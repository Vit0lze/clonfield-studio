"""Technical quality gate + capped refine loop.

Method adapted (not code) from scenario-labs/skills (MIT, b96506d): scenario-quality-gate and
scenario-refine-loop. Kept from them: a rubric of checkable lines fixed before judging, a per-line verdict that names
the failed line, cheapest-fix-first routing, one variable per round, regenerate from the baseline (never from the last
attempt), a hard round cap, stop when one line fails under two different fixes, keep the best attempt.

What this is NOT: an aesthetic or identity judge. There is no AI critic wired in, so only measurable properties are
scored; free-text rubric lines are recorded as "não avaliado". No numeric quality score is invented.
"""

import dataclasses
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

PASS, FAIL, SKIPPED = "pass", "fail", "não avaliado"


def luma(image, side=512):
    image = ImageOps.exif_transpose(image).convert("L")
    image.thumbnail((side, side))
    return np.asarray(image, dtype=np.float32)


def laplacian_variance(gray):
    lap = (-4 * gray[1:-1, 1:-1] + gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:])
    return float(lap.var())


@dataclasses.dataclass
class Verdict:
    line: str
    status: str
    reason: str = ""
    value: float | None = None


def check_not_blank(image, ctx):
    spread = float(luma(image).std())
    return Verdict("not_blank", PASS if spread >= 4 else FAIL, f"desvio de luminância {spread:.1f}" + ("" if spread >= 4 else " — imagem quase uniforme"), spread)


def check_sharp(image, ctx):
    value = laplacian_variance(luma(image))
    floor = ctx.get("sharp_floor", 25.0)
    return Verdict("sharp", PASS if value >= floor else FAIL, f"variância do Laplaciano {value:.1f} (mín. {floor:g})", value)


def check_exposure(image, ctx):
    gray = luma(image)
    dark, bright = float((gray <= 3).mean()), float((gray >= 252).mean())
    limit = ctx.get("clip_limit", 0.35)
    bad = max(dark, bright) > limit
    return Verdict("exposure", FAIL if bad else PASS, f"preto estourado {dark:.0%}, branco estourado {bright:.0%} (máx. {limit:.0%})", max(dark, bright))


def check_size(image, ctx):
    want = ctx.get("size")
    if not want:
        return Verdict("size", SKIPPED, "sem tamanho esperado")
    ok = image.size == tuple(want)
    return Verdict("size", PASS if ok else FAIL, f"{image.size[0]}×{image.size[1]} (esperado {want[0]}×{want[1]})")


def check_structure(image, ctx):
    """For edit/relight apps: the composition must stay close to the reference (low-res luminance correlation)."""
    reference = ctx.get("reference")
    if reference is None:
        return Verdict("structure", SKIPPED, "sem referência")
    a = np.asarray(ImageOps.exif_transpose(image).convert("L").resize((64, 64)), dtype=np.float32).ravel()
    b = np.asarray(ImageOps.exif_transpose(reference).convert("L").resize((64, 64)), dtype=np.float32).ravel()
    if a.std() < 1e-6 or b.std() < 1e-6:
        return Verdict("structure", FAIL, "imagem sem variação para comparar", 0.0)
    corr = float(np.corrcoef(a, b)[0, 1])
    floor = ctx.get("structure_floor", 0.5)
    return Verdict("structure", PASS if corr >= floor else FAIL, f"correlação com a referência {corr:.2f} (mín. {floor:g})", corr)


CHECKS = {f.__name__.removeprefix("check_"): f for f in (check_not_blank, check_sharp, check_exposure, check_size, check_structure)}


def judge(path, ctx, names, manual=()):
    """The verdict list for one image. Free-text rubric lines are recorded, never scored."""
    with Image.open(path) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    out = [CHECKS[name](image, ctx) for name in names]
    out += [Verdict(line, SKIPPED, "linha de texto sem avaliador automático") for line in manual]
    return out


