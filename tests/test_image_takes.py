"""The saved seed belongs to the displayed image, including a refinement retry."""

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw

import cf_api
import cf_apps
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_image_reopens_a_single_variation_and_registers_its_refinement(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    monkeypatch.setattr(cf_apps.random, "randrange", lambda *_: 160)
    seeds = []

    def simulate_worker(graph, out_dir, progress, **_):
        noise = next(node["inputs"] for node in graph.values() if node["class_type"] == "RandomNoise")
        seed = noise["noise_seed"]
        seeds.append(seed)
        folder = Path(out_dir) / f"image-{len(seeds)}"
        folder.mkdir()
        image = Image.new("RGB", (256, 256), (96, 96, 96))
        if seed != 160:
            draw = ImageDraw.Draw(image)
            for x in range(0, 256, 16):
                draw.rectangle((x, 0, x + 7, 255), fill=(175, 175, 175))
        image.save(folder / "take.png")
        return {"id": folder.name, "status": "concluído", "results": ["take.png"]}

    monkeypatch.setattr(cf_apps.workflows, "run", simulate_worker)
    app = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver/clonfield/api/",
                           headers={"Authorization": "Bearer test"}) as client:
        async def generate(params):
            job = (await client.post("jobs", json={"app": "create", "params": params})).raise_for_status().json()
            async with asyncio.timeout(5):
                while job["status"] in ("fila", "executando"):
                    await asyncio.sleep(.02)
                    job = (await client.get(f"jobs/{job['id']}")).raise_for_status().json()
            assert job["status"] == "concluído", job
            return job

        params = {"model": "flux2", "prompt": "Uma composição geométrica em cinza.", "variations": 2, "refine": True}
        for seed in (2.5, 2**53 - 1):
            bad = await client.post("jobs", json={"app": "create", "params": {**params, "seed": seed}})
            assert bad.status_code == 400
        assert not seeds
        job = await generate(params)
        first, second = job["image_takes"]
        retry_seed = 160 + 2**32
        assert seeds == [160, 161, retry_seed]
        assert [take["path"] for take in (first, second)] == [result["path"] for result in job["results"]]
        assert first["seed"] == 160 and first["refinement"]["seed"] == retry_seed
        assert first["refinement"]["graph_sha256"] != second["graph_sha256"]
        assert first["refinement"]["method"].startswith("regenerate")
        uri = f"jobs/{job['id']}/image-settings"
        values = (await client.get(uri + "/1")).raise_for_status().json()["values"]
        assert (values["variations"], values["seed"], values["refine"]) == (1, 160, True)
        assert (await client.get(uri + "/3")).status_code == 404
        saved = (await client.post("assets", json={"from": {"result": first["path"]},
                                                   "job_id": job["id"]})).raise_for_status().json()
        recipe = saved["version"]["recipe"]
        assert recipe["params"]["seed"] == 160
        assert recipe["image_generation"]["refinement"] == first["refinement"]
        repeated = await generate(values)
        assert seeds == [160, 161, retry_seed, 160, retry_seed]
        retake, = repeated["image_takes"]
        assert retake["graph_sha256"] == first["graph_sha256"]
        assert retake["refinement"] == first["refinement"]
