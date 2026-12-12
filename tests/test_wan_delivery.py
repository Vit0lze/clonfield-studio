"""A simulated worker writes real clips so the job/UI contract can be verified on CPU."""
import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw

import cf_api
import cf_apps
import cf_factory
import cf_wan
from cf_wan_review import framed_reference


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_wan_records_each_seed_and_measures_encoded_delivery(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    seeds = iter([814, 271])
    monkeypatch.setattr(cf_wan.secrets, "randbelow", lambda _: next(seeds))
    captured = []

    def simulate_worker(graph, out_dir, progress, **_):
        sample = graph["3"]["inputs"]
        layout = graph["55"]["inputs"]
        fps = graph["57"]["inputs"]["fps"]
        captured.append((sample["seed"], layout["length"]))
        folder = Path(out_dir) / f"wan-{len(captured)}"
        folder.mkdir()
        count = layout["length"] - (len(captured) == 2)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc2=s={layout['width']}x{layout['height']}:r={fps}", "-frames:v", str(count),
                        "-c:v", "libx264", "-threads", "1", str(folder / "take.mp4")], check=True)
        return {"id": folder.name, "status": "concluído", "results": ["take.mp4"]}

    monkeypatch.setattr(cf_apps.workflows, "run", simulate_worker)
    app = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    auth = {"Authorization": "Bearer test"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver/clonfield/api/", headers=auth) as client:
        params = {"prompt": "Travelling suave em uma sala de cinema.", "model": "5b-q6",
                  "size": "Horizontal · 512 × 288 (rápido)", "seconds": 1, "fps": 8, "variations": 2, "seed": -1}
        for invalid in ({"fps": 12.9}, {"steps": 20.9}, {"seed": 1.9}, {"seed": -5},
                        {"seed": 2**53 - 1}, {"variations": 1.7}):
            denied = await client.post("jobs", json={"app": "text2video", "params": {**params, **invalid}})
            assert denied.status_code == 400, denied.text
        assert not captured

        done = (await client.post("jobs", json={"app": "text2video", "params": params})).raise_for_status().json()
        route = f"jobs/{done['id']}"
        async with asyncio.timeout(8):
            while done["status"] in ("fila", "executando"):
                await asyncio.sleep(.04)
                done = (await client.get(route)).raise_for_status().json()
        assert done["status"] == "concluído", done
        first, second = done["video_takes"]
        assert captured == [(814, 9), (271, 9)]
        assert first["requested_seconds"] == 1 and first["planned"]["seconds"] == 1.125
        assert (first["seed"], first["status"], first["actual"]["seconds"]) == (814, "ok", 1.125)
        assert (second["seed"], second["status"], second["actual"]["seconds"]) == (271, "mismatch", 1)
        assert [first["path"], second["path"]] == [r["path"] for r in done["results"]]
        reopened = (await client.get(route + "/wan-settings/2")).raise_for_status().json()["values"]
        assert (reopened["seed"], reopened["seconds"], reopened["fps"], reopened["variations"]) == (271, 1, 8, 1)
        assert (await client.get(route + "/wan-settings/3")).status_code == 404

        published = (await client.post("assets", json={"from": {"result": second["path"]}, "job_id": done["id"]})).raise_for_status().json()
        recipe = published["version"]["recipe"]
        assert recipe["seed"] == 271 and recipe["params"]["variations"] == 1
        assert recipe["graph_sha256"] == second["graph_sha256"]
        assert recipe["video_delivery"]["actual"]["frames"] == 8
        assert recipe["video_delivery"]["motion_review"] == second["motion_review"]

        repeated = (await client.post("jobs", json={"app": "text2video", "params": reopened})).raise_for_status().json()
        async with asyncio.timeout(8):
            while repeated["status"] in ("fila", "executando"):
                await asyncio.sleep(.04)
                repeated = (await client.get(f"jobs/{repeated['id']}")).raise_for_status().json()
        assert repeated["status"] == "concluído", repeated
        retake, = repeated["video_takes"]
        assert retake["seed"] == 271 and retake["graph_sha256"] == second["graph_sha256"]

    restarted = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=restarted), base_url="http://testserver/clonfield/api/", headers=auth) as client:
        restored = (await client.get(route + "/wan-settings/2")).raise_for_status().json()
        assert restored["values"]["seed"] == 271
        assert restored["job"]["video_takes"][1]["actual"]["frames"] == 8


