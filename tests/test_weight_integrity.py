"""Pinned-weight checks with tiny local files; no downloads or worker."""
import hashlib

import pytest

import cf_audio
import cf_download
import cf_ltxv
import cf_moss
import cf_templates
import cf_wan
import cf_workflows


def test_verified_cache_rechecks_after_inode_content_change(tmp_path, monkeypatch):
    path = tmp_path / "model"
    path.write_bytes(b"good")
    expected = hashlib.sha256(b"good").hexdigest()[:12]
    real = cf_download.hashlib.sha256
    calls = []
    def digest():
        calls.append(1)
        return real()
    monkeypatch.setattr(cf_download.hashlib, "sha256", digest)
    cf_download.verify_weight(path, 4, expected)
    cf_download.verify_weight(path, 4, expected)
    assert len(calls) == 1
    path.write_bytes(b"evil")
    with pytest.raises(ValueError, match="SHA-256"):
        cf_download.verify_weight(path, 4, expected)
    assert path.read_bytes() == b"evil" and len(calls) == 2


def test_change_while_hashing_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "model"
    path.write_bytes(b"good")
    expected = hashlib.sha256(b"good").hexdigest()[:12]
    real = cf_download.hashlib.sha256
    class MutatingHash:
        def __init__(self): self.inner = real()
        def update(self, data):
            self.inner.update(data)
            path.write_bytes(b"evil")
        def hexdigest(self): return self.inner.hexdigest()
    monkeypatch.setattr(cf_download.hashlib, "sha256", MutatingHash)
    with pytest.raises(ValueError, match="mudou"):
        cf_download.verify_weight(path, 4, expected)


@pytest.mark.parametrize("kind", ["audio", "moss", "wan", "ltx", "template"])
def test_preexisting_bad_weight_is_preserved_and_refused(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path))
    target = tmp_path / "models" / "model.safetensors"
    target.parent.mkdir()
    target.write_bytes(b"wrong")
    sha = hashlib.sha256(b"right").hexdigest()[:12]
    monkeypatch.setattr(cf_download, "fetch_hf", lambda *a, **k: pytest.fail("preexisting file replaced"))
    monkeypatch.setattr(cf_workflows, "require_nodes", lambda *a, **k: {})
    monkeypatch.setattr(cf_audio, "require_nodes", lambda *a, **k: {})
    if kind == "audio":
        monkeypatch.setattr(cf_audio, "files_for", lambda *a: [("models", target.name, 5, sha)])
        call = lambda: cf_audio.prepare(None, {}, None)
    elif kind == "moss":
        monkeypatch.setattr(cf_moss, "files_for", lambda *a: [("models", target.name, 5, sha)])
        call = lambda: cf_moss.prepare(None, {}, None, mode="edit")
    elif kind == "wan":
        monkeypatch.setattr(cf_wan, "require_nodes", lambda *a: {})
        monkeypatch.setattr(cf_wan, "files_for", lambda *a: [("models", "repo", target.name, "rev", 5, sha)])
        call = lambda: cf_wan.prepare(None, {}, None, image=None)
    elif kind == "ltx":
        monkeypatch.setattr(cf_ltxv, "files", lambda: [("models", "repo", target.name, "rev", 5, sha)])
        call = lambda: cf_ltxv.prepare(None, {}, None)
    else:
        monkeypatch.setattr(cf_templates, "files_for", lambda *a: [(target.name, {"folder": "models", "size": 5, "sha256": sha})])
        call = lambda: cf_templates.prepare(None, {}, None, key="x", video=None, image=None)
    with pytest.raises(ValueError, match="SHA-256"):
        call()
    assert target.read_bytes() == b"wrong"
