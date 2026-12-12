"""Focused regressions using scripted ComfyUI responses and a silent local process."""
import sys
import subprocess

import pytest

import cf_3d
import cf_comfy_check
import cf_faceswap


def test_3d_unknown_model_is_refused():
    graph = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "unknown.safetensors"}}}
    with pytest.raises(ValueError, match="não catalogado"):
        cf_3d.files_for(graph)


def test_silent_faceswap_process_obeys_timeout(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    monkeypatch.setattr(cf_faceswap, "installed", lambda path: True)
    monkeypatch.setattr(cf_faceswap, "command", lambda *args, **kwargs: [sys.executable, "-c", "import time; time.sleep(10)"])
    with pytest.raises(subprocess.TimeoutExpired):
        cf_faceswap.run(tmp_path, ["source.png"], "target.png", tmp_path / "out.png", timeout=0.2)


def test_silent_faceswap_process_obeys_cancellation(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    monkeypatch.setattr(cf_faceswap, "installed", lambda path: True)
    monkeypatch.setattr(cf_faceswap, "command", lambda *args, **kwargs: [sys.executable, "-c", "import time; time.sleep(10)"])
    calls = []
    def check():
        calls.append(1)
        if len(calls) == 2: raise RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        cf_faceswap.run(tmp_path, ["source.png"], "target.png", tmp_path / "out.png", check=check, timeout=5)


def test_top_level_error_carries_extra():
    errors = cf_comfy_check._errors({"error": {"type": "value_not_in_list", "extra_info": {"received_value": "x"}}})
    assert errors[0]["extra"]["received_value"] == "x"


def test_video_placeholder_needs_no_image(tmp_path, monkeypatch):
    video = tmp_path / "source.mp4"
    video.write_bytes(b"video")
    folder = tmp_path / "input"
    folder.mkdir()
    class Reply:
        status_code = 400
        def json(self):
            return {"node_errors": {"1": {"class_type": "LoadVideo", "errors": [{"type": "custom_validation_failed", "message": "Invalid video file: required.mp4", "details": ""}]}}}
    monkeypatch.setattr(cf_comfy_check.requests, "post", lambda *a, **k: Reply())
    monkeypatch.setattr(cf_comfy_check.time, "sleep", lambda _: None)
    cf_comfy_check.validate({}, "http://scratch", input_dir=folder, video=video, rounds=1)
    assert (folder / "required.mp4").read_bytes() == b"video"


def test_seethrough_keeps_worker_until_layers_are_read(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import cf_apps
    import cf_worker

    def workflow(*args, **kwargs):
        assert cf_worker.busy()
        return {"id": "scene", "status": "concluído"}

    def fetch(*args):
        assert cf_worker.busy()
        return {}, []

    monkeypatch.setattr(cf_apps.workflows, "run", workflow)
    monkeypatch.setattr(cf_apps, "collect_job", lambda *_: [])
    monkeypatch.setattr(cf_apps.seethrough, "fetch_layers", fetch)
    monkeypatch.setattr(cf_apps.seethrough, "write_package", lambda *_: ["scene.psd"])
    ctx = SimpleNamespace(out_dir=tmp_path, progress=lambda *a, **k: None, control=None,
                          job=SimpleNamespace(update=lambda **k: None))
    assert cf_apps.run_seethrough(ctx, {"image": ["original.png"]}, None) == ["scene.psd"]
    assert not cf_worker.busy()


def test_router_suggests_chroma_and_accepts_video_for_seedvr2(monkeypatch):
    import cf_apps
    import cf_router
    import cf_tiers

    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    registry, tier = cf_apps.registry(), cf_tiers.detect()
    chroma = cf_router.route("Trocar o fundo verde com chroma key", {"video", "image"}, registry, tier)
    assert chroma["choice"] == "chroma"
    upscale = cf_router.route("restaurar detalhe", {"video"}, registry, tier)
    seedvr2 = next(c for c in upscale["candidates"] if c["app"] == "seedvr2")
    assert seedvr2["router"]["available"]
