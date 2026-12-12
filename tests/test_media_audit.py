"""Regressions for model integrity and timestamp-preserving video assembly."""
import array
import hashlib
import math
import subprocess

import pytest

import cf_audio
import cf_finish


def test_audio_weights_sha_rejects_same_sized_corruption(tmp_path, monkeypatch):
    monkeypatch.setenv('CLONFIELD_COMFY_MODELS', str(tmp_path))
    monkeypatch.setattr(cf_audio, 'require_nodes', lambda *args: None)  # no Comfy server for this file validation
    expected = b'correct'
    target = tmp_path / 'checkpoints' / 'test.safetensors'
    target.parent.mkdir()
    target.write_bytes(b'corrupt')
    monkeypatch.setattr(cf_audio, 'files_for', lambda _: [('checkpoints', 'test.safetensors', len(expected), hashlib.sha256(expected).hexdigest()[:10])])
    with pytest.raises(ValueError, match='SHA-256'):
        cf_audio.prepare(None, {}, None)
    assert target.read_bytes() == b'corrupt'


def test_video_sequence_preserves_delayed_audio(tmp_path):
    def ff(*args):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)
    first, second = tmp_path / 'first.mp4', tmp_path / 'second.mp4'
    ff('-f', 'lavfi', '-i', 'color=c=red:s=160x120:r=24:d=1.5', '-itsoffset', '0.5',
       '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=1', '-map', '0:v', '-map', '1:a',
       '-c:v', 'libx264', '-c:a', 'aac', '-t', '1.5', first)
    ff('-f', 'lavfi', '-i', 'color=c=blue:s=160x120:r=24:d=0.5', '-c:v', 'libx264', second)
    path, _ = cf_finish.video_sequence([first, second], '', 'Paisagem · 16:9', 'Preencher', False, tmp_path)
    def rms(start, duration):
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(start), '-t', str(duration), '-i', path,
                              '-map', '0:a:0', '-ac', '1', '-f', 'f32le', '-'], capture_output=True, check=True).stdout
        values = array.array('f', raw)
        return math.sqrt(sum(v*v for v in values) / len(values))
    assert rms(.05, .25) < .005
    assert rms(.75, .3) > .02


def test_audio_expands_prompt_before_the_gpu_job_is_submitted(tmp_path, monkeypatch):
    import asyncio
    from httpx import ASGITransport, AsyncClient

    import cf_api
    import cf_apps
    import cf_factory
    import cf_jobs

    base = cf_factory.data().parent if cf_factory._state["data"] is not None else tmp_path
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    calls = []

    def expand(params):
        calls.append(("expanded", params["prompt"]))
        return "soft rain on a window", True

    def submit(self, app, title, params, lane, runner):
        assert calls == [("expanded", "chuva")]
        assert lane == "gpu"
        runner(None)
        return cf_jobs.Job(app, title, params, lane)

    def audio_runner(ctx, resolved, tier):
        calls.append(("render", resolved["_audio_expansion"]))

    async def immediate(fn, *args):
        return fn(*args)

    apps = cf_apps.registry()
    monkeypatch.setattr(apps["audio"], "runner", audio_runner)
    monkeypatch.setattr(cf_apps, "registry", lambda: apps)
    monkeypatch.setattr(cf_apps, "prepare_audio_prompt", expand)
    monkeypatch.setattr(cf_jobs.Manager, "submit", submit)
    monkeypatch.setattr(cf_api, "run_in_threadpool", immediate)
    app = cf_api.build_app(base, tmp_path / "outputs", lambda t: t == "pw", "secret")

    async def check():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                               headers={"Authorization": "Bearer pw"}) as client:
            response = await client.post("/clonfield/api/jobs",
                                         json={"app": "audio", "params": {"prompt": "chuva", "reprompt": True}})
            assert response.status_code == 202, response.text

    asyncio.run(check())
    assert calls[-1] == ("render", ("soft rain on a window", True))
