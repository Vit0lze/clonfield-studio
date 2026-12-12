"""transitions: RIFE in-betweens for every pair of neighbouring frames, one folder per pair."""

from __future__ import annotations

import itertools
import shutil
import subprocess
import tempfile
from pathlib import Path

from factory.core import Episode, digest, fresh, mark

FRAMES_PER_PAIR = 48  # 2 s at 24 fps; the render stretches them over the transition length
MODEL = "rife-v4.6"
FORMAT = "jpg"  # Remotion copies the public dir before rendering: JPG keeps it ~5x smaller than PNG


def _complete(out: Path) -> bool:
    """The renderer addresses every numbered image, not just the completion marker."""
    return all((path := out / f"{i:08d}.{FORMAT}").is_file() and path.stat().st_size > 0
               for i in range(1, FRAMES_PER_PAIR + 1))


def run(ep: Episode, profile: dict) -> None:
    rife = Path(profile["rife"])
    frames = sorted(ep.work("frames").glob("[0-9][0-9]-916.png"))
    made = 0
    for a, b in itertools.pairwise(frames):
        out = ep.work("rife", f"{a.stem[:2]}-{b.stem[:2]}")
        done = out / "done"
        key = digest(a, b, FRAMES_PER_PAIR, MODEL, FORMAT)
        if fresh(done, key) and _complete(out):
            continue
        # Invalidate before removing or overwriting images, so an interrupted
        # rebuild can never make the previous key appear complete again.
        done.unlink(missing_ok=True)
        done.with_suffix(".key").unlink(missing_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            shutil.copyfile(a, src / "00000001.png")
            shutil.copyfile(b, src / "00000002.png")
            for old in [*out.glob("*.png"), *out.glob("*.jpg")]:
                old.unlink()
            subprocess.run(
                [
                    str(rife),
                    "-i",
                    str(src),
                    "-o",
                    str(out),
                    "-m",
                    str(rife.parent / MODEL),
                    "-n",
                    str(FRAMES_PER_PAIR),
                    "-f",
                    FORMAT,
                ],
                check=True,
                capture_output=True,
            )
        if not _complete(out):
            raise ValueError(f"Incomplete RIFE transition: {out}")
        mark(done, key)
        done.touch()
        made += 1
    print(f"transitions: {len(frames) - 1 - made} cached, {made} made")
