"""Cinema alfa: an editable timeline (Timeline.v1) of pinned asset versions, rendered on CPU with FFmpeg.

- Every clip is an AssetRef version (`v_<16hex>`, cf_asset_graph): the timeline pins exactly which take it uses; `a_` ids are refused.
- Each shot renders to its own normalized segment (same size, fps, codec, exact frame count). A segment is cached by the
  Content Factory stage cache (vendor/content_factory core/cache.py: digest / fresh / mark, MIT, commit 0ea76329): its key is
  the digest of the render version, the output settings, the shot's own fields and the blob's sha256. A shot whose key did not
  change is reused, so swapping one take re-renders one segment; the others keep their bytes.
- Segments are written to `.part`, moved into place and only then stamped (`mark`), so an interrupted render never leaves a
  stale stamp on a half-written file: the next run reuses every finished segment and redoes the rest.
- The picture is joined with the concat demuxer (stream copy, no re-encode). Voice, music and effects are rendered as three
  separate stems (WAV, exact length), mixed with the music ducked under the voice, and muxed as four audio streams:
  mix (default), voz, musica, efeitos.

Rendering uses FFmpeg on the CPU. The optional editorial package bundles conformed shots and stems with OpenTimelineIO."""
from __future__ import annotations

import hashlib
import bisect
import copy
import fcntl
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import weakref
import zipfile
from array import array
from contextlib import contextmanager
from fractions import Fraction
from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import cf_asset_graph
import cf_subtitles

SCHEMA = "Timeline.v1"
RENDER_VERSION = "cinema-seg-3"  # center cover uses the displayed aspect ratio, including anamorphic sources
AUDIO_VERSION = "cinema-audio-4"  # trimmed clips use a continuous sample clock before padding
LOUDNESS = dict(I=-16.0, TP=-1.5, LRA=11.0)  # web/phone delivery; EBU R128 broadcast would be I=-23  # bump when the segment encoder changes: every key changes with it
TRACKS = ("voice", "music", "sfx")
STREAM_TITLES = {"mix": "mix", "voice": "voz", "music": "musica", "sfx": "efeitos"}
LOOKS = {
    "none": "",
    # a remembered picture: colour pulled down, a little warmth, soft vignette, fine grain
    "memory": "eq=saturation=0.45:contrast=0.95:brightness=0.01,colorbalance=rs=0.04:bs=-0.03,vignette=PI/5,noise=alls=7:allf=t",
    # dusk grade shared by the sea shots so three different generations read as one place
    "dusk": "eq=saturation=0.9:contrast=1.04,colorbalance=rm=0.02:bm=0.03",
}
DIRECTION_DEFAULTS = {"speed": 1, "push": 0, "look": "none", "fade_in": 0, "fade_out": 0, "loop": False, "pingpong": False}
REVERSE_MAX_BYTES = 512 * 1024**2
_ROOT = Path(__file__).resolve().parent / "vendor" / "content_factory" / "engine"


@lru_cache(maxsize=1)
def _cache():
    """Use the standalone cache helpers without initializing Factory's storage paths."""
    path = _ROOT / "factory" / "core" / "cache.py"
    spec = spec_from_file_location("_clonfield_factory_cache", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Cancelled(RuntimeError):
    pass


# ------------------------------------------------------------------ timeline


def _crop_rect(value):
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 4
            or any(type(number) not in (int, float) or not 0 <= number <= 1 for number in value)):
        raise ValueError("O enquadramento precisa de quatro números entre 0 e 1.")
    x, y, w, h = value
    if not w or not h or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
        raise ValueError("O enquadramento precisa ter área e caber dentro da tomada.")
    return [x, y, w, h]


def _frame_size(timeline):
    size = timeline.get("size", [1280, 720])
    if (not isinstance(size, (list, tuple)) or len(size) != 2
            or any(type(side) is not int or not 160 <= side <= 3840 or side % 2 for side in size)):
        raise ValueError("O tamanho do quadro precisa de largura e altura pares entre 160 e 3840 pixels.")
    return size


def _direction_number(value, label, *, legacy=False):
    if type(value) not in (int, float) and not (legacy and isinstance(value, str)):
        raise ValueError(f"{label} precisa ser um número.")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise ValueError(f"{label} precisa ser um número finito.") from None
    if not math.isfinite(number):
        raise ValueError(f"{label} precisa ser um número finito.")
    return number


def validate(timeline, base, *, clamp_captions=False, allow_inactive_audio=False):
    """Refuse anything the renderer would have to guess. Returns the resolved sources: {version_id: (path, AssetRef)}."""
    if not isinstance(timeline, dict) or timeline.get("schema") != SCHEMA:
        raise ValueError(f"A timeline precisa de \"schema\": \"{SCHEMA}\".")
    fps = timeline.get("fps", 24)
    _frame_size(timeline)
    if not (isinstance(fps, int) and 12 <= fps <= 60):
        raise ValueError("Informe um FPS inteiro entre 12 e 60.")
    shots = timeline.get("video")
    if not isinstance(shots, list) or not shots:
        raise ValueError("A timeline precisa de pelo menos um plano em \"video\".")
    ids, sources = set(), {}

    def need(src, kind, where):
        if isinstance(src, dict) and kind == "video" and set(src) == {"color"}:
            return
        if not isinstance(src, str) or not cf_asset_graph.VERSION_ID.fullmatch(src):
            raise ValueError(f"{where}: fixe a versão do ativo (\"v_…\"); \"{src}\" não é uma versão.")
        path = cf_asset_graph.resolve(base, src)
        if path is None:
            raise ValueError(f"{where}: versão {src} não encontrada.")
        ref = cf_asset_graph.get_version(base, src)
        if ref["kind"] not in ((kind,) if kind == "audio" else ("video", "image", "character")):
            raise ValueError(f"{where}: {src} é {ref['kind']}, não serve aqui.")
        sources[src] = (path, ref)

    for shot in shots:
        if not isinstance(shot, dict):
            raise ValueError("Cada plano precisa ser um objeto.")
        sid = shot.get("id")
        if not isinstance(sid, str) or not sid or sid in ids:
            raise ValueError("Cada plano precisa de um \"id\" único.")
        ids.add(sid)
        if not (isinstance(shot.get("dur"), (int, float)) and 0.25 <= shot["dur"] <= 120):
            raise ValueError(f"Plano {sid}: \"dur\" de 0,25 a 120 s.")
        if not isinstance(shot.get("look", "none"), str) or shot.get("look", "none") not in LOOKS:
            raise ValueError(f"Plano {sid}: look desconhecido ({', '.join(LOOKS)}).")
        if not 0.1 <= _direction_number(shot.get("speed", 1), "Velocidade", legacy=True) <= 4:
            raise ValueError(f"Plano {sid}: \"speed\" de 0,1 a 4.")
        if shot.get("loop") and shot.get("pingpong"):
            raise ValueError(f"Plano {sid}: escolha repetição ou pingpong. Os dois juntos não são suportados.")
        for key in ("push", "fade_in", "fade_out"):
            if _direction_number(shot.get(key, 0), key, legacy=True) < 0:
                raise ValueError(f"Plano {sid}: {key} precisa ser não negativo.")
        need(shot.get("src"), "video", f"Plano {sid}")
        try:
            source_in = float(shot.get("in", 0))
        except (TypeError, ValueError):
            raise ValueError(f"Plano {sid}: início na tomada inválido.") from None
        if not math.isfinite(source_in) or source_in < 0:
            raise ValueError(f"Plano {sid}: início na tomada precisa ser um número não negativo.")
        src = shot.get("src")
        crop = _crop_rect(shot.get("crop"))
        if crop is not None and isinstance(src, str):
            path, ref = sources[src]
            media = cf_asset_graph.oriented_media(path, ref["kind"], ref.get("media") or {})
            dimensions = (media.get("oriented_width"), media.get("oriented_height"))
            if any(pixels and math.trunc(pixels * crop[index] / 2) < 1 for index, pixels in enumerate(dimensions, 2)):
                raise ValueError(f"Plano {sid}: o enquadramento precisa ter pelo menos dois pixels em cada lado.")
        if source_in and isinstance(src, str) and sources[src][1]["kind"] == "video" and not shot.get("loop"):
            natural = _video_duration(sources[src][0])
            if natural is not None and source_in >= natural:
                raise ValueError(f"Plano {sid}: início {source_in:g} s está no fim ou após a tomada ({natural:g} s). Ajuste o recorte ou escolha outra versão.")
        enabled = shot.get("source_audio", False)
        if not isinstance(enabled, bool):
            raise ValueError(f"Plano {sid}: source_audio precisa ser verdadeiro ou falso.")
        if enabled:
            src = shot.get("src")
            if not isinstance(src, str) or sources[src][1]["kind"] != "video":
                raise ValueError(f"Plano {sid}: áudio original exige uma tomada de vídeo.")
            if shot.get("pingpong") or shot.get("loop"):
                raise ValueError(f"Plano {sid}: áudio original não suporta loop nem pingpong; desative a repetição.")
            _source_audio_probe(sources[src][0], sid)
    audio = timeline.get("audio", {})
    if set(audio) - set(TRACKS):
        raise ValueError(f"Trilhas de áudio: {', '.join(TRACKS)}.")
    total = duration(timeline)
    cf_subtitles.normalize(timeline.get("captions", []), total, clamp=clamp_captions)
    for track in TRACKS:
        for i, clip in enumerate(audio.get(track, [])):
            need(clip.get("src"), "audio", f"Trilha {track} #{i + 1}")
            start = float(clip.get("at", 0))
            if not math.isfinite(start) or start < 0 or (start >= total and not allow_inactive_audio):
                raise ValueError(f"Trilha {track} #{i + 1}: \"at\" fora do filme (0 a {total:g} s).")
    return sources


def _stream_clock(path, stream, *, entry=None, tail=False):
    """First decoded PTS and duration in the container clock, without trusting stream metadata."""
    path = Path(path)
    stat = path.stat()
    identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    first, length, last_duration, timestamps = _stream_clock_cached(str(path), stream, identity)
    if entry is not None:
        if not timestamps:
            raise ValueError("O ajuste de entrada exige timestamps de vídeo.")
        index = bisect.bisect_left(timestamps, first + entry - 1e-6)
        return first, length, timestamps[min(index, len(timestamps) - 1)] - first
    return (first, length, last_duration) if tail else (first, length)


@lru_cache(maxsize=32)
def _stream_clock_cached(path, stream, identity):
    first = last = last_duration = None
    timestamps = array("d")
    ordered = True
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as output:
        subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_frames", "-show_entries",
                        "frame=best_effort_timestamp_time,pkt_duration_time,duration_time", "-of", "csv=p=0", path],
                       stdout=output, stderr=subprocess.PIPE, text=True, check=True, timeout=120)
        output.seek(0)
        for row in output:
            cells = row.strip().split(",")
            try:
                pts = float(cells[0])
            except (ValueError, IndexError):
                continue
            if not math.isfinite(pts):
                continue
            if stream.startswith("v:"):
                if timestamps and pts < timestamps[-1]:
                    ordered = False
                timestamps.append(pts)
            frame_duration = None
            for field in cells[1:3]:
                try:
                    value = float(field)
                    if math.isfinite(value) and value > 0:
                        frame_duration = value
                        break
                except ValueError:
                    continue
            first = pts if first is None else min(first, pts)
            if last is None or pts > last:
                last, last_duration = pts, frame_duration
    st = Path(path).stat()
    if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != identity:
        raise ValueError("A tomada mudou durante a leitura de timestamps.")
    if first is None or last is None or last_duration is None:
        raise ValueError("A faixa não possui timestamps e duração final verificáveis.")
    length = last - first + last_duration
    return first, length, last_duration, timestamps if ordered else array("d", sorted(timestamps))


def _video_duration(path):
    """Duration of decoded video frames; unavailable metadata does not invalidate legacy media."""
    try:
        return _stream_clock(path, "v:0")[1]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None


