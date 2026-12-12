"""CPU review of the delivered frames against the stills used to condition Wan."""

import logging

from PIL import Image, ImageChops, ImageOps, ImageStat

from cf_finish import media_command

MAX_REFERENCE_PIXELS = 24_000_000
PREVIEW_SIDE = 384


def framed_reference(path, size):
    """Match the centered crop and bilinear sampling of the pinned ComfyUI Wan nodes."""
    with Image.open(path) as opened:
        if opened.width * opened.height > MAX_REFERENCE_PIXELS:
            raise ValueError("A referência passa de 24 megapixels.")
        if getattr(opened, "n_frames", 1) != 1:
            raise ValueError("A comparação exige uma imagem de referência estática.")
        image = ImageOps.exif_transpose(opened).convert("RGB")

    width, height = image.size
    source, target = width / height, size[0] / size[1]
    x = round((width - width * (target / source)) / 2) if source > target else 0
    y = round((height - height * (source / target)) / 2) if source < target else 0
    cropped = image.crop((x, y, width - x, height - y))
    if not all(cropped.size):
        raise ValueError("O recorte central deixa a referência sem área útil.")
    # The affine transform uses bilinear sampling without adding a downsampling filter.
    return cropped.transform(size, Image.Transform.AFFINE,
                             (cropped.width / size[0], 0, 0, 0, cropped.height / size[1], 0),
                             Image.Resampling.BILINEAR)


def compare_anchors(video, actual, planned, references, preview_path):
    """Review frames by decoded index and produce an RGB comparison panel."""
    width, height = actual["width"], actual["height"]
    size = (width, height)
    if size != (planned["width"], planned["height"]):
        raise ValueError("O tamanho do vídeo diverge do grafo. Confira o enquadramento antes de comparar os quadros.")
    indices = {"start": 0, "end": actual["frames"] - 1}
    wanted = sorted({indices[role] for role, _ in references})
    select = "+".join(f"eq(n\\,{index})" for index in wanted)
    pixels = media_command(["ffmpeg", "-v", "error", "-xerror", "-filter_threads", "1", "-threads", "2",
                            "-noautorotate", "-i", str(video), "-map", "0:v:0", "-vf", f"select={select}",
                            "-fps_mode", "passthrough", "-frames:v", str(len(wanted)), "-threads:v", "1",
                            "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"], 45, binary=True)
    frame_bytes = width * height * 3
    if len(pixels) != len(wanted) * frame_bytes:
        raise ValueError("O vídeo não entregou todos os quadros esperados para comparação.")
    decoded = {index: Image.frombytes("RGB", size, pixels[pos * frame_bytes:(pos + 1) * frame_bytes])
               for pos, index in enumerate(wanted)}
    factor = min(1, PREVIEW_SIDE / max(size))
    thumb = tuple(max(1, round(dim * factor)) for dim in size)
    panel = Image.new("RGB", (thumb[0] * 2, thumb[1] * len(references)))
    measurements = []
    row = 0
    for role, path in references:
        try:
            reference = framed_reference(path, size)
        except ValueError as exc:
            measurements.append(dict(role=role, detail=str(exc)))
            continue
        except (OSError, Image.DecompressionBombError):
            logging.getLogger(__name__).warning("Não consegui decodificar a referência Wan.", exc_info=True)
            measurements.append(dict(role=role, detail="Não consegui ler a imagem de referência."))
            continue
        index = indices[role]
        delivered = decoded[index]
        mean_error = sum(ImageStat.Stat(ImageChops.difference(reference, delivered)).mean) / (3 * 255)
        measurements.append(dict(role=role, frame=index + 1, rgb_error=round(mean_error, 6)))
        for column, image in enumerate((reference, delivered)):
            panel.paste(image.resize(thumb, Image.Resampling.LANCZOS), (column * thumb[0], row * thumb[1]))
        row += 1
    if row:
        panel.crop((0, 0, panel.width, row * thumb[1])).save(preview_path)
    return dict(method="rgb-mae-v1", frames=measurements)
