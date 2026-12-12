"""Real FFmpeg chroma composition and input validation."""
import asyncio
import json
import subprocess

import pytest
from PIL import Image
from httpx import ASGITransport, AsyncClient

import cf_api
import cf_apps
import cf_chroma


@pytest.fixture
def green_screen(tmp_path):
    source = tmp_path / "source.mp4"
    background = tmp_path / "background.png"
    Image.new("RGB", (240, 80), (0, 0, 255)).save(background)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x00ff00:s=160x120:r=15:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-vf", "drawbox=x=50:y=30:w=60:h=60:color=red:t=fill",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source)], check=True)
    return source, background


def test_chroma_real_video_and_audio(tmp_path, green_screen):
    source, background = green_screen
    result = cf_chroma.render(source, background, tmp_path)
    info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,avg_frame_rate", "-of", "json", str(result)]))
    assert abs(float(info["format"]["duration"]) - 2) < 0.15
    assert {stream["codec_type"] for stream in info["streams"]} == {"video", "audio"}
    assert next(s for s in info["streams"] if s["codec_type"] == "video")["avg_frame_rate"] == "15/1"
    frame = tmp_path / "frame.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(result), "-frames:v", "1", str(frame)], check=True)
    image = Image.open(frame).convert("RGB")
    blue, red = image.getpixel((10, 10)), image.getpixel((80, 60))
    assert blue[2] > 180 and blue[0] < 70 and blue[1] < 70
    assert red[0] > 180 and red[1] < 70 and red[2] < 70


def test_chroma_validation_and_registry(tmp_path):
    assert cf_apps.registry()["chroma"].lane == "cpu"
    with pytest.raises(ValueError, match="Similaridade"):
        cf_chroma.render("bad", "bad", tmp_path, similarity=0)
    with pytest.raises(ValueError, match="imagem de fundo"):
        cf_chroma.render("bad", "bad", tmp_path)
    background = tmp_path / "bg.png"
    Image.new("RGB", (10, 10)).save(background)
    with pytest.raises(ValueError, match="vídeo de entrada"):
        cf_chroma.render("bad", background, tmp_path)


def test_key_color_matches_nonstandard_green(tmp_path):
    source = tmp_path / "green.mp4"
    background = tmp_path / "blue.png"
    Image.new("RGB", (64, 64), (0, 0, 255)).save(background)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=0x00b140:s=64x64:r=10:d=1", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(source)], check=True)
    default = cf_chroma.render(source, background, tmp_path, similarity=0.04, blend=0, despill=False)
    selected = cf_chroma.render(source, background, tmp_path, similarity=0.04, blend=0, despill=False, key_color="#00b140")

    def pixel(path, name):
        frame = tmp_path / name
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-frames:v", "1", str(frame)], check=True)
        return Image.open(frame).convert("RGB").getpixel((32, 32))

    unmatched, matched = pixel(default, "default.png"), pixel(selected, "selected.png")
    assert unmatched[1] > 100 and unmatched[2] < 120
    assert matched[2] > 180 and matched[1] < 70
    with pytest.raises(ValueError, match="Cor do fundo"):
        cf_chroma.render(source, background, tmp_path, key_color="green")


