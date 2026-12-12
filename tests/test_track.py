"""CPU box tracking uses actual video timestamps and stops at occlusion."""
import subprocess

import numpy as np
import pytest
from PIL import Image

import cf_cinema
import cf_chroma
import cf_track


def make_clip(tmp_path, occluded, replacement=None):
    images = tmp_path / ('hidden' if occluded else 'visible')
    images.mkdir()
    pattern = np.random.default_rng(234).integers(20, 235, size=(24, 24), dtype=np.uint8)
    for n in range(18):
        value = 190 if replacement == 'cut' and n >= 10 else 32
        frame = np.full((120, 160), value, dtype=np.uint8)
        if not occluded or n < 10:
            x = 20 + n * 3
            frame[40:64, x:x+24] = pattern
        elif replacement:
            # The same template is present after the loss, so score alone would accept it.
            x = 50 if replacement == 'cut' else 69
            frame[40:64, x:x+24] = pattern
        Image.fromarray(frame).save(images / f'{n:03}.png')
    output = tmp_path / ('hidden.mp4' if occluded else 'visible.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-framerate', '12', '-i', str(images / '%03d.png'),
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(output)], check=True)
    return output


def test_tracks_real_moving_pattern_and_returns_chroma_keyframes(tmp_path):
    video = make_clip(tmp_path, False)
    box = dict(x=20/160, y=40/120, w=24/160, h=24/120)
    result = cf_track.track(video, box)
    assert result['warning'] is None
    assert 1 <= len(result['keyframes']) <= 16
    assert result['keyframes'][-1]['x'] > box['x'] + .2
    cf_chroma._exclusion_filters([{**box, 'keyframes': result['keyframes']}], 160, 120, 1.5)


def test_restart_tracks_from_frame_under_cursor_after_a_long_leadin(tmp_path):
    take = make_clip(tmp_path, False)
    long_take = tmp_path / 'long-take.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=160x120:r=12:d=15',
                    '-i', str(take), '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]',
                    '-map', '[v]', '-c:v', 'libx264', '-threads', '2', str(long_take)], check=True)
    start = 15.72  # the picture underneath the cursor is frame 8 of the moving part
    box = dict(x=(20 + 8 * 3)/160, y=40/120, w=24/160, h=24/120)
    result = cf_track.track(long_take, box, start=start, max_keyframes=1)
    assert result['start'] == pytest.approx(15 + 8/12, abs=1e-6)
    assert result['stop'] is None
    assert all(key['time'] > start for key in result['keyframes'])
    assert len(result['keyframes']) == 1
    assert result['tracked_until'] == pytest.approx(15 + 17/12, abs=1e-6)
    assert result['keyframes'][-1]['x'] == pytest.approx((20 + 17 * 3)/160, abs=.006)


def test_restart_uses_picture_clock_when_audio_leads(tmp_path):
    take = make_clip(tmp_path, False)
    offset = tmp_path / 'offset.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-itsoffset', '0.25', '-i', str(take), '-f', 'lavfi',
                    '-i', 'sine=d=2', '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac',
                    str(offset)], check=True)
    box = dict(x=(20 + 8 * 3)/160, y=40/120, w=24/160, h=24/120)
    result = cf_track.track(offset, box, start=.72)
    assert result['start'] == pytest.approx(8/12, abs=1e-6)
    assert result['tracked_until'] == pytest.approx(17/12, abs=1e-6)


def test_restart_preserves_vfr_timestamps(tmp_path):
    take = make_clip(tmp_path, False)
    vfr = tmp_path / 'vfr.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(take), '-vf', 'setpts=PTS+floor(N/4)*0.25/TB',
                    '-fps_mode', 'passthrough', '-c:v', 'libx264', '-threads', '2', str(vfr)], check=True)
    times = cf_track._probe(vfr, None)[2]
    assert len(times) == 18
    assert max(np.diff(times)) > 2 * min(np.diff(times))
    start = (times[7] + times[8]) / 2
    box = dict(x=(20 + 7 * 3)/160, y=40/120, w=24/160, h=24/120)
    result = cf_track.track(vfr, box, start=start)
    assert result['start'] == pytest.approx(times[7], abs=1e-6)
    assert result['tracked_until'] == pytest.approx(times[-1], abs=1e-6)


def test_tracking_stops_when_object_is_occluded(tmp_path):
    video = make_clip(tmp_path, True)
    box = dict(x=20/160, y=40/120, w=24/160, h=24/120)
    result = cf_track.track(video, box)
    assert result['keyframes'] and result['warning'] and 'interrompido' in result['warning']
    assert result['tracked_until'] < 10/12
    assert result['stop']['reason'] == 'ambiguous_target'


