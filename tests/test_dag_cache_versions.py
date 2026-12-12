"""Immutable DAG cache versions keep prior runs' output paths usable."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import cf_dag as dag


def artifact(path):
    return {'type': 'image', 'path': str(path), 'value': None}


def test_concurrent_publication_and_forced_result_preserve_old_paths(tmp_path):
    env = dag.Env(tmp_path, tmp_path / 'out', None, None)
    cap = SimpleNamespace(id='sample', version='1')
    one, two, newer = (tmp_path / p for p in ('one.png', 'two.png', 'new.png'))
    for p, data in ((one, b'one'), (two, b'two'), (newer, b'forced')):
        p.write_bytes(data)
    barrier = threading.Barrier(2)
    def publish(path):
        barrier.wait(timeout=5)
        return dag.store(env, 'a' * 64, cap, {'image': artifact(path)}, 0)['image']['path']
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(publish, one)
        b = pool.submit(publish, two)
        first, second = a.result(timeout=10), b.result(timeout=10)
    assert first == second
    prior = Path(first).read_bytes()
    current = dag.store(env, 'a' * 64, cap, {'image': artifact(newer)}, 0, force=True)['image']['path']
    assert current != first and Path(current).read_bytes() == b'forced'
    assert Path(first).read_bytes() == prior
    assert dag.load_cached(env, 'a' * 64)['image']['path'] == current


def test_legacy_cache_is_readable_and_force_keeps_its_path(tmp_path):
    env = dag.Env(tmp_path, tmp_path / 'out', None, None)
    digest = 'b' * 64
    old = env.cache / digest
    (old / 'out').mkdir(parents=True)
    (old / 'out' / 'image.png').write_bytes(b'old')
    (old / 'meta.json').write_text(json.dumps({'outputs': {'image': {'type': 'image', 'file': 'image.png'}}}))
    old_path = dag.load_cached(env, digest)['image']['path']
    fresh = tmp_path / 'fresh.png'
    fresh.write_bytes(b'new')
    cap = SimpleNamespace(id='sample', version='1')
    result = dag.store(env, digest, cap, {'image': artifact(fresh)}, 0, force=True)
    assert Path(old_path).read_bytes() == b'old'
    assert Path(result['image']['path']).read_bytes() == b'new'
