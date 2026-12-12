"""Bounded CPU template tracking for Chroma exclusion boxes; no model downloads."""
import bisect
import json
import math
import re
import subprocess
import tempfile
import time
from pathlib import Path
from fractions import Fraction

import numpy as np

import cf_cinema

MAX_SECONDS = 12.0
MAX_KEYFRAMES = 16
MAX_ANALYSIS_FRAMES = 145
MAX_DECODE_FRAMES = 2400
MAX_SIDE = 192
MIN_SCORE = .65
MIN_MARGIN = .04
MAX_DISPLACEMENT_ERROR = .55


def _scene_break(previous, current):
    """Identify a widespread tonal change before matching a local texture."""
    delta = np.abs(current.astype(np.int16) - previous)
    return np.count_nonzero(delta > 36) > delta.size * .55


def validate_box(box):
    try:
        values = [box[k] for k in ('x', 'y', 'w', 'h')]
        if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in values):
            raise ValueError
        x, y, w, h = values
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1 or y + h > 1:
            raise ValueError
    except (TypeError, KeyError, ValueError):
        raise ValueError('Caixa inválida: use x, y, w e h normalizados dentro da imagem.') from None
    return dict(x=float(x), y=float(y), w=float(w), h=float(h))


def _check(control):
    if control is not None and control.cancelled:
        raise cf_cinema.Cancelled('Rastreamento cancelado.')


def validate_start(start):
    if type(start) not in (int, float) or not 0 <= start <= 1e7:
        raise ValueError('Informe um tempo de início válido dentro da tomada.')
    return float(start)


def validate_keyframe_limit(limit):
    if type(limit) is not int or not 1 <= limit <= MAX_KEYFRAMES:
        raise ValueError(f'Informe um limite de chaves entre 1 e {MAX_KEYFRAMES}.')
    return limit


def _capture(command, control):
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 120
    try:
        while True:
            _check(control)
            try:
                out, err = proc.communicate(timeout=.2)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    raise TimeoutError('A leitura dos quadros excedeu o tempo limite.')
        if proc.returncode:
            raise ValueError('Não foi possível ler o vídeo para rastreamento.')
        return out, err
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


def _probe(video, control, *, origin=False):
    # A two-second allowance covers ordinary container start offsets while keeping the probe bounded.
    out, _ = _capture(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-read_intervals',
                      f'%+{MAX_SECONDS + 2:g}', '-show_streams', '-show_frames', '-show_entries',
                      'stream=width,height,start_time,duration:stream_side_data=rotation:stream_tags=rotate:frame=best_effort_timestamp_time',
                      '-of', 'json', str(video)], control)
    try:
        data = json.loads(out)
        stream = data['streams'][0]
        raw = [float(f['best_effort_timestamp_time']) for f in data['frames']]
        if not raw or not all(math.isfinite(t) for t in raw) or any(b <= a for a, b in zip(raw, raw[1:])):
            raise ValueError('O vídeo não tem timestamps de quadros válidos.')
        times = [t - raw[0] for t in raw]
        width, height = int(stream['width']), int(stream['height'])
        rot = float(next((s['rotation'] for s in stream.get('side_data_list', []) if 'rotation' in s),
                         stream.get('tags', {}).get('rotate', 0))) % 360
        if not math.isfinite(rot) or min(abs(rot - n) for n in (0, 90, 180, 270, 360)) > .01:
            raise ValueError('Rotação do vídeo não suportada.')
        if abs(rot - 90) < .01 or abs(rot - 270) < .01:
            width, height = height, width
        try:
            duration = float(stream.get('duration'))
            if not math.isfinite(duration) or duration <= 0:
                duration = None
        except (TypeError, ValueError):
            duration = None
        return (width, height, times, duration, raw[0]) if origin else (width, height, times, duration)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('Não foi possível ler os timestamps do vídeo.') from exc


