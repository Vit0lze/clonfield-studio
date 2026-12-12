"""Scripted SeedVR2 worker ownership and cancellation; no GPU/network."""
from types import SimpleNamespace

import cf_seedvr2 as seed
import cf_workflows


def test_timeout_quarantines_and_targets_own_prompt(tmp_path, monkeypatch):
    calls = []
    job = {"prompt_id": "ours", "status": "enviado", "kind": "Imagem", "model": seed.LIGHT}
    monkeypatch.setattr(seed, "download_result", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("late")))
    monkeypatch.setattr(cf_workflows, "settle_prompt", lambda url, prompt, stop=False: calls.append((url, prompt, stop)) or False)
    result = seed.collect_with_fallback(None, tmp_path, job, 1, lambda *a, **k: None)
    assert result["status"] == "falhou" and "confirmar" in result["error"]
    assert calls == [(seed.SERVER, "ours", True)]


def test_cancel_during_poll_settles_own_prompt(tmp_path, monkeypatch):
    control = SimpleNamespace(cancelled=True, prompt_id="ours")
    calls = []
    job = {"prompt_id": "ours", "status": "enviado", "kind": "Imagem", "model": seed.LIGHT}
    monkeypatch.setattr(cf_workflows, "settle_prompt", lambda url, prompt, stop=False: calls.append((prompt, stop)) or True)
    result = seed.collect_with_fallback(None, tmp_path, job, 1, lambda *a, **k: None, control)
    assert result["status"] == "cancelado" and control.prompt_id is None
    assert calls == [("ours", True)]


def test_oom_fallback_never_starts_before_prior_prompt_is_cleared(tmp_path, monkeypatch):
    job = {"prompt_id": "old", "status": "enviado", "kind": "Imagem", "model": "7B normal · INT8", "uploaded_file": "x"}
    monkeypatch.setattr(seed, "download_result", lambda *a, **k: (_ for _ in ()).throw(seed.WorkerError([["execution_error", {"exception_message": "out of memory"}]])))
    monkeypatch.setattr(cf_workflows, "settle_prompt", lambda *a, **k: False)
    monkeypatch.setattr(seed, "submit", lambda *a, **k: (_ for _ in ()).throw(AssertionError("fallback launched")))
    result = seed.collect_with_fallback(None, tmp_path, job, 1, lambda *a, **k: None)
    assert result["status"] == "falhou" and not result.get("out_of_memory")
