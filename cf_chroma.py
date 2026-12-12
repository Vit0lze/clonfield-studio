"""Replace a green background in a video with a still image using FFmpeg."""
import json
import bisect
import math
import re
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from PIL import Image

import cf_cinema
import cf_finish


BACKGROUND_MOTION = {"start_x": .5, "start_y": .5, "start_zoom": 1.,
                     "end_x": .5, "end_y": .5, "end_zoom": 1.}
BACKGROUND_AXES = ("x", "y", "zoom")
MAX_BACKGROUND_KEYS = 12


def _motion_values(settings):
    if settings is None:
        settings = {}
    if not isinstance(settings, dict) or settings.keys() - (BACKGROUND_MOTION.keys() | {"keyframes"}):
        raise ValueError("Informe os ajustes de movimento do cenário.")
    values = {axis: settings.get(axis, default) for axis, default in BACKGROUND_MOTION.items()}

    def coordinate(axis, value):
        low, high = (1, 2) if axis.endswith("_zoom") else (0, 1)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError("Use posições do cenário entre 0 e 1 e zoom entre 1 e 2.")
    for axis, value in values.items():
        coordinate(axis, value)
    keys = settings.get("keyframes", [])
    if not isinstance(keys, list) or len(keys) > MAX_BACKGROUND_KEYS:
        raise ValueError(f"Use até {MAX_BACKGROUND_KEYS} chaves intermediárias de cenário.")
    previous = 0.
    normalized = []
    for key in keys:
        if not isinstance(key, dict) or set(key) != {"time", *BACKGROUND_AXES}:
            raise ValueError("Cada chave de cenário precisa de tempo, posição e zoom.")
        at = key["time"]
        if type(at) not in (int, float) or not 0 < at <= 1e7:
            raise ValueError("Use tempos positivos e crescentes nas chaves de cenário.")
        at = round(at, 6)
        if at <= previous:
            raise ValueError("Use tempos positivos e crescentes nas chaves de cenário.")
        for axis in BACKGROUND_AXES:
            coordinate(f"key_{axis}", key[axis])
        normalized.append({**key, "time": at})
        previous = at
    return values, normalized


def _motion_filter(values, keys, last_frame):
    first = {axis: values[f"start_{axis}"] for axis in BACKGROUND_AXES}
    last = {axis: values[f"end_{axis}"] for axis in BACKGROUND_AXES}
    points = [dict(first, time=0.), *keys]
    if last_frame > 0:
        points.append(dict(last, time=last_frame))

    def interpolate(axis):
        expr = f"{points[-1][axis]:.12g}"
        for a, b in reversed(list(zip(points, points[1:]))):
            start, span = a["time"], b["time"] - a["time"]
            step = f"{a[axis]:.12g}+({b[axis]-a[axis]:.12g})*clip((T-{start:.9f})/{span:.9f},0,1)"
            expr = f"if(lt(T,{b['time']:.9f}),{step},{expr})"
        return f"({expr})"
    # Each GEQ slice prepares its coefficients once per frame, using that frame's PTS.
    expression = (f"if(eq(ld(4),N+1),0,st(4,N+1);st(1,1/{interpolate('zoom')});"
                  f"st(2,(W-1)*(1-ld(1))*{interpolate('x')});st(3,(H-1)*(1-ld(1))*{interpolate('y')}));"
                  "p(X*ld(1)+ld(2),Y*ld(1)+ld(3))")
    planes = ":".join(f"{plane}='{expression}'" for plane in ("lum", "cb", "cr"))
    return f"format=yuv420p,geq={planes}"


def _active_interval(box, duration):
    """Return the optional picture interval on the editor's microsecond clock."""
    start, end = box.get("active_from"), box.get("active_until")
    if start is None and end is None:
        return 0, None
    values = [value for value in (start, end) if value is not None]
    if any(type(value) not in (int, float) or not 0 <= value <= 1e7 for value in values):
        raise ValueError("Intervalo inválido na caixa de exclusão. Use tempos em segundos.")
    first = round((start or 0) * 1e6)
    last = round(end * 1e6) if end is not None else None
    limit = round(duration * 1e6) if duration is not None else None
    if ((last is not None and last <= first)
            or (limit is not None and (first >= limit or (last is not None and last > limit)))):
        raise ValueError("Intervalo inválido na caixa de exclusão. O fim deve vir após o início e caber na tomada.")
    return first, last


