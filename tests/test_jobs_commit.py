"""Cancellation and successful publication have one linearization point."""
import threading
import time

import cf_jobs


def wait_final(job):
    deadline = time.monotonic() + 5
    while job.status not in cf_jobs.FINAL and time.monotonic() < deadline:
        time.sleep(.01)
    assert job.status in cf_jobs.FINAL


def test_cancel_wins_during_publish(tmp_path, monkeypatch):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=1)
    entered, resume, cancelled = threading.Event(), threading.Event(), threading.Event()
    original = manager._publish
    def blocked(job, files):
        entered.set()
        assert resume.wait(5)
        return original(job, files)
    monkeypatch.setattr(manager, '_publish', blocked)
    def runner(ctx):
        path = ctx.out_dir / 'result.png'
        path.write_bytes(b'image')
        return [path]
    job = manager.submit('test', 'test', {}, 'cpu', runner, on_cancel=lambda _: cancelled.set())
    assert entered.wait(5)
    assert manager.cancel(job.id) is True
    resume.set()
    wait_final(job)
    assert job.status == 'cancelado' and not job.results and cancelled.wait(5)


def test_explicit_commit_wins_and_is_idempotent(tmp_path):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=1)
    committed, resume = threading.Event(), threading.Event()
    def runner(ctx):
        ctx.commit()
        ctx.commit()
        committed.set()
        assert resume.wait(5)
        return cf_jobs.Effect('saved')
    job = manager.submit('test', 'test', {}, 'cpu', runner)
    assert committed.wait(5)
    assert job.status == 'executando' and manager.cancel(job.id) is False
    resume.set()
    wait_final(job)
    assert job.status == 'concluído' and job.message == 'saved'
