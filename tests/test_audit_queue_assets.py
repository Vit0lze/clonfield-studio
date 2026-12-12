"""Small regression tests for persistent asset indexes and job cancellation."""
import json
import threading
import time

import pytest

import cf_asset_graph as assets
import cf_jobs


def test_corrupt_index_is_never_replaced_on_publication(tmp_path):
    media = tmp_path / 'media'
    media.mkdir()
    source = media / 'image.png'
    source.write_bytes(b'not empty')
    index = tmp_path / 'assets' / 'index.json'
    index.parent.mkdir()
    for content in ('{broken', '[]', '{"assets": [] , "versions": {}}'):
        index.write_text(content)
        with pytest.raises(assets.InvalidIndex, match='índice|Índice'):
            assets.publish(tmp_path, source, [media], kind='image')
        assert index.read_text() == content
    assert not (index.parent / 'blobs').exists()


def test_queued_cancel_discards_runner_and_clear_does_not_interrupt_foreign_work(tmp_path, monkeypatch):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=0)
    job = manager.submit('test', 'queued', {}, 'cpu', lambda ctx: None)
    monkeypatch.setattr(cf_jobs.workflows, 'clear_orphans', lambda: pytest.fail('interrupted foreign job'))
    assert manager.clear_queue() == 1
    assert job.status == 'cancelado' and job.id not in manager.runners
    assert json.loads((manager.store / f'{job.id}.json').read_text())['status'] == 'cancelado'


def test_cancel_during_gpu_preparation_never_starts_runner(tmp_path):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=0)
    started, release, called = threading.Event(), threading.Event(), threading.Event()
    def prepare():
        started.set()
        assert release.wait(5)
        return True
    manager.before_gpu = prepare
    job = manager.submit('test', 'gpu', {}, 'gpu', lambda ctx: called.set())
    assert started.wait(5)
    assert manager.cancel(job.id)
    release.set()
    deadline = time.monotonic() + 5
    while job.status not in cf_jobs.FINAL and time.monotonic() < deadline:
        time.sleep(.01)
    assert job.status == 'cancelado' and not called.is_set()


def test_gpu_gate_excludes_planner_and_cancelled_waiter(tmp_path):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=0)
    called = threading.Event()
    with manager.gpu_gate:
        job = manager.submit('test', 'gpu', {}, 'gpu', lambda ctx: called.set())
        deadline = time.monotonic() + 5
        while job.status != 'executando' and time.monotonic() < deadline:
            time.sleep(.01)
        assert job.status == 'executando' and not manager.gpu_active
        assert manager.cancel(job.id)
    deadline = time.monotonic() + 5
    while job.status not in cf_jobs.FINAL and time.monotonic() < deadline:
        time.sleep(.01)
    assert job.status == 'cancelado' and not called.is_set()


def test_runner_systemexit_keeps_lane_alive_and_preserves_result_message(tmp_path):
    import time

    import cf_jobs

    manager = cf_jobs.Manager(tmp_path, cpu_workers=1)

    def refuse(_):
        raise SystemExit("Componente opcional não instalado")

    def success(ctx):
        output = tmp_path / "output.png"
        output.write_bytes(b"media")
        ctx.job.update(message="A etapa de acabamento foi aplicada.")
        return [output]

    failed = manager.submit("one", "Um", {}, "cpu", refuse)
    finished = manager.submit("two", "Dois", {}, "cpu", success)
    deadline = time.monotonic() + 5
    while finished.finished is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert failed.status == "falhou" and "Componente opcional" in failed.message
    assert finished.status == "concluído" and finished.message == "A etapa de acabamento foi aplicada."