def test_matte_preview_is_optional_and_shows_foreground(tmp_path, green_screen):
    source, background = green_screen
    plain = cf_chroma.render(source, background, tmp_path, despill=False)
    video, matte = cf_chroma.render(source, background, tmp_path, despill=False, matte_preview=True)
    assert plain.is_file() and video.is_file() and matte.is_file()
    mask = Image.open(matte).convert("L")
    assert mask.getpixel((10, 10)) < 20
    assert mask.getpixel((80, 60)) > 235
    # Both runs use the same compositing path and should have identical video pixels.
    for path, name in ((plain, "plain.png"), (video, "preview.png")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-frames:v", "1", str(tmp_path / name)], check=True)
    assert Image.open(tmp_path / "plain.png").tobytes() == Image.open(tmp_path / "preview.png").tobytes()


@pytest.mark.parametrize("audio_seconds", [1, 4])
def test_video_duration_is_independent_of_audio(tmp_path, audio_seconds):
    source = tmp_path / "unequal.mp4"
    background = tmp_path / "background.png"
    Image.new("RGB", (64, 64), (0, 0, 255)).save(background)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=green:s=64x64:r=10:d=2",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={audio_seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)], check=True)
    for preserve in (True, False):
        output = cf_chroma.render(source, background, tmp_path, despill=False, preserve_audio=preserve)
        metadata = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                              "stream=codec_type,duration:format=duration", "-of", "json", str(output)]))
        video = next(s for s in metadata["streams"] if s["codec_type"] == "video")
        assert abs(float(video["duration"]) - 2) < 0.15
        assert abs(float(metadata["format"]["duration"]) - 2) < 0.15
        assert any(s["codec_type"] == "audio" for s in metadata["streams"]) is preserve


