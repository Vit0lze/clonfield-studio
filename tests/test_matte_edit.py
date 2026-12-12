"""Temporal brush semantics and CPU-only MP4 delivery."""

import subprocess

import pytest

import cf_matte_edit as edit
from cf_object_video import inspect


STROKE = dict(mode="add", start=1, end=2, radius=.1, points=[[.25, .5], [.75, .5]])


@pytest.mark.parametrize("strokes", [
    None, [], [STROKE] * 81, [None], [{}], [dict(STROKE, extra=True)], [dict(STROKE, mode="erase")],
    [dict(STROKE, start=True)], [dict(STROKE, end=2.)], [dict(STROKE, start=-1)],
    [dict(STROKE, end=0)], [dict(STROKE, end=81)], [dict(STROKE, radius=.001)],
    [dict(STROKE, radius=.251)], [dict(STROKE, radius=float("nan"))],
])
def test_invalid_strokes(strokes):
    with pytest.raises(ValueError):
        edit.validate(strokes)


@pytest.mark.parametrize("points", [[], [[0, 1]] * 513, [[0]], [[0, 1, 2]], [[False, 1]],
                                    [[-1, 0]], [[0, 1.1]], [[float("nan"), 0]], [None], "xy"])
def test_invalid_points(points):
    with pytest.raises(ValueError):
        edit.validate([dict(STROKE, points=points)])


def test_limits():
    strokes = [dict(STROKE, radius=.002, points=[[0, 1]] * 512, start=0, end=80)] * 80
    edit.validate(strokes)
    edit.validate([dict(STROKE, radius=.25, start=2)], frames=3)
    with pytest.raises(ValueError):
        edit.validate([STROKE], frames=2)


def _clip(path, rate="30000/1001"):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s=160x100:r={rate}",
                    "-f", "lavfi", "-i", "sine=duration=0.1", "-vf", "drawbox=0:0:10:100:white:t=fill",
                    "-frames:v", "4", "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(path)], check=True)
    return path


def _pixels(path):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-pix_fmt", "gray",
                                    "-threads", "1", "-f", "rawvideo", "-"])


def test_order_timing_round_caps_and_silent_output(tmp_path):
    source = _clip(tmp_path / "source.mp4")
    mask = _clip(tmp_path / "mask.mp4")
    remove = dict(STROKE, mode="remove", start=2, points=[[.5, .5]], radius=.05)
    corner = dict(STROKE, start=2, points=[[1, 1]])
    progress = []
    out = edit.render(source, mask, tmp_path / "out.mp4", [STROKE, remove, corner],
                      lambda value, desc: progress.append(value), lambda: None)
    assert progress == sorted(progress) and progress[-1] == 1
    assert inspect(out) == inspect(source)
    assert not subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a", "-show_streams", str(out)])
    pixels = bytes(255 if v >= 128 else 0 for v in _pixels(out))
    original = bytes(255 if v >= 128 else 0 for v in _pixels(mask))
    assert set(pixels) == {0, 255}
    assert pixels[:16000] == original[:16000] and pixels[-16000:] == original[-16000:]

    def pixel(index, x, y):
        return pixels[index * 16000 + y * 160 + x]

    assert all(pixel(1, x, 50) == 255 for x in range(31, 129))
    assert pixel(1, 31, 41) == pixel(1, 80, 38) == 0
    assert pixel(2, 80, 50) == 0 and pixel(2, 90, 50) == 255
    assert pixel(2, 159, 99) == 255 and pixel(1, 159, 99) == 0
    assert all(pixel(i, 3, 50) == 255 for i in range(4))


def test_mismatch_and_cancellation_preserve_existing_file(tmp_path):
    source = _clip(tmp_path / "source.mp4")
    wrong = _clip(tmp_path / "wrong.mp4", "24")
    output = tmp_path / "out.mp4"
    output.write_bytes(b"original")
    before = set(tmp_path.iterdir())
    seen = []

    def progress(value, desc):
        seen.append(value)

    def check():
        if seen:
            raise RuntimeError("cancelado")

    with pytest.raises(ValueError, match="máscara"):
        edit.render(source, wrong, output, [STROKE], progress, check)
    with pytest.raises(ValueError, match="quadros"):
        edit.render(source, source, output, [dict(STROKE, end=4)], progress, check)
    with pytest.raises(RuntimeError, match="cancelado"):
        edit.render(source, source, output, [STROKE], progress, check)
    assert set(tmp_path.iterdir()) == before
    assert output.read_bytes() == b"original"


def test_follow_uses_unedited_centers_and_stops_at_empty_frames(tmp_path):
    width, height = 160, 100
    source = _clip(tmp_path / "source.mp4")

    def moving(name, gap):
        path = tmp_path / name
        data = bytearray(width * height * 4)
        for i in range(4):
            if i == gap:
                continue
            for y in range(30, 70):
                start = (i * height + y) * width + 20 + i * 20
                data[start:start+40] = b"\xff" * 40
        subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-s", "160x100", "-r", "30000/1001",
                        "-pix_fmt", "gray", "-i", "-", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
                        str(path)], input=data, check=True)
        return path

    stroke = dict(mode="remove", start=0, end=3, follow=True, points=[[.25, .5]], radius=.05)
    out = tmp_path / "out.mp4"
    with pytest.raises(ValueError, match="vazia"):
        edit.render(source, moving("gap.mp4", 1), out, [stroke], lambda *a, **kw: None, lambda: None)
    assert not out.exists()
    edit.render(source, moving("moving.mp4", None), out, [stroke], lambda *a, **kw: None, lambda: None)
    pixels = _pixels(out)
    for i in range(4):
        center = (i * height + 50) * width + 40 + 20 * i
        assert pixels[center] < 128 and pixels[center - 10] >= 128 and pixels[center + 10] >= 128
    with pytest.raises(ValueError):
        edit.validate([dict(stroke, follow="false")])
