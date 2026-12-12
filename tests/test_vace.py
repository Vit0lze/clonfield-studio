"""Offline checks for VACE conditioning, uploads and pinned weight verification."""
from pathlib import Path
from unittest.mock import Mock, call

import pytest

import cf_vace as vace


def graph(**changes):
    params = dict(prompt="empty beach", negative="people", width=512, height=288,
                  frames=33, fps=23.976, steps=20, cfg=5.5, seed=0)
    return vace.make_graph(**{**params, **changes})


def test_white_is_replaced_and_same_mask_conditions_sampler():
    nodes = graph()

    def inputs(link, kind, output=0):
        key, index = link
        assert index == output and nodes[key]["class_type"] == kind
        return nodes[key]["inputs"]

    save, = [node["inputs"] for node in nodes.values() if node["class_type"] == "SaveVideo"]
    assert save["format"] == "mp4" and save["format.codec"] == "h264"
    video = inputs(save["video"], "CreateVideo")
    assert video["fps"] == 23.976
    sampler = inputs(inputs(video["images"], "VAEDecode")["samples"], "KSampler")
    assert (sampler["steps"], sampler["cfg"], sampler["seed"]) == (20, 5.5, 0)
    control = inputs(sampler["latent_image"], "WanVaceToVideo", 2)
    assert inputs(sampler["positive"], "WanVaceToVideo") is control
    assert inputs(sampler["negative"], "WanVaceToVideo", 1) is control
    assert (control["width"], control["height"], control["length"]) == (512, 288, 33)
    composite = inputs(control["control_video"], "ImageCompositeMasked")
    assert composite["mask"] == control["control_masks"]
    assert inputs(inputs(composite["source"], "MaskToImage")["mask"], "SolidMask")["value"] == 0.5
    binary = inputs(composite["mask"], "ThresholdMask")
    assert binary["value"] == 0.5
    channel = inputs(binary["mask"], "ImageToMask")
    assert channel["channel"] == "red"
    for link, name in [(channel["image"], "mask.mp4"), (composite["destination"], "video.mp4")]:
        assert inputs(inputs(link, "GetVideoComponents")["video"], "LoadVideo")["file"] == name


@pytest.mark.parametrize("changes", [dict(width=510), dict(height=287), dict(frames=32), dict(frames=33.5),
                                     dict(fps=0), dict(steps=0), dict(cfg=float("nan")), dict(seed=-2)])
def test_reject_incompatible_controls_without_rounding(changes):
    with pytest.raises(ValueError):
        graph(**changes)


def test_prepare_pins_verifies_and_uploads(monkeypatch, tmp_path):
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path))
    session, progress, nodes = Mock(), Mock(), graph()
    session.get.return_value.json.return_value = {n["class_type"]: {} for n in nodes.values()}
    fetch, verify = Mock(), Mock()
    monkeypatch.setattr(vace.cf_download, "fetch_hf", fetch)
    monkeypatch.setattr(vace.cf_download, "verify_weight", verify)
    upload = Mock(side_effect=["a.mp4", "b.mp4"])
    monkeypatch.setattr(vace, "upload_input", upload)
    expected = []
    for folder, repo, filename, revision, size, sha in vace.WEIGHTS:
        target = tmp_path / folder / Path(filename).name
        expected.append(call(target, size, sha))
        if folder != "diffusion_models":
            target.parent.mkdir()
            target.touch()
    vace.prepare(session, nodes, progress, video="clip.mp4", mask="mask.mp4")
    fetch.assert_called_once()
    assert fetch.call_args.args == (vace.VACE[1], vace.VACE[2], expected[0].args[0])
    assert fetch.call_args.kwargs["revision"] == vace.VACE[3] != "main"
    assert verify.call_args_list == expected
    assert upload.call_args_list == [call(session, "clip.mp4"), call(session, "mask.mp4")]
    assert [n["inputs"]["file"] for n in nodes.values() if n["class_type"] == "LoadVideo"] == ["a.mp4", "b.mp4"]
    verify.side_effect = ValueError("SHA-256")
    with pytest.raises(ValueError, match="SHA-256"):
        vace.prepare(session, nodes, None, video="clip.mp4", mask="mask.mp4")
    assert upload.call_count == 2
