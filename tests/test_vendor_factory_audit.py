"""Standalone vendored Factory regressions, without server or network."""
import json
import threading

import pytest

import cf_factory

@pytest.fixture(scope="module", autouse=True)
def factory_environment(tmp_path_factory):
    if cf_factory._state["data"] is None:
        cf_factory.configure(tmp_path_factory.mktemp("factory-standalone"))


def test_concurrent_episode_reservations_are_unique(tmp_path, monkeypatch):
    from factory.studio import store

    monkeypatch.setattr(store, "EPISODES", tmp_path)
    gate = threading.Barrier(8)
    results = []
    def reserve():
        gate.wait(timeout=5)
        results.append(store.reserve_slug("same title"))
    threads = [threading.Thread(target=reserve) for _ in range(8)]
    for thread in threads: thread.start()
    for thread in threads: thread.join(5)
    assert len(results) == len(set(results)) == 8
    assert all((tmp_path / slug).is_dir() for slug in results)


def test_format_validation_exception_restores_previous_version(tmp_path, monkeypatch):
    from factory.studio import formats

    own, shipped = tmp_path / "own", tmp_path / "shipped"
    own.mkdir()
    shipped.mkdir()
    old = own / "custom"
    old.mkdir()
    (old / "marker.txt").write_text("original")
    monkeypatch.setattr(formats, "OWN_FORMATS", own)
    monkeypatch.setattr(formats, "FORMATS", shipped)
    monkeypatch.setattr(formats, "_declared", lambda _: [])
    monkeypatch.setattr(formats, "_files", lambda _: [])
    def fail(_): raise json.JSONDecodeError("invalid example", "x", 0)
    monkeypatch.setattr(formats, "_scripts", fail)
    with pytest.raises(json.JSONDecodeError):
        formats.save("custom", {"marker.txt": "replacement"})
    assert (old / "marker.txt").read_text() == "original"
    assert not (own / ".old-custom").exists()


def test_cancel_during_spawn_signals_registered_child(monkeypatch):
    from factory import jobs

    created, release, signalled = threading.Event(), threading.Event(), threading.Event()
    job_id = 999991
    class Output:
        def __iter__(self):
            assert signalled.wait(5)
            return iter(())
    class Process:
        pid = 424242
        stdout = Output()
        returncode = 0
        def poll(self): return None
        def wait(self): return 0
        def terminate(self): signalled.set()
    def popen(*args, **kwargs):
        created.set()
        assert release.wait(5)
        return Process()
    monkeypatch.setattr(jobs.subprocess, "Popen", popen)
    monkeypatch.setattr(jobs.os, "killpg", lambda *args: signalled.set())
    monkeypatch.setattr(jobs, "_update", lambda *a, **k: None)
    monkeypatch.setattr(jobs, "get", lambda _: {"status": "running"})
    outcome = []
    def execute():
        try: jobs.run_stages(job_id, "episode", ["render"], lambda _: None)
        except InterruptedError: outcome.append("cancelled")
    runner = threading.Thread(target=execute)
    runner.start()
    assert created.wait(5)
    canceller = threading.Thread(target=lambda: jobs.cancel(job_id))
    canceller.start()
    release.set()
    canceller.join(5)
    runner.join(5)
    jobs._cancelled.discard(job_id)
    assert not runner.is_alive() and not canceller.is_alive()
    assert signalled.is_set() and outcome == ["cancelled"]
