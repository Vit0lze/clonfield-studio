"""Reframing after reload must begin with the exact input of the earlier job."""

import asyncio
import io

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

import cf_api
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_frame_source_uses_the_version_from_the_completed_job(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    app = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    auth = {"Authorization": "Bearer test"}
    prefix = "/clonfield/api/"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=auth) as client:
        async def upload(color):
            source = io.BytesIO()
            Image.new("RGB", (160, 64), color).save(source, format="PNG")
            item, = (await client.post(prefix + "upload", files={"files": ("original.png", source.getvalue(), "image/png")})).raise_for_status().json()
            return item["id"], source.getvalue()

        original, original_bytes = await upload("red")
        asset = (await client.post(prefix + "assets", json={"from": {"upload": original}})).raise_for_status().json()
        ident, original_version = asset["asset"]["asset_id"], asset["version"]["version_id"]
        settings = {"ratio": "Quadrado · 1:1", "fit": "Preencher", "focus": [.25, .75]}
        done = (await client.post(prefix + "jobs", json={"app": "frame", "params": {
            "image": [ident], **settings,
        }})).raise_for_status().json()
        job = prefix + "jobs/" + done["id"]
        async with asyncio.timeout(8):
            while done["status"] in ("fila", "executando"):
                await asyncio.sleep(.02)
                done = (await client.get(job)).raise_for_status().json()
        assert done["status"] == "concluído", done
        changed, _ = await upload("blue")
        new = (await client.post(prefix + f"assets/{ident}/versions", json={"from": {"upload": changed}})).raise_for_status().json()
        assert new["version"]["version_id"] != original_version

    restarted = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=restarted), base_url="http://testserver", headers=auth) as client:
        result = (await client.get(job + "/frame-source")).raise_for_status().json()
        assert result["source"]["id"] == original_version
        assert result["settings"] == settings
        assert (await client.get(result["source"]["url"])).raise_for_status().content == original_bytes
        assert (await client.get(prefix + "jobs/missing/frame-source")).status_code == 404
