"""Advisory CPU checks for short object mattes."""
import math

import numpy as np

from cf_finish import media_command
from cf_object_video import MAX_FRAMES, Clip


def _jump(previous, current):
    area, x, y = current
    before, px, py = previous
    if max(area, before) >= 3 * min(area, before):
        return "Mudança brusca de área"
    if math.hypot(x - px, y - py) > .25:
        return "Deslocamento brusco"


def review(mask, clip: Clip, check, *, tracking=False):
    """Measure an aligned matte. Flag suspicious frames without rejecting edits."""
    check()
    if not 2 <= clip.frames <= MAX_FRAMES:
        raise ValueError(f"Use de 2 a {MAX_FRAMES} quadros.")
    # Apply the compositor threshold before averaging so thin shapes survive.
    # At most 82 gray thumbnails, including one extra to detect a mismatch.
    w, h = min(256, clip.width), min(256, clip.height)
    vf = f"format=gray,lut=y='if(gte(val,128),255,0)',scale={w}:{h}:flags=area"
    data = media_command([
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "2", "-filter_threads", "1",
        "-i", str(mask), "-map", "0:v:0", "-vf", vf, "-vsync", "0", "-frames:v", str(clip.frames + 1),
        "-threads", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"
    ], 45, binary=True)
    if len(data) != clip.frames * w * h:
        raise ValueError("A quantidade de quadros da máscara difere da tomada.")

    xs, ys = np.arange(w) / w, np.arange(h) / h
    issues, coverage, centers = [], [], []
    previous = fallback = None
    for i, pixels in enumerate(np.frombuffer(data, np.uint8).reshape(-1, h, w)):
        check()
        mass = float(pixels.sum())
        area = mass / (255 * w * h)
        coverage.append(area)
        if not mass:
            centers.append(None)
            issues.append({"frame": i, "reason": "Máscara vazia"})
            previous = fallback = None
            continue
        current = (area, float(pixels.sum(axis=0) @ xs) / mass, float(pixels.sum(axis=1) @ ys) / mass)
        centers.append(list(current[1:]))
        reason = previous and _jump(previous, current)
        # Don't flag the return to normal after a one-frame glitch.
        if reason and (fallback is None or _jump(fallback, current)):
            issues.append({"frame": i, "reason": reason})
            fallback = previous
        else:
            fallback = None
        previous = current
    result = {"frames": clip.frames, "fps": float(clip.rate), "issues": issues, "coverage": coverage}
    if tracking:
        result["centers"] = centers
    return result
