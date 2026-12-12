"""Scripted worker queues; no network or GPU required."""
import json

import pytest
import requests

import cf_worker
import cf_workflows


class Reply:
    def __init__(self, data): self.data = data
    def raise_for_status(self): pass
    def json(self): return self.data


class Session:
    def __init__(self, data): self.data = data
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def get(self, *args, **kwargs):
        if isinstance(self.data, Exception): raise self.data
        return Reply(self.data)


@pytest.fixture(autouse=True)
def clear_quarantine():
    cf_worker._quarantine.update(url=None, prompt_id=None)
    yield
    cf_worker._quarantine.update(url=None, prompt_id=None)


def test_uncertain_prompt_blocks_new_worker_and_text_then_recovers(monkeypatch):
    cf_worker.quarantine("http://worker", "ours")
    monkeypatch.setattr(cf_worker.requests, "Session", lambda: Session(requests.ConnectionError("offline")))
    assert cf_worker.busy()
    with pytest.raises(cf_worker.WorkerUnavailable, match="prompt anterior"):
        with cf_worker.hold(): pass
    with cf_worker.reserve_idle() as allowed:
        assert not allowed
    monkeypatch.setattr(cf_worker.requests, "Session", lambda: Session({"queue_running": [[1, "ours"]], "queue_pending": []}))
    with pytest.raises(cf_worker.WorkerUnavailable):
        with cf_worker.hold(): pass
    monkeypatch.setattr(cf_worker.requests, "Session", lambda: Session({"queue_running": [[1, "other"]], "queue_pending": []}))
    with cf_worker.hold():
        assert cf_worker.busy()
    assert not cf_worker.busy()


def test_bad_queue_cannot_clear_quarantine(monkeypatch):
    cf_worker.quarantine("http://worker", "ours")
    monkeypatch.setattr(cf_worker.requests, "Session", lambda: Session({}))
    with pytest.raises(cf_worker.WorkerUnavailable):
        with cf_worker.hold(): pass


def test_timeout_targets_own_prompt_and_persists_status(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cf_workflows, "interrupt", calls.append)
    job = {"prompt_id": "ours", "status": "enviado", "results": []}
    result = cf_workflows.collect(Session({}), tmp_path, job, timeout=0)
    assert result["status"] == "travado" and calls == ["ours"]
    assert json.loads((tmp_path / "job.json").read_text())["status"] == "travado"
    calls.clear()
    resumed = cf_workflows.collect(Session({}), tmp_path, job, timeout=0, stop_on_timeout=False)
    assert resumed["status"] == "aguardando_coleta" and not calls


def test_collect_keeps_sampler_progress_when_decoding_starts(monkeypatch, tmp_path):
    seen = []
    session = Session({})
    monkeypatch.setattr(cf_workflows, "queue_state", lambda *_: ("running", 0))
    monkeypatch.setattr(cf_workflows, "persist", lambda *_: None)

    def events(socket, delay, prompt_id, graph, say):
        say(.63, desc="passo 12/20")
        say(.25, desc="CreateVideo")
        session.data = {"ours": {"outputs": {}}}
        return True

    monkeypatch.setattr(cf_workflows, "wait_events", events)
    cf_workflows.collect(session, tmp_path, dict(prompt_id="ours", results=[]), 5,
                         progress=lambda f, desc: seen.append((f, desc)), socket=object())
    assert seen[-3:-1] == [(.63, "passo 12/20"), (.63, "CreateVideo")]