def video_edit_clock(path, entry):
    """Duration and the first usable picture at the requested point in the take."""
    try:
        if not entry:
            return _stream_clock(path, "v:0")[1], 0.0
        _, length, shown = _stream_clock(path, "v:0", entry=entry)
        return length, shown
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None, entry


def video_motion_clock(path):
    """Measure picture length, then choose a bounded uniform rate for motion effects."""
    length = _video_duration(path)
    if length is None:
        raise ValueError("Não consegui medir a duração da imagem para aplicar o efeito.")
    try:
        stream = next(s for s in _probe(path)["streams"] if s["codec_type"] == "video")
        rate = Fraction(stream.get("avg_frame_rate") or "0/1")
        if rate <= 0:
            rate = Fraction(stream["r_frame_rate"])
        width, height = int(stream["width"]), int(stream["height"])
        if rate <= 0 or width < 1 or height < 1:
            raise ValueError("Parâmetros inválidos.")
    except (KeyError, StopIteration, ValueError, ZeroDivisionError, subprocess.SubprocessError) as exc:
        raise ValueError("Não consegui medir resolução e FPS da tomada.") from exc
    return length, min(60, max(1, round(rate))), width, height


def _source_audio_probe(path, sid):
    """Audio start relative to the first video frame and decoded audio length."""
    try:
        video_start, _ = _stream_clock(path, "v:0")
        try:
            audio_start, audio_length = _stream_clock(path, "a:0")
        except ValueError as exc:
            raise ValueError(f"Plano {sid}: a tomada não possui áudio original legível ou timestamps válidos.") from exc
        return audio_start - video_start, audio_length
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        if str(exc).startswith(f"Plano {sid}:"):
            raise
        raise ValueError(f"Plano {sid}: não foi possível verificar o tempo do áudio original.") from exc


def source_audio_window(path, shot, seconds):
    """Return the picture cap, source trim and output interval of the original sound."""
    offset, length = _source_audio_probe(path, shot["id"])
    video_length, cut = video_edit_clock(path, float(shot.get("in", 0)))
    speed = float(shot.get("speed", 1))
    trim = max(0.0, cut - offset)
    delay = max(0.0, offset - cut) / speed
    cap = seconds if video_length is None else min(seconds, max(0, video_length - cut) / speed)
    end = min(cap, delay + max(0.0, length - trim) / speed)
    return (cap, trim, delay, end) if end > delay else None


def duration(timeline):
    fps = timeline.get("fps", 24)
    return sum(count - dissolve for _, count, dissolve in shot_spans(timeline)) / fps


def frames(seconds, fps):
    return max(1, round(float(seconds) * fps))


def shot_spans(timeline):
    """Yield each shot's first frame, uncut length and overlap with its predecessor."""
    fps = timeline.get("fps", 24)
    end, available = 0, 0
    for shot in timeline["video"]:
        count = frames(shot["dur"], fps)
        dissolve = shot.get("dissolve_frames", 0)
        if type(dissolve) is not int or not 0 <= dissolve <= min(available, count - 1):
            raise ValueError(f"Plano {shot['id']}: dissolvência inválida. Preserve um quadro próprio em cada plano.")
        start = end - dissolve
        end = start + count
        available = count - dissolve - 1
        yield start, count, dissolve


def dissolve_limits(spans):
    for index, (_, count, _) in enumerate(spans):
        if not index:
            yield 0
            continue
        _, prior_count, prior_overlap = spans[index - 1]
        next_overlap = spans[index + 1][2] if index + 1 < len(spans) else 0
        yield min(prior_count - prior_overlap - 1, count - next_overlap - 1)


def _settings(timeline):
    return dict(fps=timeline.get("fps", 24), size=list(timeline.get("size", [1280, 720])), version=RENDER_VERSION)


def shot_key(timeline, shot, sources):
    cache = _cache()
    spec = {k: v for k, v in shot.items() if k not in ("id", "note", "source_audio", "loop_manual", "dissolve_frames")}
    src = shot["src"]
    blob = sources[src][1]["sha256"] if isinstance(src, str) else src
    settings = _settings(timeline)
    if isinstance(src, str) and shot.get("in") and not shot.get("loop"):
        settings["trim_clock"] = 1
    if any(shot.get(key) for key in ("push", "fade_in", "fade_out")) or shot.get("look") == "memory":
        settings["finish_clock"] = 1
    if shot.get("pingpong"):
        settings["pingpong_clock"] = 1
    return cache.digest(settings, spec, blob)


# ------------------------------------------------------------------ ffmpeg


def _run(args, control=None, timeout=1800, max_bytes=None):
    """ffmpeg with a cancel check every 0.2 s (kills the child on cancel)."""
    args = list(args)
    target = Path(args[-1])
    if max_bytes is not None:
        args[-1:-1] = ["-fs", str(max_bytes)]
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    start = time.monotonic()
    while True:
        try:
            _, err = proc.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if max_bytes is not None and target.exists() and target.stat().st_size >= max_bytes:
                proc.kill()
                proc.communicate()
                raise ValueError("ffmpeg excedeu o limite do arquivo de áudio.")
            if (control is not None and control.cancelled) or time.monotonic() - start > timeout:
                proc.kill()
                proc.communicate()
                raise Cancelled("Montagem cancelada.") if control is not None and control.cancelled else TimeoutError("ffmpeg passou do tempo.")
    if proc.returncode:
        raise ValueError("ffmpeg falhou: " + err.decode(errors="replace")[-400:])
    if max_bytes is not None and target.stat().st_size >= max_bytes:
        raise ValueError("ffmpeg excedeu o limite do arquivo de áudio.")


def _wav_limit(total, sample_bytes):
    """48 kHz stereo PCM plus room for headers and encoder packet rounding."""
    return math.ceil(total * 48000) * 2 * sample_bytes + 1024 * 1024


