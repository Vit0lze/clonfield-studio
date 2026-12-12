"""GPU ownership with a scripted text backend and real manager threads."""
import threading
import time
from contextlib import contextmanager

import cf_colibri
import cf_jobs
import cf_llm


def test_text_reservation_blocks_gpu_job_until_response(tmp_path, monkeypatch):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=0)
    manager.before_gpu = lambda: True
    in_post, finish_post, gpu_started = threading.Event(), threading.Event(), threading.Event()
    @contextmanager
    def idle():
        yield True
    cf_llm.set_gpu_guard(lambda: manager.gpu_active)
    cf_llm.set_gpu_reservation(manager.gpu_gate, idle)
    monkeypatch.setattr(cf_llm, "available", lambda: True)
    monkeypatch.setattr(cf_llm, "models", lambda: ["test"])
    monkeypatch.setattr(cf_llm, "backend", lambda: "llama")
    monkeypatch.setattr(cf_llm, "base_url", lambda: "http://scripted")
    class Response:
        ok = True
        def json(self): return {"choices": [{"message": {"content": "ok"}}]}
    def post(*args, **kwargs):
        in_post.set()
        assert finish_post.wait(5)
        return Response()
    monkeypatch.setattr(cf_llm.requests, "post", post)
    thread = threading.Thread(target=lambda: cf_llm.generate("s", "u"))
    try:
        thread.start()
        assert in_post.wait(5)
        job = manager.submit("test", "test", {}, "gpu", lambda ctx: (gpu_started.set(), cf_jobs.Effect("done"))[1])
        assert not gpu_started.wait(0.2)
        finish_post.set()
        thread.join(5)
        assert gpu_started.wait(5)
    finally:
        finish_post.set()
        thread.join(5)
        cf_llm.set_gpu_reservation(None, None)
        cf_llm.set_gpu_guard(lambda: False)


def test_unknown_text_gpu_state_refuses_gpu_job(tmp_path):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=0)
    manager.before_gpu = lambda: None
    ran = threading.Event()
    job = manager.submit("test", "test", {}, "gpu", lambda ctx: ran.set())
    for _ in range(100):
        if job.status in cf_jobs.FINAL: break
        time.sleep(0.02)
    assert job.status == "falhou" and not ran.is_set()
    assert "confirmar" in job.message


def test_colibri_rebuilds_when_cuda_variant_changes(tmp_path, monkeypatch):
    src = cf_colibri.src_dir(tmp_path)
    (src / ".git").mkdir(parents=True)
    (src / "c").mkdir()
    engine = src / "c" / "qwen36"
    engine.write_text("old CPU build")
    calls = []
    def run(command, cwd, **kwargs):
        calls.append(command)
        if command[:2] == ["git", "rev-parse"]: return cf_colibri.COMMIT
        if "qwen36" in command: engine.write_text("rebuilt")
        return ""
    monkeypatch.setattr(cf_colibri, "run", run)
    cf_colibri.install_engine(tmp_path, cuda=True)
    assert ["make", "clean"] in calls and any("CUDA=1" in call for call in calls)
    calls.clear()
    cf_colibri.install_engine(tmp_path, cuda=True)
    assert not any(call[0] == "make" for call in calls)
    cf_colibri.install_engine(tmp_path, cuda=False)
    assert ["make", "clean"] in calls and any("qwen36" in call and "CUDA=1" not in call for call in calls)


def test_colibri_model_id_refreshes_after_same_port_restart(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv("CLONFIELD_LLM_MODEL", raising=False)
    monkeypatch.setattr(cf_llm, "pick", lambda: ("colibri", "http://scripted.invalid"))
    names = iter(("first-model", "second-model"))
    monkeypatch.setattr(cf_llm.requests, "get", lambda *_a, **_k: SimpleNamespace(json=lambda: {
        "data": [{"id": next(names)}]
    }))
    assert cf_llm.models() == ["first-model"]
    assert cf_llm.models() == ["second-model"]


def test_colibri_rejects_health_without_owned_listener(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pytest

    stopped = []
    process = SimpleNamespace(pid=10, poll=lambda: None)
    monkeypatch.setattr(cf_colibri, "_listening_inodes", lambda _port: set())
    monkeypatch.setattr(cf_colibri, "_owns_listener", lambda *_: False)
    monkeypatch.setattr(cf_colibri.subprocess, "Popen", lambda *_a, **_k: process)
    monkeypatch.setattr(cf_colibri.requests, "get", lambda *_a, **_k: SimpleNamespace(json=lambda: {"status": "ok"}))
    monkeypatch.setattr(cf_colibri.time, "sleep", lambda _: None)
    monkeypatch.setattr(cf_colibri, "_stop_process", stopped.append)
    with pytest.raises(RuntimeError, match="não foi possível confirmar"):
        cf_colibri.start(tmp_path, wait=1)
    assert stopped == [process]


def test_dag_admits_variant_to_same_lane_as_standalone(monkeypatch):
    import cf_apps
    import cf_capabilities
    import cf_dag
    import cf_tiers

    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    tier = cf_tiers.detect()
    apps = cf_apps.registry()
    registry = cf_capabilities.Registry(apps, tier)
    upscale = {"id": "up", "cap": "app.upscale", "inputs": {"image": {"media": "image"}}}

    def lane(*nodes):
        report = cf_dag.validate({"nodes": list(nodes)}, registry, tier, lambda _: {"type": "image"})
        assert report["ok"], report
        return report["resources"]["lane"]

    assert lane(upscale) == "cpu"
    ai_mode = next(iter(cf_apps.upscale.MODELS))
    assert lane({**upscale, "params": {"mode": ai_mode}}) == apps["upscale"].lane_for({"mode": ai_mode}) == "gpu"
    factory = {"id": "video", "cap": "app.factory"}
    assert lane(factory) == "cpu"
    assert lane({**factory, "params": {"script": '{"render_mode": "states"}'}}) == "gpu"
    text = {"id": "text", "cap": "text_join"}
    # Bindings can produce a different mode at runtime, so they reserve the GPU conservatively.
    assert apps["factory"].lane_for({}, {"script": text["id"]}) == "gpu"
    assert registry.get("app.audio").outputs[0].type == "audio"