def test_audio_start_offset_is_preserved(tmp_path):
    source = tmp_path / "offset.mp4"
    background = tmp_path / "background.png"
    Image.new("RGB", (64, 64), (0, 0, 255)).save(background)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=green:s=64x64:r=10:d=2",
                    "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)], check=True)
    timing = {}
    output = cf_chroma.render(source, background, tmp_path, despill=False, timing=timing)
    assert abs(timing['source_picture_start']) < .05
    assert abs(timing['picture_duration'] - 2) < .05
    def audio_start(path):
        data = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                                    "stream=start_time", "-of", "json", str(path)]))
        return float(data["streams"][0]["start_time"])
    assert abs(audio_start(output) - audio_start(source)) < 0.05


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_approve_chroma_and_export_the_take_with_sound(tmp_path, green_screen, asgi_loop_tick, monkeypatch):
    import cf_factory

    # This integration test uses isolated application storage and never starts the Factory.
    monkeypatch.setattr(cf_factory, "configure", lambda _base: None)
    source, background = green_screen
    base = tmp_path / "studio"
    app = cf_api.build_app(base, base / "outputs", lambda token: token == "test", "test")
    prefix = "/clonfield/api"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                           headers={"Authorization": "Bearer test"}) as client:
        async def post(route, payload=None):
            return (await client.post(prefix + route, json=payload)).raise_for_status().json()

        async def get(route):
            return (await client.get(prefix + route)).raise_for_status().json()

        async def finished(job_id):
            for _ in range(300):
                snapshot = await get(f"/jobs/{job_id}")
                if snapshot["status"] not in ("fila", "executando"):
                    assert snapshot["status"] == "concluído", snapshot
                    return snapshot
                await asyncio.sleep(0.05)
            pytest.fail(f"Job {job_id} ainda ativo")

        sent = await client.post(prefix + "/upload", files=[("files", (source.name, source.read_bytes(), "video/mp4")),
                                                             ("files", (background.name, background.read_bytes(), "image/png"))])
        plate, backdrop = sent.raise_for_status().json()
        backdrop_asset = await post("/assets", {"from": {"upload": backdrop["id"]}})
        backdrop_id = backdrop_asset["asset"]["asset_id"]
        boxes = [{"x": 0.1, "y": 0, "w": 0.2, "h": 0.2, "active_from": .2, "active_until": 1.2,
                  "keyframes": [{"time": 0.75, "x": 0.2, "y": 0, "w": 0.2, "h": 0.2}]}]
        motion = {"background_start_x": .1, "background_end_x": .9, "background_end_zoom": 1.4,
                  "background_keyframes": [{"time": .6, "x": .7, "y": .25, "zoom": 1.2}]}
        job = await post("/jobs", {"app": "chroma", "params": {"video": [plate["id"]], "background": [backdrop_id],
                                                               "matte_preview": True, "matte_video": True, "exclusion_boxes": boxes,
                                                               **motion}})
        done = await finished(job["id"])
        updated_image = tmp_path / "new-background.png"
        Image.new("RGB", (240, 80), "orange").save(updated_image)
        updated_upload = (await client.post(prefix + "/upload", files={"files": (
            updated_image.name, updated_image.read_bytes(), "image/png")})).raise_for_status().json()[0]
        updated = await post(f"/assets/{backdrop_id}/versions", {"from": {"upload": updated_upload["id"]}})
        assert updated["version"]["version_id"] != backdrop_asset["version"]["version_id"]
        settings = await get(f"/jobs/{job['id']}/chroma-settings")
        assert settings["job"]["id"] == job["id"]
        assert settings["values"]["video"][0]["id"] == plate["id"]
        assert settings["values"]["background"][0]["id"] == backdrop_asset["version"]["version_id"]
        assert settings["values"]["exclusion_boxes"] == boxes
        assert {key: settings["values"][key] for key in motion} == motion
        assert settings["values"]["preserve_audio"] is True
        assert settings["values"]["matte_video"] is True
        assert done["source_video_id"] == plate["id"]
        assert [result["kind"] for result in done["results"]] == ["video", "image", "video"]
        assert done["results"][-1]["name"].startswith("chroma-mascara-video-")
        url = (await get(f"/uploads/{plate['id']}"))["url"]
        assert (await client.get(url)).raise_for_status().content == source.read_bytes()
        approval = f"/jobs/{job['id']}/publish-chroma"
        approved = await post(approval)
        assert (await post(approval))["deduplicated"] is True
        assert len(await get("/assets")) == 2
        asset_id = approved["asset"]["asset_id"]
        original, composite = (await get(f"/assets/{asset_id}"))["versions"]
        assert approved["version"]["version_id"] == composite["version_id"]
        parents = {p["role"]: p["version_id"] for p in composite["parents"]}
        assert parents["source"] == original["version_id"]
        assert parents["background"] == backdrop_asset["version"]["version_id"]
        assert composite["recipe"]["params"]["background"] == [parents["background"]]
        assert {key: composite["recipe"]["params"][key] for key in motion} == motion

        project = await post("/cinema/projects", {"title": "Cena composta"})
        route = f"/cinema/projects/{project['id']}"
        shot, = (await post(route + "/shots", {"asset": asset_id}))["shots"]
        assert shot["src"] == composite["version_id"]
        await post(route + f"/shots/{shot['id']}", {"source_audio": True})
        assert (await get(route))["shots"][0]["source_audio"] is True
        rendered = await finished((await post(route + "/export", {}))["id"])

        # A recipe made from ordinary uploads stays usable once the job and uploads are gone.
        matte_source = tmp_path / "external.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=white:s=160x120:r=15:d=2", "-vf",
                        "drawbox=x=0:y=0:w=30:h=30:color=black:t=fill",
                        "-c:v", "libx264", str(matte_source)], check=True)
        matte_upload = (await client.post(prefix + "/upload", files={"files": (
            matte_source.name, matte_source.read_bytes(), "video/mp4")})).raise_for_status().json()[0]
        background_video = tmp_path / "moving-background.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=orange:s=160x120:r=15:d=3", "-c:v", "libx264", str(background_video)], check=True)
        background_upload = (await client.post(prefix + "/upload", files={"files": (
            background_video.name, background_video.read_bytes(), "video/mp4")})).raise_for_status().json()[0]
        second_job = await post("/jobs", {"app": "chroma", "params": {
            "video": [original["version_id"]], "background": [background_upload["id"]],
            "background_in": 0.5, "external_matte": [matte_upload["id"]],
            **motion,
        }})
        await finished(second_job["id"])
        second = await post(f"/jobs/{second_job['id']}/publish-chroma")
        version_id = second["version"]["version_id"]
        video_inputs = {parent["role"]: parent["version_id"] for parent in second["version"]["parents"]}
        (base / "uploads" / background_upload["id"] / background_upload["name"]).unlink()
        (base / "uploads" / matte_upload["id"] / matte_upload["name"]).unlink()
        (base / "outputs" / "jobs" / f"{second_job['id']}.json").unlink()
        (base / "uploads" / updated_upload["id"] / updated_upload["name"]).unlink()
        reopened_app = cf_api.build_app(base, base / "outputs", lambda token: token == "test", "test")
        async with AsyncClient(transport=ASGITransport(app=reopened_app), base_url="http://testserver",
                               headers={"Authorization": "Bearer test"}) as reopened:
            assert (await reopened.get(prefix + f"/jobs/{second_job['id']}/chroma-settings")).status_code == 404
            recipe = (await reopened.get(prefix + f"/assets/versions/{version_id}/chroma-settings")).raise_for_status().json()["values"]
            assert {key: recipe[key] for key in motion} == motion
            assert recipe["video"][0]["id"] == original["version_id"]
            assert recipe["background"][0]["id"] == video_inputs["background"]
            assert recipe["background"][0]["kind"] == "video"
            assert recipe["background_in"] == 0.5
            assert recipe["external_matte"][0]["id"] == video_inputs["matte"]
            assert (await reopened.get(recipe["external_matte"][0]["url"])).raise_for_status().content == matte_source.read_bytes()
            assert (await reopened.get(recipe["background"][0]["url"])).raise_for_status().content == background_video.read_bytes()
    stem, = [r for r in rendered["results"] if r["name"].endswith("-efeitos.wav")]
    level = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(base / "outputs" / stem["path"]),
                            "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, check=True).stderr
    peak = next(line.split("max_volume: ")[1] for line in level.splitlines() if "max_volume:" in line)
    assert float(peak.split()[0]) > -30


