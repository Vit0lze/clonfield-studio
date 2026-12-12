"""Protect the static product above a moving foreground in a locked-off 16:9 shot."""

import argparse
import subprocess
from pathlib import Path


def finish(still, video, dest, *, start=0.796, end=0.835):
    if not 0 <= start < end <= 1:
        raise ValueError("Escolha duas alturas crescentes entre 0 e 1.")
    if dest.resolve() in {video.resolve(), still.resolve()}:
        raise ValueError("Escolha outro arquivo de saída.")
    # The still comes from FLUX. Keep the generated splash and reflection below the stone.
    import cf_object_video

    clip = cf_object_video.inspect(video)
    w, h = clip.width, clip.height
    if w * 9 != h * 16:
        raise ValueError("Esta composição foi ajustada para 16:9.")
    # Use normalized Y separately in each YUV plane, including subsampled chroma.
    expression = f"A*clip((Y/H-{start})/({end}-{start}),0,1)+B*(1-clip((Y/H-{start})/({end}-{start}),0,1))"
    graph = (
        f"[1:v]scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={w}:{h},setsar=1,format=yuv420p[photo];"
        f"[0:v]format=yuv420p[movie];[movie][photo]blend=all_expr='{expression}':repeatlast=1[v]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(video),
            "-i",
            str(still),
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-map",
            "0:a?",
            "-c:a",
            "copy",
            "-c:v",
            "libx264",
            "-crf",
            "14",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(dest),
        ],
        check=True,
    )


def add_drop(source, output):
    """Render the single foreground drop for frame5261 at 16 fps, impact at frame 7."""
    import subprocess as sp

    import numpy as np

    import cf_object_video

    clip = cf_object_video.inspect(source)
    if (clip.width, clip.height, clip.frames) != (1280, 720, 33):
        raise ValueError("A gota foi calibrada para 33 quadros em 1280 × 720.")
    frames = (
        np.frombuffer(
            sp.check_output(
                ["ffmpeg", "-v", "error", "-i", str(source), "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
            ),
            np.uint8,
        )
        .reshape((33, 720, 1280, 3))
        .copy()
    )
    for i in range(3, 8):
        a = frames[i].astype(float)
        # 16 samples across a short exposure, accelerating to contact at frame 7.
        for t in np.linspace(i - 0.041, i + 0.041, 16):
            x0 = 641 + 1.1 * (t - 3)
            y0 = 590 - 197 * (7 - t) + 11 * (7 - t) ** 2
            if y0 < -16 or t > 7:
                continue
            y, x = np.mgrid[max(0, int(y0) - 19) : min(720, int(y0) + 20), 626:666]
            u, v = (x - x0) / 10.5, (y - y0) / 13
            r = u * u + v * v
            z = np.sqrt(np.maximum(0, 1 - r))

            def glint(dx, dy, w, u=u, v=v):
                return np.exp(-((u - dx) ** 2 + (v - dy) ** 2) / w)

            glass = (
                frames[i, np.clip((y0 - 148 * v * z).astype(int), 0, 719), (x0 - 370 * u * z).astype(int)] * 0.68
            )
            glass += np.exp(-(((r - 0.84) / 0.115) ** 2))[..., None] * np.array([195, 219, 235])
            glass += glint(-0.48, -0.5, 0.043)[..., None] * [580, 485, 330] + glint(0.58, 0.38, 0.15)[
                ..., None
            ] * [90, 145, 210]
            glass += glint(0.09, 0.73, 0.068)[..., None] * [285, 204, 120]
            a[y, x] += ((glass.clip(0, 255) - frames[i, y, x]) * np.clip((1 - r) * 9, 0, 1)[..., None]) / 16
        frames[i] = np.clip(a, 0, 255).astype(np.uint8)
    sp.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            "1280x720",
            "-r",
            "16",
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "13",
            "-movflags",
            "+faststart",
            str(output),
        ],
        input=frames.tobytes(),
        check=True,
    )


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("still", "video", "dest"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--start", type=float, default=0.796)
    parser.add_argument("--end", type=float, default=0.835)
    parser.add_argument("--drop", action="store_true")
    args = vars(parser.parse_args())
    if args.pop("drop"):
        import tempfile

        target = args["dest"]
        if target.resolve() in {args["still"].resolve(), args["video"].resolve()}:
            parser.error("Escolha outro arquivo de saída.")
        with tempfile.TemporaryDirectory() as tmp:
            args["dest"] = Path(tmp) / "protected.mp4"
            finish(**args)
            add_drop(args["dest"], target)
    else:
        finish(**args)
