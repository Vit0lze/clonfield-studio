"""Render errors must retain their status in both the job and export history."""

import asyncio

from httpx import ASGITransport, AsyncClient
import pytest

import cf_api
import cf_cinema
import cf_factory
import cf_jobs


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.parametrize("status", ["falhou", "travado"])
async def test_render_job_error_is_not_reported_as_cancellation(tmp_path, monkeypatch, asgi_loop_tick, status):
    monkeypatch.setattr(cf_factory, "configure", lambda _base: None)
    message = "Não foi possível renderizar o plano."

    def fail_export(*args, **kwargs):
        raise cf_jobs.JobError(message, status)

    monkeypatch.setattr(cf_cinema, "export_project", fail_export)
    app = cf_api.build_app(tmp_path, tmp_path / "outputs", lambda value: value == "test", "test")
    timeline = {"schema": "Timeline.v1", "fps": 24, "size": [160, 160],
                "video": [{"id": "red", "src": {"color": "red"}, "dur": 0.5}]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                           headers={"Authorization": "Bearer test"}) as client:
        project = (await client.post("/clonfield/api/cinema/projects",
                                     json={"title": "Falha", "timeline": timeline})).raise_for_status().json()
        route = f"/clonfield/api/cinema/projects/{project['id']}"
        job = (await client.post(route + "/export", json={})).raise_for_status().json()
        for _ in range(200):
            job = (await client.get("/clonfield/api/jobs/" + job["id"])).raise_for_status().json()
            project = (await client.get(route)).raise_for_status().json()
            entry = next(e for e in project["exports"] if e["job_id"] == job["id"])
            if job["status"] == status and entry["status"] == status:
                break
            await asyncio.sleep(.02)
        assert job["status"] == status
        assert job["message"] == message
        assert entry["status"] == status
        assert entry["message"] == message
        assert project["last_good"] is None
