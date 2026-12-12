"""A generated Opus file stays audio from job publication through upload and AssetRef."""
import shutil
import subprocess

import pytest
from starlette.testclient import TestClient

import cf_api
import cf_apps
import cf_asset_graph
import cf_jobs


def test_opus_result_upload_and_asset_are_reusable_audio(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg não instalado")
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    source = outputs / "som.opus"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.2",
                    "-c:a", "libopus", str(source)], check=True)

    # Exercise the same result classifier used by the job manager.
    manager = object.__new__(cf_jobs.Manager)
    manager.out_dir = outputs
    result = manager._publish(None, [source])[0]
    assert result["kind"] == "audio"

    monkeypatch.setattr(cf_apps, "configure", lambda *_: None)
    client = TestClient(cf_api.build_app(tmp_path, outputs, lambda token: token == "pw", "secret"),
                        headers={"Authorization": "Bearer pw"})
    uploaded = client.post("/clonfield/api/upload", files={"files": ("som.opus", source.read_bytes(), "audio/ogg")})
    assert uploaded.status_code == 200
    media = uploaded.json()[0]
    assert media["kind"] == "audio"
    response = client.get(media["url"])
    assert response.status_code == 200 and response.headers["content-type"].startswith("audio/ogg")

    created = client.post("/clonfield/api/assets", json={"from": {"upload": media["id"]}})
    assert created.status_code == 201
    version = created.json()["version"]
    assert version["kind"] == "audio" and version["mime"] == "audio/ogg"
    path, resolved = cf_asset_graph.resolve_ref(tmp_path, version["version_id"])
    assert resolved["kind"] == "audio" and path.read_bytes() == source.read_bytes()
    assert client.get(version["url"]).headers["content-type"].startswith("audio/ogg")
    details = client.get(f"/clonfield/api/uploads/{version['version_id']}")
    assert details.status_code == 200 and details.json()["kind"] == "audio"
