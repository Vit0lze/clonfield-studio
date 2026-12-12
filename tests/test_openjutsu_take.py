"""A simulated GPU result exercises the real job, asset and Cinema APIs."""
import asyncio
import subprocess
import threading

from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest

import cf_api
import cf_apps
import cf_asset_graph
import cf_cinema
import cf_factory


def clip(path, color, length, *, first_second=None):
    source = f"color={color}:s=160x160:r=24:d={length}"
    if first_second:
        source += f",drawbox=color={first_second}:t=fill:enable='lt(t,1)'"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
                    "-c:v", "libx264", "-threads", "1", str(path)], check=True)


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_openjutsu_approval_pins_inputs_and_enters_cinema_as_a_retake(tmp_path, monkeypatch, asgi_loop_tick):
    base = tmp_path / "studio"
    video, other = tmp_path / "plate.mp4", tmp_path / "other.mp4"
    clip(video, "red", 8)
    clip(other, "green", 8)
    reference, replacement, anchor = (tmp_path / name for name in ("ref.png", "new.png", "anchor.png"))
    for path, color in [(reference, "red"), (replacement, "green"), (anchor, "blue")]:
        Image.new("RGB", (32, 32), color).save(path)
    performance = cf_asset_graph.publish(base, video, [tmp_path])
    character = cf_asset_graph.publish(base, reference, [tmp_path], kind="character")
    original, face = performance["version"]["version_id"], character["version"]["version_id"]
    started, release = threading.Event(), threading.Event()
    observed = {}

    def simulated_worker(graph, out_dir, progress, **settings):
        observed.update(graph=graph, inputs=settings["prepare"].keywords)
        folder = out_dir / "simulated-openjutsu"
        folder.mkdir()
        clip(folder / "swap.mp4", "blue", 5, first_second="green")
        started.set()
        assert release.wait(10)
        return {"status": "concluído", "id": folder.name, "results": ["swap.mp4"]}

    monkeypatch.setattr(cf_factory, "configure", lambda _: None)
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "96")
    monkeypatch.setattr(cf_apps.workflows, "run", simulated_worker)
    monkeypatch.setattr(cf_apps.openjutsu.secrets, "randbits", lambda _: 1729)
    out = base / "outputs"
    app = cf_api.build_app(base, out, lambda token: token == "test", "test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver/clonfield/api/",
                           headers={"Authorization": "Bearer test"}) as client:
        sent, = (await client.post("upload", files={"files": ("anchor.png", anchor.read_bytes(), "image/png")})).raise_for_status().json()
        params = {"video": [performance["asset"]["asset_id"]], "character": [character["asset"]["asset_id"]],
                  "anchor": [sent["id"]], "start": 1, "seed": -1}
        invalid = await client.post("jobs", json={"app": "openjutsu", "params": {**params, "character": params["character"] * 2}})
        assert invalid.status_code == 400
        job = (await client.post("jobs", json={"app": "openjutsu", "params": params})).raise_for_status().json()
        route = f"jobs/{job['id']}"
        try:
            assert await asyncio.to_thread(started.wait, 5)
            rejected = await client.post(route + "/publish-openjutsu")
            assert rejected.status_code == 400
            new_plate = cf_asset_graph.add_version(base, performance["asset"]["asset_id"], other, [tmp_path])["version"]
            cf_asset_graph.add_version(base, character["asset"]["asset_id"], replacement, [tmp_path])
        finally:
            release.set()
        async with asyncio.timeout(5):
            while True:
                done = (await client.get(route)).raise_for_status().json()
                if done["status"] not in ("fila", "executando"):
                    break
                await asyncio.sleep(.04)
        assert done["status"] == "concluído", done
        assert done["openjutsu_review"] is True
        review = (await client.get(route + "/openjutsu-review")).raise_for_status().json()
        assert review["source"]["id"] == original
        assert (review["offset"], review["duration"], review["has_audio"]) == (1, 5, False)
        assert observed["graph"]["801"]["inputs"]["seed"] == 1729
        assert observed["inputs"]["video"] == str(cf_asset_graph.resolve(base, original))
        assert observed["inputs"]["character"] == str(cf_asset_graph.resolve(base, face))
        opened = (await client.get(route + "/openjutsu-settings")).raise_for_status().json()["values"]
        assert opened["seed"] == 1729 and opened["video"][0]["id"] == original and opened["character"][0]["id"] == face

        approvals = await asyncio.gather(*(client.post(route + "/publish-openjutsu") for _ in range(2)))
        assert sorted(r.status_code for r in approvals) == [200, 201]
        result = approvals[0].json()
        assert result["asset"]["asset_id"] == performance["asset"]["asset_id"]
        assert result["version"]["version_id"] == approvals[1].json()["version"]["version_id"]
        take = result["version"]
        parents = {item["role"]: item["version_id"] for item in take["parents"]}
        assert parents["source"] == original and parents["character"] == face and parents["previous"] == new_plate["version_id"]
        assert take["recipe"]["params"]["anchor"] == [parents["anchor"]]
        assert take["recipe"]["seed"] == 1729 and take["recipe"]["requested_seed"] == -1
        assert take["recipe"]["workflow_revision"] == cf_apps.openjutsu.UPSTREAM_REVISION
        assert len(take["recipe"]["workflow_sha256"]) == 64
        assert take["metadata"]["source_window"] == {"start": 1, "duration": 5}

        timeline = {"schema": "Timeline.v1", "fps": 24, "size": [160, 160],
                    "video": [{"id": "s", "src": original, "dur": 4, "in": 2}]}
        project = (await client.post("cinema/projects", json={"title": "Atuação", "timeline": timeline})).raise_for_status().json()
        assert project["shots"][0]["src"] == original
        assert take["version_id"] in {v["version_id"] for v in project["shots"][0]["versions"]}
        assert project["shots"][0]["take_alignment"][take["version_id"]]["entry"] == 1
        assert new_plate["version_id"] not in project["shots"][0]["take_alignment"]
        shot_route = f"cinema/projects/{project['id']}/shots/s"
        refused = await client.post(shot_route, json={"version": new_plate["version_id"], "align_entry": True})
        assert refused.status_code == 400
        switched = (await client.post(f"cinema/projects/{project['id']}/shots/s",
                    json={"version": take["version_id"], "align_entry": True})).raise_for_status().json()
        assert switched["shots"][0]["in"] == 1 and switched["shots"][0]["dur"] == 4
        assert switched["history"][-1]["reference_alignment"]["ancestor"] == original
        assert switched["shots"][0]["take_alignment"][original]["entry"] == 2
        restored = (await client.post(shot_route, json={"version": original, "align_entry": True})).raise_for_status().json()
        assert restored["shots"][0]["in"] == 2 and restored["shots"][0]["dur"] == 4
        undone = (await client.post(f"cinema/projects/{project['id']}/history",
                  json={"action": "undo", "expected_revision": restored["revision"]})).raise_for_status().json()
        assert undone["shots"][0]["in"] == 1 and undone["shots"][0]["src"] == take["version_id"]

        # Reopen from the asset even after its reference upload has gone away.
        upload = base / "uploads" / sent["id"] / "anchor.png"
        upload.unlink()
        persisted = (await client.get(f"assets/versions/{take['version_id']}/openjutsu-settings")).raise_for_status().json()["values"]
        assert persisted["video"][0]["id"] == original and persisted["character"][0]["id"] == face
        assert persisted["anchor"][0]["id"] == parents["anchor"]
        assert persisted["seed"] == 1729

    render_dir = tmp_path / "cinema"
    render = cf_cinema.render(cf_cinema.compose(switched, switched["cut"]), base, render_dir)
    assert render["frames"] == 96 and render["segments"][0]["src"] == take["version_id"]
    pixel = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(render_dir / render["film"]["file"]),
                                     "-vf", "scale=1:1", "-frames:v", "1", "-threads", "1",
                                     "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    assert pixel[2] > 200 and pixel[0] < 30