def _exclusion_filters(boxes, width, height, duration=None):
    if boxes is None:
        return []
    if not isinstance(boxes, list) or len(boxes) > 16:
        raise ValueError("Use até 16 caixas de exclusão.")
    filters = []
    def rectangle(box):
        try:
            values = [box[k] for k in ("x", "y", "w", "h")]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
                raise ValueError
            x, y, w, h = values
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1 or y + h > 1:
                raise ValueError
        except (TypeError, KeyError, ValueError):
            raise ValueError("Caixa de exclusão inválida: use x, y, largura e altura normalizados dentro da imagem.") from None
        return values

    def interpolate(points, axis):
        # Build a piecewise linear expression in video time T, holding the last keyframe.
        expr = f"{points[-1][1][axis]:.12g}"
        for (start, before), (end, after) in reversed(list(zip(points, points[1:]))):
            linear = f"({before[axis]:.12g}+({after[axis] - before[axis]:.12g})*(T-{start:.12g})/({end - start:.12g}))"
            expr = f"if(lt(T\\,{end:.12g})\\,{linear}\\,{expr})"
        return expr

    for box in boxes:
        x, y, w, h = rectangle(box)
        first, last = _active_interval(box, duration)
        frames = box.get("keyframes", [])
        if not isinstance(frames, list) or len(frames) > 16:
            raise ValueError("Use até 16 keyframes por caixa de exclusão.")
        points = [(0.0, [x, y, w, h])]
        for frame in frames:
            try:
                t = frame["time"]
                if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or t <= points[-1][0] or (duration is not None and t > duration):
                    raise ValueError
                points.append((float(t), rectangle(frame)))
            except (TypeError, KeyError, ValueError):
                raise ValueError("Keyframes inválidos: tempos devem ser crescentes, maiores que zero e dentro do vídeo; cada caixa deve ser válida.") from None
        if frames:
            xx, yy, ww, hh = (interpolate(points, i) for i in range(4))
            x0, y0 = f"floor(({xx})*{width})", f"floor(({yy})*{height})"
            x1, y1 = f"ceil((({xx})+({ww}))*{width})", f"ceil((({yy})+({hh}))*{height})"
        else:
            x0, y0 = math.floor(x * width), math.floor(y * height)
            x1, y1 = math.ceil((x + w) * width), math.ceil((y + h) * height)
        # Write exact alpha zero, independent of video-level black (16 in limited range).
        test = f"gte(X\\,{x0})*lt(X\\,{x1})*gte(Y\\,{y0})*lt(Y\\,{y1})"
        if first:
            test += f"*gte(round(T*1000000)\\,{first})"
        if last is not None:
            test += f"*lt(round(T*1000000)\\,{last})"
        filters.append(f"geq=lum='if({test}\\,0\\,lum(X\\,Y))'")
    return filters


def _frame_timing(path, *, prefer_frames=False):
    """Read exact video PTS and duration on the stream timebase, including duration-less containers."""
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-show_frames",
                             "-show_entries", "stream=width,height,time_base,duration,duration_ts:stream_side_data=rotation:stream_tags=rotate:frame=best_effort_timestamp,duration,pkt_duration,duration_time,pkt_duration_time",
                             "-of", "json", str(path)], capture_output=True, text=True, check=True, timeout=120)
    data = json.loads(result.stdout)
    stream, frames = data["streams"][0], data["frames"]
    base = Fraction(stream["time_base"])
    if base <= 0 or not frames:
        raise ValueError("Base de tempo ou quadros inválidos.")
    ticks = [int(frame["best_effort_timestamp"]) for frame in frames]
    if any(b <= a for a, b in zip(ticks, ticks[1:])):
        raise ValueError("Timestamps de vídeo inválidos.")
    stream["_first_frame_time"] = float(ticks[0] * base)
    duration_ticks = stream.get("duration_ts")
    duration_value = stream.get("duration")
    if not prefer_frames and duration_ticks not in (None, "N/A"):
        length = int(duration_ticks) * base
    elif not prefer_frames and duration_value not in (None, "N/A"):
        length = Fraction(duration_value)
    else:
        last = frames[-1]
        last_ticks = last.get("duration") or last.get("pkt_duration")
        last_seconds = last.get("duration_time") or last.get("pkt_duration_time")
        tail = int(last_ticks) * base if last_ticks not in (None, "N/A") else Fraction(last_seconds)
        length = (ticks[-1] - ticks[0]) * base + tail
    if length <= 0:
        raise ValueError("Duração de vídeo inválida.")
    return stream, length, [(tick - ticks[0]) * base for tick in ticks]


