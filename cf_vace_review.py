"""Prepare the single VACE reference and make a visual continuity check on CPU."""
from dataclasses import dataclass
import hashlib
from pathlib import Path

from PIL import Image, ImageChops, ImageOps, ImageStat

import cf_cast
from cf_finish import media_command


@dataclass(frozen=True)
class Guidance:
    prompt: str
    image: Path | None
    origin: str
    names: tuple


def resolve(base, params):
    """Freeze the chosen file and expanded text when entering the queue."""
    refs = params.get("reference") or []
    if len(refs) > 1:
        raise ValueError("Use uma imagem de referência por edição.")
    expanded = cf_cast.expand(base, params["prompt"], 1 if not refs else 0)
    if not refs and expanded["dropped"]:
        raise ValueError("Há mais de uma foto no Elenco para esta cena. Envie uma referência para escolher qual usar.")
    origin = "upload" if refs else "cast" if expanded["refs"] else "text"
    paths = refs or expanded["refs"]
    return Guidance(expanded["prompt"], Path(paths[0]) if paths else None, origin, tuple(expanded["used"]))


def prepare_image(source, destination, size):
    """Prevent Wan's center crop from cutting off a portrait inside a landscape shot."""
    try:
        with Image.open(source) as opened:
            if getattr(opened, "n_frames", 1) != 1:
                raise ValueError("Use uma referência estática, sem animação.")
            if opened.width * opened.height > 24_000_000:
                raise ValueError("A imagem de referência excede 24 megapixels.")
            image = ImageOps.exif_transpose(opened).convert("RGBA")
            scale = min(size[0] / image.width, size[1] / image.height)
            fitted = image.resize(tuple(max(1, round(n * scale)) for n in image.size), Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", size, (128, 128, 128))
            xy = ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2)
            canvas.paste(fitted, xy, fitted.getchannel("A"))
            canvas.save(destination, "PNG")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("A referência não está disponível ou não é uma imagem legível.") from exc
    return hashlib.sha256(canvas.tobytes()).hexdigest()


def _samples(path, indices, size, gray=False):
    select = "+".join(f"eq(n\\,{i})" for i in indices)
    w, h = size
    command = ["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-threads", "2", "-filter_threads", "1",
               "-i", str(path), "-map", "0:v:0", "-vf", f"select={select}", "-fps_mode", "passthrough",
               "-frames:v", str(len(indices)), "-pix_fmt", "gray" if gray else "rgb24",
               "-threads", "1", "-f", "rawvideo", "-"]
    raw = media_command(command, 45, binary=True)
    count = w * h * (1 if gray else 3)
    if len(raw) != len(indices) * count:
        raise ValueError("A revisão não encontrou todos os quadros solicitados.")
    return [Image.frombytes("L" if gray else "RGB", size, raw[i:i+count]) for i in range(0, len(raw), count)]


def _error(diff, mask):
    if not mask.getbbox():
        return None
    return round(sum(ImageStat.Stat(diff, mask).mean) / 3, 3)


def compare(source, matte, output, clip, preview, check):
    """One row per sampled frame, source and composite in the same crop."""
    size = clip.width, clip.height
    factor = min(1, 480 / max(size))
    cell = tuple(max(1, round(n * factor)) for n in size)
    indices = sorted({0, clip.frames // 2, clip.frames - 1})
    before = _samples(source, indices, size)
    check()
    after = _samples(output, indices, size)
    check()
    masks = _samples(matte, indices, size, gray=True)
    sheet = Image.new("RGB", (cell[0]*2, cell[1]*len(indices)))
    rows = []
    for row, index in enumerate(indices):
        check()
        mask = masks[row].point(lambda p: 255 if p >= 128 else 0)
        diff = ImageChops.difference(before[row], after[row])
        rows.append(dict(frame=index + 1, inside=_error(diff, mask), outside=_error(diff, ImageOps.invert(mask))))
        for column, frame in enumerate((before[row], after[row])):
            sheet.paste(frame.resize(cell, Image.Resampling.LANCZOS), (cell[0]*column, cell[1]*row))
    sheet.save(preview, "PNG")
    return rows
