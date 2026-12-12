"""Unknown prompt submission stays quarantined until verified local worker replacement."""
import pytest
import requests

import cf_seedvr2
import cf_worker
import cf_workflows


@pytest.fixture(autouse=True)
def clear_state():
    cf_worker._quarantine.update(url=None, prompt_id=None)
    cf_worker._unknown_origin["identity"] = None
    yield
    cf_worker._quarantine.update(url=None, prompt_id=None)
    cf_worker._unknown_origin["identity"] = None


class LostResponse:
    trust_env = False
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def post(self, *args, **kwargs): raise requests.Timeout("response lost")


def test_unknown_submission_requires_process_replacement(monkeypatch):
    state = {"identity": (101, 1000)}
    monkeypatch.setattr(cf_worker, "process_identity", lambda url: state["identity"])
    cf_worker.quarantine_unknown("http://127.0.0.1:8188", state["identity"])
    assert cf_worker.busy()
    with pytest.raises(cf_worker.WorkerUnavailable):
        with cf_worker.hold(): pass
    with cf_worker.reserve_idle() as allowed: assert not allowed
    state["identity"] = None
    with pytest.raises(cf_worker.WorkerUnavailable):
        with cf_worker.hold(): pass
    state["identity"] = (101, 2000)  # PID reuse alone is insufficient; start time must differ too
    with cf_worker.hold(): pass
    assert not cf_worker.busy()


def test_unknown_remote_identity_cannot_be_auto_cleared(monkeypatch):
    monkeypatch.setattr(cf_worker, "process_identity", lambda url: (1, 1))
    cf_worker.quarantine_unknown("http://remote:8188", None)
    with pytest.raises(cf_worker.WorkerUnavailable):
        with cf_worker.hold(): pass


def test_seedvr_lost_response_quarantines_without_interrupt(tmp_path, monkeypatch):
    monkeypatch.setattr(cf_worker, "process_identity", lambda url: (9, 123))
    job = {"status": "preparando"}
    with pytest.raises(requests.Timeout):
        cf_seedvr2.submit(LostResponse(), tmp_path, job, {})
    assert job["status"] == "enviando" and cf_worker.busy()
    assert cf_worker._quarantine["prompt_id"] == cf_worker._UNKNOWN_PROMPT


def test_workflow_lost_response_quarantines(tmp_path, monkeypatch):
    monkeypatch.setattr(cf_worker, "process_identity", lambda url: (9, 123))
    monkeypatch.setattr(cf_worker, "ensure_up", lambda *a, **k: True)
    monkeypatch.setattr(cf_worker, "restart_if_bloated", lambda *a, **k: False)
    monkeypatch.setattr(cf_workflows, "require_nodes", lambda *a, **k: None)
    monkeypatch.setattr(cf_workflows, "open_worker_socket", lambda *a, **k: None)
    monkeypatch.setattr(cf_workflows.requests, "Session", LostResponse)
    job = cf_workflows.run({}, tmp_path, lambda *a, **k: None)
    assert job["status"] == "envio_indeterminado" and cf_worker.busy()
    assert cf_worker._quarantine["prompt_id"] == cf_worker._UNKNOWN_PROMPT