def _validate_external_matte(video, matte, size, duration, source_timing=None):
    """Match display dimensions, duration and exact relative timestamps in a common rational timebase."""
    def inspect(path, timing=None):
        stream, length, times = timing if timing is not None else _frame_timing(path, prefer_frames=Path(path).suffix.lower() in (".mkv", ".webm"))
        width, height = int(stream["width"]), int(stream["height"])
        rotation = float(next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s), stream.get("tags", {}).get("rotate", 0))) % 360
        if not math.isfinite(rotation) or min(abs(rotation - n) for n in (0, 90, 180, 270, 360)) > .01:
            raise ValueError("Rotação da máscara externa não suportada.")
        if abs(rotation - 90) < .01 or abs(rotation - 270) < .01:
            width, height = height, width
        return (width, height), length, times

    try:
        _, video_duration, video_times = inspect(video, source_timing)
        matte_size, matte_duration, matte_times = inspect(matte)
        if matte_size != size:
            raise ValueError("dimensões diferentes")
        if abs(float(video_duration) - duration) > .000001 or matte_duration != video_duration:
            raise ValueError("duração diferente")
        if video_times != matte_times:
            raise ValueError("quadros ou timestamps diferentes")
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"Máscara externa incompatível com a tomada: {exc}.") from exc


