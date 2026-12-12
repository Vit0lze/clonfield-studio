"""Vendor music manifest preserves tracks whose files are temporarily absent."""
import importlib
from pathlib import Path

import pytest
import yaml


def test_upsert_keeps_unavailable_tracks(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1] / 'vendor' / 'content_factory' / 'engine'
    monkeypatch.syspath_prepend(str(root))
    library = importlib.import_module('factory.music.library')
    monkeypatch.setattr(library, 'DIR', tmp_path)
    monkeypatch.setattr(library, 'MANIFEST', tmp_path / 'library.yaml')
    original = {'id': 'missing', 'file': 'missing.m4a'}
    library.MANIFEST.write_text(yaml.safe_dump([original]))
    assert library.tracks() == []
    (tmp_path / 'new.m4a').write_bytes(b'audio')
    library.upsert({'id': 'new', 'file': 'new.m4a'})
    assert yaml.safe_load(library.MANIFEST.read_text()) == [original, {'id': 'new', 'file': 'new.m4a'}]
    assert [track['id'] for track in library.tracks()] == ['new']
    assert not list(tmp_path.glob('*.part'))


def test_invalid_music_manifest_is_preserved(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1] / 'vendor' / 'content_factory' / 'engine'
    monkeypatch.syspath_prepend(str(root))
    library = importlib.import_module('factory.music.library')
    monkeypatch.setattr(library, 'DIR', tmp_path)
    monkeypatch.setattr(library, 'MANIFEST', tmp_path / 'library.yaml')
    library.MANIFEST.write_text('not-a-list')
    with pytest.raises(ValueError, match='preserved'):
        library.upsert({'id': 'new', 'file': 'new.m4a'})
    assert library.MANIFEST.read_text() == 'not-a-list'
