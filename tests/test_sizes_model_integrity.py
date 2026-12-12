"""Concurrent cache updates and collision-safe local model staging."""
import json
import os
import threading
from types import SimpleNamespace

import pytest

import cf_model_lab
import cf_sizes


def test_concurrent_sizes_merge_and_preserve_valid_json(tmp_path, monkeypatch):
    monkeypatch.setattr(cf_sizes.lab, "PRESETS", {
        "a": SimpleNamespace(files={"x": ("repo", "a")}),
        "b": SimpleNamespace(files={"x": ("repo", "b")}),
    })
    barrier = threading.Barrier(2)
    def head(repo, name):
        barrier.wait(timeout=5)
        return {"a": 123, "b": 456}[name]
    monkeypatch.setattr(cf_sizes, "head", head)
    results, errors = [], []
    def run(key):
        try: results.append(cf_sizes.sizes_for(tmp_path, [key]))
        except Exception as exc: errors.append(exc)
    workers = [threading.Thread(target=run, args=(key,)) for key in ("a", "b")]
    for thread in workers: thread.start()
    for thread in workers: thread.join(5)
    assert not errors and all(not thread.is_alive() for thread in workers)
    assert json.loads((tmp_path / "sizes.json").read_text()) == {"repo/a": 123, "repo/b": 456}
    assert len(results) == 2


def test_stage_existing_same_and_different_content(tmp_path, monkeypatch):
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path / "models"))
    first, second = tmp_path / "a", tmp_path / "b"
    first.write_bytes(b"abcd")
    second.write_bytes(b"wxyz")
    target = cf_model_lab.stage_local("loras", "same.safetensors", first)
    assert cf_model_lab.stage_local("loras", "same.safetensors", target) == target
    assert cf_model_lab.stage_local("loras", "same.safetensors", first) == target
    with pytest.raises(ValueError, match="conteúdo diferente"):
        cf_model_lab.stage_local("loras", "same.safetensors", second)
    assert target.read_bytes() == b"abcd"


def test_stage_concurrent_target_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path / "models"))
    source = tmp_path / "source"
    source.write_bytes(b"first")
    target = tmp_path / "models" / "loras" / "model.safetensors"
    link = os.link
    def collide(src, dst):
        if str(dst) == str(target):
            target.write_bytes(b"other")
        return link(src, dst)
    monkeypatch.setattr(cf_model_lab.os, "link", collide)
    with pytest.raises(ValueError, match="conteúdo diferente"):
        cf_model_lab.stage_local("loras", target.name, source)
    assert target.read_bytes() == b"other"