def _seek_frames(video, path, start, origin, width, height, control):
    """Keep the frame underneath the requested cursor, then keep actual source PTS."""
    cursor = origin + start
    preroll = cursor - 2
    seek = ['-seek_timestamp', '1', '-ss', f'{preroll:.9f}'] if preroll > origin and preroll > 0 else []
    vf = (f'trim=start={preroll:.9f}:end={cursor + MAX_SECONDS + .000001:.9f},'
          f'scale={width}:{height}:flags=area,format=gray,showinfo')
    _, log = _capture(['ffmpeg', '-hide_banner', '-nostdin', '-y', '-nostats', '-copyts', *seek, '-i', str(video),
                      '-map', '0:v:0', '-vf', vf, '-filter_threads', '1', '-fps_mode', 'passthrough',
                      '-frames:v', str(MAX_DECODE_FRAMES), '-threads', '1', '-f', 'rawvideo', str(path)], control)
    info = log.decode(errors='replace')
    clock = re.search(r'showinfo.*config in time_base:\s*(\d+/\d+)', info)
    pts = re.findall(r'showinfo.*\bn:\s*\d+\s+pts:\s*(-?\d+)', info)
    frame_bytes = width * height
    count, remainder = divmod(path.stat().st_size, frame_bytes)
    if remainder or not clock or not count or len(pts) < count:
        raise ValueError('Não consegui ler o intervalo solicitado para rastreamento.')
    scale = Fraction(clock.group(1))
    times = [round(float(int(pts[i]) * scale) - origin, 6) for i in range(count)]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError('O intervalo selecionado não tem timestamps de quadros válidos.')
    anchor = bisect.bisect_right(times, start + .000001) - 1
    if anchor < 0 or anchor >= count - 1:
        raise ValueError('Escolha uma chave num quadro válido com imagem depois dele.')
    return times, anchor


