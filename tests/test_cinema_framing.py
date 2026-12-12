"""A portrait Cinema project changes only the selected shot's framing."""
import subprocess

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw

import cf_api
import cf_asset_graph
import cf_cinema
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_crop_round_trips_through_api_and_renders_portrait(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    base = tmp_path / "studio"
    image_path = tmp_path / "bands.png"
    image = Image.new("RGB", (320, 320), "red")
    draw = ImageDraw.Draw(image)
    draw.rectangle((160, 0, 239, 319), fill="green")
    draw.rectangle((240, 0, 319, 319), fill="blue")
    image.save(image_path)
    version = cf_asset_graph.publish(base, image_path, [tmp_path], kind="image")["version"]
    source = version["version_id"]
    app = cf_api.build_app(base, base / "outputs", lambda t: t == "test", "secret")
    timeline = {"schema": "Timeline.v1", "fps": 24, "size": [180, 320], "video": [
        {"id": "image", "src": source, "dur": .5}, {"id": "black", "src": {"color": "black"}, "dur": .5},
    ]}
    out = tmp_path / "frames"
    before = cf_cinema.render(timeline, base, out)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                           headers={"Authorization": "Bearer test"}) as client:
        invalid_size = await client.post("/clonfield/api/cinema/projects", json={"timeline": {**timeline, "size": [180, None]}})
        assert invalid_size.status_code == 400
        project = (await client.post("/clonfield/api/cinema/projects", json={"title": "Vertical", "timeline": timeline})).raise_for_status().json()
        assert project["frame_size"] == [180, 320]
        url = f"/clonfield/api/cinema/projects/{project['id']}/shots/image"
        for crop in ([.8, 0, .5, 1], [0, 0, .001, 1], [0, 0, True, 1]):
            assert (await client.post(url, json={"crop": crop})).status_code == 400
        rect = [.75, .1, .25, .8]
        updated = (await client.post(url, json={"crop": rect, "expected_revision": project["revision"]})).raise_for_status().json()
        assert updated["revision"] == project["revision"] + 1
        assert updated["shots"][0]["crop"] == rect
        assert updated["shots"][0]["src"] == source
        assert (await client.post(url, json={"crop": None, "expected_revision": project["revision"]})).status_code == 409
        restored = (await client.post(url, json={"crop": None, "expected_revision": updated["revision"]})).raise_for_status().json()
        assert "crop" not in restored["shots"][0]

    record = cf_cinema.render(cf_cinema.compose(updated, updated["cut"]), base, out)
    assert record["segments"][0]["key"] != before["segments"][0]["key"]
    assert record["segments"][1]["key"] == before["segments"][1]["key"]
    assert "video:black" in record["reused"]
    frame_path = tmp_path / "portrait.png"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(out / record["film"]["file"]), "-frames:v", "1",
                    "-threads", "1", str(frame_path)], check=True)
    with Image.open(frame_path) as frame:
        assert frame.size == (180, 320)
        for point in ((15, 15), (90, 160), (165, 305)):
            r, g, b = frame.getpixel(point)
            assert max(r, g) < 24 and b > 230