# ---- fixes, cheapest first. "finish" = deterministic pass over the baseline output; "regenerate" = new seed only.
def unsharp(path, dest):
    with Image.open(path) as image:
        image.convert("RGB").filter(ImageFilter.UnsharpMask(radius=2, percent=160, threshold=2)).save(dest)


def autocontrast(path, dest):
    with Image.open(path) as image:
        ImageOps.autocontrast(image.convert("RGB"), cutoff=1).save(dest)


LADDER = {
    "sharp": [("finish", "unsharp", unsharp), ("regenerate", "nova seed", None)],
    "exposure": [("finish", "autocontrast", autocontrast), ("regenerate", "nova seed", None)],
    "not_blank": [("regenerate", "nova seed", None)],
    "structure": [("regenerate", "nova seed", None)],
    "size": [("regenerate", "nova seed", None)],
}


def failures(verdicts):
    return [v for v in verdicts if v.status == FAIL]


def refine(generate, params, ctx, names, workdir, manual=(), max_rounds=3, *, seed_stride=1):
    """generate(params) -> Path. Returns a report; `best` is the attempt with fewest failed lines (earliest wins ties)."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    baseline = Path(generate(params))
    attempts = [dict(round=0, how="baseline", path=baseline, verdicts=judge(baseline, ctx, names, manual))]
    used = {}  # line -> number of rungs already tried
    stop = "passou"
    for round_no in range(1, max_rounds + 1):
        failed = failures(attempts[-1]["verdicts"])
        if not failed:
            break
        line = failed[0].line
        rung = used.get(line, 0)
        ladder = LADDER.get(line, [("regenerate", "nova seed", None)])
        if rung >= len(ladder):
            stop = f"a linha «{line}» falhou sob {rung} correções diferentes: troque modelo/receita em vez de repetir"
            break
        kind, label, func = ladder[rung]
        used[line] = rung + 1
        if kind == "finish":
            target = workdir / f"{baseline.stem}_r{round_no}.png"
            func(baseline, target)  # always from the baseline output, never from the previous attempt
        else:
            changed = dict(params, seed=int(params.get("seed", 0)) + round_no * seed_stride)
            target = Path(generate(changed))
        attempts.append(dict(round=round_no, how=f"{kind}: {label}", fixes=line, path=target,
                             verdicts=judge(target, ctx, names, manual)))
    else:
        stop = "limite de rodadas" if failures(attempts[-1]["verdicts"]) else "passou"
    if stop == "passou" and failures(attempts[-1]["verdicts"]):
        stop = "limite de rodadas"
    best = min(attempts, key=lambda a: (len(failures(a["verdicts"])), a["round"]))
    return dict(best=best, attempts=attempts, stop=stop, passed=not failures(best["verdicts"]))


def summarize(report):
    lines = []
    for a in report["attempts"]:
        bad = [v.line for v in failures(a["verdicts"])]
        lines.append(f"rodada {a['round']} ({a['how']}): " + ("ok" if not bad else "falhou " + ", ".join(bad)))
    return " · ".join(lines) + f" → {report['stop']}"


def technical_report(verdicts):
    """An unevaluated requested check cannot certify the image."""
    incomplete = [v for v in verdicts if v.status == SKIPPED]
    failed = failures(verdicts)
    status = 'fail' if failed else 'incomplete' if incomplete or not verdicts else 'pass'
    return dict(passed=status == 'pass', status=status,
                reasons=[dict(line=v.line, reason=v.reason, status=v.status) for v in [*failed, *incomplete]],
                verdicts=[dataclasses.asdict(v) for v in verdicts])


def _file_identity(file):
    st = file.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _video_clock(path, check):
    """Read first/last decoded timestamps with a cancellable, bounded ffprobe."""
    import math
    import subprocess
    import tempfile
    import time
    from array import array
    from statistics import median

    file = Path(path)
    before = _file_identity(file)
    with tempfile.TemporaryFile(mode='w+t', encoding='utf-8') as output:
        proc = subprocess.Popen(['ffprobe', '-v', 'error', '-threads', '2', '-select_streams', 'v:0', '-show_frames',
                                 '-show_entries', 'frame=best_effort_timestamp_time,pkt_duration_time,duration_time:format=start_time',
                                 '-of', 'compact=p=1', str(path)], stdout=output, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 120
        try:
            while True:
                check()
                try:
                    code = proc.wait(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > deadline:
                        raise TimeoutError('A leitura dos timestamps excedeu o tempo limite.')
            check()
            if code:
                raise ValueError('Não foi possível ler os timestamps do vídeo.')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        output.seek(0)
        last = last_duration = origin = None
        timestamps = array('d')
        for i, row in enumerate(output):
            if i % 1000 == 0:
                check()
            section, *cells = row.strip().split('|')
            fields = dict(cell.split('=', 1) for cell in cells if '=' in cell)
            if section == 'format':
                try:
                    origin = float(fields['start_time'])
                except (KeyError, ValueError):
                    pass
            if section != 'frame':
                continue
            try:
                pts = float(fields['best_effort_timestamp_time'])
            except (KeyError, ValueError):
                continue
            if not math.isfinite(pts):
                continue
            frame_duration = None
            for name in ('duration_time', 'pkt_duration_time'):
                try:
                    value = float(fields[name])
                    if math.isfinite(value) and value > 0:
                        frame_duration = value
                        break
                except (KeyError, ValueError):
                    continue
            timestamps.append(pts)
            if last is None or pts > last:
                last, last_duration = pts, frame_duration
    if before != _file_identity(file):
        raise ValueError('A tomada mudou durante a leitura de timestamps.')
    if not timestamps or last is None or last_duration is None:
        raise ValueError('A faixa não possui timestamps e duração final verificáveis.')
    ordered = sorted(timestamps)
    first = ordered[0]
    steps = [b - a for a, b in zip(ordered, ordered[1:]) if b > a]
    typical = median(steps) if steps else None
    gaps = []
    gap_limit = max(.25, 4 * typical) if typical is not None else None
    if gap_limit is not None and len(steps) >= 4:
        for a, b in zip(ordered, ordered[1:]):
            if b - a + 1e-6 >= gap_limit:
                gaps.append(dict(start=a - first, end=b - first, duration=b - a))
    return dict(duration=last - first + last_duration, single_frame=first == last,
                picture_start=max(0., first - origin) if origin is not None and math.isfinite(origin) else 0.,
                frame_count=len(timestamps), median_frame_interval=typical, gap_limit=gap_limit, gaps=gaps)


def _rapid_luma_changes(samples, threshold):
    """Locate repeated opposite luma changes at intervals of at most 125 ms."""
    result = []
    start = end = None
    sign, count, peak = 0, 0, 0.

    def close():
        if count >= 4:
            result.append(dict(start=start, end=end, duration=end - start, changes=count, peak_luma_delta=peak))

    for (a, before), (b, after) in zip(samples, samples[1:]):
        delta = after - before
        direction = 1 if delta > 0 else -1
        if abs(delta) < threshold or not 0 < b - a <= .125001:
            close()
            count = 0
            continue
        if count and direction == sign:
            close()
            count = 0
        if not count:
            start, peak = a, 0.
        end, sign = b, direction
        peak = max(peak, abs(delta))
        count += 1
    close()
    return result


def video_quality(path, check, *, freeze_seconds=1.0, freeze_noise=.003,
                  black_seconds=1.0, black_pixel=.10, black_ratio=.98, flicker_delta=.18):
    """Detect technical intervals on decoded frames, in seconds from the first picture."""
    import math
    import re
    import subprocess
    import tempfile
    import time

    limits = ((freeze_seconds, .1, 60), (freeze_noise, .000001, 1),
              (black_seconds, .1, 60), (black_pixel, 0, 1), (black_ratio, 0, 1), (flicker_delta, .01, 1))
    if any(not math.isfinite(v) or not low <= v <= high for v, low, high in limits):
        raise ValueError('Limites de análise temporal inválidos.')
    check()
    file = Path(path)
    identity = _file_identity(file)
    clock = _video_clock(file, check)
    duration = clock['duration']
    check()
    filters = (f'setpts=PTS-STARTPTS,freezedetect=n={freeze_noise}:d=0,'
               f'blackdetect=d=0:pix_th={black_pixel}:pic_th={black_ratio},metadata=print,'
               'scale=160:90:flags=area,format=yuv420p,signalstats,metadata=print:key=lavfi.signalstats.YAVG')
    with tempfile.TemporaryFile(mode='w+t', encoding='utf-8') as log:
        proc = subprocess.Popen(['ffmpeg', '-hide_banner', '-nostdin', '-nostats', '-xerror', '-v', 'info',
                                 '-threads', '2', '-filter_threads', '1', '-i', str(path),
                                 '-map', '0:v:0', '-an', '-vf', filters, '-f', 'null', '-'],
                                stdout=subprocess.DEVNULL, stderr=log)
        deadline = time.monotonic() + 1800
        try:
            while True:
                check()
                try:
                    code = proc.wait(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > deadline:
                        raise TimeoutError('A análise temporal excedeu o tempo limite.')
            check()
            if code:
                raise ValueError('Não foi possível analisar o vídeo com FFmpeg; confira os filtros instalados.')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        log.seek(0)
        freezes, blacks, samples = [], [], []
        freeze_start = black_start = timestamp = None
        number = r'(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)'

        def add(intervals, start, end, threshold):
            end = min(duration, end)
            length = max(0.0, end - start)
            if length + 1e-6 >= threshold:
                intervals.append(dict(start=start, end=end, duration=length))

        for index, line in enumerate(log):
            if index % 1000 == 0:
                check()
            match = re.search(r'pts_time:' + number, line)
            if match:
                timestamp = float(match.group(1))
            match = re.search(r'lavfi\.signalstats\.YAVG=' + number, line)
            if match and timestamp is not None:
                samples.append((timestamp, float(match.group(1)) / 255))
            match = re.search(r'lavfi\.freezedetect\.freeze_start=' + number, line)
            if match:
                freeze_start = float(match.group(1))
            match = re.search(r'lavfi\.freezedetect\.freeze_end=' + number, line)
            if match and freeze_start is not None:
                add(freezes, freeze_start, float(match.group(1)), freeze_seconds)
                freeze_start = None
            match = re.search(r'lavfi\.black_start=' + number, line)
            if match:
                black_start = float(match.group(1))
            match = re.search(r'lavfi\.black_end=' + number, line)
            if match and black_start is not None:
                add(blacks, black_start, float(match.group(1)), black_seconds)
                black_start = None
    if identity != _file_identity(file):
        raise ValueError('A tomada mudou durante a análise temporal.')
    if len(samples) != clock['frame_count']:
        raise ValueError('A análise não conseguiu medir a luminosidade de todos os quadros.')
    if freeze_start is not None:
        add(freezes, freeze_start, duration, freeze_seconds)
    elif clock['single_frame']:
        add(freezes, 0.0, duration, freeze_seconds)
    if black_start is not None:
        add(blacks, black_start, duration, black_seconds)
    return dict(passed=not (freezes or blacks), status='fail' if freezes or blacks else 'pass',
                duration=duration, freeze=freezes, black=blacks,
                flicker=_rapid_luma_changes(samples, flicker_delta), gaps=clock['gaps'],
                picture_start=clock['picture_start'], frame_count=clock['frame_count'],
                median_frame_interval=clock['median_frame_interval'],
                thresholds=dict(freeze_seconds=freeze_seconds, freeze_noise=freeze_noise,
                                black_seconds=black_seconds, black_pixel=black_pixel, black_ratio=black_ratio,
                                flicker_delta=flicker_delta, gap_seconds=clock['gap_limit']))