def _match(image, template, x, y):
    """Zero-mean normalized cross-correlation using FFT and integral-window sums."""
    h, w = template.shape
    radius = max(8, int(max(w, h) * 1.2))
    x0, y0 = max(0, x-radius), max(0, y-radius)
    x1, y1 = min(image.shape[1], x+w+radius), min(image.shape[0], y+h+radius)
    region = image[y0:y1, x0:x1].astype(np.float64)
    centered = template.astype(np.float64) - float(template.mean())
    norm = float(np.sqrt(np.square(centered).sum()))
    shape = (region.shape[0] + h - 1, region.shape[1] + w - 1)
    dots = np.fft.irfft2(np.fft.rfft2(region, shape) * np.fft.rfft2(centered[::-1, ::-1], shape), shape)[h-1:region.shape[0], w-1:region.shape[1]]
    def windows(values):
        integral = np.pad(values, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return integral[h:, w:] - integral[:-h, w:] - integral[h:, :-w] + integral[:-h, :-w]
    sums = windows(region)
    energy = np.maximum(0, windows(region * region) - sums * sums / (w * h))
    denominator = np.sqrt(energy) * norm
    scores = np.divide(dots, denominator, out=np.full_like(dots, -1), where=denominator > 1e-8)
    iy, ix = np.unravel_index(np.argmax(scores), scores.shape)
    score = float(scores[iy, ix])
    rival = scores.copy()
    gap = max(3, min(w, h) // 3)
    rival[max(0, iy-gap):iy+gap+1, max(0, ix-gap):ix+gap+1] = -1
    margin = score - float(rival.max())
    return x0 + int(ix), y0 + int(iy), score, margin


def _compress(points, width, height, max_keyframes=MAX_KEYFRAMES):
    """Keep the largest interpolation errors first, with a deterministic earliest tie break."""
    if len(points) <= 1:
        return []
    selected = {0, len(points) - 1}
    while len(selected) - 1 < max_keyframes:
        worst_error, worst_index = 0.5, None  # subpixel differences do not need a keyframe
        indices = sorted(selected)
        for left, right in zip(indices, indices[1:]):
            a, b = points[left], points[right]
            span = b['time'] - a['time']
            for i in range(left + 1, right):
                p = points[i]
                fraction = (p['time'] - a['time']) / span
                dx = (p['x'] - (a['x'] + fraction * (b['x'] - a['x']))) * width
                dy = (p['y'] - (a['y'] + fraction * (b['y'] - a['y']))) * height
                error = math.hypot(dx, dy)
                if error > worst_error:
                    worst_error, worst_index = error, i
        if worst_index is None:
            break
        selected.add(worst_index)
    return [points[i] for i in sorted(selected) if i]


def track(video, box, *, start=0, max_keyframes=MAX_KEYFRAMES, control=None, progress=None):
    """Suggest keys after the cursor on a clock relative to the first picture frame."""
    base = validate_box(box)
    start = validate_start(start)
    max_keyframes = validate_keyframe_limit(max_keyframes)
    say = progress or (lambda *a, **k: None)
    _check(control)
    say(.02, desc='Lendo tempos da tomada')
    width, height, times, duration, origin = _probe(video, control, origin=True)
    if start and duration is not None and start >= duration:
        raise ValueError('O início está no fim ou fora da faixa de vídeo.')
    if width < 2 or height < 2:
        raise ValueError('O vídeo tem dimensões inválidas.')
    scale = min(1.0, MAX_SIDE / max(width, height))
    sw, sh = max(2, round(width * scale)), max(2, round(height * scale))
    x, y = round(base['x'] * sw), round(base['y'] * sh)
    w, h = round(base['w'] * sw), round(base['h'] * sh)
    w, h = min(w, sw-x), min(h, sh-y)
    if w < 8 or h < 8:
        raise ValueError('A caixa é pequena demais para rastrear nesta resolução.')
    with tempfile.TemporaryDirectory(prefix='clonfield-track-') as temp:
        raw = Path(temp) / 'frames.gray'
        say(.1, desc='Preparando quadros reduzidos')
        anchor = 0
        if start:
            times, anchor = _seek_frames(video, raw, start, origin, sw, sh, control)
        last_index = bisect.bisect_right(times, start + MAX_SECONDS) - 1
        limit = times[last_index]
        indexes = list(range(anchor, last_index + 1))
        subsampled = len(indexes) > MAX_ANALYSIS_FRAMES
        if subsampled:
            indexes = sorted({min(bisect.bisect_left(times, times[anchor] + n * (limit - times[anchor])
                                                     / (MAX_ANALYSIS_FRAMES - 1), lo=anchor), last_index)
                              for n in range(MAX_ANALYSIS_FRAMES)})
        if start:
            images = np.memmap(raw, dtype=np.uint8, mode='r', shape=(len(times), sh, sw))[indexes]
        else:
            select = '+'.join(f'eq(n\\,{index})' for index in indexes)
            cf_cinema._run(['-i', video, '-map', '0:v:0', '-vf', f'select={select},scale={sw}:{sh}:flags=area,format=gray',
                            '-fps_mode', 'passthrough', '-frames:v', str(len(indexes)), '-threads', '1', '-f', 'rawvideo', raw],
                           control, timeout=120)
            if raw.stat().st_size != len(indexes) * sw * sh:
                raise ValueError('Não consegui ler todos os quadros escolhidos para rastreamento.')
            images = np.memmap(raw, dtype=np.uint8, mode='r', shape=(len(indexes), sh, sw))
        template = np.array(images[0, y:y+h, x:x+w], copy=True)
        if float(template.std()) < 5:
            raise ValueError('A caixa tem pouco detalhe para rastrear; escolha uma região com mais textura.')
        anchor_time = round(times[anchor], 6)
        trajectory = [dict(time=start, **base)]
        warning = stop = None
        vx = vy = 0.
        for k, index in enumerate(indexes[1:], 1):
            _check(control)
            say(.1 + .85*k/max(1, len(indexes)-1), desc='Rastreando a caixa')
            nx, ny, score, margin = _match(images[k], template, x, y)
            step = index - indexes[k - 1]
            error = math.hypot(nx - x - vx * step, ny - y - vy * step)
            reason = None
            if _scene_break(images[k - 1], images[k]):
                reason = 'scene_change'
                detail = 'mudança brusca de cena'
            elif score < MIN_SCORE or margin < MIN_MARGIN:
                reason = 'ambiguous_target'
                detail = 'alvo perdido ou ambíguo'
            elif error > max(4, MAX_DISPLACEMENT_ERROR * max(w, h)):
                reason = 'motion_jump'
                detail = 'salto de posição incompatível com o movimento observado'
            if reason:
                stop = dict(time=round(times[index], 6), reason=reason)
                warning = f'Rastreamento interrompido em {times[index]:.2f} s: {detail}. Revise os pontos.'
                break
            vx, vy = (nx - x) / step, (ny - y) / step
            x, y = nx, ny
            trajectory.append(dict(time=round(times[index], 6), x=min(round(x/sw, 6), 1-base['w']),
                                   y=min(round(y/sh, 6), 1-base['h']), w=base['w'], h=base['h']))
        del images
    keyframes = _compress(trajectory, sw, sh, max_keyframes)
    if warning is None and (times[-1] >= start + MAX_SECONDS or
                            start and duration is not None and duration > start + MAX_SECONDS):
        warning = f'Rastreamento limitado a {MAX_SECONDS:g} s após o início escolhido; revise os pontos.'
    elif warning is None and start and len(times) == MAX_DECODE_FRAMES:
        warning = 'O intervalo atingiu o limite de quadros da análise; revise os pontos.'
    elif warning is None and duration is None:
        warning = 'Não foi possível confirmar a duração total da tomada; revise os pontos.'
    elif warning is None and duration > start + MAX_SECONDS:
        warning = 'A duração informada não corresponde aos quadros lidos; confirme o fim da tomada e revise os pontos.'
    if subsampled:
        detail = 'Alguns quadros não foram analisados; confira possíveis oclusões breves.'
        warning = f'{warning} {detail}' if warning else detail
    return dict(start=anchor_time, keyframes=keyframes, warning=warning, stop=stop,
                tracked_until=keyframes[-1]['time'] if keyframes else anchor_time)