@pytest.mark.parametrize('key,background_color', [('#0000ff', 'blue'), ('#ff0000', 'red')])
def test_despill_preserves_unrelated_green_foreground(tmp_path, key, background_color):
    source, backdrop = tmp_path / 'plate.mp4', tmp_path / 'backdrop.png'
    Image.new('RGB', (64, 64), (240, 240, 240)).save(backdrop)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color={background_color}:s=64x64:r=10:d=1',
                    '-vf', 'drawbox=x=16:y=16:w=32:h=32:color=0x00cc00:t=fill', '-c:v', 'libx264',
                    '-pix_fmt', 'yuv420p', str(source)], check=True)
    output = cf_chroma.render(source, backdrop, tmp_path, key_color=key, despill=True, similarity=.05, blend=0)
    frame = tmp_path / 'frame.png'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(output), '-frames:v', '1', str(frame)], check=True)
    foreground = Image.open(frame).convert('RGB').getpixel((32, 32))
    assert foreground[1] > 140 and foreground[1] > foreground[0] * 2


def test_rotated_video_uses_display_dimensions(tmp_path):
    raw, source, backdrop = tmp_path / 'raw.mp4', tmp_path / 'rotated.mp4', tmp_path / 'background.png'
    Image.new('RGB', (64, 64), 'white').save(backdrop)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=green:s=160x96:r=10:d=1',
                    '-c:v', 'libx264', str(raw)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-display_rotation', '90', '-i', str(raw), '-c', 'copy', str(source)], check=True)
    output = cf_chroma.render(source, backdrop, tmp_path, despill=False)
    frame = tmp_path / 'rotated.png'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(output), '-frames:v', '1', str(frame)], check=True)
    assert Image.open(frame).size == (96, 160)


def test_variable_rate_keeps_source_frame_timestamps(tmp_path):
    source, backdrop = tmp_path / 'vfr.mp4', tmp_path / 'background.png'
    Image.new('RGB', (64, 64), 'white').save(backdrop)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=green:s=64x64:r=10:d=2',
                    '-vf', "select='not(eq(mod(n,3),1))'", '-fps_mode', 'vfr', '-c:v', 'libx264', str(source)], check=True)
    output = cf_chroma.render(source, backdrop, tmp_path, despill=False)
    def timestamps(path):
        out = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                       'frame=best_effort_timestamp_time', '-of', 'json', str(path)])
        return [float(frame['best_effort_timestamp_time']) for frame in json.loads(out)['frames']]
    before, after = timestamps(source), timestamps(output)
    assert len(after) == len(before)
    assert max(abs(a-b) for a, b in zip(after, before)) < .005


