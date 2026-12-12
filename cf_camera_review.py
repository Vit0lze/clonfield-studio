"""Estimate apparent image-plane translation and mask centroid displacement."""
import numpy as np

from cf_finish import media_command
from cf_track import _match


def _ends(path, count, width, height):
    vf = f"select='eq(n,0)+eq(n,{count-1})',scale={width}:{height}:flags=area,format=gray"
    raw = media_command(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "2",
                         "-i", str(path), "-map", "0:v:0", "-vf", vf, "-fps_mode", "passthrough",
                         "-frames:v", "2", "-f", "rawvideo", "-"], 45, binary=True)
    if len(raw) != 2 * width * height:
        raise ValueError("Não foi possível ler as extremidades da tomada.")
    return np.frombuffer(raw, dtype=np.uint8).reshape(2, height, width)


def _background(images, masks, check):
    first, last = images
    height, width = first.shape
    side = min(32, min(height, width) // 4)
    votes = []
    for y in range(0, height - side + 1, side):
        check()
        for x in range(0, width - side + 1, side):
            tile = first[y:y+side, x:x+side]
            if masks[0, y:y+side, x:x+side].any() or tile.std() < 7:
                continue
            u, v, score, margin = _match(last, tile, x, y)
            if score < .75 or margin < .06 or masks[1, v:v+side, u:u+side].any():
                continue
            votes.append((u-x, v-y))
    # Require a majority of independent, unambiguous matches to agree.
    if len(votes) < 5:
        return None
    offsets = np.asarray(votes)
    center = np.median(offsets, axis=0)
    consistent = offsets[np.linalg.norm(offsets - center, axis=1) <= 2]
    if len(consistent) < max(5, .55 * len(votes)):
        return None
    return np.median(consistent, axis=0)


def review(video, mask, clip, check):
    """Compare endpoints. Positive x is right, positive y is down."""
    check()
    masks = _ends(mask, clip.frames, clip.width, clip.height) >= 128
    areas = masks.sum(axis=(1, 2))
    if areas.min() < 16 or areas.max() > 2 * areas.min():
        return {"detail": "A área marcada sumiu ou variou demais entre os quadros."}
    centers = np.column_stack([
        masks.sum(axis=1) @ np.arange(clip.width),
        masks.sum(axis=2) @ np.arange(clip.height),
    ]) / areas[:, None]
    subject = centers[1] - centers[0]

    check()
    scale = min(1., 416 / max(clip.width, clip.height))
    width, height = round(clip.width * scale), round(clip.height * scale)
    if min(width, height) < 64:
        return {"detail": "A imagem é estreita demais para comparar o fundo."}
    if scale < 1:
        masks = _ends(mask, clip.frames, width, height) > 16
    check()
    background = _background(_ends(video, clip.frames, width, height), masks, check)
    if background is None:
        return {"detail": "Pouca textura ou deslocamentos divergentes no fundo visível."}
    background *= [clip.width / width, clip.height / height]
    return {f"{name}_d{axis}": round(float(value), 2)
            for name, delta in (("background", background), ("subject", subject),
                                ("relative", subject - background))
            for axis, value in zip("xy", delta)}
