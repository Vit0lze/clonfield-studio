"""Jobs remain usable across transient snapshot and cleanup failures."""
import json
import threading
import time
from pathlib import Path

import cf_jobs


def test_double_disk_failure_does_not_escape_and_indicator_recovers(tmp_path, monkeypatch):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=0)
    job = cf_jobs.Job('test', 'test', {}, 'cpu')
    job.update(message='Original message')
    write, unlink = Path.write_text, Path.unlink
    def fail_write(path, *args, **kwargs):
        if path.suffix == '.tmp': raise OSError('disk full')
        return write(path, *args, **kwargs)
    def fail_unlink(path, *args, **kwargs):
        if path.suffix == '.tmp': raise PermissionError('cannot clean')
        return unlink(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'write_text', fail_write)
        patch.setattr(Path, 'unlink', fail_unlink)
        manager._save(job)
    assert job.snapshot()['persistence_warning'] is True
    assert job.message == 'Original message'
    manager._save(job)
    assert job.snapshot()['persistence_warning'] is False
    persisted = json.loads((manager.store / f'{job.id}.json').read_text())
    assert persisted['persistence_warning'] is False and persisted['message'] == 'Original message'


def test_failure_in_worker_save_does_not_kill_cpu_lane(tmp_path, monkeypatch):
    manager = cf_jobs.Manager(tmp_path, cpu_workers=1)
    write, unlink = Path.write_text, Path.unlink
    failure = threading.Event()
    def fail_worker_write(path, *args, **kwargs):
        if path.suffix == '.tmp' and threading.current_thread().name.startswith('cf-cpu-') and not failure.is_set():
            failure.set()
            raise OSError('disk full')
        return write(path, *args, **kwargs)
    def fail_cleanup(path, *args, **kwargs):
        if path.suffix == '.tmp': raise PermissionError('cleanup failed')
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', fail_worker_write)
    monkeypatch.setattr(Path, 'unlink', fail_cleanup)
    first = manager.submit('test', 'first', {}, 'cpu', lambda ctx: cf_jobs.Effect('one'))
    second = manager.submit('test', 'second', {}, 'cpu', lambda ctx: cf_jobs.Effect('two'))
    deadline = time.monotonic() + 5
    while second.status not in cf_jobs.FINAL and time.monotonic() < deadline:
        time.sleep(.01)
    assert failure.is_set() and first.status == second.status == 'concluído'
    assert not first.persistence_warning and not second.persistence_warning
