"""Review two Wan runs with matching framing and render a synchronized comparison."""

import argparse
import json
import subprocess
from pathlib import Path

import coastal_take


def validate(low, high):
    for key in (
        "image_sha256",
        "model",
        "seed",
        "steps",
        "cfg",
        "sampler",
        "fast",
        "prompt",
        "negative",
        "engine",
    ):
        if low[key] != high[key]:
            raise ValueError(f"Par incompatível em {key}.")
    a = low.get("width", 832), low.get("height", 480)
    b = high["width"], high["height"]
    if a[0] >= b[0] or a[0] * b[1] != b[0] * a[1]:
        raise ValueError("Use primeiro o vídeo menor e preserve a proporção.")
    return a, b


def compare(low, high, output):
    runs = [json.loads((p / "run.json").read_text()) for p in (low, high)]
    sizes = validate(*runs)
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    filters = []
    for index, (folder, size, run) in enumerate(zip((low, high), sizes, runs)):
        coastal_take.review(folder, size=size)
        audit = json.loads((folder / "review.json").read_text())
        if audit["sha256"] != {"flux.png": run["image_sha256"], "wan.mp4": run["video_sha256"]}:
            raise ValueError(f"Os arquivos em {folder} não correspondem à execução.")
        command.extend(["-i", str(folder / "wan.mp4")])
        width, height = sizes[1]
        filters.append(
            f"[{index}:v]scale={width}:{height}:flags=lanczos,setsar=1,"
            f"pad=iw:ih+48:0:48:color=0x16171d,drawtext=text='{size[0]} × {size[1]}':"
            f"x=18:y=10:fontsize=26:fontcolor=white[v{index}]"
        )
    filters.append("[v0][v1]vstack,loop=loop=2:size=33:start=0,setpts=N/(16*TB)[out]")
    subprocess.run(
        command
        + [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[out]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "4",
            "-crf",
            "15",
            "-movflags",
            "+faststart",
            str(output),
        ],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("low", "high", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    compare(args.low, args.high, args.output)
