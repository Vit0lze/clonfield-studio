"""Catalog variants and Civitai links retain their file identities."""
import json

import pytest

import cf_loras
import cf_search


def test_colliding_lora_names_do_not_replace_bytes_or_metadata(tmp_path):
    first, second = tmp_path / 'first', tmp_path / 'second'
    first.write_bytes(b'first model')
    second.write_bytes(b'different model')
    base = {'title': 'first', 'version': 12, 'model': 4, 'file': 1, 'name': 'style+a.safetensors'}
    target = cf_loras.link_civitai(tmp_path, base, first, ['qwen21'], [], None)
    sidecar = target.with_suffix('.json')
    before = json.loads(sidecar.read_text())
    collision = {**base, 'title': 'second', 'file': 2, 'name': 'style a.safetensors'}
    with pytest.raises(ValueError, match='equivalente'):
        cf_loras.link_civitai(tmp_path, collision, second, ['qwen21'], [], None)
    assert target.read_bytes() == b'first model'
    assert json.loads(sidecar.read_text()) == before


def test_component_search_does_not_hide_variants(monkeypatch, tmp_path):
    files = [{'file': i, 'name': f'model-{i}.safetensors', 'size_bytes': i + 100} for i in range(8)]
    card = {'model': 1, 'version': 2, 'title': 'model', 'creator': 'author', 'base': 'Qwen 2.1',
            'page': 'https://example.invalid/', 'stats': {'downloads': 1}, 'files': files}
    monkeypatch.setattr(cf_search.civitai, 'browse_loras', lambda *args, **kwargs: ([card], None))
    monkeypatch.setattr(cf_search.civitai, 'inventory', lambda *args, **kwargs: [])
    found, _ = cf_search.civitai_search('VAE', 'qwen21', tmp_path, '', None)
    assert len(found) == 8
    assert {item['variant']['file_id'] for item in found} == set(range(8))