def render(video, background, out_dir, similarity=0.20, blend=0.10, despill=True, control=None, key_color="#00ff00", matte_preview=False, preserve_audio=True, exclusion_boxes=None, timing=None, matte_video=False, external_matte=None, background_in=0, background_loop=False, background_motion=None):
    motion, motion_keys = _motion_values(background_motion)
    if external_matte is None:
        if not isinstance(key_color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", key_color):
            raise ValueError("Cor do fundo inválida. Use # seguido de seis dígitos hexadecimais, por exemplo #00b140.")
        try:
            similarity, blend = float(similarity), float(blend)
            if not math.isfinite(similarity) or not 0.00001 <= similarity <= 1 or not math.isfinite(blend) or not 0 <= blend <= 1:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("Similaridade deve estar entre 0,00001 e 1; suavidade entre 0 e 1.") from None
    source_timing = None
    if isinstance(background_in, bool) or not isinstance(background_in, (int, float)) or not math.isfinite(background_in) or background_in < 0:
        raise ValueError("O início do cenário deve ser um número de segundos igual ou maior que zero.")
    if not isinstance(background_loop, bool):
        raise ValueError("A repetição do cenário precisa ser verdadeira ou falsa.")
    background_video = Path(background).suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")
    if not background_video:
        try:
            with Image.open(background) as image:
                image.verify()
        except (OSError, ValueError):
            raise ValueError("Não consegui abrir a imagem de fundo.") from None
        if background_in or background_loop:
            raise ValueError("Início e repetição do cenário exigem um vídeo de fundo.")
    elif background_loop and background_in:
        raise ValueError("Repetição do cenário só é compatível com início em zero.")
    try:
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,sample_aspect_ratio,avg_frame_rate,duration,start_time:stream_side_data=rotation:stream_tags=rotate:format=start_time", "-of", "json", str(video)], capture_output=True, text=True, check=True, timeout=30)
        data = json.loads(probe.stdout)
        streams = data["streams"]
        stream = next(item for item in streams if item.get("codec_type") == "video")
        audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
        try:
            picture_start = float(stream["start_time"]) - float(data["format"]["start_time"])
            if not math.isfinite(picture_start):
                raise ValueError
            picture_start = max(0.0, picture_start)
        except (KeyError, TypeError, ValueError):
            picture_start = 0.0
        width, height = int(stream["width"]), int(stream["height"])
        sar_text = stream.get("sample_aspect_ratio") or "1:1"
        try:
            sar = Fraction(sar_text.replace(":", "/")) if sar_text not in ("N/A", "0:1") else Fraction(1)
            if sar <= 0:
                raise ValueError
        except (ValueError, ZeroDivisionError, AttributeError):
            raise ValueError("Proporção de pixels do vídeo inválida.") from None
        rotation = next((entry.get("rotation") for entry in stream.get("side_data_list", []) if entry.get("rotation") is not None),
                        stream.get("tags", {}).get("rotate", 0))
        rotation = float(rotation) % 360
        if not math.isfinite(rotation) or min(abs(rotation - n) for n in (0, 90, 180, 270, 360)) > .01:
            raise ValueError("Rotação do vídeo não suportada; use múltiplos de 90 graus.")
        if abs(rotation - 90) < .01 or abs(rotation - 270) < .01:
            width, height = height, width
            sar = 1 / sar
        display_width = max(2, round(width * sar / 2) * 2)
        if display_width > 32768:
            raise ValueError("Proporção de pixels do vídeo é grande demais para compor o cenário.")
        rate = stream.get("avg_frame_rate") or "25/1"
        if rate == "0/0":
            raise ValueError("Não consegui determinar a taxa de quadros do vídeo.")
        try:
            duration = float(stream.get("duration", "nan"))
        except (TypeError, ValueError):
            duration = float("nan")
        if Path(video).suffix.lower() in (".mkv", ".webm") or not math.isfinite(duration) or duration <= 0:
            # Some containers omit stream duration: derive it from actual decoded frame timestamps.
            try:
                source_timing = _frame_timing(video, prefer_frames=Path(video).suffix.lower() in (".mkv", ".webm"))
                duration = float(source_timing[1])
                stream["start_time"] = source_timing[0]["_first_frame_time"]
                try:
                    picture_start = max(0.0, float(stream["start_time"]) - float(data["format"]["start_time"]))
                    if not math.isfinite(picture_start):
                        picture_start = 0.0
                except (KeyError, TypeError, ValueError):
                    picture_start = 0.0
            except (OSError, subprocess.SubprocessError, IndexError, KeyError, TypeError, ValueError, ZeroDivisionError):
                raise ValueError("Não consegui determinar a duração da faixa de vídeo; converta o arquivo para um formato com timestamps válidos.") from None
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Não consegui determinar a duração da faixa de vídeo; converta o arquivo para um formato com timestamps válidos.")
        if width < 2 or height < 2 or width % 2 or height % 2:
            raise ValueError("O vídeo precisa ter largura e altura pares para o MP4.")
    except (subprocess.SubprocessError, OSError, KeyError, IndexError, StopIteration, json.JSONDecodeError):
        raise ValueError("Não consegui ler o vídeo de entrada com ffprobe.") from None
    if external_matte is not None:
        _validate_external_matte(video, external_matte, (width, height), duration, source_timing)
    if background_video:
        try:
            _, background_duration, background_times = _frame_timing(background, prefer_frames=Path(background).suffix.lower() in (".mkv", ".webm"))
            first = bisect.bisect_left(background_times, Fraction(str(background_in)))
            if first >= len(background_times):
                raise ValueError("O início está além do último quadro do cenário.")
            available = float(background_duration - background_times[first])
            if not background_loop and available + .000001 < duration:
                raise ValueError("O vídeo do cenário é curto para a tomada; escolha outro trecho ou ative a repetição.")
        except (OSError, subprocess.SubprocessError, KeyError, IndexError, TypeError, ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"Não foi possível usar o vídeo de cenário: {exc}") from exc
    destination = cf_finish.output_path(out_dir, "chroma", ".mp4")
    exclusions = _exclusion_filters(exclusion_boxes, width, height, duration)
    # Bound both the repeated still and the output by video duration, never by audio duration.
    key = f"format=yuva420p,chromakey=0x{key_color[1:]}:{similarity}:{blend}" if external_matte is None else ""
    matte_key = key
    red, green, blue = (int(key_color[i:i + 2], 16) for i in (1, 3, 5)) if external_matte is None else (0, 0, 0)
    spill = "green" if green > max(red, blue) else "blue" if blue > max(red, green) else None
    if external_matte is None and despill and spill:
        filters_info = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30, check=True).stdout
        if not any(line.split()[1:2] == ["despill"] for line in filters_info.splitlines()):
            raise ValueError("Este FFmpeg não oferece o filtro despill. Desligue a redução de reflexo ou instale uma versão com esse filtro.")
        key += f",despill=type={spill}"
    alpha = ",".join(exclusions)
    if external_matte is not None:
        mask_filters = ",".join(["setpts=PTS-STARTPTS", "format=gray", *exclusions])
        mask_out = ",split[mask][maskvideo]" if matte_video else "[mask]"
        foreground = f"[source]format=yuv420p[color];[2:v]{mask_filters}{mask_out};[color][mask]alphamerge[fg]"
    elif exclusions or matte_video:
        alpha_filters = ",".join(["alphaextract", *exclusions])
        mask_out = ",split[mask][maskvideo]" if matte_video else "[mask]"
        foreground = f"[source]{key},split[color][alpha];[alpha]{alpha_filters}{mask_out};[color][mask]alphamerge[fg]"
    else:
        foreground = f"[source]{key}[fg]"
    background_trim = f"setpts=PTS-STARTPTS,trim=start={background_in:.9f},setpts=PTS-STARTPTS," if background_video else ""
    # Fit in display pixels first, then map back to the source pixel grid. The foreground
    # keeps its original SAR and exclusion coordinates; only the scenario is resampled.
    bg_fit = f"{cf_cinema.cover_filter(display_width, height)},scale={width}:{height},setsar=1"
    background_mapped = ""
    motion_enabled = motion["start_zoom"] > 1 or motion["end_zoom"] > 1 or any(key["zoom"] > 1 for key in motion_keys)
    if motion_enabled or motion_keys:
        try:
            last_frame = float((source_timing or _frame_timing(video))[2][-1])
        except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError, IndexError) as exc:
            raise ValueError("Não consegui medir o último quadro para mover o cenário.") from exc
        if motion_keys and motion_keys[-1]["time"] >= round(last_frame, 6):
            raise ValueError("A última chave intermediária precisa ficar antes do último quadro da tomada.")
        if motion_enabled:
            background_mapped = "," + _motion_filter(motion, motion_keys, last_frame)
    filters = (f"[1:v]{background_trim}{bg_fit}[bg];"
               f"[0:v]setpts=PTS-STARTPTS,split[clock][source];{foreground};"
               f"[clock][bg]overlay=eof_action=repeat:format=auto{background_mapped}[base];"
               f"[base][fg]overlay=shortest=1:repeatlast=0:format=auto,format=yuv420p[out]")
    matte = cf_finish.output_path(out_dir, "chroma-mascara", ".png") if matte_preview else None
    matte_mp4 = cf_finish.output_path(out_dir, "chroma-mascara-video", ".mp4") if matte_video else None
    audio_args = []
    if preserve_audio and audio:
        try:
            offset = float(audio["start_time"]) - float(stream["start_time"])
            if not math.isfinite(offset):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError("Não consegui determinar o início do áudio em relação ao vídeo; converta o arquivo com timestamps válidos ou desative o áudio.") from None
        if offset < 0:
            # Cut samples that precede the picture; negative PTS alone can shorten the output at mux time.
            audio_filter = f"asetpts=PTS-STARTPTS,atrim=start={-offset:.9f},asetpts=PTS-STARTPTS"
        else:
            audio_filter = f"asetpts=PTS-STARTPTS+({offset:.9f})/TB"
        audio_args = ["-map", "0:a:0", "-af", audio_filter, "-c:a", "aac"]
    try:
        # FFmpeg's script options avoid Linux's per-argument limit for large keyframe graphs.
        # The files live until both child processes finish, including cancellation and errors.
        with tempfile.TemporaryDirectory(prefix="clonfield-chroma-") as temp:
            graph_file = Path(temp) / "composite.ffgraph"
            graph_file.write_text(filters, encoding="utf-8")
            background_input = (["-an", *( ["-stream_loop", "-1"] if background_loop else []), "-i", background] if background_video else
                                ["-loop", "1", "-framerate", rate, "-t", f"{duration:.9f}", "-i", background])
            args = ["-filter_complex_threads", "2", "-i", video, *background_input,
                    *(["-i", external_matte] if external_matte is not None else []),
                    "-filter_complex_script", graph_file, "-map", "[out]", *audio_args, "-c:v", "libx264", "-crf", "18",
                    "-fps_mode", "passthrough", "-t", f"{duration:.9f}", "-movflags", "+faststart", destination]
            if matte_mp4 is not None:
                args += ["-map", "[maskvideo]", "-an", "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
                         "-fps_mode", "passthrough", "-t", f"{duration:.9f}", "-movflags", "+faststart", matte_mp4]
            cf_cinema._run(args, control)
            if matte is not None:
                matte_file = Path(temp) / "matte.ffgraph"
                preview_filters = (["setpts=PTS-STARTPTS", "format=gray", *exclusions] if external_matte is not None else
                                   ["setpts=PTS-STARTPTS", matte_key, "alphaextract", *exclusions])
                matte_file.write_text(",".join(preview_filters), encoding="utf-8")
                cf_cinema._run(["-i", external_matte if external_matte is not None else video, "-filter_script:v", matte_file, "-frames:v", "1", "-threads", "1", matte], control)
    except Exception:
        Path(destination).unlink(missing_ok=True)
        if matte is not None:
            Path(matte).unlink(missing_ok=True)
        if matte_mp4 is not None:
            Path(matte_mp4).unlink(missing_ok=True)
        raise
    if timing is not None:
        timing.update(source_picture_start=picture_start, picture_duration=duration)
    outputs = [destination, *([matte] if matte is not None else []), *([matte_mp4] if matte_mp4 is not None else [])]
    return tuple(outputs) if len(outputs) > 1 else destination
