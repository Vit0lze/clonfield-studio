"""FaceFusion invocation work directories belong to one call only."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
import cf_faceswap


def test_parallel_invocations_use_separate_workspaces_and_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(cf_faceswap, 'installed', lambda path: True)
    barrier = Barrier(2)
    used = []
    def run_owned(path, sources, target, output, work, check, on_line, timeout, options):
        args = cf_faceswap.command(path, sources, target, output, temp=work / 'tmp', jobs=work / 'jobs')
        temp, jobs = Path(args[args.index('--temp-path') + 1]), Path(args[args.index('--jobs-path') + 1])
        temp.mkdir()
        jobs.mkdir()
        used.append((work, temp, jobs))
        barrier.wait(timeout=5)
        assert (work / 'tmp').exists() and (work / 'jobs').exists()
        return Path(output)
    monkeypatch.setattr(cf_faceswap, '_run_owned', run_owned)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(cf_faceswap.run, tmp_path, ['face.png'], 'same.mp4', tmp_path / f'{n}.mp4') for n in range(2)]
        for future in futures: future.result(timeout=10)
    assert used[0][0] != used[1][0]
    assert all(not work.exists() for work, _, _ in used)


def test_cancel_cleans_only_owned_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(cf_faceswap, 'installed', lambda path: True)
    sibling = tmp_path / '.facefusion-other'
    sibling.mkdir()
    (sibling / 'keep').write_text('active')
    owned = []
    def run_owned(path, sources, target, output, work, check, on_line, timeout, options):
        owned.append(work)
        (work / 'partial').write_text('partial')
        raise RuntimeError('cancelled')
    monkeypatch.setattr(cf_faceswap, '_run_owned', run_owned)
    with pytest.raises(RuntimeError, match='cancelled'):
        cf_faceswap.run(tmp_path, ['face.png'], 'target.mp4', tmp_path / 'out.mp4')
    assert not owned[0].exists()
    assert (sibling / 'keep').read_text() == 'active'
