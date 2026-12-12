"""Offline checks for VACE conditioning, uploads and pinned weight verification."""
from pathlib import Path
from unittest.mock import Mock, call

import pytest

import cf_vace as vace


def graph(**changes):
    params = dict(prompt="empty beach", negative="people", width=512, height=288,
                  frames=33, fps=23.976, steps=20, cfg=5.5, seed=0)
    return vace.make_graph(**{**params, **changes})


@pytest.mark.parametrize("reference", [False, True])
def test_white_is_replaced_and_same_mask_conditions_sampler(reference):
    nodes = graph(reference=reference)

    def inputs(link, kind, output=0):
        key, index = link
        assert index == output and nodes[key]["class_type"] == kind
        return nodes[key]["inputs"]

    save, = [node["inputs"] for node in nodes.values() if node["class_type"] == "SaveVideo"]
    assert save["format"] == "mp4" and save["format.codec"] == "h264"
    video = inputs(save["video"], "CreateVideo")
    assert video["fps"] == 23.976
    samples = inputs(video["images"], "VAEDecode")["samples"]
    if reference:
        trim = inputs(samples, "TrimVideoLatent")
        samples = trim["samples"]
    sampler = inputs(samples, "KSampler")
    assert (sampler["steps"], sampler["cfg"], sampler["seed"]) == (20, 5.5, 0)
    control = inputs(sampler["latent_image"], "WanVaceToVideo", 2)
    if reference:
        assert inputs(trim["trim_amount"], "WanVaceToVideo", 3) is control
        assert inputs(control["reference_image"], "LoadImage")["image"] == "reference.png"
    else:
        assert "reference_image" not in control
        assert not any(n["class_type"] in {"TrimVideoLatent", "LoadImage"} for n in nodes.values())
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


@pytest.mark.parametrize("reference", [None, Path("prepared.png")])
def test_prepare_pins_verifies_and_uploads(monkeypatch, tmp_path, reference):
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path))
    session, progress, nodes = Mock(), Mock(), graph(reference=reference is not None)
    session.get.return_value.json.return_value = {n["class_type"]: {} for n in nodes.values()}
    fetch, verify = Mock(), Mock()
    monkeypatch.setattr(vace.cf_download, "fetch_hf", fetch)
    monkeypatch.setattr(vace.cf_download, "verify_weight", verify)
    upload = Mock(side_effect=["a.mp4", "b.mp4", "c.png"])
    monkeypatch.setattr(vace, "upload_input", upload)
    expected = []
    for folder, repo, filename, revision, size, sha in vace.WEIGHTS:
        target = tmp_path / folder / Path(filename).name
        expected.append(call(target, size, sha))
        if folder != "diffusion_models":
            target.parent.mkdir()
            target.touch()
    vace.prepare(session, nodes, progress, video="clip.mp4", mask="mask.mp4", reference=reference)
    fetch.assert_called_once()
    assert fetch.call_args.args == (vace.VACE[1], vace.VACE[2], expected[0].args[0])
    assert fetch.call_args.kwargs["revision"] == vace.VACE[3] != "main"
    assert verify.call_args_list == expected
    uploads = [call(session, "clip.mp4"), call(session, "mask.mp4")]
    if reference is not None:
        uploads.append(call(session, reference))
        image, = [n for n in nodes.values() if n["class_type"] == "LoadImage"]
        assert image["inputs"]["image"] == "c.png"
    assert upload.call_args_list == uploads
    assert [n["inputs"]["file"] for n in nodes.values() if n["class_type"] == "LoadVideo"] == ["a.mp4", "b.mp4"]
    verify.side_effect = ValueError("SHA-256")
    with pytest.raises(ValueError, match="SHA-256"):
        vace.prepare(session, nodes, None, video="clip.mp4", mask="mask.mp4", reference=reference)
    assert upload.call_args_list == uploads


@pytest.mark.parametrize("enabled, reference", [(True, None), (False, "unexpected.png")])
def test_reference_mismatch_fails_before_network(enabled, reference):
    session = Mock()
    with pytest.raises(ValueError, match="referência"):
        vace.prepare(session, graph(reference=enabled), None, video="clip.mp4", mask="mask.mp4", reference=reference)
    assert not session.mock_calls
