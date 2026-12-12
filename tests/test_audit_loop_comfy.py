"""Regression coverage for seam measurement and targeted scratch-worker cancellation."""
import numpy as np
import pytest

import cf_comfy_check
import cf_loop


def test_cancel_targets_only_the_checked_prompt(monkeypatch):
    calls = []
    monkeypatch.setattr(cf_comfy_check.requests, "post", lambda url, **kw: calls.append((url, kw)))
    cf_comfy_check._cancel("http://scratch", "own")
    assert calls[0][1]["json"] == {"prompt_id": "own"}
    assert calls[1][1]["json"] == {"delete": ["own"]}
    with pytest.raises(ValueError, match="prompt_id"):
        cf_comfy_check._cancel("http://scratch", None)
    assert len(calls) == 2


def test_frozen_video_with_different_last_frame_is_not_seamless(monkeypatch):
    clip = np.zeros((10, 3, 3, 3), dtype=np.float32)
    clip[-1] = 1
    monkeypatch.setattr(cf_loop, "frames", lambda path: clip)
    assert cf_loop.seam("unused")["verdict"] == "emenda visível"


def test_long_video_is_refused_instead_of_measuring_frame_400(monkeypatch):
    class Done:
        returncode = 0
        stdout = bytes(4 * 2 * 2 * 3)
        stderr = b""
    monkeypatch.setattr(cf_loop.subprocess, "run", lambda *args, **kwargs: Done())
    with pytest.raises(cf_loop.LoopError, match="passa de 3 quadros"):
        cf_loop.frames("unused", side=2, limit=3)
