"""Short CFR clips for object segmentation and protected VACE edits."""
import json
import math
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from cf_finish import media_command

MAX_FRAMES = 81


@dataclass(frozen=True)
class Clip:
    width: int
    height: int
    frames: int
    rate: Fraction

    def model_size(self):
        # Bound attention memory to about one 832x480, 33-frame shot.
        count = 1 + 4 * math.ceil((self.frames - 1) / 4)
        scale = min(1., math.sqrt(832 * 480 * 33 / (self.width * self.height * count)))
        width, height = (16 * int(dim * scale / 16) for dim in (self.width, self.height))
        if min(width, height) < 128:
            raise ValueError("O lado menor deve ter pelo menos 128 pixels na resolução de trabalho.")
        return width, height, count


def inspect(path):
    # Stop after one frame beyond the supported shot length.
    data = json.loads(media_command([
        "ffprobe", "-v", "error", "-threads", "2", "-select_streams", "v:0", "-read_intervals", "%+#100",
        "-show_entries", "stream=width,height,time_base,avg_frame_rate,nb_frames,sample_aspect_ratio,duration_ts:"
        "stream_side_data=rotation:frame=best_effort_timestamp", "-of", "json", str(path)], 45))
    try:
        stream, = data["streams"]
        width, height = int(stream["width"]), int(stream["height"])
        rate, base = Fraction(stream["avg_frame_rate"]), Fraction(stream["time_base"])
        ticks = [int(row["best_effort_timestamp"]) for row in data["frames"]]
        count = int(stream.get("nb_frames", len(ticks)))
        duration = int(stream["duration_ts"]) * base
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("Converta a tomada para MP4 com taxa de quadros constante.") from exc
    if not 2 <= count <= MAX_FRAMES or count != len(ticks):
        raise ValueError("Use Cortar vídeo para preparar de 2 a 81 quadros.")
    if min(width, height) < 16 or max(width, height) > 1920 or width * height > 1920 * 1080 or width % 2 or height % 2:
        raise ValueError("Use dimensões pares de até 1920 × 1080 ou 1080 × 1920.")
    if stream.get("sample_aspect_ratio", "1:1") not in ("1:1", "N/A") or any(
            item.get("rotation", 0) % 360 for item in stream.get("side_data_list", [])):
        raise ValueError("Normalize a rotação e use pixels quadrados antes da seleção.")
    if (not 1 <= rate <= 60 or base <= 0 or duration != count / rate or
            any((tick - ticks[0]) * base != i / rate for i, tick in enumerate(ticks))):
        raise ValueError("Use uma tomada com taxa de quadros constante de 1 a 60 fps.")
    return Clip(width, height, count, rate)


def selection(boxes):
    if not isinstance(boxes, list) or len(boxes) != 1 or not isinstance(boxes[0], dict):
        raise ValueError("Marque um único objeto no primeiro quadro.")
    box = tuple(boxes[0].get(k) for k in ("x", "y", "w", "h"))
    if not all(type(v) in (int, float) and 0 <= v <= 1 for v in box):
        raise ValueError("Caixa inválida.")
    x, y, w, h = box
    if min(w, h) <= 0 or x + w > 1.000001 or y + h > 1.000001:
        raise ValueError("A caixa deve estar dentro do quadro.")
    return box


def validate_mask(mask, clip):
    if inspect(mask) != clip:
        raise ValueError("A máscara precisa ter a mesma resolução, duração e taxa de quadros da tomada.")
    # Fail before fetching weights or using GPU time for a completely black matte.
    maxima = media_command(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "2",
                            "-i", str(mask), "-map", "0:v:0", "-vf", "format=gray,scale=96:96:flags=area",
                            "-frames:v", str(clip.frames), "-pix_fmt", "gray", "-f", "rawvideo", "-"], 45, binary=True)
    if not maxima or max(maxima) < 128:
        raise ValueError("A máscara não contém uma área branca utilizável. Confira a seleção do objeto.")


def aligned_inputs(video, mask, folder, clip):
    validate_mask(mask, clip)
    width, height, count = clip.model_size()
    result = []
    for src, name in ((video, "source"), (mask, "mask")):
        if (width, height, count) == (clip.width, clip.height, clip.frames) and Path(src).suffix.lower() == ".mp4":
            result.append(Path(src))
            continue
        out = Path(folder) / (name + ".mp4")
        vf = f"scale={width}:{height},setsar=1,tpad=stop_mode=clone:stop={count - clip.frames}"
        media_command(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(src), "-map", "0:v:0",
                       "-an", "-vf", vf, "-c:v", "libx264", "-crf", "14", "-threads", "2",
                       "-pix_fmt", "yuv420p", "-r", str(clip.rate), str(out)], 120)
        result.append(out)
    return result


def composite(video, mask, generated, output, clip):
    width, height, count = clip.model_size()
    raw = inspect(generated)
    if (raw.width, raw.height, raw.frames) != (width, height, count) or abs(float(raw.rate - clip.rate)) > .01:
        raise ValueError("O vídeo retornado pelo VACE não corresponde à tomada preparada.")
    return _merge(video, mask, generated, output, clip, f"trim=end_frame={clip.frames},scale={clip.width}:{clip.height}")


def recolor(video, mask, output, degrees, saturation):
    clip = inspect(video)
    validate_mask(mask, clip)
    if (type(degrees) not in (float, int) or not -180 <= degrees <= 180 or
            type(saturation) not in (float, int) or not 0 <= saturation <= 3):
        raise ValueError("Use matiz entre -180 e 180 graus e saturação entre 0 e 3.")
    return _merge(video, mask, video, output, clip, f"hue=h={degrees}:s={saturation}")


def _merge(video, mask, generated, output, clip, effect):
    # Use the same mask for all three planes. A gray video converted to YUV would
    # otherwise mix chroma at 50% everywhere, including the protected background.
    clock = f"settb=1/{clip.rate.numerator},setpts=N*{clip.rate.denominator}"
    vf = (f"[0:v:0]format=gbrp,{clock}[src];"
          f"[1:v:0]{effect},format=gbrp,{clock}[edit];"
          f"[2:v:0]format=gray,lut=y='if(gte(val,128),255,0)',format=gbrp,{clock}[mask];"
          "[src][edit][mask]maskedmerge,format=yuv420p[out]")
    media_command(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-filter_complex_threads", "1",
                   "-i", str(video), "-i", str(generated), "-i", str(mask), "-filter_complex", vf,
                   "-map", "[out]", "-map", "0:a:0?", "-c:a", "aac", "-b:a", "192k",
                   "-t", f"{float(clip.frames / clip.rate):.9f}", "-r", str(clip.rate),
                   "-c:v", "libx264", "-crf", "15", "-threads", "2", "-movflags", "+faststart", str(output)], 150)
    if inspect(output) != clip:
        raise ValueError("A montagem alterou a duração ou o formato da tomada.")
    return output