def test_failed_take_publication_leaves_no_loose_references(tmp_path, monkeypatch):
    base = tmp_path / "studio"
    original, changed, ref = (tmp_path / name for name in ("plate.mp4", "result.mp4", "ref.png"))
    clip(original, "red", 1)
    clip(changed, "blue", 1)
    Image.new("RGB", (16, 16), "blue").save(ref)
    store = cf_asset_graph._store_blob

    def fail_on_result(base, source):
        if source == changed:
            raise OSError("falha simulada na gravação do resultado")
        return store(base, source)

    monkeypatch.setattr(cf_asset_graph, "_store_blob", fail_on_result)
    args = (base, (None, original), changed, [tmp_path], {"job_id": "job_test", "app": "openjutsu"},
            {"params": {}}, {"character": (None, ref)}, cf_apps.openjutsu.INPUTS, "Nova tomada")
    with pytest.raises(OSError, match="simulada"):
        cf_asset_graph.publish_derived_take(*args)
    assert not cf_asset_graph.list_assets(base)
    monkeypatch.setattr(cf_asset_graph, "_store_blob", store)
    published = cf_asset_graph.publish_derived_take(*args)
    assert published["version"]["number"] == 2
    assert len(cf_asset_graph.list_assets(base)) == 2
    parents = {entry["role"]: entry["version_id"] for entry in published["version"]["parents"]}
    pinned_character = cf_asset_graph.resolve(base, parents["character"])
    moved = pinned_character.with_suffix(".missing")
    pinned_character.rename(moved)
    try:
        with pytest.raises(ValueError, match="versão usada em character"):
            cf_asset_graph.publish_derived_take(
                base, (parents["source"], None), changed, [tmp_path], {"job_id": "job_new", "app": "openjutsu"},
                {"params": {}}, {"character": (parents["character"], None)}, cf_apps.openjutsu.INPUTS, "Nova tomada",
            )
        assert len(cf_asset_graph.versions(base, published["asset"]["asset_id"])) == 2
    finally:
        moved.rename(pinned_character)


