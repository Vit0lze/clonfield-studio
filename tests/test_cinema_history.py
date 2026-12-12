"""The persisted editorial history is independent of export history."""
import asyncio
import json
import threading

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

import cf_api
import cf_asset_graph
import cf_cinema as cinema
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_history_reopens_and_preserves_a_running_export(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    started, release = threading.Event(), threading.Event()
    render = cinema.export_project

    def held_render(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return render(*args, **kwargs)

    monkeypatch.setattr(cinema, "export_project", held_render)
    app = cf_api.build_app(tmp_path, tmp_path / "out", lambda token: token == "test", "secret")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://studio",
                           headers={"Authorization": "Bearer test"}) as client:
        project = cinema.create_project(tmp_path, "Histórico", timeline={
            "schema": "Timeline.v1", "fps": 24, "size": [160, 160],
            "video": [{"id": "a", "src": {"color": "red"}, "dur": .5},
                      {"id": "b", "src": {"color": "blue"}, "dur": .5}],
        })
        route = f"/clonfield/api/cinema/projects/{project['id']}"

        async def history(action, revision):
            return await client.post(route + "/history", json={"action": action, "expected_revision": revision})

        assert (await client.get(route)).json()["history_actions"] == {"undo": False, "redo": False}
        assert (await history("undo", 1)).status_code == 409
        assert (await history("bad", 1)).status_code == 400
        assert (await history("undo", None)).status_code == 400
        assert (await client.post(route + "/history", content="{")).status_code == 400
        joined = (await client.post(route + "/shots/b", json={"dissolve_frames": 3})).raise_for_status().json()
        cut = (await client.post(route + "/cuts", json={"label": "Outra versão"})).raise_for_status().json()
        assert cut["revision"] == 3
        alt = cut["cut"]
        export = (await client.post(route + "/export", json={"cuts": [alt]})).raise_for_status().json()
        job = export["id"]
        try:
            for _ in range(100):
                if started.is_set():
                    break
                await asyncio.sleep(.03)
            else:
                pytest.fail("A exportação não iniciou.")
            undone = (await history("undo", 3)).raise_for_status().json()
            assert undone["revision"] == 4 and alt not in undone["cuts_view"]
            assert undone["cut"] == joined["cut"]
            assert undone["exports"][-1]["revision"] == 3
            assert undone["last_export"] == job and undone["last_good"] is None
            assert (await history("undo", 3)).status_code == 409
            outdated = [
                ("/shots/b", {"dur": 1}),
                ("/order", {"order": ["b", "a"]}),
                ("/cuts", {"label": "Edição atrasada"}),
                ("/mix", {"mix": {"voice": 2}}),
            ]
            for path, body in outdated:
                assert (await client.post(route + path, json={**body, "expected_revision": 3})).status_code == 409
            undone = (await history("undo", 4)).raise_for_status().json()
            assert undone["duration_s"] == 1 and undone["revision"] == 5
            reopened = (await client.get(route)).raise_for_status().json()
            assert reopened["history_actions"] == {"undo": False, "redo": True}
            assert "_undo" not in reopened and "_redo" not in reopened
            assert (await client.post(route + "/shots/b", json={"dissolve_frames": 0})).json()["history_actions"]["redo"]
            redone = (await history("redo", 5)).raise_for_status().json()
            assert redone["shots"][1]["dissolve_frames"] == 3 and redone["revision"] == 6
        finally:
            release.set()
        for _ in range(200):
            result = (await client.get(f"/clonfield/api/jobs/{job}")).raise_for_status().json()
            if result["status"] == "concluído":
                break
            assert result["status"] in ("fila", "executando"), result
            await asyncio.sleep(.03)
        else:
            pytest.fail("A exportação não terminou.")
        final = (await client.get(route)).raise_for_status().json()
        assert final["last_good"] == job and final["revision"] == 6
        assert final["exports"][-1]["signatures"] == {alt: cut["cuts_view"][alt]["signature"]}
        assert any(item["path"].endswith(f"-{alt}.mp4") for item in result["results"])
        record = next(item["path"] for item in result["results"] if item["path"].endswith(".render.json"))
        rendered = json.loads((tmp_path / "out" / record).read_text())
        assert rendered["frames"] == 21 and rendered["timeline"]["video"][1]["dissolve_frames"] == 3
        captions = {"cues": [{"start": 0, "end": .5, "text": "Revisão"}], "expected_revision": 6}
        new = (await client.post(route + "/captions", json=captions)).raise_for_status().json()
        assert new["revision"] == 7 and new["history_actions"] == {"undo": True, "redo": False}
        assert new["last_good"] == job


def test_missing_pinned_media_leaves_undo_retryable(tmp_path):
    # Only an image reference is needed here. No rendering takes place.
    plate = tmp_path / "plate.png"
    Image.new("RGB", (8, 8), "red").save(plate)
    v1 = cf_asset_graph.publish(tmp_path, plate, [tmp_path], kind="image")["version"]
    project = cinema.create_project(tmp_path, "Plano fixado")
    ident = project["id"]
    added = cinema.add_shot(tmp_path, ident, v1["version_id"])
    timeline = added["timeline"]
    removed = cinema.remove_shot(tmp_path, ident, timeline["video"][0]["id"])
    Image.new("RGB", (8, 8), "blue").save(plate)
    v2 = cf_asset_graph.add_version(tmp_path, v1["asset_id"], plate, [tmp_path])["version"]
    assert v2["version_id"] != v1["version_id"]
    path = cf_asset_graph.resolve(tmp_path, v1["version_id"])
    offline = path.with_suffix(".offline")
    path.rename(offline)
    try:
        with pytest.raises(ValueError, match="não encontrada"):
            cinema.step_history(tmp_path, ident, "undo", removed["revision"])
        assert cinema.load_project(tmp_path, ident) == removed
    finally:
        offline.rename(path)
    restored = cinema.step_history(tmp_path, ident, "undo", removed["revision"])
    assert restored["revision"] == removed["revision"] + 1
    assert restored["timeline"] == timeline
