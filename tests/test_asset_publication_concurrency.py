"""Simultaneous publications from independent processes share one asset index."""
import multiprocessing

from PIL import Image

import cf_asset_graph as assets


def publish(base, source, ident, start):
    if not start.wait(8):
        raise RuntimeError('Publicação não iniciada no teste.')
    assets.publish(base, source, [source.parent], kind='image', producer={'kind': 'job', 'job_id': ident, 'app': 'dag'})


def test_parallel_job_origins_keep_one_blob_and_all_publications(tmp_path):
    source = tmp_path / 'shared.png'
    Image.new('RGB', (16, 16), 'red').save(source)
    original = assets.publish(tmp_path, source, [tmp_path], kind='image')
    version_id = original['version']['version_id']
    ctx = multiprocessing.get_context('spawn')
    start = ctx.Event()
    ids = ['job_first', 'job_second', 'job_third']
    processes = [ctx.Process(target=publish, args=(tmp_path, source, ident, start)) for ident in ids]
    try:
        for proc in processes:
            proc.start()
        start.set()
        for proc in processes:
            proc.join(10)
            assert proc.exitcode == 0
    finally:
        for proc in processes:
            if proc.is_alive():
                proc.terminate()
                proc.join(3)
    version = assets.get_version(tmp_path, version_id)
    assert version['producer']['kind'] == 'upload'
    assert {entry['producer']['job_id'] for entry in version['publications']} == set(ids)
    assert len(assets.list_assets(tmp_path)) == 1
    assert len(list((tmp_path / 'assets' / 'blobs').iterdir())) == 1
