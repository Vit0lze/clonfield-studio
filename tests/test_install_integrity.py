"""Existing model files and interrupted renderer installation remain verifiable."""
import hashlib
import subprocess

import pytest

import cf_assets
import cf_civitai
import cf_factory
import cf_upscale


def test_upscaler_rejects_existing_wrong_checksum(tmp_path):
    name = next(name for name, spec in cf_upscale.MODELS.items() if spec['sha256'])
    weight = tmp_path / 'upscalers' / cf_upscale.MODELS[name]['file']
    weight.parent.mkdir()
    weight.write_bytes(b'corrupt existing model')
    with pytest.raises(ValueError, match='SHA-256'):
        cf_upscale.load(name, tmp_path)
    assert weight.read_bytes() == b'corrupt existing model'


def test_assets_existing_file_verified_against_metadata(tmp_path, monkeypatch):
    # Metadata server deliberately scripted; actual file and hash checks are real.
    metadata = {'files': [{'name': 'sample.safetensors', 'type': 'Model', 'primary': True,
                           'hashes': {'SHA256': hashlib.sha256(b'expected').hexdigest()}}], 'model': {'type': 'Checkpoint'}}
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def json(self): return metadata
    monkeypatch.setattr(cf_assets, 'request', lambda *args, **kwargs: Response())
    dest = tmp_path / 'civitai' / 'models' / '123-sample.safetensors'
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b'wrong')
    with pytest.raises(ValueError, match='SHA-256'):
        cf_assets.fetch(None, {'version': 123}, None, tmp_path)
    assert dest.read_bytes() == b'wrong'


def test_civitai_existing_workflow_does_not_gain_false_manifest(tmp_path):
    entry = {'role': 'Workflow', 'version': 1, 'file': 2, 'preset': 'x', 'name': 'test.json',
             'sha256': hashlib.sha256(b'expected').hexdigest()}
    dest = cf_civitai.asset_path(entry, tmp_path)
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b'wrong')
    with pytest.raises(ValueError, match='SHA-256'):
        cf_civitai.install(entry, tmp_path)
    assert dest.read_bytes() == b'wrong'
    assert not (tmp_path / 'inventory').exists()


def test_failed_npm_install_is_retried_despite_node_modules(tmp_path, monkeypatch):
    # Simulate interrupted npm explicitly; filesystem and marker operations are real.
    monkeypatch.setattr(cf_factory, 'data', lambda: tmp_path)
    monkeypatch.setattr(cf_factory.shutil, 'which', lambda name: '/usr/bin/npm')
    calls = []
    def npm(args, cwd, **kwargs):
        calls.append(args)
        (cwd / 'node_modules').mkdir(exist_ok=True)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(cf_factory.subprocess, 'run', npm)
    with pytest.raises(subprocess.CalledProcessError):
        cf_factory.ensure_render()
    assert not (tmp_path / 'render' / '.clonfield-render-ready').exists()
    target = cf_factory.ensure_render()
    assert len(calls) == 2 and calls[1][1] == 'ci'
    assert (target / '.clonfield-render-ready').is_file()
    cf_factory.ensure_render()
    assert len(calls) == 2