def test_exclusion_boxes_cut_matte_and_composite_together(tmp_path, green_screen):
    source, background = green_screen
    video, matte = cf_chroma.render(source, background, tmp_path, despill=False, matte_preview=True,
                                   exclusion_boxes=[{'x': .30, 'y': .35, 'w': .12, 'h': .25}])
    mask = Image.open(matte).convert('L')
    assert mask.getpixel((55, 55)) == 0
    assert mask.getpixel((90, 55)) > 235
    frame = tmp_path / 'excluded.png'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(video), '-frames:v', '1', str(frame)], check=True)
    image = Image.open(frame).convert('RGB')
    assert image.getpixel((55, 55))[2] > 180
    assert image.getpixel((90, 55))[0] > 180


@pytest.mark.parametrize('boxes', [
    [{'x': float('nan'), 'y': 0, 'w': .2, 'h': .2}],
    [{'x': .9, 'y': 0, 'w': .2, 'h': .2}],
    [{'x': 0, 'y': 0, 'w': 0, 'h': .2}],
    [{'x': True, 'y': 0, 'w': .2, 'h': .2}],
    [{}], 'bad', [{}] * 17,
])
def test_exclusion_boxes_reject_invalid_values(tmp_path, green_screen, boxes):
    source, background = green_screen
    with pytest.raises(ValueError, match='caixa|Caixa'):
        cf_chroma.render(source, background, tmp_path, despill=False, exclusion_boxes=boxes)


def test_animated_exclusion_interpolates_on_vfr_timestamps(tmp_path):
    source, background = tmp_path / 'moving.mp4', tmp_path / 'blue.png'
    Image.new('RGB', (160, 120), 'blue').save(background)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=160x120:r=10:d=2',
                    '-vf', "select='not(eq(mod(n,3),1))'", '-fps_mode', 'vfr', '-c:v', 'libx264', str(source)], check=True)
    box = {'x': .1, 'y': .2, 'w': .2, 'h': .4,
           'keyframes': [{'time': 1, 'x': .7, 'y': .2, 'w': .2, 'h': .4}]}
    result, matte = cf_chroma.render(source, background, tmp_path, despill=False, matte_preview=True, exclusion_boxes=[box])
    assert Image.open(matte).convert('L').getpixel((32, 48)) == 0
    assert Image.open(matte).convert('L').getpixel((128, 48)) > 235
    def frame(n):
        path = tmp_path / f'frame-{n}.png'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(result), '-vf', f'select=eq(n\\,{n})',
                        '-fps_mode', 'vfr', '-frames:v', '1', str(path)], check=True)
        return Image.open(path).convert('RGB')
    # Frame 0 is at 0s, frame 3 at .5s, frame 7 at 1.1s; last keyframe stays fixed.
    for n, removed, kept in [(0, 32, 128), (3, 80, 32), (7, 128, 32)]:
        image = frame(n)
        assert image.getpixel((removed, 48))[2] > 180
        assert image.getpixel((kept, 48))[0] > 180