def test_reference_alignment_intersects_the_source_windows_across_branches():
    def version(ident, parent=None, start=0, length=0):
        return dict(version_id=ident, asset_id="asset", kind="video",
                    producer={"app": "openjutsu"} if parent else {},
                    parents=[{"role": "source", "version_id": parent}] if parent else [],
                    metadata={"source_window": {"start": start, "duration": length}} if parent else {})

    original = version("original")
    first = version("first", "original", 3, 5)
    sibling = version("sibling", "original", 4, 5)
    nested = version("nested", "first", 2, 5)  # only 3 s of the first recipe remain after its local 2 s
    versions = {v["version_id"]: v for v in (original, first, sibling, nested)}
    shot = {"in": 1, "dur": 3, "speed": .5}
    forward = cf_cinema.take_reference_alignment(shot, nested, sibling, versions, 24)
    assert forward == {"entry": 2, "fits": True, "span": 1.5, "ancestor": "original"}
    assert cf_cinema.take_reference_alignment({**shot, "in": 2}, sibling, nested, versions, 24)["entry"] == 1
    assert not cf_cinema.take_reference_alignment({**shot, "dur": 5}, nested, sibling, versions, 24)["fits"]
    assert not cf_cinema.take_reference_alignment({**shot, "loop": True}, nested, sibling, versions, 24)["fits"]
    assert not cf_cinema.take_reference_alignment({"in": 1, "dur": 2}, original, first, versions, 24)["fits"]


def test_requested_reference_window_does_not_hide_a_shorter_render(tmp_path):
    source, changed = tmp_path / "source.mp4", tmp_path / "result.mp4"
    clip(source, "red", 8)
    clip(changed, "blue", 3)
    original = cf_asset_graph.publish(tmp_path, source, [tmp_path])["version"]
    parent = {"role": "source", "asset_id": original["asset_id"], "version_id": original["version_id"]}
    take = cf_asset_graph.add_version(tmp_path, original["asset_id"], changed, [tmp_path],
                                     producer={"app": "openjutsu"}, parents=[parent],
                                     metadata={"source_window": {"start": 1, "duration": 5}})["version"]
    project = cf_cinema.create_project(tmp_path, "Cobertura", {
        "schema": "Timeline.v1", "fps": 24, "size": [160, 160],
        "video": [{"id": "s", "src": original["version_id"], "in": 2, "dur": 3}],
    })
    with pytest.raises(ValueError, match="não cobre todo"):
        cf_cinema.set_shot_version(tmp_path, project["id"], "s", take["version_id"], align_entry=True)
    saved = cf_cinema.load_project(tmp_path, project["id"])
    assert saved["revision"] == project["revision"]
    assert saved["timeline"]["video"] == project["timeline"]["video"]
