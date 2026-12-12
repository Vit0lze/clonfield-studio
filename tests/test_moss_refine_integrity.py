"""MOSS weights must match their pin; quality checks use displayed image orientation."""
import hashlib

import pytest
from PIL import Image

import cf_moss
import cf_refine
import cf_workflows


def test_moss_preserves_and_rejects_existing_wrong_weight(tmp_path, monkeypatch):
    monkeypatch.setenv('CLONFIELD_COMFY_MODELS', str(tmp_path))
    monkeypatch.setattr(cf_workflows, 'require_nodes', lambda *args: None)  # isolate file checks from ComfyUI
    target = tmp_path / 'diffusion_models' / 'weight.safetensors'
    target.parent.mkdir()
    target.write_bytes(b'corrupt')
    sha = hashlib.sha256(b'correct').hexdigest()[:10]
    monkeypatch.setattr(cf_moss, 'files_for', lambda _: [('diffusion_models', 'weight.safetensors', 7, sha)])
    with pytest.raises(ValueError, match='SHA-256'):
        cf_moss.prepare(None, {}, None, mode='generate')
    assert target.read_bytes() == b'corrupt'


def test_quality_size_uses_exif_transposed_dimensions(tmp_path):
    image = Image.new('RGB', (12, 20), 'red')
    exif = image.getexif()
    exif[274] = 6
    path = tmp_path / 'portrait.jpg'
    image.save(path, exif=exif)
    verdict, = cf_refine.judge(path, {'size': (20, 12)}, ['size'])
    assert verdict.status == cf_refine.PASS
