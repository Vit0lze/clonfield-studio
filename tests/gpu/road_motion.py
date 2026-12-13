"""Measure horizontal red-paint displacement on the ClonField roadster takes.

Screen coordinates only. Perspective, body deformation, cropping and camera travel
change these measurements even when the subject's speed on the road is constant.
"""

import argparse
import json
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np


def paint_x(frame):
    # Exclude sky and glare from the setting sun.
    r, g, b = frame[round(frame.shape[0] * 198 / 480) :].transpose(2, 0, 1)
    _, x = np.nonzero((r > 90) & (r > 1.65 * g) & (r > 1.5 * b))
    if x.size <= 100:
        return None, "sem sinal"
    if (x < 3).sum() >= 6 or (x >= frame.shape[1] - 3).sum() >= 6:
        return None, "na borda"
    return float(x.mean()), "visível"


def trajectory(video):
    stream = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,r_frame_rate",
                "-of",
                "json",
                str(video),
            ]
        )
    )["streams"][0]
    w, h = stream["width"], stream["height"]
    fps = Fraction(stream["r_frame_rate"])
    if fps not in (16, 24) or w > 1920 or h > 1080:
        raise ValueError("Use as tomadas de teste de 16 ou 24 fps até 1920 × 1080.")
    interval = int(fps / 2)
    # Sample the native frames at t=0, 0.5, ...; keep the decoder's presentation order.
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(video),
            "-map",
            "0:v:0",
            "-vf",
            f"select=not(mod(n\\,{interval}))",
            "-fps_mode",
            "passthrough",
            "-frames:v",
            "11",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    rows = []
    prev = None
    for i, frame in enumerate(np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)):
        x, state = paint_x(frame)
        dx = round(x - prev, 1) if x is not None and prev is not None else None
        rows.append(
            {
                "t": i / 2,
                "state": state,
                "x": None if x is None else round(x, 1),
                "dx": dx,
            }
        )
        prev = x
    return {"width": w, "fps": int(fps), "samples": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    print(
        json.dumps(trajectory(parser.parse_args().video), ensure_ascii=False, indent=2)
    )
