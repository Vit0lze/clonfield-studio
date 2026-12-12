"""Check admission through all three HTTP entry points without rendering GPU media."""

import asyncio

from httpx import ASGITransport, AsyncClient

import cf_api
import cf_factory
import cf_dag
import cf_jobs
import cf_recipes


def test_confirmation_is_required_before_any_batch_job_is_enqueued(tmp_path, monkeypatch):
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    base = cf_factory.data().parent if cf_factory._state["data"] is not None else tmp_path
    submitted = []

    def record(self, app, title, params, lane, runner, **kwargs):
        submitted.append((title, lane))
        return cf_jobs.Job(app, title, params, lane)

    def build(values):
        return {"nodes": [{"id": "text", "cap": "text_list", "params": {"text": values["text"]}}]}

    recipe = cf_recipes.Recipe("test", "Roteiro", "", "", [{"id": "text", "kind": "text"}], build)
    graph = build({"text": "especial"})
    validate = cf_dag.validate

    def classify(graph, *args):
        report = validate(graph, *args)
        if graph["nodes"][0]["params"]["text"] == "especial":
            report["resources"]["risk"] = "high"
        return report

    monkeypatch.setattr(cf_jobs.Manager, "submit", record)
    monkeypatch.setattr(cf_dag, "validate", classify)
    monkeypatch.setattr(cf_dag, "load_run", lambda *_: {"id": "prior", "graph": graph})
    monkeypatch.setattr(cf_recipes, "get", lambda *_: recipe)
    app = cf_api.build_app(base, tmp_path / "outputs", lambda t: t == "pw", "secret")
    batch = {"batch": [{"text": "comum"}, {"text": "especial"}]}

    async def check():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver/clonfield/api/",
                               headers={"Authorization": "Bearer pw"}) as client:
            preview = await client.post("recipes/test/preview", json=batch)
            assert preview.raise_for_status().json()["needs_confirmation"] is True
            pending = [
                ("dag/run", {"graph": graph}),
                ("dag/runs/prior/revise", {}),
                ("recipes/test/run", batch),
            ]
            for path, body in pending:
                response = await client.post(path, json={**body, "confirm": "false"})
                assert response.status_code == 409 and response.json()["needs_confirmation"], response.text
            assert submitted == []
            for path, body in pending:
                response = await client.post(path, json={**body, "confirm": True})
                assert response.status_code == 202, response.text
            assert len(submitted) == 4

    asyncio.run(check())
