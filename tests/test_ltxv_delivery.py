"""LTX delivery uses the same take contract as Wan, without a real worker."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import cf_apps
import cf_ltxv
import cf_wan


def test_ltx_records_effective_seed_before_worker_mutation_and_retake(tmp_path, monkeypatch):
    seeds = iter([814, 271, 271])
    seen = []
    def build(_info, mode, prompt, seconds, fps, width, height, steps, cfg, seed, **_):
        spec = cf_ltxv.T2V
        seed = next(seeds) if seed < 0 else seed
        return {spec['sampler']: {'inputs': {'noise_seed': seed, 'cfg': cfg}},
                spec['latent']: {'inputs': {'width': width, 'height': height, 'length': 9}},
                spec['video']: {'inputs': {'fps': fps}},
                spec['positive']: {'inputs': {'text': prompt}},
                'upload': {'inputs': {'image': 'entrada.png'}}}
    monkeypatch.setattr(cf_ltxv, 'build', build)
    class Session:
        trust_env = False
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, *args, **kwargs): return SimpleNamespace(json=lambda: {})
    import requests
    monkeypatch.setattr(requests, 'Session', Session)
    def run(graph, out_dir, progress, **kwargs):
        seen.append(graph['upload']['inputs']['image'])
        graph['upload']['inputs']['image'] = 'random-worker-upload.png'
        folder = Path(out_dir) / str(len(seen))
        folder.mkdir()
        output = folder / 'video.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=768x512:r=8',
                        '-frames:v', '9', '-c:v', 'libx264', '-threads', '1', str(output)], check=True)
        return [output]
    monkeypatch.setattr(cf_apps.workflows, 'run', run)
    monkeypatch.setattr(cf_apps, 'collect_job', lambda ctx, job: job)
    class Job:
        app = 'text2video'
        params = {}
        require_all_files = False
        def update(self, **fields):
            for key, value in fields.items(): setattr(self, key, value)
    ctx = SimpleNamespace(job=Job(), out_dir=tmp_path, check=lambda: None,
                          progress=lambda *a, **k: None, control=None)
    params = {'mode': cf_wan.TEXT_MODE, 'prompt': 'A detailed landscape with motion.', 'fps': 8,
              'steps': 30, 'seconds': 1, 'seed': -1, 'variations': 2}
    cf_apps.run_ltxv(ctx, params, SimpleNamespace())
    takes = ctx.job.params['_video_takes']
    assert [t['seed'] for t in takes] == [814, 271]
    assert all(t['status'] == 'ok' and t['actual']['frames'] == 9 for t in takes)
    assert all(t["motion_review"]["pairs"] == 8 for t in takes)
    assert seen == ['entrada.png', 'entrada.png']
    previous_hash = takes[1]['graph_sha256']
    cf_apps.run_ltxv(ctx, {**params, 'variations': 1, 'seed': 271}, SimpleNamespace())
    assert ctx.job.params['_video_takes'][0]['graph_sha256'] == previous_hash