@pytest.mark.parametrize('external', [False, True])
def test_exclusion_interval_uses_vfr_picture_boundaries(tmp_path, external):
    source, background = tmp_path / 'source.mp4', tmp_path / 'blue.png'
    Image.new('RGB', (160, 120), 'blue').save(background)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=160x120:r=10:d=2',
                    '-vf', "select='not(eq(mod(n,3),1))'", '-fps_mode', 'passthrough',
                    '-c:v', 'libx264', '-threads', '2', str(source)], check=True)
    mask = tmp_path / 'white.mp4' if external else None
    if mask:
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(source), '-vf', 'lutyuv=y=235:u=128:v=128',
                        '-fps_mode', 'passthrough', '-c:v', 'libx264', '-threads', '2', str(mask)], check=True)
    box = {'x': .1, 'y': .2, 'w': .2, 'h': .4, 'active_from': .5, 'active_until': 1.1,
           'keyframes': [{'time': 1, 'x': .7, 'y': .2, 'w': .2, 'h': .4}]}
    composite, preview, matte = cf_chroma.render(source, background, tmp_path, despill=False,
                                                matte_preview=True, matte_video=True, exclusion_boxes=[box],
                                                external_matte=mask)
    assert Image.open(preview).convert('L').getpixel((32, 48)) > 235
    assert cf_chroma._frame_timing(source)[2] == cf_chroma._frame_timing(composite)[2]
    assert cf_chroma._frame_timing(source)[2] == cf_chroma._frame_timing(matte)[2]

    def pixel(path, frame, x):
        return subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-vf',
                                       f'select=eq(n\\,{frame}),format=rgb24,crop=1:1:{x}:48',
                                       '-frames:v', '1', '-threads', '1', '-f', 'rawvideo', '-'])

    # Relative picture times are 0.3, 0.5, 0.9, and 1.1 seconds at these indexes.
    for frame, x, removed in ((2, 65, False), (3, 80, True), (6, 118, True), (7, 128, False)):
        colors = pixel(composite, frame, x)
        assert colors[2 if removed else 0] > 180
        assert colors[0 if removed else 2] < 70
        mask_pixel = pixel(matte, frame, x)[0]
        assert mask_pixel < 15 if removed else mask_pixel > 235


@pytest.mark.parametrize('interval', [
    {'active_from': -1}, {'active_from': True}, {'active_until': float('inf')},
    {'active_from': 2}, {'active_until': 2.1}, {'active_from': 1, 'active_until': 1},
    {'active_from': 1.2, 'active_until': 1}, {'active_until': '1.0'},
])
def test_invalid_exclusion_interval(interval):
    box = {'x': .1, 'y': .2, 'w': .2, 'h': .4, **interval}
    with pytest.raises(ValueError, match='Intervalo inválido'):
        cf_chroma._exclusion_filters([box], 160, 120, 2)


def test_null_interval_keeps_the_original_full_shot_filter():
    box = {'x': .1, 'y': .2, 'w': .2, 'h': .4}
    full = cf_chroma._exclusion_filters([box], 160, 120, 2)
    assert cf_chroma._exclusion_filters([dict(box, active_from=None, active_until=None)], 160, 120, 2) == full


@pytest.mark.parametrize('keyframes', [
    [{'time': 0, 'x': .2, 'y': 0, 'w': .2, 'h': .2}],
    [{'time': float('nan'), 'x': .2, 'y': 0, 'w': .2, 'h': .2}],
    [{'time': 3, 'x': .2, 'y': 0, 'w': .2, 'h': .2}],
    [{'time': .5, 'x': .9, 'y': 0, 'w': .2, 'h': .2}],
    [{'time': .5, 'x': .2, 'y': 0, 'w': .2, 'h': .2}] * 2,
    'invalid', [{}] * 17,
])
def test_animated_exclusion_rejects_bad_keyframes(tmp_path, green_screen, keyframes):
    source, background = green_screen
    with pytest.raises(ValueError, match='[Kk]eyframe'):
        cf_chroma.render(source, background, tmp_path, despill=False,
                         exclusion_boxes=[{'x': .1, 'y': .1, 'w': .2, 'h': .2, 'keyframes': keyframes}])


