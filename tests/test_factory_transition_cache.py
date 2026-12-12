"""Interrupted and incomplete RIFE output must never be reused as a transition."""
import subprocess

import pytest

import cf_factory


@pytest.fixture
def transitions(tmp_path_factory):
    if cf_factory._state['data'] is None:
        cf_factory.configure(tmp_path_factory.mktemp('factory-transition'))
    from factory.stages import transitions
    return transitions


def test_failed_rebuild_and_missing_frame_are_recomputed(tmp_path, monkeypatch, transitions):
    class Episode:
        def work(self, *parts):
            path = tmp_path.joinpath(*parts)
            path.mkdir(parents=True, exist_ok=True)
            return path

    ep = Episode()
    frame_dir = ep.work('frames')
    first, second = frame_dir / '01-916.png', frame_dir / '02-916.png'
    first.write_bytes(b'first')
    second.write_bytes(b'original')
    output = ep.work('rife', '01-02')
    calls = []

    def rife(command, **kwargs):
        calls.append(command)
        target = command[command.index('-o') + 1]
        from pathlib import Path
        target = Path(target)
        (target / '00000001.jpg').write_bytes(b'frame')
        if len(calls) == 2:
            raise subprocess.CalledProcessError(1, command)
        for n in range(2, transitions.FRAMES_PER_PAIR + 1):
            (target / f'{n:08d}.jpg').write_bytes(b'frame')

    monkeypatch.setattr(transitions.subprocess, 'run', rife)
    profile = {'rife': str(tmp_path / 'rife')}
    transitions.run(ep, profile)
    transitions.run(ep, profile)
    assert len(calls) == 1
    second.write_bytes(b'changed')
    with pytest.raises(subprocess.CalledProcessError):
        transitions.run(ep, profile)
    assert not (output / 'done').exists()
    second.write_bytes(b'original')
    transitions.run(ep, profile)
    assert len(calls) == 3
    (output / '00000007.jpg').unlink()
    transitions.run(ep, profile)
    assert len(calls) == 4
    assert all((output / f'{n:08d}.jpg').is_file() for n in range(1, transitions.FRAMES_PER_PAIR + 1))


def test_success_exit_with_incomplete_output_is_not_cached(tmp_path, monkeypatch, transitions):
    class Episode:
        def work(self, *parts):
            path = tmp_path.joinpath(*parts)
            path.mkdir(parents=True, exist_ok=True)
            return path

    ep = Episode()
    for name in ('01-916.png', '02-916.png'):
        (ep.work('frames') / name).write_bytes(name.encode())
    monkeypatch.setattr(transitions.subprocess, 'run', lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match='Incomplete RIFE transition'):
        transitions.run(ep, {'rife': str(tmp_path / 'rife')})
    assert not (ep.work('rife', '01-02') / 'done').exists()
