"""Check pan/zoom on the picture clock while keeping foreground and sound intact."""
import subprocess

from PIL import Image
import pytest

import cf_chroma


def _ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-y", *map(str, args)])


def _rgb(path):
    data = _ffmpeg("-i", path, "-map", "0:v:0", "-pix_fmt", "rgb24", "-fps_mode", "passthrough",
                   "-threads", 1, "-f", "rawvideo", "-")
    size = 160 * 120 * 3
    return [Image.frombytes("RGB", (160, 120), data[i:i + size]) for i in range(0, len(data), size)]


@pytest.mark.parametrize("animated_media", [False, True])
def test_pan_and_zoom_follow_exact_picture_pts(tmp_path, animated_media):
    source = tmp_path / "source.mp4"
    still = tmp_path / "gradient.png"
    pixels = [20 + round(150 * x / 159 + 55 * y / 119) for y in range(120) for x in range(160)]
    Image.frombytes("L", (160, 120), bytes(pixels)).convert("RGB").save(still)
    _ffmpeg("-f", "lavfi", "-i", "color=lime:s=160x120:r=10:d=2", "-f", "lavfi", "-i", "sine=f=440:d=2:r=48000",
            "-vf", "drawbox=x=8:y=8:w=18:h=20:color=red:t=fill,select='not(eq(mod(n,3),1))'",
            "-fps_mode", "passthrough", "-c:v", "libx264", "-threads", "2", "-c:a", "aac", source)
    background = still
    if animated_media:
        background = tmp_path / "gradient.mp4"
        _ffmpeg("-loop", "1", "-framerate", "3", "-i", still, "-t", 3, "-c:v", "libx264", "-threads", 2, background)
    original = cf_chroma.render(source, background, tmp_path, despill=False)
    motion = dict(start_x=0, start_y=0, start_zoom=1.25, end_x=1, end_y=1, end_zoom=2)
    moved = cf_chroma.render(source, background, tmp_path, despill=False, background_motion=motion)
    source_pts = cf_chroma._frame_timing(source)[2]
    assert cf_chroma._frame_timing(moved)[2] == source_pts
    assert cf_chroma._frame_timing(original)[2] == source_pts
    original_frames, moved_frames = _rgb(original), _rgb(moved)
    assert len(moved_frames) == len(original_frames) == len(source_pts)
    for i in (0, len(source_pts) // 2, len(source_pts) - 1):
        frame = moved_frames[i]
        t = float(source_pts[i] / source_pts[-1])
        inverse = 1 / (1.25 + .75 * t)
        for x, y in ((80, 48), (158, 118), (2, 2)):
            sx = x * inverse + 159 * (1 - inverse) * t
            sy = y * inverse + 119 * (1 - inverse) * t
            expected = 20 + 150 * sx / 159 + 55 * sy / 119
            assert frame.getpixel((x, y))[0] == pytest.approx(expected, abs=9)
        assert frame.getpixel((16, 16))[0] > 210
    for i in range(1, len(moved_frames)):
        assert moved_frames[i].getpixel((80, 48))[0] >= moved_frames[i - 1].getpixel((80, 48))[0] - 2
    # Both renders keep the source sound on the same path.
    args = ("-map", "0:a:0", "-f", "s16le", "-")
    assert _ffmpeg("-i", original, *args) == _ffmpeg("-i", moved, *args)


@pytest.mark.parametrize("motion", [
    {"start_zoom": .9}, {"end_zoom": 2.01}, {"start_x": "0.5"},
    {"end_y": True}, {"end_x": float("nan")}, {"curve": "linear"}, [],
])
def test_invalid_background_motion_is_rejected_before_probing(motion, tmp_path):
    with pytest.raises(ValueError, match="cenário"):
        cf_chroma.render("not-video", "not-background", tmp_path, background_motion=motion)


def test_intermediate_keys_hold_and_return_on_vfr_clock(tmp_path):
    source = tmp_path / "source.mp4"
    still = tmp_path / "gradient.png"
    ramp = bytes(round(140 * x / 159 + 25) for x in range(160))
    Image.frombytes("L", (160, 120), ramp * 120).convert("RGB").save(still)
    _ffmpeg("-f", "lavfi", "-i", "color=lime:s=160x120:r=10:d=2",
            "-vf", "select='not(eq(mod(n,3),1))'", "-fps_mode", "passthrough",
            "-c:v", "libx264", "-threads", "2", source)
    pose = dict(x=1, y=.5, zoom=2)
    keys = [dict(pose, time=.5), dict(pose, time=1.1)]
    output = cf_chroma.render(source, still, tmp_path, despill=False, background_motion={"keyframes": keys})
    times = cf_chroma._frame_timing(source)[2]
    assert cf_chroma._frame_timing(output)[2] == times
    frames = _rgb(output)
    for at, frame in zip(times, frames, strict=True):
        t, end = float(at), float(times[-1])
        progress = min(t / .5, 1., (end - t) / (end - 1.1))
        inverse = 1 / (1 + progress)
        effective = .5 + .5 * progress
        expected_x = 32 * inverse + 159 * (1 - inverse) * effective
        assert frame.getpixel((32, 60))[0] == pytest.approx(25 + 140 * expected_x / 159, abs=7)
    assert frames[0].getpixel((32, 60))[0] == pytest.approx(frames[-1].getpixel((32, 60))[0], abs=3)
    assert frames[3].getpixel((32, 60))[0] > frames[0].getpixel((32, 60))[0] + 40
    with pytest.raises(ValueError, match="antes do último quadro"):
        cf_chroma.render(source, still, tmp_path, background_motion={"keyframes": [dict(pose, time=float(times[-1]))]})


@pytest.mark.parametrize("keys", [
    [{"time": 0, "x": 0, "y": 0, "zoom": 1}],
    [{"time": .5, "x": 0, "y": 0, "zoom": True}],
    [{"time": .5, "x": 0, "y": 0, "zoom": 2}] * 13,
    [{"time": .5, "x": 0, "y": 0, "zoom": 2}, {"time": .5000001, "x": 1, "y": 0, "zoom": 2}],
    [{"time": .5, "x": 0, "y": 0, "zoom": 1, "extra": 1}],
])
def test_invalid_intermediate_keyframes_are_rejected(keys, tmp_path):
    with pytest.raises(ValueError, match="cenário"):
        cf_chroma.render("not-video", "not-background", tmp_path, background_motion={"keyframes": keys})
