"""Cache stages serialize matching targets, but unrelated targets can progress."""
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

import cf_cinema as cinema


def test_same_key_builds_once_and_other_keys_run_in_parallel(tmp_path):
    first_started, release, other_done = threading.Event(), threading.Event(), threading.Event()
    reports = [[], [], []]
    def stage(path, report, block=False):
        def build(part):
            if block:
                first_started.set()
                assert release.wait(10)
            else:
                other_done.set()
            return ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '0.1', '-c:a', 'pcm_f32le', '-f', 'wav', part]
        return cinema._step(path, 'key', build, None, report, path.name)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(stage, tmp_path / 'same.wav', reports[0], True)
        assert first_started.wait(5)
        second = pool.submit(stage, tmp_path / 'same.wav', reports[1])
        other = pool.submit(stage, tmp_path / 'other.wav', reports[2])
        try:
            assert other_done.wait(5)
            assert other.result(timeout=10) is True
        finally:
            release.set()
        assert first.result(timeout=10) is True
        assert second.result(timeout=10) is False
    assert reports[0][0]['status'] == 'rendered'
    assert reports[1][0]['status'] == 'reused'
    assert not list(tmp_path.glob('*.part'))


def test_failed_stage_cleans_partial_and_never_stamps(tmp_path):
    output = tmp_path / 'bad.wav'
    def broken(part):
        part.write_text('incomplete')
        raise ValueError('failed')
    with pytest.raises(ValueError, match='failed'):
        cinema._step(output, 'key', broken, None, [], 'bad')
    assert not output.exists()
    assert not output.with_name(output.name + '.part').exists()
    assert not output.with_name(output.name + '.key').exists()


def test_valid_but_short_cached_mp4_is_rebuilt(tmp_path):
    timeline = {'schema': 'Timeline.v1', 'name': 'repair', 'size': [160, 160], 'fps': 24,
                'video': [{'id': 'plate', 'src': {'color': 'red'}, 'dur': 1}]}
    output = tmp_path / 'out'
    original = cinema.render(timeline, tmp_path, output)
    cache = tmp_path / 'cinema' / 'cache'
    segment = cache / 'segments' / (original['segments'][0]['key'] + '.mp4')
    picture = cache / next(step['file'] for step in original['steps'] if step['step'] == 'picture')
    for target in (segment, picture):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=blue:s=160x160:r=24:d=0.5',
                        '-c:v', 'libx264', str(target)], check=True)
        assert target.with_name(target.name + '.key').exists()
    fixed = cinema.render(timeline, tmp_path, output)
    assert {'video:plate', 'picture'} <= set(fixed['rendered'])
    for path in (segment, picture, output / fixed['film']['file']):
        cinema._check_video(path, 24, 160, 160, 24)
    assert fixed['segments'][0]['sha256'] == original['segments'][0]['sha256']
    assert fixed['rendered'] and not cinema.render(timeline, tmp_path, output)['rendered']
    segment.with_name(segment.name + '.key').write_bytes(b'\xff')
    assert 'video:plate' in cinema.render(timeline, tmp_path, output)['rendered']


def test_cancelled_mux_cleans_temporary_without_replacing_last_film(tmp_path, monkeypatch):
    timeline = {'schema': 'Timeline.v1', 'name': 'shot', 'size': [160, 160], 'video': [
        {'id': 'fill', 'src': {'color': 'green'}, 'dur': .5},
    ]}
    output = tmp_path / 'out'
    cinema.render(timeline, tmp_path, output)
    film = output / 'shot.mp4'
    before = film.read_bytes()
    run = cinema._run

    def interrupted(args, *options, **kw):
        if args[-1].parent == output:
            args[-1].write_bytes(b'partial')
            raise cinema.Cancelled('cancelado')
        return run(args, *options, **kw)

    monkeypatch.setattr(cinema, '_run', interrupted)
    with pytest.raises(cinema.Cancelled, match='cancelado'):
        cinema.render(timeline, tmp_path, output)
    assert film.read_bytes() == before
    assert not list(output.glob('*.part'))


def _process_stage(path, started, release, queue):
    """Standalone process; a fake encoder makes synchronization deterministic."""
    import cf_cinema
    def run(args, control, max_bytes=None):
        part = args[0]
        part.write_bytes(b'complete')
        started.set()
        if not release.wait(15):
            raise RuntimeError('timed out')
    cf_cinema._run = run
    try:
        made = cf_cinema._step(path, 'shared-key', lambda part: [part], None, [], 'stage')
        queue.put(('ok', made))
    except Exception as exc:
        queue.put(('error', repr(exc)))


def test_processes_serialize_and_reuse_cache(tmp_path):
    import multiprocessing as mp
    ctx = mp.get_context('spawn')
    started, release, second_started = ctx.Event(), ctx.Event(), ctx.Event()
    queue = ctx.Queue()
    path = tmp_path / 'shared.mp4'
    a = ctx.Process(target=_process_stage, args=(path, started, release, queue))
    b = ctx.Process(target=_process_stage, args=(path, second_started, release, queue))
    a.start()
    try:
        assert started.wait(10)
        b.start()
        assert not second_started.wait(.5)
        release.set()
        a.join(10)
        b.join(10)
        assert a.exitcode == b.exitcode == 0
        assert sorted([queue.get(timeout=3), queue.get(timeout=3)]) == [('ok', False), ('ok', True)]
        assert path.read_bytes() == b'complete'
    finally:
        release.set()
        for process in (a, b):
            if process.is_alive():
                process.terminate()
                process.join()


def test_crashed_writer_part_is_not_reused_or_deleted(tmp_path):
    import multiprocessing as mp
    ctx = mp.get_context('spawn')
    started, release, next_started, next_release = (ctx.Event() for _ in range(4))
    queue = ctx.Queue()
    path = tmp_path / 'shared.mp4'
    dead = ctx.Process(target=_process_stage, args=(path, started, release, queue))
    retry = ctx.Process(target=_process_stage, args=(path, next_started, next_release, queue))
    dead.start()
    try:
        assert started.wait(10)
        abandoned, = tmp_path.glob('*.part')
        dead.terminate()
        dead.join(10)
        retry.start()
        assert next_started.wait(10)
        assert abandoned.exists()
        next_release.set()
        retry.join(10)
        assert retry.exitcode == 0
        assert queue.get(timeout=3) == ('ok', True)
        assert path.read_bytes() == b'complete'
        assert abandoned.exists()
    finally:
        next_release.set()
        for process in (dead, retry):
            if process.is_alive():
                process.terminate()
                process.join()
