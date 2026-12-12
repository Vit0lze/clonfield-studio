import asyncio
import threading

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

import cf_api
import cf_factory
import cf_jobs


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_only_finished_results_can_be_imported_or_published(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    output = tmp_path / "outputs"
    app = cf_api.build_app(tmp_path, output, lambda token: token == "test", "test")
    manager = app.state.manager
    started, release = threading.Event(), threading.Event()

    def render_partial(ctx):
        path = ctx.out_dir / "partial.png"
        Image.new("RGB", (16, 16), "red").save(path)
        started.set()
        assert release.wait(5)
        return [path]

    async def wait_final(job):
        async with asyncio.timeout(5):
            while job.status not in cf_jobs.FINAL:
                await asyncio.sleep(0.01)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver/clonfield/api/",
                           headers={"Authorization": "Bearer test"}) as client:
        partial = manager.submit("render", "Parcial", {}, "cpu", render_partial)
        try:
            assert await asyncio.to_thread(started.wait, 5)
            for endpoint, body in (
                ("import", {"path": "partial.png", "job_id": partial.id}),
                ("assets", {"from": {"result": "partial.png"}}),
            ):
                assert (await client.post(endpoint, json=body)).status_code == 400
            assert manager.cancel(partial.id)
        finally:
            release.set()
        await wait_final(partial)
        assert partial.status == "cancelado"
        assert (await client.post("import", json={"path": "partial.png"})).status_code == 400
        assert not list((tmp_path / "uploads").iterdir())

        rendered = output / ("finished_" * 15 + ".png")

        def render_finished(ctx):
            Image.new("RGB", (16, 16), "blue").save(rendered)
            return [rendered]

        finished = manager.submit("render", "Concluído", {}, "cpu", render_finished)
        await wait_final(finished)
        assert finished.status == "concluído"
        assert (await client.post("import", json={"path": rendered.name, "job_id": partial.id})).status_code == 400
        original = rendered.read_bytes()
        for body in ({"path": rendered.name, "job_id": finished.id}, {"path": rendered.name}):
            imported = (await client.post("import", json=body)).raise_for_status().json()
            assert len(imported["name"]) == 120 and imported["name"].endswith(".png")
            assert imported["kind"] == "image"
            assert (tmp_path / "uploads" / imported["id"] / imported["name"]).read_bytes() == original
        asset = await client.post("assets", json={"from": {"result": rendered.name}, "job_id": finished.id})
        assert asset.status_code == 201, asset.text
        rendered.write_bytes(original[:10])
        assert (await client.post("import", json={"path": rendered.name})).status_code == 400
        assert (await client.post("assets", json={"from": {"result": rendered.name}})).status_code == 400