def test_large_keyframe_graph_uses_temporary_script_files(tmp_path, green_screen, monkeypatch):
    source, background = green_screen
    frames = [dict(time=(i + 1) * .123456789012, x=.112345678912 + i * .010938679123,
                   y=.212345678912 + i * .003791312312, w=.221234567891 + i * .001194121314,
                   h=.111234567891 + i * .001589331234) for i in range(16)]
    boxes = [dict(x=.137519327199, y=.234829372999, w=.212894233887, h=.112438791199,
                  keyframes=frames) for _ in range(16)]
    scripts = []
    def simulated_run(args, control):
        option = '-filter_complex_script' if '-filter_complex_script' in args else '-filter_script:v'
        path = args[args.index(option) + 1]
        assert path.is_file() and path.stat().st_size > 131072
        assert max(len(str(arg).encode()) for arg in args) < 4096
        scripts.append(path)
        args[-1].write_bytes(b'output')
    monkeypatch.setattr(cf_chroma.cf_cinema, '_run', simulated_run)
    video, matte = cf_chroma.render(source, background, tmp_path, despill=False,
                                    matte_preview=True, exclusion_boxes=boxes)
    assert video.exists() and matte.exists() and len(scripts) == 2
    assert all(not path.exists() for path in scripts)


def test_filter_scripts_cleaned_after_render_failure(tmp_path, green_screen, monkeypatch):
    source, background = green_screen
    scripts = []
    def failing_run(args, control):
        path = args[args.index('-filter_complex_script') + 1]
        assert path.exists()
        scripts.append(path)
        raise RuntimeError('simulated failure')
    monkeypatch.setattr(cf_chroma.cf_cinema, '_run', failing_run)
    with pytest.raises(RuntimeError, match='simulated failure'):
        cf_chroma.render(source, background, tmp_path, despill=False, exclusion_boxes=[])
    assert scripts and not scripts[0].exists()


def test_audio_before_video_is_trimmed_and_keeps_full_picture_duration(tmp_path):
    import array
    import math
    source, background = tmp_path / 'audio-first.mp4', tmp_path / 'background.png'
    Image.new('RGB', (64, 64), 'blue').save(background)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=3',
                    '-itsoffset', '1', '-f', 'lavfi', '-i', 'color=green:s=64x64:r=10:d=2',
                    '-filter:a', "volume=enable='lt(t,1)':volume=0", '-map', '1:v', '-map', '0:a',
                    '-c:v', 'libx264', '-fps_mode', 'passthrough', '-c:a', 'aac', '-t', '3', str(source)], check=True)
    timing = {}
    output = cf_chroma.render(source, background, tmp_path, despill=False, timing=timing)
    assert abs(timing['source_picture_start'] - 1) < .05
    assert abs(timing['picture_duration'] - 2) < .05
    metadata = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                                                    'stream=codec_type,duration', '-of', 'json', str(output)]))
    audio = next(s for s in metadata['streams'] if s['codec_type'] == 'audio')
    assert abs(float(audio['duration']) - 2) < .1
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(output), '-t', '0.3', '-map', '0:a:0',
                                   '-ac', '1', '-f', 'f32le', '-'])
    values = array.array('f', raw)
    assert math.sqrt(sum(v*v for v in values) / len(values)) > .02


def test_identical_media_can_record_distinct_chroma_recipes(tmp_path, green_screen):
    import cf_asset_graph

    plate, _ = green_screen
    base = tmp_path / "studio"
    roots = [tmp_path]
    original = cf_asset_graph.publish(base, plate, roots, kind="video")["version"]

    def approve(job, similarity):
        return cf_asset_graph.publish_chroma_take(
            base, None, original["version_id"], plate, roots,
            {"kind": "job", "job_id": job, "app": "chroma"}, {"params": {"similarity": similarity}}, {},
        )

    first = approve("job_one", 0.1)
    second = approve("job_two", 0.2)
    assert first["version"]["sha256"] == second["version"]["sha256"]
    assert first["version"]["version_id"] != second["version"]["version_id"]
    assert approve("job_two", 0.2)["deduplicated"]
    assert second["version"]["recipe"]["params"]["similarity"] == 0.2
