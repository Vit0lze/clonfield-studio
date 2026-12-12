"""Cancellation reaches Remotion and removes incomplete render artifacts."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import cf_factory
from cf_jobs import JobError


@pytest.fixture
def renderer(tmp_path_factory):
    if cf_factory._state['data'] is None:
        cf_factory.configure(tmp_path_factory.mktemp('factory-cancel'))
    from factory.stages import render
    return render


def test_render_cancel_kills_group_and_cleans_files(renderer, tmp_path, monkeypatch):
    render = renderer
    work = tmp_path / 'work'
    work.mkdir()
    templates = tmp_path / 'templates'
    templates.mkdir()
    episode = SimpleNamespace(dir=tmp_path, slug='sample', format={'template': 'Demo'}, work=lambda: work)
    monkeypatch.setattr(render, 'timeline', lambda ep: {'duration': 1})
    monkeypatch.setattr(render, 'gather_template', lambda ep: templates)
    monkeypatch.setattr(render.shutil, 'which', lambda name: name)
    events = []

    class Process:
        pid = 12345
        stopped = False
        def wait(self, timeout=None):
            if not self.stopped:
                (tmp_path / 'out' / 'sample.raw.mp4').write_bytes(b'partial')
                raise subprocess.TimeoutExpired('npx', timeout)
            return -15
        def poll(self):
            return -15 if self.stopped else None

    process = Process()
    monkeypatch.setattr(render.subprocess, 'Popen', lambda *a, **k: process)
    def killpg(pid, sig):
        events.append((pid, sig))
        process.stopped = True
    monkeypatch.setattr(render.os, 'killpg', killpg)
    checks = 0
    def check():
        nonlocal checks
        checks += 1
        if checks >= 3:
            raise JobError('Cancelado por você.', 'cancelado')

    with pytest.raises(JobError) as error:
        render.run(episode, {}, check=check)
    assert error.value.status == 'cancelado'
    assert events and events[0][0] == process.pid
    assert not templates.exists()
    assert not (tmp_path / 'out' / 'sample.raw.mp4').exists()


def test_render_cancel_stops_child_that_ignores_term(renderer, tmp_path, monkeypatch):
    ready = tmp_path / 'child'
    child = '''
import os, pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(30)
'''
    parent = 'import subprocess, sys; subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]]).wait()'
    monkeypatch.setattr(renderer, 'RENDER', tmp_path)
    deadline = time.monotonic() + 5

    def check():
        if ready.exists() and ready.stat().st_size:
            raise JobError('Cancelado por você.', 'cancelado')
        if time.monotonic() > deadline:
            pytest.fail('O subprocesso não iniciou.')

    try:
        with pytest.raises(JobError, match='Cancelado'):
            renderer._render_process([sys.executable, '-c', parent, child, str(ready)], os.environ.copy(), check)
        pid = int(ready.read_text())
        stat = Path(f'/proc/{pid}/stat')
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                state = stat.read_text().rsplit(')', 1)[1].split()[0]
            except FileNotFoundError:
                break
            if state == 'Z':
                break
            time.sleep(.02)
        else:
            pytest.fail('Um subprocesso continuou ativo após o cancelamento.')
    finally:
        if ready.exists() and ready.stat().st_size:
            try:
                os.kill(int(ready.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_cancel_after_audio_preserves_previous_final(renderer, tmp_path, monkeypatch):
    work = tmp_path / 'work'
    work.mkdir()
    templates = tmp_path / 'templates'
    templates.mkdir()
    out = tmp_path / 'out'
    out.mkdir()
    previous = out / 'sample.mp4'
    previous.write_bytes(b'previous export')
    episode = SimpleNamespace(dir=tmp_path, slug='sample', format={'template': 'Demo'}, beats={}, work=lambda: work)
    monkeypatch.setattr(renderer, 'timeline', lambda _: {'duration': 1, 'mode': 'drawn'})
    monkeypatch.setattr(renderer, 'gather_template', lambda _: templates)
    monkeypatch.setattr(renderer, '_render_process', lambda *_: (out / 'sample.raw.mp4').write_bytes(b'raw'))
    monkeypatch.setattr(renderer.formats, 'keys', lambda *_: [])
    monkeypatch.setattr(renderer.library, 'pick', lambda *_: None)
    monkeypatch.setattr(renderer.audio, 'has_audio', lambda _: True)
    monkeypatch.setattr(renderer.audio, 'loudness', lambda _, final: final.write_bytes(b'new export'))

    def check():
        if (out / 'sample.final.mp4').is_file():
            raise JobError('Cancelado por você.', 'cancelado')

    with pytest.raises(JobError, match='Cancelado'):
        renderer.run(episode, {}, check=check)
    assert previous.read_bytes() == b'previous export'
    assert list(out.iterdir()) == [previous]
    assert not templates.exists()