@pytest.mark.parametrize("size,box", [((8, 12), (3, 0, 10, 11)), ((12, 8), (0, 1, 13, 10))])
def test_wan_anchor_crop_uses_symmetric_rounding(tmp_path, size, box):
    path = tmp_path / "reference.png"
    source = Image.new("RGB", (13, 11))
    source.putdata([(x * 16, y * 16, 0) for y in range(11) for x in range(13)])
    source.save(path)
    framed = framed_reference(path, size)
    x0, y0, x1, y1 = box
    for x, y in ((0, 0), (size[0] - 1, size[1] - 1), (size[0] // 2, size[1] // 2)):
        source_x = max(x0, min(x1 - 1, x0 + (x + .5) * (x1 - x0) / size[0] - .5))
        source_y = max(y0, min(y1 - 1, y0 + (y + .5) * (y1 - y0) / size[1] - .5))
        assert framed.getpixel((x, y)) == pytest.approx((source_x * 16, source_y * 16, 0), abs=1)


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_wan_two_reference_review_is_per_take_and_durable(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    start = Image.new("RGB", (288, 512), (255, 0, 0))
    ImageDraw.Draw(start).rectangle((0, 175, 287, 336), fill=(32, 64, 96))
    start.save(tmp_path / "start.png")
    Image.new("RGB", (512, 288), (128, 160, 192)).save(tmp_path / "end.png")
    made = []
    graph_hashes = []

    def simulate_stages(ctx, graph, prepare, title, **_):
        assert graph["55"]["class_type"] == "WanFirstLastFrameToVideo"
        graph_hashes.append(hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest())
        graph["56"]["inputs"]["image"] = f"worker-{len(made)}.png"
        folder = ctx.out_dir / f"wan-{len(made)}"
        folder.mkdir()
        out = folder / "take.mp4"
        size = (512, 288)
        frames = [(32, 64, 96)] + [(0, 0, 0)] * 7 + [(0, 0, 0) if made else (128, 160, 192)]
        subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "512x288",
                        "-r", "8", "-i", "pipe:0", "-c:v", "libx264rgb", "-threads", "1", "-crf", "0", str(out)],
                       input=b"".join(Image.new("RGB", size, color).tobytes() for color in frames), check=True)
        made.append(out)
        return [out]

    monkeypatch.setattr(cf_apps, "run_a14b_staged", simulate_stages)
    auth = {"Authorization": "Bearer test"}
    base = "http://testserver/clonfield/api/"
    app = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url=base, headers=auth) as client:
        ids = {}
        for role in ("start", "end"):
            path = tmp_path / f"{role}.png"
            item, = (await client.post("upload", files={"files": (path.name, path.read_bytes(), "image/png")})).raise_for_status().json()
            ids[role] = item["id"]
        params = {"mode": cf_wan.TEXT_MODE, "prompt": "Plano fixo.", "model": "a14b-q4",
                  "image": [ids["start"]], "end_image": [ids["end"]], "fps": 8, "seconds": 1, "variations": 2,
                  "size": "Horizontal · 512 × 288 (rápido)", "seed": 7}
        done = (await client.post("jobs", json={"app": "flf2v", "params": params})).raise_for_status().json()
        route = f"jobs/{done['id']}"
        async with asyncio.timeout(8):
            while done["status"] in ("fila", "executando"):
                await asyncio.sleep(.04)
                done = (await client.get(route)).raise_for_status().json()
        assert done["status"] == "concluído", done
        assert [result["kind"] for result in done["results"]] == ["video", "video"]
        assert [take["graph_sha256"] for take in done["video_takes"]] == graph_hashes
        first, second = (take["anchor_review"] for take in done["video_takes"])
        assert [(r["role"], r["frame"], r["rgb_error"]) for r in first["frames"]] == [
            ("start", 1, 0), ("end", 9, 0)]
        assert second["frames"][0]["rgb_error"] == 0
        assert second["frames"][1]["rgb_error"] == pytest.approx(160 / 255, abs=1e-6)
        assert "preview_path" not in first and first["preview_url"] != second["preview_url"]
        preview = "http://testserver" + first["preview_url"]
        image = (await client.get(preview)).raise_for_status()
        assert image.headers["content-type"] == "image/png"
        denied = await client.get(preview.split("?")[0])
        assert denied.status_code == 403
        made_asset = (await client.post("assets", json={"from": {"result": done["results"][1]["path"]},
                                                       "job_id": done["id"]})).raise_for_status().json()
        proof = made_asset["version"]["recipe"]["video_delivery"]["anchor_review"]
        assert proof["frames"] == second["frames"] and "preview_path" not in proof and "preview_url" not in proof

    restarted = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=restarted), base_url=base, headers=auth) as client:
        restored = (await client.get(route)).raise_for_status().json()
        assert restored["video_takes"][1]["anchor_review"]["frames"] == second["frames"]
        assert (await client.get("http://testserver" + restored["video_takes"][1]["anchor_review"]["preview_url"])).status_code == 200


def test_wan_review_refuses_to_compare_animated_reference(tmp_path):
    path = tmp_path / "animated.gif"
    Image.new("RGB", (16, 16)).save(path, save_all=True,
                                  append_images=[Image.new("RGB", (16, 16), "white")], duration=100)
    with pytest.raises(ValueError, match="estática"):
        framed_reference(path, (16, 16))


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_ltx_reopen_keeps_reference_strength_including_old_template(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    out = tmp_path / "out"
    (out / "jobs").mkdir(parents=True)
    take = dict(seed=4351, model="ltxv-2b", planned=dict(fps=16), prompt="A red car on a coastal road.")
    for name, strength in (("old", None), ("new", .65)):
        params = dict(model=take["model"], _video_takes=[dict(take)])
        if strength is not None:
            params["_video_takes"][0]["ltx_strength"] = strength
        job = dict(id="job_" + name, app="animate", title="LTX", status="concluído", fraction=1., desc="pronto", results=[],
                   created=100., started=101., finished=102., lane="gpu", params=params, version=1)
        (out / "jobs" / f"job_{name}.json").write_text(json.dumps(job))
    app = cf_api.build_app(tmp_path, out, lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver/clonfield/api/",
                           headers={"Authorization": "Bearer test"}) as client:
        for name, expected in (("old", .15), ("new", .65)):
            response = await client.get(f"jobs/job_{name}/wan-settings/1")
            assert response.raise_for_status().json()["values"]["ltx_strength"] == expected