def _check_wav(path, total, sample_bytes):
    size = path.stat().st_size
    if size >= _wav_limit(total, sample_bytes):
        raise ValueError("Arquivo de áudio excede o tamanho esperado.")
    try:
        actual = float(_probe(path)["format"]["duration"])
    except (KeyError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("Não foi possível verificar a duração do áudio.") from exc
    if abs(actual - total) > 2 / 48000:
        raise ValueError(f"Duração do áudio inválida: {actual:.6f}s; esperada {total:.6f}s.")


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration,size:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames,sample_rate,channels:stream_tags=handler_name",
                          "-of", "json", str(path)], capture_output=True, check=True, text=True).stdout
    return json.loads(out)


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _check_video(path, expected_frames, width, height, fps):
    """Check a conformed MP4 by reading its packets, without re-encoding it."""
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                                 "stream=codec_name,width,height,r_frame_rate,nb_read_packets", "-of", "json", str(path)],
                                capture_output=True, text=True, check=True, timeout=120)
        stream, = json.loads(result.stdout)["streams"]
        numerator, denominator = map(int, stream["r_frame_rate"].split("/"))
        count = int(stream["nb_read_packets"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise ValueError("Não foi possível ler o vídeo renderizado.") from exc
    if result.stderr.strip() or stream.get("codec_name") != "h264" or not denominator:
        raise ValueError("A faixa de vídeo renderizada está incompleta ou inválida.")
    if (count, stream.get("width"), stream.get("height")) != (expected_frames, width, height) or numerator != fps * denominator:
        raise ValueError(f"Vídeo renderizado com {count} quadros. Esperados {expected_frames} em {width}×{height} a {fps} fps.")


def cover_filter(width, height):
    """Center crop in source pixels, then scale to a square-pixel display frame."""
    sar = "if(gt(sar,0),sar,1)"
    ratio = f"({width}/{height})"
    wider = f"gte(iw/ih*{sar},{ratio})"
    crop_w = f"if({wider},max(2,trunc(ih*{ratio}/{sar}/2)*2),iw)"
    crop_h = f"if({wider},ih,max(2,trunc(iw*{sar}/{ratio}/2)*2))"
    return f"crop=w='{crop_w}':h='{crop_h}',scale={width}:{height}:flags=lanczos,setsar=1"


def pingpong_chain(source_label, fps, frames_per_leg, output_label, *, prefix="ping"):
    """Play every forward frame, then only interior frames in reverse on the same CFR clock."""
    timebase = f"settb=1/{fps},setpts=N"
    conform = f"{source_label}tpad=stop_mode=clone:stop={frames_per_leg},trim=end_frame={frames_per_leg},{timebase}"
    if frames_per_leg < 3:
        return f"{conform}{output_label}"
    forward, reverse, tail = (f"[{prefix}{suffix}]" for suffix in ("Forward", "Reverse", "Tail"))
    return (f"{conform},split{forward}{reverse};"
            f"{reverse}trim=start_frame=1:end_frame={frames_per_leg - 1},reverse,{timebase}{tail};"
            f"{forward}{tail}concat=n=2:v=1:a=0,{timebase}{output_label}")


def _segment_args(timeline, shot, sources, target):
    fps = timeline.get("fps", 24)
    width, height = timeline.get("size", [1280, 720])
    count = frames(shot["dur"], fps)
    seconds = count / fps
    pad = f"tpad=stop_mode=clone:stop_duration={seconds:.9f}"
    src = shot["src"]
    if isinstance(src, dict):
        inputs = ["-f", "lavfi", "-i", f"color=c={src['color']}:s={width}x{height}:r={fps}"]
        chain = f"[0:v]setsar=1,{pad}"
    else:
        path, ref = sources[src]
        still = ref["kind"] in ("image", "character")
        inputs = (["-loop", "1", "-framerate", str(fps)] if still else ["-stream_loop", "-1"] if shot.get("loop") else [])
        inputs += ["-i", str(path)]
        # 'in' is relative to the first video frame, not the container's start
        # (which may be earlier when the original audio begins before picture).
        parts = [] if still else ["setpts=PTS-STARTPTS"]
        original_entry = float(shot.get("in", 0))
        entry = original_entry
        if not still and shot.get("in"):
            if not shot.get("loop"):
                _, entry = video_edit_clock(path, entry)
            parts += [f"trim=start={max(0, entry - (0 if shot.get('loop') else 1e-6)):.9f}", "setpts=PTS-STARTPTS"]
        speed = float(shot.get("speed", 1))
        if speed != 1:
            parts.append(f"setpts={1 / speed:.6f}*PTS")
        # 'framerate' blends neighbouring frames when slowing a 16/24 fps take, which reads smoother than duplicated frames
        parts.append(f"framerate=fps={fps}" if speed < 1 else f"fps={fps}")
        x, y, w, h = shot.get("crop") or [0, 0, 1, 1]  # fractions of the source frame: where the camera looks
        parts.append(f"crop=trunc(iw*{w}/2)*2:trunc(ih*{h}/2)*2:trunc(iw*{x}):trunc(ih*{y})")
        parts.append(cover_filter(width, height))
        chain = "[0:v]" + ",".join(parts)
        if shot.get("pingpong") and not still:
            length, first = video_edit_clock(path, original_entry)
            if length is None:
                raise ValueError("Não consegui medir o trecho de imagem para o vai e volta.")
            leg = frames((length - first) / speed, fps)
            if leg < count:
                if leg * width * height * 4 > REVERSE_MAX_BYTES:
                    raise ValueError("O vai e volta passa do limite de memória do efeito. Use uma tomada menor ou reduza o quadro.")
                chain += ",format=yuv420p[pingInput];" + pingpong_chain("[pingInput]", fps, leg, "[pingOutput]") + ";[pingOutput]"
            else:
                chain += ","
        else:
            chain += ","
        chain += pad
        zoom = float(shot.get("push", 0))  # slow push-in, as a fraction of the frame over the whole shot
        if zoom:
            chain += (f",scale={width * 2}:{height * 2}:flags=lanczos,zoompan=z='1+{zoom:.4f}*on/{max(1, count - 1)}':d=1:"
                      f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps}")
        chain += ",setsar=1"
    look = LOOKS[shot.get("look", "none")]
    if look:
        chain += "," + look
    for key, mode in (("fade_in", "in"), ("fade_out", "out")):
        fade = float(shot.get(key, 0))
        if fade:
            length = min(count - 1, frames(fade, fps))
            start = 0 if mode == "in" else count - 1 - length
            chain += f",fade=t={mode}:s={start}:n={length}"
    chain += ",format=yuv420p[v]"
    return [*inputs, "-filter_complex", chain, *_segment_output(fps, count, target)]


def _segment_output(fps, count, target):
    return ["-map", "[v]", "-frames:v", count, "-r", fps, "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", fps, "-threads", "2",
            "-video_track_timescale", fps * 1000, "-movflags", "+faststart", "-f", "mp4", target]


def _conform_dissolve(current, preceding, fps, count, overlap, previous_count, target):
    # Both inputs have already been normalized to the export clock and geometry.
    graph = f"[0:v]trim=end_frame={count},setpts=PTS-STARTPTS"
    args = ["-i", current]
    if overlap:
        args += ["-i", preceding]
        # blend numbers frames starting at 1, so both endpoint shots keep their pure frames.
        graph += (f",split[head][body];[head]trim=end_frame={overlap}[in];"
                  f"[1:v]trim=start_frame={previous_count - overlap},setpts=PTS-STARTPTS[out];"
                  f"[out][in]blend=all_expr='A+(B-A)*N/{overlap + 1}':shortest=1[mix];"
                  f"[body]trim=start_frame={overlap},setpts=PTS-STARTPTS[rest];"
                  "[mix][rest]concat=n=2:v=1:a=0")
    graph += f",setpts=N/({fps}*TB)[v]"
    return [*args, "-filter_complex", graph, *_segment_output(fps, count, target)]


def _stem_args(timeline, track, sources, total, target):
    clips = timeline.get("audio", {}).get(track, [])
    originals = _source_audio(timeline, sources) if track == "sfx" else []
    if not clips and not originals:
        return ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{total:.9f}", "-c:a", "pcm_f32le", "-f", "wav", target]
    args, chains, tags = [], [], []
    for i, clip in enumerate(clips):
        path, _ = sources[clip["src"]]
        args += (["-stream_loop", "-1"] if clip.get("loop") else []) + ["-i", str(path)]
        start = float(clip.get("in", 0))
        chain = f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS,atrim=start={start:.9f},asetpts=N/SR/TB"
        if clip.get("dur"):
            chain += f",atrim=duration={float(clip['dur']):.9f}"
        if clip.get("gain_db"):
            chain += f",volume={float(clip['gain_db']):.2f}dB"
        if clip.get("fade_in"):
            chain += f",afade=t=in:st=0:d={float(clip['fade_in']):.3f}"
        if clip.get("fade_out") and clip.get("dur"):
            chain += f",afade=t=out:st={float(clip['dur']) - float(clip['fade_out']):.3f}:d={float(clip['fade_out']):.3f}"
        delay = round(float(clip.get("at", 0)) * 48000)
        chain += f",adelay={delay}S:all=1,asetpts=N/SR/TB[a{i}]"
        chains.append(chain)
        tags.append(f"[a{i}]")
    for original in originals:
        i = len(tags)
        shot = original["shot"]
        args += ["-i", str(sources[shot["src"]][0])]
        speed = float(shot.get("speed", 1))
        factors = []
        while speed < 0.5:
            factors.append(0.5)
            speed /= 0.5
        while speed > 2:
            factors.append(2.0)
            speed /= 2.0
        factors.append(speed)
        tempo = ",".join(f"atempo={factor:.8f}" for factor in factors)
        chain = (f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS,"
                 f"atrim=start={original['trim']:.9f},asetpts=PTS-STARTPTS,{tempo},"
                 f"atrim=duration={original['duration'] - original['delay']:.9f},asetpts=PTS-STARTPTS")
        delay = round((original["start"] + original["delay"]) * 48000)
        if original["fade_in"] or original["fade_out"]:
            local = round(original["delay"] * 48000)
            delay = round(original["start"] * 48000)
            chain += f",adelay={local}S:all=1,asetpts=N/SR/TB"
            if original["fade_in"]:
                chain += f",afade=t=in:ns={round(original['fade_in'] * 48000)}"
            if original["fade_out"]:
                first_sample = round((original["shot_seconds"] - original["fade_out"]) * 48000)
                chain += f",afade=t=out:ss={first_sample}:ns={round(original['fade_out'] * 48000)}"
        chains.append(f"{chain},adelay={delay}S:all=1,asetpts=N/SR/TB[a{i}]")
        tags.append(f"[a{i}]")
    chains.append(f"{''.join(tags)}amix=inputs={len(tags)}:normalize=0:dropout_transition=0,asetpts=N/SR/TB,"
                  f"apad=whole_dur={total:.9f},atrim=duration={total:.9f}[out]")
    # 32-bit float: a stem that goes over full scale keeps its shape (and its measured peak says so) instead of clipping
    return [*args, "-filter_complex", ";".join(chains), "-map", "[out]", "-t", f"{total:.9f}", "-c:a", "pcm_f32le", "-ar", 48000, "-f", "wav", target]


def _source_audio(timeline, sources):
    """Enabled source sounds, positioned on the same frame boundaries as picture."""
    fps = timeline.get("fps", 24)
    result = []
    spans = list(shot_spans(timeline))
    for i, (shot, (position, count, overlap)) in enumerate(zip(timeline["video"], spans)):
        if shot.get("source_audio", False):
            path = sources[shot["src"]][0]
            window = source_audio_window(path, shot, count / fps)
            if window is not None:
                cap, trim, delay, _ = window
                result.append(dict(shot=shot, start=position / fps, duration=cap, trim=trim, delay=delay,
                                   fade_in=overlap / fps, shot_seconds=count / fps,
                                   fade_out=(spans[i + 1][2] / fps if i + 1 < len(spans) else 0),
                                   sha256=sources[shot["src"]][1]["sha256"]))
    return result


# What the mix of a cut applies when the cut says nothing. A project saved before the mix had a screen has `mix: {}` and
# therefore sounds exactly like this; the screen shows these values instead of hiding them.
MIX_DEFAULT = dict(voice=0.0, music=-12.0, sfx=-4.0, duck=True, duck_ratio=6.0, duck_threshold=0.03, duck_attack=80.0, duck_release=900.0)
GAIN_TRACK = (-30.0, 12.0)  # a whole track, in the mix of one cut
MIX_RANGE = dict(voice=GAIN_TRACK, music=GAIN_TRACK, sfx=GAIN_TRACK, duck_ratio=(1.0, 20.0),
                 duck_threshold=(0.001, 0.5), duck_attack=(5.0, 2000.0), duck_release=(20.0, 5000.0))


def mix_values(mix):
    """The full set of mix values a cut renders with (its own over the defaults)."""
    return {**MIX_DEFAULT, **(mix or {})}


def mix_stored(mix):
    """Only what differs from the defaults: an untouched (or reset) value adds nothing to the cache key nor to the signature,
    so an old `mix: {}` and a mix whose values equal the defaults are the same render."""
    return {k: v for k, v in mix_values(mix).items() if k not in MIX_DEFAULT or v != MIX_DEFAULT[k]}


def mix_heard(mix):
    """What the mix key depends on: the stored mix minus the ducking settings when the ducking is off (kept so that turning it
    back on restores them, but they change nothing that is heard)."""
    stored = mix_stored(mix)
    return stored if mix_values(mix)["duck"] else {k: v for k, v in stored.items() if not k.startswith("duck_")}


def _mix_args(timeline, stems, target):
    mix = mix_values(timeline.get("mix"))
    v, m, s = stems["voice"], stems["music"], stems["sfx"]
    graph = [f"[0:a]volume={mix['voice']}dB,asplit=2[v][key]", f"[1:a]volume={mix['music']}dB[m0]", f"[2:a]volume={mix['sfx']}dB[s]"]
    if mix["duck"]:  # the music steps back while someone speaks
        graph.append(f"[m0][key]sidechaincompress=threshold={mix['duck_threshold']:g}:ratio={mix['duck_ratio']:g}"
                     f":attack={mix['duck_attack']:g}:release={mix['duck_release']:g}[m]")
    else:
        graph.append("[key]anullsink;[m0]anull[m]")
    graph.append("[v][m][s]amix=inputs=3:normalize=0:dropout_transition=0[out]")
    return ["-i", v, "-i", m, "-i", s, "-filter_complex", ";".join(graph), "-map", "[out]", "-t", f"{duration(timeline):.9f}", "-c:a", "pcm_f32le", "-ar", 48000, "-f", "wav", target]


def _loudness(path, stream="0:a:0"):
    """First loudnorm pass: the measured values the second (linear) pass needs."""
    done = subprocess.run(["ffmpeg", "-nostats", "-hide_banner", "-i", str(path), "-map", stream, "-af",
                           "loudnorm=I={I}:TP={TP}:LRA={LRA}:print_format=json".format(**LOUDNESS), "-f", "null", "-"],
                          capture_output=True, text=True, check=True, timeout=180).stderr
    return json.loads(done[done.rindex("{"):done.rindex("}") + 1])


def _master_args(premix, target, total=None):
    m = _loudness(premix)
    if not math.isfinite(float(m["input_i"])):  # the integrated measurement can also be unavailable for short or quiet audio
        return ["-i", premix, *(["-t", f"{total:.9f}"] if total is not None else []), "-c:a", "pcm_s16le", "-ar", 48000, "-f", "wav", target]
    norm = ("loudnorm=I={I}:TP={TP}:LRA={LRA}".format(**LOUDNESS) +
            f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
            f":offset={m['target_offset']}:linear=true")
    return ["-i", premix, "-af", f"{norm},aresample=48000", *(["-t", f"{total:.9f}"] if total is not None else []), "-c:a", "pcm_s16le", "-ar", 48000, "-f", "wav", target]


def peak_db(path):
    out = subprocess.run(["ffmpeg", "-nostats", "-hide_banner", "-i", str(path), "-af", "astats=measure_overall=Peak_level:measure_perchannel=none",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    line = [x for x in out.splitlines() if "Peak level dB" in x]
    return _finite(float(line[-1].rsplit(":", 1)[1])) if line else None


def integrated_lufs(path, stream="0:a:0", *, seconds=None):
    """Measure the selected track as decoded from the delivered file."""
    measured = _loudness(path, stream)
    level = _finite(float(measured["input_i"]))
    peak = _finite(float(measured["input_tp"]))
    if level is not None:
        status = "measured"
    elif peak is None:
        status = "silent"
    else:
        if seconds is None:
            seconds = float(_probe(path)["format"]["duration"])
        status = "too_short" if seconds < .4 else "below_gate"
    return dict(I=level, true_peak=peak, status=status, peak_over_target=None if peak is None else peak > LOUDNESS["TP"])


def _finite(value):
    """Silence measures as -inf, which JSON (and the browser) cannot read: None instead."""
    import math
    return value if value is not None and math.isfinite(value) else None


# ------------------------------------------------------------------ render


_cache_locks_guard = threading.Lock()
_cache_locks = weakref.WeakValueDictionary()


@contextmanager
def _cache_lock(out, control):
    """Serialize a cache path across threads and processes using a stable lock inode."""
    ident = str(out.resolve())
    with _cache_locks_guard:
        lock = _cache_locks.get(ident)
        if lock is None:
            lock = threading.Lock()
            _cache_locks[ident] = lock
    while not lock.acquire(timeout=0.2):
        if control is not None and control.cancelled:
            raise Cancelled("Montagem cancelada.")
    try:
        lock_path = out.with_name(out.name + ".lock")
        with lock_path.open("a+b") as lock_file:
            while True:
                if control is not None and control.cancelled:
                    raise Cancelled("Montagem cancelada.")
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.2)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock.release()


def _step(out, key, build, control, report, name, wav=None, *, video=None):
    """One cached step: reuse when the Content Factory stamp matches, else render to .part, move, stamp."""
    with _cache_lock(out, control):
        return _step_locked(out, key, build, control, report, name, wav, video)


def _step_locked(out, key, build, control, report, name, wav, video):
    cache = _cache()
    witness = out.with_name(out.name + ".sha256")
    digest = None
    try:
        fresh = cache.fresh(out, key)
    except (OSError, UnicodeError):
        fresh = False
    if fresh:
        try:
            if wav is not None:
                _check_wav(out, *wav)
            if video is not None:
                expected = witness.read_text(encoding="ascii").strip()
                digest = _sha256(out)
                if expected != digest:
                    raise ValueError("O vídeo do cache não confere com seu SHA-256.")
        except (OSError, ValueError):
            pass  # old video entries and damaged media are rebuilt from source
        else:
            entry = dict(step=name, key=key, status="reused", file=out.name)
            if digest is not None:
                entry["sha256"] = digest
            report.append(entry)
            return False
    if control is not None and control.cancelled:
        raise Cancelled("Montagem cancelada.")
    stamp = out.with_name(out.name + ".key")
    stamp.unlink(missing_ok=True)  # a stamp must never outlive the bytes it describes
    if video is not None:
        witness.unlink(missing_ok=True)
    part = out.with_name(out.name + "." + uuid.uuid4().hex + ".part")
    started = time.monotonic()
    try:
        _run(build(part), control, max_bytes=_wav_limit(*wav) if wav is not None else None)
        if wav is not None:
            _check_wav(part, *wav)
        if video is not None:
            _check_video(part, *video)
            digest = _sha256(part)
        os.replace(part, out)
        if video is not None:
            witness.write_text(digest, encoding="ascii")  # the stage becomes reusable only after cache.mark()
        cache.mark(out, key)
    finally:
        part.unlink(missing_ok=True)
        part.with_name(part.name + ".pre.wav").unlink(missing_ok=True)
    entry = dict(step=name, key=key, status="rendered", file=out.name, seconds=round(time.monotonic() - started, 2))
    if digest is not None:
        entry["sha256"] = digest
    report.append(entry)
    return True


def _embedded_captions(cues, target, control):
    """Verify the exact timed-text samples before handing them to the film mux."""
    spans, vtt = cf_subtitles.timed_text(cues)
    input_file = target.with_suffix(".vtt")
    try:
        input_file.write_text(vtt, encoding="utf-8")
        _run(["-f", "webvtt", "-i", input_file, "-map", "0:s:0", "-c:s", "mov_text",
              "-metadata:s:s:0", "handler_name=Legendas", "-metadata:s:s:0", "language=und", "-f", "mp4", target],
             control, timeout=30)
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0", "-show_packets",
                                "-show_entries", "packet=pts_time,duration_time,pos,size", "-of", "json", str(target)],
                               capture_output=True, text=True, check=True, timeout=30)
        packets = json.loads(probe.stdout)["packets"]
        actual = []
        with target.open("rb") as stream:
            for packet in packets:
                stream.seek(int(packet["pos"]))
                length = int.from_bytes(stream.read(2), "big")
                if not length:
                    continue
                if length > int(packet["size"]) - 2:
                    raise ValueError("A faixa de texto do MP4 ficou inválida.")
                start = round(float(packet["pts_time"]) * 1000)
                end = round((float(packet["pts_time"]) + float(packet["duration_time"])) * 1000)
                actual.append((start, end, stream.read(length).decode("utf-8")))
        if actual != spans:
            raise ValueError("O codificador alterou o texto ou o tempo das legendas.")
        return len(spans)
    finally:
        input_file.unlink(missing_ok=True)


def render(timeline, base, out_dir, progress=None, control=None):
    """Render the timeline. Cache lives in <base>/cinema/cache (shared by every timeline); the film, the stems and
    the record (<name>.render.json) go to out_dir. Returns the record."""
    say = progress or (lambda *a, **k: None)
    sources = validate(timeline, base, clamp_captions=True)
    cache = _cache()
    folder = Path(base) / "cinema" / "cache"
    (folder / "segments").mkdir(parents=True, exist_ok=True)
    (folder / "stems").mkdir(parents=True, exist_ok=True)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fps = timeline.get("fps", 24)
    width, height = _frame_size(timeline)
    total = duration(timeline)
    cues = cf_subtitles.normalize(timeline.get("captions", []), total, clamp=True)
    if "captions" in timeline:
        timeline = dict(timeline, captions=cues)
    report, segments, started = [], [], time.monotonic()

    spans = list(shot_spans(timeline))
    preceding = None
    for i, (shot, (_, count, overlap)) in enumerate(zip(timeline["video"], spans)):
        key = shot_key(timeline, shot, sources)
        out = folder / "segments" / f"{key}.mp4"
        tail = spans[i + 1][2] if i + 1 < len(spans) else 0
        name = f"video:{shot['id']}"
        say(0.05 + 0.6 * i / len(timeline["video"]), desc=f"Plano {shot['id']}")
        _step(out, key, lambda part, s=shot: _segment_args(timeline, s, sources, part), control, report,
              f"source:{shot['id']}" if overlap or tail else name, video=(count, width, height, fps))
        source_digest = report[-1]["sha256"]
        if overlap or tail:
            previous_path, previous_count, previous_digest = preceding if overlap else (None, None, None)
            key = cache.digest(_settings(timeline), "dissolve-1", source_digest, previous_digest, overlap, tail)
            conformed = folder / "segments" / f"{key}.mp4"
            _step(conformed, key, lambda part: _conform_dissolve(out, previous_path, fps, count - tail, overlap,
                                                              previous_count, part),
                  control, report, name, video=(count - tail, width, height, fps))
        segments.append(dict(shot=shot["id"], src=shot["src"], key=key,
                             frames=count - tail, sha256=report[-1]["sha256"]))
        preceding = out, count, source_digest

    total_frames = sum(s["frames"] for s in segments)
    picture_spec = (total_frames, width, height, fps)
    picture_key = cache.digest(_settings(timeline), [(s["key"], s["sha256"]) for s in segments])
    picture = folder / f"picture-{picture_key}.mp4"
    listing = folder / f"picture-{picture_key}-{uuid.uuid4().hex}.txt"

    def join(part):
        listing.write_text("".join(f"file segments/{s['key']}.mp4\n" for s in segments), encoding="utf-8")
        return ["-f", "concat", "-i", listing, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", part]

    say(0.7, desc="Juntando os planos (cópia, sem recodificar)")
    try:
        _step(picture, picture_key, join, control, report, "picture", video=picture_spec)
    finally:
        listing.unlink(missing_ok=True)

    stems = {}
    for track in TRACKS:
        clips = timeline.get("audio", {}).get(track, [])
        key = cache.digest(_settings(timeline), AUDIO_VERSION, total, [{**{k: v for k, v in c.items() if k != "note"}, "sha256": sources[c["src"]][1]["sha256"]} for c in clips])  # a note (the spoken line) does not re-render
        originals = _source_audio(timeline, sources) if track == "sfx" else []
        if originals:
            key = cache.digest(key, "source-audio-3", [dict(start=o["start"], duration=o["duration"], sha256=o["sha256"],
                                  **{k: o["shot"].get(k) for k in ("in", "speed", "loop")}) for o in originals])
            if any(o["fade_in"] or o["fade_out"] for o in originals):
                key = cache.digest(key, "dissolve-audio-1", [(o["fade_in"], o["fade_out"], o["shot_seconds"]) for o in originals])
        stems[track] = folder / "stems" / f"{track}-{key}.wav"
        say(0.75, desc=f"Trilha {STREAM_TITLES[track]}")
        _step(stems[track], key, lambda part, t=track: _stem_args(timeline, t, sources, total, part), control, report, f"stem:{track}", wav=(total, 4))
    mix_key = cache.digest(_settings(timeline), AUDIO_VERSION, LOUDNESS, mix_heard(timeline.get("mix")), [stems[t].name for t in TRACKS])
    mixed = folder / "stems" / f"mix-{mix_key}.wav"
    say(0.85, desc="Mixando (música abaixa sob a voz) e acertando o volume")

    def master(part):
        premix = part.with_name(part.name + ".pre.wav")
        _run(_mix_args(timeline, stems, premix), control, max_bytes=_wav_limit(total, 4))
        _check_wav(premix, total, 4)
        return _master_args(premix, part, total)  # the pre-mix is removed after the step

    _step(mixed, mix_key, master, control, report, "mix", wav=(total, 2))
    master_sha256 = _sha256(mixed)

    name = timeline.get("name") or "curta"
    film = out_dir / f"{name}.mp4"
    say(0.92, desc="Gravando o filme com as quatro trilhas")
    args = ["-i", picture, "-i", mixed, *sum((["-i", stems[t]] for t in TRACKS), [])]
    maps = ["-map", "0:v"]
    for i in range(4):
        maps += ["-map", f"{i + 1}:a"]
    maps += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", 48000]
    for i, label in enumerate(["mix", *TRACKS]):
        # MP4 keeps a track's name in handler_name (a plain "title" is dropped by the muxer); players list it by that name
        maps += [f"-metadata:s:a:{i}", f"handler_name={STREAM_TITLES[label]}", f"-metadata:s:a:{i}", "language=por",
                 f"-disposition:a:{i}", "default" if i == 0 else "0"]
    maps += ["-t", f"{total:.9f}", "-metadata", f"title={timeline.get('title', name)}", "-movflags", "+faststart", "-f", "mp4"]
    part = film.with_name(f"{film.name}.{uuid.uuid4().hex}.part")
    caption_input = part.with_suffix(".legendas.mp4")
    embedded = None
    try:
        if cues:
            try:
                count = _embedded_captions(cues, caption_input, control)
            except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
                embedded = {"status": "sidecars_only", "reason": str(exc).splitlines()[0][:240]}
            else:
                embedded = {"status": "embedded", "codec": "mov_text", "samples": count}
                args += ["-i", caption_input]
                maps += ["-map", "5:s:0", "-c:s", "copy", "-metadata:s:s:0", "handler_name=Legendas",
                         "-metadata:s:s:0", "language=und"]
        _run([*args, *maps, part], control)
        _check_video(part, *picture_spec)
        loudness = integrated_lufs(part, seconds=total)
        os.replace(part, film)
    finally:
        part.unlink(missing_ok=True)
        caption_input.unlink(missing_ok=True)
    exported = []
    stem_sha256 = {}
    for track in TRACKS:
        copy = out_dir / f"{name}-{STREAM_TITLES[track]}.wav"
        stem_sha256[copy.name] = _sha256(stems[track])
        shutil.copyfile(stems[track], copy)
        exported.append(copy)
    subtitles = {}
    if cues:
        for kind in ("srt", "vtt"):
            path = out_dir / f"{name}.{kind}"
            path.write_text(cf_subtitles.serialize(cues, kind), encoding="utf-8")
            subtitles[kind] = dict(file=path.name, sha256=_sha256(path))
    record = dict(schema="CinemaRender.v1", timeline=timeline, duration_s=round(total, 3), frames=total_frames,
                  segments=segments, steps=report,
                  rendered=[r["step"] for r in report if r["status"] == "rendered"], reused=[r["step"] for r in report if r["status"] == "reused"],
                  film=dict(file=film.name, sha256=_sha256(film), probe=_probe(film), loudness=loudness), stems=[p.name for p in exported],
                  stem_sha256=stem_sha256, stem_peaks_db={t: peak_db(stems[t]) for t in TRACKS}, subtitles=subtitles,
                  master=dict(key=mix_key, sha256=master_sha256),
                  seconds=round(time.monotonic() - started, 2))
    if embedded:
        record["film"]["subtitle"] = embedded
    (out_dir / f"{name}.timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / f"{name}.render.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    say(1.0, desc=f"{len(record['rendered'])} passo(s) refeito(s), {len(record['reused'])} reaproveitado(s)")
    return record


def result_files(record, out_dir):
    out_dir = Path(out_dir)
    name = Path(record["film"]["file"]).stem
    return [out_dir / record["film"]["file"], *(out_dir / s for s in record["stems"]),
            *(out_dir / caption["file"] for caption in record.get("subtitles", {}).values()),
            out_dir / f"{name}.timeline.json", out_dir / f"{name}.render.json"]


# ------------------------------------------------------------------ projects (what the Studio screen opens and edits)
# CinemaProject.v1: one picture + voice (`timeline.video`, `timeline.audio.voice`) and named cuts that differ ONLY in music,
# effects and mix. A/B cuts therefore share every video segment and the joined picture by construction.

PROJECT_ID = re.compile(r"p_[0-9a-f]{12}")
CUT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_projects_lock = threading.Lock()
SHOT_DUR = (0.5, 60.0)  # what the screen lets a shot last


def projects_dir(base):
    return Path(base) / "cinema" / "projects"


def _captions_from_voice(base, timeline):
    total = duration(timeline)
    result = []
    for clip in timeline.get("audio", {}).get("voice", []):
        text = clip.get("note")
        if not isinstance(text, str) or not text.strip():
            continue
        start = float(clip.get("at", 0))
        if start >= total:
            continue
        path = cf_asset_graph.resolve(base, clip["src"])
        try:
            limit, _, _ = audio_clip_span(path, clip, total)
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            raise ValueError("Não consegui medir a duração de uma fala. Use os tempos da legenda manualmente.") from exc
        if limit >= .001:
            result.append(dict(start=start, end=start + limit, text=text.strip(), timing="voice_clip"))
    if not result:
        raise ValueError("Nenhuma nota da voz tem um intervalo utilizável para preencher legendas.")
    return cf_subtitles.normalize(result, total, clamp=True)


def audio_clip_span(path, clip, total):
    """Duration inside the film, source duration and clip duration before the film limit."""
    remaining = max(0., total - float(clip.get("at", 0)))
    requested = float(clip["dur"]) if clip.get("dur") else None
    if clip.get("loop"):
        return min(remaining, requested) if requested is not None else remaining, None, requested
    _, natural = _stream_clock(path, "a:0")
    available = max(0., natural - float(clip.get("in", 0)))
    before_film_end = min(requested, available) if requested is not None else available
    return min(remaining, before_film_end), natural, before_film_end


def caption_coverage(cue, total):
    """Whether the saved interval will be shortened or skipped in the render."""
    end = min(cue["end"], total)
    if round(cue["start"] * 1000) >= round(end * 1000):
        return "outside"
    return "trimmed" if cue["end"] > total else "full"


def set_captions(base, project_id, cues, *, from_voice=False, expected_revision=None):
    if not isinstance(from_voice, bool) or (from_voice and cues is not None):
        raise ValueError("Escolha legendas manuais ou use as notas da voz.")

    def change(project):
        timeline = project["timeline"]
        old = timeline.get("captions", [])
        if from_voice:
            if old:
                raise ValueError("As notas da voz só preenchem uma faixa de legendas vazia.")
            new = _captions_from_voice(base, timeline)
        else:
            total = duration(timeline)
            # The interface displays the end of the film rounded to milliseconds.
            shown_end = max(total, round(total, 3))
            intervals = {(cue["start"], cue["end"]) for cue in old}
            bound = max([shown_end, *(end for _, end in intervals)])
            new = cf_subtitles.normalize(cues, bound)
            for cue in new:
                if (cue["start"], cue["end"]) in intervals:
                    continue
                if cue["end"] > shown_end or cue["start"] >= total:
                    raise ValueError("Legenda fora da duração do filme.")
                cue["end"] = min(cue["end"], total)
                if round(cue["start"] * 1000) >= round(cue["end"] * 1000):
                    raise ValueError("Legenda curta demais para precisão de milissegundos.")
        if new == old:
            return None
        if new:
            timeline["captions"] = new
        else:
            timeline.pop("captions", None)
        return dict(what="Legendas atualizadas", track="captions")

    return _edit(base, project_id, change, expected_revision=expected_revision)


def blank_timeline(fps=24, size=(1280, 720)):
    return {"schema": SCHEMA, "fps": fps, "size": list(size), "video": [], "audio": {"voice": []}}


def compose(project, cut_id, *, include_inactive=False):
    """Build the cut for render, optionally including sound kept after the film ends."""
    cut = project["cuts"].get(cut_id)
    if cut is None:
        raise ValueError(f"Corte «{cut_id}» não existe neste projeto.")
    timeline = json.loads(json.dumps(project["timeline"]))
    timeline["audio"] = {"voice": timeline.get("audio", {}).get("voice", []), "music": cut.get("music", []), "sfx": cut.get("sfx", [])}
    if not include_inactive:
        total = duration(timeline)
        timeline["audio"] = {track: [clip for clip in clips if not total <= float(clip.get("at", 0)) < math.inf]
                             for track, clips in timeline["audio"].items()}
    timeline["mix"] = mix_stored(cut.get("mix", timeline.get("mix", {})))
    timeline["name"] = f"{project['slug']}-{cut_id}"
    timeline["title"] = f"{project['title']} · {cut.get('label', cut_id)}"
    return timeline


def signature(project, cut_id):
    """What the render of one cut depends on (notes, names and titles left out). Equal signature = the export shows this timeline."""
    import hashlib
    timeline = compose(project, cut_id)
    for key in ("name", "title"):
        timeline.pop(key, None)
    strip = lambda items: [{k: v for k, v in i.items() if k != "note"} for i in items]
    timeline["video"] = strip(timeline["video"])
    timeline["audio"] = {k: strip(v) for k, v in timeline["audio"].items()}
    captions = cf_subtitles.normalize(timeline.pop("captions", []), duration(timeline), clamp=True)
    if captions:
        timeline["captions"] = captions
    return hashlib.sha256(json.dumps(timeline, sort_keys=True).encode()).hexdigest()[:16]


def _check(project, base):
    if not project.get("cuts"):
        raise ValueError("O projeto precisa de pelo menos um corte.")
    for cut_id in project["cuts"]:
        if not CUT_ID.fullmatch(cut_id):
            raise ValueError(f"Nome de corte inválido: «{cut_id}» (minúsculas, números e hífen).")
        if project["timeline"]["video"]:  # an empty project is allowed; it only cannot be exported
            validate(compose(project, cut_id, include_inactive=True), base, clamp_captions=True, allow_inactive_audio=True)
    if project.get("cut") not in project["cuts"]:
        project["cut"] = next(iter(project["cuts"]))


def _write_project(base, project):
    folder = projects_dir(base)
    folder.mkdir(parents=True, exist_ok=True)
    project["updated"] = int(time.time())
    path = folder / f"{project['id']}.json"
    part = path.with_suffix(".json.part")
    part.write_text(json.dumps(project, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(part, path)
    return project


def create_project(base, title, timeline=None, cuts=None, cut=None):
    """A new project. Without a timeline it starts empty (no shots) with one silent cut, «Corte 1»."""
    import secrets
    title = str(title or "").strip()[:80] or "Sem título"
    slug = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()).strip("-")[:40] or "curta"
    timeline = blank_timeline() if timeline is None else timeline
    if not isinstance(timeline, dict) or not isinstance(timeline.get("video"), list):
        raise ValueError('A timeline precisa de uma lista "video".')
    _frame_size(timeline)
    audio = timeline.get("audio", {})
    if not isinstance(audio, dict):
        raise ValueError('O áudio da timeline precisa ser um objeto.')
    if cuts is not None and (not isinstance(cuts, dict) or any(not isinstance(value, dict) for value in cuts.values())):
        raise ValueError('Os cortes precisam ser descritos em um objeto.')
    if not cuts:
        cuts = {"principal": dict(label="Corte 1", music=audio.get("music", []), sfx=audio.get("sfx", []),
                                   mix=timeline.get("mix", {}))}
    project = dict(schema="CinemaProject.v1", id="p_" + secrets.token_hex(6), title=title, slug=slug,
                   timeline=timeline, cuts=cuts,
                   cut=cut, revision=1, history=[dict(at=int(time.time()), revision=1, what="projeto criado")], exports=[],
                   last_export=None, last_good=None, created=int(time.time()))
    _check(project, base)
    with _projects_lock:
        return _write_project(base, project)


def load_project(base, project_id):
    if not isinstance(project_id, str) or not PROJECT_ID.fullmatch(project_id):
        raise KeyError(project_id)
    path = projects_dir(base) / f"{project_id}.json"
    if not path.is_file():
        raise KeyError(project_id)
    project = json.loads(path.read_text(encoding="utf-8"))
    project.setdefault("revision", 1)  # projects saved before revisions existed
    project.setdefault("exports", [])
    project.setdefault("last_good", None)
    return project


def list_projects(base):
    out = []
    for path in sorted(projects_dir(base).glob("p_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        p = json.loads(path.read_text(encoding="utf-8"))
        out.append(dict(id=p["id"], title=p["title"], shots=len(p["timeline"]["video"]), cuts=list(p["cuts"]),
                        duration_s=round(duration(p["timeline"]), 3) if p["timeline"]["video"] else 0, updated=p.get("updated"),
                        revision=p.get("revision", 1)))
    return out


class StaleProject(ValueError):
    """The editing client selected a clip from an older revision."""


def _expect_revision(project, expected_revision):
    if type(expected_revision) is not int:
        raise ValueError("Revisão esperada inválida. Atualize o projeto e tente novamente.")
    if project["revision"] != expected_revision:
        raise StaleProject("O projeto mudou desde que este ajuste foi aberto. Atualize a edição e tente novamente.")


def _log_edit(base, project, what):
    project["revision"] += 1
    event = dict(at=int(time.time()), revision=project["revision"], **what)
    project["history"] = [*project.get("history", []), event][-80:]
    return _write_project(base, project)


def _push_history(project, stack, entry):
    entries = [*project.get(stack, []), entry][-20:]
    # Retain at least the newest step, even for a large imported timeline.
    size = 0
    for i in range(len(entries) - 1, -1, -1):
        size += len(json.dumps(entries[i], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size > 16 * 1024**2:
            entries = entries[min(i + 1, len(entries) - 1):]
            break
    project[stack] = entries


def _edit(base, project_id, change, expected_revision=None):
    """Apply one change to the timeline: `change(project)` returns what to log; the project gets a new revision."""
    with _projects_lock:
        project = load_project(base, project_id)
        if expected_revision is not None:
            _expect_revision(project, expected_revision)
        before = copy.deepcopy({field: project[field] for field in ("timeline", "cuts")})
        what = change(project)
        if what is None:  # nothing changed: same revision
            return project
        _check(project, base)
        previous = {field: value for field, value in before.items() if value != project[field]}
        if previous:
            _push_history(project, "_undo", dict(state=previous, what=what["what"]))
            project.pop("_redo", None)
        return _log_edit(base, project, what)


def step_history(base, project_id, action, expected_revision):
    if action not in ("undo", "redo"):
        raise ValueError("Escolha desfazer ou refazer.")
    stack, other, label = ("_undo", "_redo", "Desfeito") if action == "undo" else ("_redo", "_undo", "Refeito")
    with _projects_lock:
        project = load_project(base, project_id)
        _expect_revision(project, expected_revision)
        entries = project.get(stack, [])
        if not entries:
            raise StaleProject("Não há uma edição disponível para desfazer ou refazer.")
        entry = entries[-1]
        current = {field: project[field] for field in entry["state"]}
        project.update(entry["state"])
        _check(project, base)
        entries.pop()
        _push_history(project, other, dict(state=current, what=entry["what"]))
        return _log_edit(base, project, dict(what=f"{label} · {entry['what']}"))


def _shot(project, shot_id):
    shot = next((s for s in project["timeline"]["video"] if s["id"] == shot_id), None)
    if shot is None:
        raise ValueError(f"Plano {shot_id} não existe.")
    return shot


def _take_source_chain(version, versions):
    """Each linked version's offset and usable length in its ancestors' requested clock."""
    chain = {}
    offset, available = 0., math.inf
    while version["version_id"] not in chain:
        chain[version["version_id"]] = (offset, available)
        if version["producer"].get("app") != "openjutsu":
            break
        window = version["metadata"].get("source_window")
        source_ids = [p["version_id"] for p in version["parents"] if p.get("role") == "source"]
        if not isinstance(window, dict) or len(source_ids) != 1:
            break
        parent = versions.get(source_ids[0])
        if parent is None or parent["asset_id"] != version["asset_id"]:
            break
        start, length = window.get("start"), window.get("duration")
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in (start, length)):
            break
        if start < 0 or length <= 0:
            break
        available = min(available, max(0., length - offset))
        offset += start
        version = parent
    return chain


def take_reference_alignment(shot, old, new, versions, fps):
    """Translate editorial seconds along recorded trim windows, without estimating model motion."""
    if old["version_id"] == new["version_id"] or old["kind"] != "video" or new["kind"] != "video":
        return None
    source, target = _take_source_chain(old, versions), _take_source_chain(new, versions)
    shared = next((ident for ident in source if ident in target), None)
    if shared is None:
        return None
    old_offset, old_limit = source[shared]
    new_offset, new_limit = target[shared]
    entry = float(shot.get("in", 0))
    target_entry = round(entry + old_offset - new_offset, 6)
    requested = frames(shot["dur"], fps) / fps * float(shot.get("speed", 1))
    fits = (target_entry >= 0 and entry + requested <= old_limit + 1e-6
            and target_entry + requested <= new_limit + 1e-6
            and not (shot.get("loop") or shot.get("pingpong")))
    return dict(entry=target_entry, fits=fits, span=requested, ancestor=shared)


def set_shot_version(base, project_id, shot_id, version_id, *, reset_entry=False, align_entry=False,
                     mute_original=False, expected_revision=None):
    """Swap the take of one shot for another VERSION OF THE SAME ASSET (the gesture is «trocar a tomada», not «trocar o plano»)."""
    if any(type(value) is not bool for value in (reset_entry, align_entry, mute_original)):
        raise ValueError("As opções de início e áudio precisam ser verdadeiro ou falso.")
    if reset_entry and align_entry:
        raise ValueError("Escolha começar em zero ou usar o tempo de referência.")

    def change(project):
        shot = _shot(project, shot_id)
        if not isinstance(shot["src"], str):
            raise ValueError(f"Plano {shot_id} não tem tomada para trocar.")
        if not isinstance(version_id, str) or not cf_asset_graph.VERSION_ID.fullmatch(version_id):
            raise ValueError("Escolha uma versão (v_…).")
        old, new = cf_asset_graph.get_version(base, shot["src"]), cf_asset_graph.get_version(base, version_id)
        if old["asset_id"] != new["asset_id"]:
            raise ValueError("Essa versão é de outro ativo; aqui só se troca a tomada do mesmo plano.")
        if shot["src"] == version_id:
            return None
        alignment = None
        if align_entry:
            versions = {v["version_id"]: v for v in cf_asset_graph.versions(base, old["asset_id"])}
            fps = project["timeline"].get("fps", 24)
            alignment = take_reference_alignment(shot, old, new, versions, fps)
            if alignment is None:
                raise ValueError(f"Plano {shot_id}: não há referência de tempo compartilhada entre essas tomadas.")
            if not alignment["fits"]:
                raise ValueError(f"Plano {shot_id}: o trecho do plano não cabe na referência comum ou usa repetição. Escolha o início local ou ajuste o trecho.")
            for version, start in ((old, float(shot.get("in", 0))), (new, alignment["entry"])):
                path = cf_asset_graph.resolve(base, version["version_id"])
                natural, first_frame = video_edit_clock(path, start) if path is not None else (None, start)
                if natural is None or first_frame + alignment["span"] > natural + 1e-6:
                    raise ValueError(f"Plano {shot_id}: a imagem da v{version['number']} não cobre todo o plano no tempo de referência.")
            if alignment["entry"]:
                shot["in"] = alignment["entry"]
            else:
                shot.pop("in", None)
        if reset_entry:
            shot.pop("in", None)
        if mute_original:
            shot.pop("source_audio", None)
        shot["src"] = version_id
        if new["kind"] == "video" and (shot.get("in") or shot.get("source_audio")):
            path = cf_asset_graph.resolve(base, version_id)
            if path is None:
                raise ValueError("O arquivo da nova tomada não foi encontrado.")
            entry = float(shot.get("in", 0))
            natural = _video_duration(path) if entry else None
            if natural is not None and entry >= natural:
                raise ValueError(f"Plano {shot_id}: início {entry:g} s está no fim ou após a tomada ({natural:g} s). Restaure o início na troca ou escolha outra versão.")
            if shot.get("source_audio"):
                fps = project["timeline"].get("fps", 24)
                try:
                    available = source_audio_window(path, shot, frames(shot["dur"], fps) / fps)
                except ValueError:
                    available = None
                if available is None:
                    raise ValueError(f"Plano {shot_id}: a nova tomada não tem áudio original no trecho usado. Mude o início ou silencie o original na troca.")
        return dict(what=f"{shot_id}: tomada v{old['number']} → v{new['number']}", shot=shot_id, before=old["version_id"], after=version_id,
                    numbers=[old["number"], new["number"]], reset_entry=reset_entry,
                    mute_original=mute_original, **({"reference_alignment": alignment} if alignment else {}))
    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_shot_source_audio(base, project_id, shot_id, enabled, *, expected_revision=None):
    """Enable the take's original sound in effects, or restore the silent default."""
    if not isinstance(enabled, bool):
        raise ValueError("Áudio original precisa ser verdadeiro ou falso.")

    def change(project):
        shot = _shot(project, shot_id)
        if shot.get("source_audio", False) == enabled:
            return None
        if enabled:
            shot["source_audio"] = True
        else:
            shot.pop("source_audio", None)
        return dict(what=f"{shot_id}: áudio original {'ativado' if enabled else 'desativado'}", shot=shot_id)

    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_shot_crop(base, project_id, shot_id, crop, *, expected_revision=None):
    """Change framing on the shot while keeping the original asset version pinned."""
    rectangle = _crop_rect(crop)
    if rectangle == [0, 0, 1, 1]:
        rectangle = None

    def change(project):
        shot = _shot(project, shot_id)
        if not isinstance(shot["src"], str):
            raise ValueError(f"Plano {shot_id}: escolha uma tomada para ajustar o enquadramento.")
        if shot.get("crop") == rectangle:
            return None
        if rectangle is None:
            shot.pop("crop", None)
        else:
            shot["crop"] = rectangle
        return dict(what=f"{shot_id}: enquadramento {'restaurado' if rectangle is None else 'ajustado'}", shot=shot_id)

    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_shot_in(base, project_id, shot_id, value, *, expected_revision=None):
    if type(value) not in (int, float) or not 0 <= value < math.inf:
        raise ValueError("O início na tomada precisa ser um número não negativo.")

    def change(project):
        shot = _shot(project, shot_id)
        src = shot["src"]
        if not isinstance(src, str) or cf_asset_graph.get_version(base, src)["kind"] != "video":
            raise ValueError("O início só pode ser ajustado em uma tomada de vídeo.")
        before = float(shot.get("in", 0))
        if value == before:
            return None
        if value and shot.get("loop"):
            length = _video_duration(cf_asset_graph.resolve(base, src))
            if length is not None and value >= length:
                raise ValueError(f"O início precisa ficar antes de {length:g} s, onde termina a imagem da tomada.")
        if value:
            shot["in"] = value
        else:
            shot.pop("in", None)
        return dict(what=f"{shot_id}: início na tomada em {value:g} s", shot=shot_id, before=before, after=value)

    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_shot_direction(base, project_id, shot_id, fields, *, expected_revision=None):
    if not isinstance(fields, dict) or not fields or set(fields) - DIRECTION_DEFAULTS.keys():
        raise ValueError("Informe ajustes de direção válidos.")

    def change(project):
        shot = _shot(project, shot_id)
        src = shot["src"]
        kind = cf_asset_graph.get_version(base, src)["kind"] if isinstance(src, str) else "color"
        limits = {"speed": (0.1, 4), "push": (0, .5), "fade_in": (0, shot["dur"]), "fade_out": (0, shot["dur"])}
        edited = {}
        for key, value in fields.items():
            if key == "look":
                if not isinstance(value, str) or value not in LOOKS:
                    raise ValueError("Tratamento de cor desconhecido.")
            elif key in ("loop", "pingpong"):
                if not isinstance(value, bool):
                    raise ValueError("Repetição e vai e volta precisam ser verdadeiro ou falso.")
            else:
                value = _direction_number(value, key)
                low, high = limits[key]
                if value != float(shot.get(key, DIRECTION_DEFAULTS[key])) and not low <= value <= high:
                    raise ValueError(f"Ajuste {key} precisa estar entre {low:g} e {high:g}.")
            if key in ("speed", "loop", "pingpong") and kind != "video" and value != DIRECTION_DEFAULTS[key]:
                raise ValueError("Velocidade e repetição precisam de uma tomada de vídeo.")
            if key == "push" and kind == "color" and value:
                raise ValueError("A aproximação precisa de uma imagem ou vídeo.")
            before = shot.get(key, DIRECTION_DEFAULTS[key])
            if before == value:
                continue
            edited[key] = [before, value]
            if value != DIRECTION_DEFAULTS[key]:
                shot[key] = value
            else:
                shot.pop(key, None)
            if key in ("loop", "pingpong"):
                shot["loop_manual"] = True
        if edited:
            return dict(what=f"{shot_id}: direção do plano ajustada", shot=shot_id, direction=edited)
        return None

    return _edit(base, project_id, change, expected_revision=expected_revision)


def add_shot(base, project_id, ident, dur=None, *, expected_revision=None):
    """Append a shot made from a Library asset. An `a_` id is pinned to that asset's current version right here."""
    found = cf_asset_graph.resolve_ref(base, ident)
    if found is None:
        raise ValueError("Ativo ou versão não encontrado.")
    version = found[1]
    if version["kind"] not in ("video", "image", "character"):
        raise ValueError("Só imagem ou vídeo viram plano.")
    asset = cf_asset_graph.get(base, version["asset_id"])
    natural = (_video_duration(found[0]) if version["kind"] == "video" else None) or (version.get("media") or {}).get("duration_s")
    seconds = float(dur) if dur is not None else (round(min(max(float(natural), SHOT_DUR[0]), 8.0), 2) if version["kind"] == "video" and natural else 3.0)

    def change(project):
        if not SHOT_DUR[0] <= seconds <= SHOT_DUR[1]:
            raise ValueError(f"Duração de {SHOT_DUR[0]:g} a {SHOT_DUR[1]:g} s.")
        taken = {s["id"] for s in project["timeline"]["video"]}
        n = 1
        while f"s{n:02d}" in taken:
            n += 1
        shot = dict(id=f"s{n:02d}", src=version["version_id"], dur=seconds, note=asset.get("title"))
        if version["kind"] == "video" and natural and seconds > float(natural):
            shot["loop"] = True  # longer than the take: loop it instead of freezing the last frame
        project["timeline"]["video"].append(shot)
        return dict(what=f"{shot['id']}: adicionado «{asset.get('title')}» v{version['number']}", shot=shot["id"], after=version["version_id"])
    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_shot_dissolve(base, project_id, shot_id, value, *, expected_revision=None):
    if type(value) is not int or value < 0:
        raise ValueError("Informe a dissolvência em quadros inteiros.")

    def change(project):
        timeline = project["timeline"]
        shots = timeline["video"]
        shot = _shot(project, shot_id)
        limit = list(dissolve_limits(list(shot_spans(timeline))))[shots.index(shot)]
        if value > limit:
            raise ValueError(f"Dissolvência de 0 a {limit} quadros nesta junção.")
        if value == shot.get("dissolve_frames", 0):
            return None
        if value:
            shot["dissolve_frames"] = value
        else:
            shot.pop("dissolve_frames", None)
        return dict(what=f"{shot_id}: dissolvência de {value} quadros", shot=shot_id)

    return _edit(base, project_id, change, expected_revision=expected_revision)


def _keep_dissolves(before, after):
    pairs = {(a["id"], b["id"]) for a, b in zip(before, before[1:])}
    previous = None
    for shot in after:
        if (previous, shot["id"]) not in pairs:
            shot.pop("dissolve_frames", None)
        previous = shot["id"]


def remove_shot(base, project_id, shot_id, *, expected_revision=None):
    def change(project):
        shot = _shot(project, shot_id)
        before = project["timeline"]["video"]
        after = [item for item in before if item is not shot]
        _keep_dissolves(before, after)
        project["timeline"]["video"] = after
        return dict(what=f"{shot_id}: removido", shot=shot_id, before=shot["src"] if isinstance(shot["src"], str) else None)
    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_shot_duration(base, project_id, shot_id, dur, *, expected_revision=None):
    def change(project):
        shot = _shot(project, shot_id)
        try:
            seconds = round(float(dur), 2)
        except (TypeError, ValueError):
            raise ValueError("Duração inválida.") from None
        if not SHOT_DUR[0] <= seconds <= SHOT_DUR[1]:
            raise ValueError(f"Duração de {SHOT_DUR[0]:g} a {SHOT_DUR[1]:g} s.")
        if shot["dur"] == seconds:
            return None
        before = shot["dur"]
        shot["dur"] = seconds
        if isinstance(shot["src"], str):
            ref = cf_asset_graph.get_version(base, shot["src"])
            natural = (_video_duration(cf_asset_graph.resolve(base, shot["src"])) if ref["kind"] == "video" else None) or (ref.get("media") or {}).get("duration_s")
            if ref["kind"] == "video" and natural and not shot.get("speed") and not shot.get("pingpong") and not shot.get("loop_manual"):
                available = float(natural) - float(shot.get("in", 0))
                shot["loop"] = not shot.get("source_audio") and seconds > available + 0.05
        pt = lambda v: f"{v:g}".replace(".", ",")
        return dict(what=f"{shot_id}: {pt(before)} s → {pt(seconds)} s", shot=shot_id)
    return _edit(base, project_id, change, expected_revision=expected_revision)


def reorder(base, project_id, order, *, expected_revision=None):
    def change(project):
        before = project["timeline"]["video"]
        shots = {s["id"]: s for s in before}
        if not isinstance(order, list) or sorted(order) != sorted(shots):
            raise ValueError("A nova ordem precisa ter exatamente os mesmos planos.")
        if order == [s["id"] for s in project["timeline"]["video"]]:
            return None
        after = [shots[i] for i in order]
        _keep_dissolves(before, after)
        project["timeline"]["video"] = after
        return dict(what="ordem: " + " ".join(order))
    return _edit(base, project_id, change, expected_revision=expected_revision)


TRACK_LABEL = {"voice": "voz", "music": "música", "sfx": "efeitos"}
GAIN_DB = (-40.0, 12.0)


def shot_spec(shot):
    """What the render of one shot depends on (its note left out): equal spec = the cached segment is still this shot."""
    import hashlib
    return hashlib.sha256(json.dumps({k: v for k, v in shot.items() if k != "note"}, sort_keys=True).encode()).hexdigest()[:12]


def picture_specs(shots):
    """The displayed shot depends on both edges when the picture overlaps."""
    specs = {}
    for i, shot in enumerate(shots):
        before = shot.get("dissolve_frames", 0)
        after = shots[i + 1].get("dissolve_frames", 0) if i + 1 < len(shots) else 0
        spec = shot_spec(shot)
        if before or after:
            preceding = shot_spec(shots[i - 1]) if before else ""
            spec = hashlib.sha256(f"{spec}:{preceding}:{after}".encode()).hexdigest()[:12]
        specs[shot["id"]] = spec
    return specs


def _clips(project, track, cut_id=None):
    """The list a track lives in: voice is the project's (shared by every cut); music and effects belong to one cut."""
    if track == "voice":
        return project["timeline"].setdefault("audio", {}).setdefault("voice", [])
    if track not in ("music", "sfx"):
        raise ValueError("Pista desconhecida (voz, música ou efeitos).")
    cut = project["cuts"].get(cut_id or project["cut"])
    if cut is None:
        raise ValueError(f"Corte «{cut_id}» não existe.")
    return cut.setdefault(track, [])


def _seconds(value, low, high, label):
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError):
        raise ValueError(f"{label}: número inválido.") from None
    if not low <= number <= high:
        raise ValueError(f"{label}: de {low:g} a {high:g}.".replace(".", ","))
    return number


def add_clip(base, project_id, track, ident, at=0.0, gain_db=0.0, cut_id=None, *, expected_revision=None):
    """Put an audio asset on a track at `at` seconds. An `a_` id is pinned to its current version here."""
    found = cf_asset_graph.resolve_ref(base, ident)
    if found is None:
        raise ValueError("Ativo de áudio não encontrado.")
    version = found[1]
    if version["kind"] != "audio":
        raise ValueError("Só ativo de áudio entra numa pista de som.")
    title = (version.get("metadata") or {}).get("title") or cf_asset_graph.get(base, version["asset_id"]).get("title")

    def change(project):
        total = duration(project["timeline"]) if project["timeline"]["video"] else 0
        start = _seconds(at, 0, max(total - 0.1, 0), "Entrada")
        clip = dict(src=version["version_id"], at=start)
        gain = _seconds(gain_db, *GAIN_DB, "Ganho")
        if gain:
            clip["gain_db"] = gain
        _clips(project, track, cut_id).append(clip)
        where = "todos os cortes" if track == "voice" else f"corte «{project['cuts'][cut_id or project['cut']].get('label')}»"
        return dict(what=f"{TRACK_LABEL[track]}: «{title}» entra em {start:g} s ({where})".replace(".", ","), track=track)
    return _edit(base, project_id, change, expected_revision=expected_revision)


def update_clip(base, project_id, track, index, fields, cut_id=None, expected_revision=None):
    """Move / re-level / trim / fade one clip, or remove it (`{"remove": true}`)."""
    def change(project):
        clips = _clips(project, track, cut_id)
        if not isinstance(index, int) or not 0 <= index < len(clips):
            raise ValueError("Esse som não está nessa pista.")
        clip = clips[index]
        if fields.get("remove"):
            clips.pop(index)
            return dict(what=f"{TRACK_LABEL[track]}: som {index + 1} removido", track=track)
        total = duration(project["timeline"]) if project["timeline"]["video"] else 0
        before = dict(clip)
        if "at" in fields:
            clip["at"] = _seconds(fields["at"], 0, max(total - 0.1, 0), "Entrada")
        if "gain_db" in fields:
            gain = _seconds(fields["gain_db"], *GAIN_DB, "Ganho")
            clip.pop("gain_db", None) if gain == 0 else clip.__setitem__("gain_db", gain)
        for key, label in (("dur", "Duração"), ("fade_in", "Fade de entrada"), ("fade_out", "Fade de saída"), ("in", "Início no arquivo")):
            if key not in fields:
                continue
            empty = fields[key] in (None, "") or (key != "dur" and fields[key] == 0)  # empty duration = the whole file
            if empty:
                clip.pop(key, None)
            else:
                clip[key] = _seconds(fields[key], 0.1 if key == "dur" else 0.0, 600.0, label)
        if clip.get("fade_out") and not clip.get("dur"):
            raise ValueError("Fade de saída precisa de uma duração.")
        if clip == before:
            return None
        names = {"at": "entrada", "gain_db": "ganho", "dur": "duração", "fade_in": "fade de entrada", "fade_out": "fade de saída", "in": "início no arquivo"}
        units = {"gain_db": " dB"}
        show = lambda k, v: "–" if v is None else f"{v:g}{units.get(k, ' s')}"
        changed = ", ".join(f"{names.get(k, k)} {show(k, before.get(k))} → {show(k, clip.get(k))}" for k in sorted(set(clip) | set(before)) if clip.get(k) != before.get(k))
        return dict(what=f"{TRACK_LABEL[track]}: som {index + 1}: {changed}".replace(".", ","), track=track)
    return _edit(base, project_id, change, expected_revision=expected_revision)


def add_cut(base, project_id, label, from_cut=None, *, expected_revision=None):
    """A new cut that starts as a copy of another one's music, effects and mix (the voice is shared anyway). It becomes the chosen cut."""
    label = str(label or "").strip()[:40]
    if not label:
        raise ValueError("Dê um nome ao corte.")

    def change(project):
        source = project["cuts"].get(from_cut or project["cut"])
        if source is None:
            raise ValueError("Corte de origem não existe.")
        slug = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()).strip("-")[:28] or "corte"
        ident, n = slug, 2
        while ident in project["cuts"]:
            ident, n = f"{slug}-{n}", n + 1
        project["cuts"][ident] = dict(json.loads(json.dumps({k: v for k, v in source.items() if k in ("music", "sfx", "mix")})), label=label)
        project["cut"] = ident
        return dict(what=f"corte novo «{label}» (cópia de «{source.get('label')}»)")
    return _edit(base, project_id, change, expected_revision=expected_revision)


MIX_LABEL = dict(voice="pista de voz", music="pista de música", sfx="pista de efeitos", duck="música recua sob a voz",
                 duck_ratio="intensidade do recuo", duck_threshold="limiar do recuo", duck_attack="ataque do recuo", duck_release="retorno do recuo")


def _mix_show(key, value):
    if key == "duck":
        return "ligado" if value else "desligado"
    if key == "duck_threshold":
        return f"{20 * math.log10(value):.1f} dBFS".replace("-", "−")
    if key == "duck_ratio":
        return f"{value:g}:1"
    if key in ("duck_attack", "duck_release"):
        return f"{value:g} ms"
    return f"{value:+g} dB".replace("-", "−").replace("+0 ", "0 ")


def set_mix(base, project_id, fields, cut_id=None, *, expected_revision=None):
    """Change the mix of one cut: track gains (dB), whether the music ducks under the voice and how. `null` resets a value to
    the default. Only values that differ from the defaults are stored (see mix_stored)."""
    def change(project):
        ident = cut_id or project["cut"]
        cut = project["cuts"].get(ident)
        if cut is None:
            raise ValueError(f"Corte «{ident}» não existe.")
        before = mix_values(cut.get("mix"))
        after = dict(before)
        for key, value in fields.items():
            if key not in MIX_DEFAULT:
                raise ValueError(f"Mix: «{key}» não é um ajuste da mix.")
            if value is None:
                after[key] = MIX_DEFAULT[key]
            elif key == "duck":
                if not isinstance(value, bool):
                    raise ValueError("Mix: o recuo é ligado ou desligado.")
                after[key] = value
            else:
                low, high = MIX_RANGE[key]
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"Mix: {MIX_LABEL[key]}: número inválido.") from None
                number = round(number, 6 if key == "duck_threshold" else 1)
                if not math.isfinite(number) or not low <= number <= high:
                    raise ValueError(f"Mix: {MIX_LABEL[key]}: de {_mix_show(key, low)} a {_mix_show(key, high)}.".replace(".", ","))
                after[key] = number
        if after == before:
            return None
        cut["mix"] = mix_stored(after)
        changed = ", ".join(f"{MIX_LABEL[k]} {_mix_show(k, before[k])} → {_mix_show(k, after[k])}" for k in MIX_DEFAULT if after[k] != before[k])
        return dict(what=f"mix do corte «{cut.get('label', ident)}»: {changed}".replace(".", ","), track="mix")
    return _edit(base, project_id, change, expected_revision=expected_revision)


def set_cut(base, project_id, cut_id):
    """Which cut is the chosen one. Not a timeline change: no new revision."""
    with _projects_lock:
        project = load_project(base, project_id)
        if cut_id not in project["cuts"]:
            raise ValueError(f"Corte «{cut_id}» não existe.")
        project["cut"] = cut_id
        return _write_project(base, project)


def begin_export(base, snapshot, job_id, cut_ids, *, editorial=False):
    """Add history to the live project, using the exact snapshot the worker will render."""
    with _projects_lock:
        project = load_project(base, snapshot["id"])
        entry = dict(job_id=job_id, status="na fila", at=int(time.time()), revision=snapshot["revision"], cuts=cut_ids, editorial=editorial,
                     signatures={c: signature(snapshot, c) for c in cut_ids}, versions={s["id"]: s["src"] for s in snapshot["timeline"]["video"]
                                                                                    if isinstance(s["src"], str)},
                     shots=picture_specs(snapshot["timeline"]["video"]))
        exports = [*project["exports"], entry]
        recent = exports[-20:]
        # The UI resolves last_good through exports. Keep that record even when
        # repeated failed attempts would otherwise push it out of the window.
        good = next((e for e in exports[:-20] if e["job_id"] == project.get("last_good")), None)
        project["exports"] = [good, *recent[-19:]] if good is not None else recent
        project["last_export"] = job_id
        return _write_project(base, project)


def _refresh_last_good(project):
    exports = project["exports"]
    current = next((e for e in exports if e["job_id"] == project.get("last_good")), None)
    completed = [e for e in exports if e["status"] == "concluído"]
    if completed:
        latest = max(completed, key=lambda e: e.get("finished") or e.get("at") or 0)
        project["last_good"] = latest["job_id"]
    elif current is not None:
        project["last_good"] = None


def finish_export(base, project_id, job_id, status, summary=None, message=None, *, finished=None):
    """Close an export entry. Only a finished one becomes `last_good`: a failed export never hides the last pair that worked."""
    with _projects_lock:
        project = load_project(base, project_id)
        entry = next((e for e in project["exports"] if e["job_id"] == job_id), None)
        if entry is None:
            return project
        entry.update(status=status, finished=finished or time.time(), summary=summary, message=message)
        _refresh_last_good(project)
        return _write_project(base, project)


def recover_exports(base, project_id, job_state):
    """Reconcile unfinished export entries with a stable snapshot of the job registry.

    Caller must hold the manager's queue lock across submission's prepare+publication
    and this call; job_state(id) must not acquire that lock in another thread.
    It returns a job snapshot (or None if absent). Editorial revision is unchanged.
    """
    terminal = {"concluído", "falhou", "cancelado", "travado"}
    active = {"fila", "executando"}
    with _projects_lock:
        project = load_project(base, project_id)
        changed = False
        for entry in project.get("exports", []):
            previous = entry.get("status")
            if previous in terminal and previous != "concluído":
                continue
            state = job_state(entry["job_id"])
            if previous == "concluído" and (state is None or state.get("status") == previous):
                continue
            if state is None:
                status = "falhou"
                message = "O job desta exportação não foi encontrado após a retomada. Exporte novamente."
                finished = int(time.time())
            else:
                status = state.get("status")
                if status in active or state.get("persistence_warning"):
                    continue
                if status not in terminal:
                    raise ValueError("Estado de job desconhecido durante a recuperação da exportação.")
                message = state.get("message") or None
                finished = state.get("finished") or int(time.time())
            entry.update(status=status, finished=finished, message=message)
            if status != "concluído":
                entry.pop("summary", None)
            changed = True
        if changed:
            _refresh_last_good(project)
        return _write_project(base, project) if changed else project


def _video_md5(path):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", "-f", "md5", "-"], capture_output=True, text=True, check=True)
    return out.stdout.strip().removeprefix("MD5=")


def editorial_package(base, record, out_dir, control=None):
    """Bundle picture with its exact PCM master, plus a separate remix timeline."""
    import cf_otio

    timeline = record["timeline"]
    name = Path(record["film"]["file"]).stem
    out_dir = Path(out_dir)
    out = out_dir / f"{name}-editorial.zip"
    sources = {}
    picture, sound, editable_picture = [], [], []
    spans = list(shot_spans(timeline))
    base_steps = {step["step"]: step for step in record.get("steps", []) if step["step"].startswith("source:")}
    cache_dir = Path(base) / "cinema" / "cache" / "segments"
    for i, (segment, shot) in enumerate(zip(record["segments"], timeline["video"], strict=True), 1):
        key = segment["key"]
        if segment["shot"] != shot["id"] or not re.fullmatch(r"[0-9a-f]{16}", key):
            raise ValueError("O registro dos planos não corresponde à timeline exportada.")
        relative = f"planos/{i:03d}.mp4"
        sources[relative] = (cache_dir / f"{key}.mp4", segment["sha256"])
        picture.append(dict(name=shot.get("note") or f"Plano {i}", path=relative, frames=segment["frames"],
                            metadata={"shot_id": shot["id"], "source_version": segment["src"],
                                      "source_edit": shot_spec(shot), "sha256": segment["sha256"]}))
        _, count, overlap = spans[i - 1]
        following = spans[i][2] if i < len(spans) else 0
        entry = picture[-1]
        if overlap or following:
            step = base_steps.get(f"source:{shot['id']}", {})
            base_key, digest = step.get("key", ""), step.get("sha256", "")
            if not re.fullmatch(r"[0-9a-f]{16}", base_key) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("A tomada anterior à dissolvência não consta no registro. Exporte novamente.")
            media = f"tomadas/{i:03d}.mp4"
            sources[media] = (cache_dir / f"{base_key}.mp4", digest)
            entry = dict(entry, path=media, frames=count, metadata={**entry["metadata"], "sha256": digest})
        editable_picture.append(dict(entry, dissolve_frames=overlap))
    for track, stem in zip(TRACKS, record["stems"], strict=True):
        relative = f"audio/{STREAM_TITLES[track]}.wav"
        expected = record.get("stem_sha256", {}).get(stem)
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("SHA-256 da trilha renderizada ausente ou inválido. Exporte novamente.")
        sources[relative] = (out_dir / stem, expected)
        sound.append(dict(name=TRACK_LABEL[track], path=relative, metadata={"baked_stem": track, "sha256": expected}))
    master = record.get("master", {})
    key, digest = master.get("key", ""), master.get("sha256", "")
    if not re.fullmatch(r"[0-9a-f]{16}", key) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("O master de áudio não consta no registro. Exporte novamente.")
    master_path = "audio/mix.wav"
    sources[master_path] = (cache_dir.parent / "stems" / f"mix-{key}.wav", digest)
    mastered = [dict(name="Mix final", path=master_path, metadata={"master": True, "sha256": digest})]
    title, fps = timeline.get("title") or name, timeline.get("fps", 24)
    interchange = cf_otio.build(title, fps, picture, mastered)
    interchange["metadata"] = {"clonfield": {"format": "conformed", "mix": timeline.get("mix", {}),
                                              "remix": "timeline-remix.otio",
                                              "source_timeline": "timeline-clonfield.json"}}
    for kind, subtitle in record.get("subtitles", {}).items():
        relative = f"legendas/legendas.{kind}"
        sources[relative] = (out_dir / subtitle["file"], subtitle["sha256"])
        interchange["metadata"]["clonfield"].setdefault("subtitles", {})[kind] = relative
    editable = None
    if any(item["dissolve_frames"] for item in editable_picture):
        editable = cf_otio.build(title, fps, editable_picture, mastered)
        metadata = interchange["metadata"]["clonfield"]
        editable["metadata"] = {"clonfield": {**metadata, "format": "editable_dissolves", "conformed_reference": "timeline.otio"}}
        metadata["editable_dissolves"] = "timeline-montagem.otio"
    remix = cf_otio.build(title, fps, editable_picture, sound)
    remix["metadata"] = {"clonfield": {**interchange["metadata"]["clonfield"], "format": "remix",
                                      "audio": "stems_without_master_mix", "conformed_reference": "timeline.otio"}}
    partial = out.with_name(f".{out.name}.{uuid.uuid4().hex}.part")

    def check():
        if control is not None and control.cancelled:
            raise Cancelled("Exportação editorial cancelada.")

    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_STORED) as bundle:
            for relative, (path, expected) in sources.items():
                check()
                digest = hashlib.sha256()
                with path.open("rb") as media, bundle.open(relative, "w", force_zip64=True) as target:
                    while block := media.read(1 << 20):
                        check()
                        target.write(block)
                        if expected:
                            digest.update(block)
                if expected and digest.hexdigest() != expected:
                    raise ValueError("Uma mídia renderizada mudou durante o empacotamento. Exporte novamente.")
            bundle.writestr("timeline.otio", json.dumps(interchange, ensure_ascii=False, indent=2, allow_nan=False))
            if editable is not None:
                bundle.writestr("timeline-montagem.otio", json.dumps(editable, ensure_ascii=False, indent=2, allow_nan=False))
            bundle.writestr("timeline-remix.otio", json.dumps(remix, ensure_ascii=False, indent=2, allow_nan=False))
            bundle.writestr("timeline-clonfield.json", json.dumps(timeline, ensure_ascii=False, indent=2, allow_nan=False))
        check()
        partial.replace(out)
    finally:
        partial.unlink(missing_ok=True)
    return out


def export_project(base, project, cut_ids, out_dir, progress=None, control=None, *, editorial=False):
    """Render the chosen cuts one after the other. With two or more, also an A/B record: is the picture byte-identical
    (same joined picture, same video stream MD5) and is every cut at the same reference loudness?"""
    say = progress or (lambda *a, **k: None)
    records, files = [], []
    for i, cut_id in enumerate(cut_ids):
        span = (i / len(cut_ids), (i + 1) / len(cut_ids))
        step = lambda value=None, desc="", **k: say(span[0] + (span[1] - span[0]) * float(value or 0), desc=f"{project['cuts'][cut_id].get('label', cut_id)} · {desc}")
        record = render(compose(project, cut_id), base, out_dir,
                        (lambda value=None, **kw: step(.92 * (value or 0), **kw)) if editorial else step,
                        control)
        records.append(record)
        files.extend(result_files(record, out_dir))
        if editorial:
            step(.93, desc="Empacotando timeline e mídias")
            files.append(editorial_package(base, record, out_dir, control))
            step(1.0, desc="Pacote editorial pronto")
    if len(records) > 1:
        pictures = {r["timeline"]["name"]: next(s["key"] for s in r["steps"] if s["step"] == "picture") for r in records}
        streams = {r["timeline"]["name"]: _video_md5(Path(out_dir) / r["film"]["file"]) for r in records}
        loud = {r["timeline"]["name"]: r["film"]["loudness"] for r in records}
        levels = [m["I"] for m in loud.values() if m["I"] is not None]
        spread = round(max(levels) - min(levels), 2) if len(levels) == len(loud) else None
        ab = dict(schema="CinemaAB.v1", cuts=cut_ids, picture_key=pictures, video_md5=streams,
                  picture_identical=len(set(pictures.values())) == 1 and len(set(streams.values())) == 1,
                  loudness=loud, target=LOUDNESS, loudness_spread_lu=spread)
        path = Path(out_dir) / f"{project['slug']}.ab.json"
        path.write_text(json.dumps(ab, ensure_ascii=False, indent=2), encoding="utf-8")
        files.append(path)
    return records, files


if __name__ == "__main__":  # python cf_cinema.py <base> <timeline.json> <out_dir>
    base, path, out = sys.argv[1:4]
    done = render(json.loads(Path(path).read_text(encoding="utf-8")), base, out,
                  progress=lambda value, desc="": print(f"{value:4.0%} {desc}", flush=True))
    print(json.dumps(dict(rendered=done["rendered"], reused=done["reused"], seconds=done["seconds"], film=done["film"]["sha256"]), indent=1))
