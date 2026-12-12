import json
import subprocess
from dataclasses import replace

import numpy as np
import pytest

from cf_matte_quality import review
from cf_object_video import inspect


def _encode(path, frames):
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
        "-s", "512x128", "-framerate", "24000/1001", "-i", "-", "-c:v", "libx264",
        "-threads", "1", "-pix_fmt", "yuv420p", str(path)
    ], input=frames.tobytes(), check=True)
    return inspect(path)


@pytest.mark.parametrize("count", [2, 81])
def test_smooth_motion(tmp_path, count):
    path = tmp_path / "mask.mp4"
    frames = np.zeros((count, 128, 512), np.uint8)
    for i, frame in enumerate(frames):
        frame[32:96, i*4:i*4+64] = 255
    result = review(path, _encode(path, frames), lambda: None)
    assert json.loads(json.dumps(result)) == {
        "frames": count, "fps": 24000/1001, "issues": [], "coverage": [1/16] * count,
    }


def test_isolated_errors_without_flagging_recovery(tmp_path):
    path = tmp_path / "edited.mp4"
    frames = np.zeros((7, 128, 512), np.uint8)
    frames[:, 32:96, 32:96] = 255
    frames[1] = 0
    frames[3, :, :128] = 255
    frames[5] = np.roll(frames[5], 320, axis=1)
    result = review(path, _encode(path, frames), lambda: None)
    assert result["issues"] == [
        {"frame": 1, "reason": "Máscara vazia"},
        {"frame": 3, "reason": "Mudança brusca de área"},
        {"frame": 5, "reason": "Deslocamento brusco"},
    ]
    assert result["coverage"] == [1/16, 0, 1/16, 1/4, 1/16, 1/16, 1/16]


def test_frame_count_and_cancellation(tmp_path):
    path = tmp_path / "mask.mp4"
    clip = _encode(path, np.zeros((3, 128, 512), np.uint8))
    for count in (2, 4, 82):
        with pytest.raises(ValueError, match="quadros"):
            review(path, replace(clip, frames=count), lambda: None)

    def cancel():
        raise InterruptedError

    with pytest.raises(InterruptedError):
        review(path, clip, cancel)