@pytest.mark.parametrize(('replacement', 'reason'), [('cut', 'scene_change'), ('decoy', 'motion_jump')])
def test_tracking_stops_before_a_confident_false_match(tmp_path, replacement, reason):
    video = make_clip(tmp_path, True, replacement)
    box = dict(x=20/160, y=40/120, w=24/160, h=24/120)
    result = cf_track.track(video, box)
    assert result['stop'] == {'time': .833333, 'reason': reason}
    assert result['tracked_until'] == .75
    assert all(key['time'] < result['stop']['time'] for key in result['keyframes'])


def test_cancel_and_invalid_box(tmp_path):
    class Control:
        cancelled = True
    with pytest.raises(cf_cinema.Cancelled):
        cf_track.track(tmp_path / 'never-read.mp4', dict(x=0, y=0, w=.2, h=.2), control=Control())
    with pytest.raises(ValueError, match='Caixa'):
        cf_track.validate_box(dict(x=float('nan'), y=0, w=.2, h=.2))


def test_tracking_stops_on_brief_occlusion_between_old_keyframe_samples(tmp_path):
    folder = tmp_path / 'frames'
    folder.mkdir()
    pattern = np.random.default_rng(624).integers(20, 235, size=(24, 24), dtype=np.uint8)
    for n in range(120):
        frame = np.full((120, 160), 32, dtype=np.uint8)
        if n != 10:  # at 60 fps this frame fell between the old 16 analysis samples
            x = 20 + n // 3
            frame[40:64, x:x+24] = pattern
        Image.fromarray(frame).save(folder / f'{n:03}.png')
    video = tmp_path / 'brief-occlusion.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-framerate', '60', '-i', str(folder / '%03d.png'),
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video)], check=True)
    result = cf_track.track(video, dict(x=20/160, y=40/120, w=24/160, h=24/120))
    assert result['warning'] and 'interrompido' in result['warning']
    assert result['tracked_until'] < 10/60


def test_keyframe_reduction_keeps_largest_deviation_and_last_point():
    base = {'w': .2, 'h': .2}
    points = [dict(time=float(n), x=n/100 + (.1 if n == 5 else 0), y=.1, **base) for n in range(21)]
    reduced = cf_track._compress(points, 100, 100)
    assert len(reduced) <= 16
    assert points[5] in reduced and reduced[-1] == points[-1]


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.parametrize(("occluded", "cursor"), [(False, 0), (True, 0), (False, .72)])
async def test_tracking_job_exposes_keyframes_over_http(tmp_path, monkeypatch, asgi_loop_tick, occluded, cursor):
    import asyncio

    from httpx import ASGITransport, AsyncClient

    import cf_api
    import cf_factory

    monkeypatch.setattr(cf_factory, "configure", lambda _base: None)
    video = make_clip(tmp_path, occluded)
    base = tmp_path / "studio"
    app = cf_api.build_app(base, base / "outputs", lambda value: value == "test", "test")
    box = dict(x=(44 if cursor else 20)/160, y=40/120, w=24/160, h=24/120)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                           headers={"Authorization": "Bearer test"}) as client:
        prefix = "/clonfield/api"
        posted = await client.post(prefix + "/upload", files={"files": ("take.mp4", video.read_bytes(), "video/mp4")})
        ident = posted.raise_for_status().json()[0]["id"]
        bad = await client.post(prefix + "/chroma/track", json={"video": ident, "box": {**box, "w": -1}})
        assert bad.status_code == 400
        bad_start = await client.post(prefix + "/chroma/track", json={"video": ident, "box": box, "start": True})
        assert bad_start.status_code == 400
        start = await client.post(prefix + "/chroma/track", json={"video": ident, "box": box, "start": cursor,
                                                                "max_keyframes": 1})
        job = start.raise_for_status().json()
        for _ in range(200):
            job = (await client.get(prefix + "/jobs/" + job["id"])).raise_for_status().json()
            if job["status"] not in ("fila", "executando"):
                break
            await asyncio.sleep(.035)
        assert job["status"] == "concluído", job
        assert job["outcome"] == "json"
        tracking = job["tracking"]
        if occluded:
            assert tracking["stop"] == {"time": .833333, "reason": "ambiguous_target"}
            assert tracking["tracked_until"] == .75
        elif cursor:
            assert tracking["start"] == pytest.approx(8/12, abs=1e-6)
            key, = tracking["keyframes"]
            assert key["time"] > cursor and key["x"] > box["x"] + .15
        else:
            assert tracking["stop"] is None
            assert tracking["keyframes"][-1]["x"] > box["x"] + .2
