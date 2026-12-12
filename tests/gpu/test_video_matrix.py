
import pytest

import video_matrix as vm


@pytest.mark.parametrize("name", [key for key in vm.CASES if not key.startswith("ltx")])
def test_wan_keeps_geometry_and_seed(name):
    cfg = vm.CASES[name]
    graph, prepare = vm.make(cfg, "driver.png")
    latent, sampler = graph["55"]["inputs"], graph["3"]["inputs"]
    assert (latent["width"], latent["height"], latent["length"]) == (cfg.width, cfg.height, 81 if name.endswith("-81") else 33)
    assert graph["57"]["inputs"]["fps"] == 16
    assert graph["6"]["inputs"]["text"] == cfg.prompt
    assert graph["7"]["inputs"]["text"] == cfg.negative
    assert prepare.keywords["model_key"] == cfg.model
    assert sampler.get("seed", sampler.get("noise_seed")) == vm.SEED
    assert (sampler["steps"], sampler["cfg"], sampler["sampler_name"]) == (cfg.steps, cfg.cfg, cfg.sampler)
    assert ("4" in graph) == cfg.model.startswith("a14b-")
    assert ("60" in graph) == cfg.fast


def test_q8_changes_only_denoiser():
    graph, _ = vm.make(vm.CASES["q6"], "driver.png")
    other, _ = vm.make(vm.CASES["q8"], "driver.png")
    assert [k for k in graph if graph[k] != other[k]] == ["37"]


def test_refuse_mismatched_results(tmp_path):
    image = tmp_path / "reference.png"
    image.write_bytes(b"reference")
    folder = tmp_path / "q6"
    folder.mkdir()
    vm.save(folder / "run.json", {"status": "ok", "image_sha256": "old"})
    with pytest.raises(ValueError, match="imagem"):
        vm.execute("q6", image, tmp_path)


@pytest.mark.parametrize("steps", [20, 30])
def test_ltx_pair_changes_only_strength(monkeypatch, steps):
    import json
    from pathlib import Path

    class RecordedRegistry:
        def raise_for_status(self):
            pass

        def json(self):
            return json.loads((Path(__file__).parents[1] / "fixtures/objinfo_comfyui_0.44.0.json").read_text())

    monkeypatch.setattr(vm.requests, "get", lambda *a, **kwargs: RecordedRegistry())
    suffix = "-20" if steps == 20 else ""
    a, _ = vm.make(vm.CASES["ltx" + suffix], "driver.png")
    b, _ = vm.make(vm.CASES["ltx-anchor" + suffix], "driver.png")
    assert a["71"]["inputs"]["steps"] == steps
    assert a["77"]["inputs"]["strength"] == .15
    assert b["77"]["inputs"]["strength"] == 1.
    a["77"]["inputs"]["strength"] = 1.
    assert a == b


@pytest.mark.parametrize("small,big,sizes", [
    ("a14-fast", "driver-hd", ((832, 480), (1248, 720))),
    ("product-low", "product-hd", ((768, 432), (1280, 720))),
])
def test_resolution_pair(small, big, sizes):
    from dataclasses import asdict
    from compare_resolution import validate

    low, high = [dict(**asdict(vm.CASES[key]), seed=vm.SEED, image_sha256="same", engine="ComfyUI")
                 for key in (small, big)]
    assert validate(low, high) == sizes
    with pytest.raises(ValueError, match="proporção"):
        validate(low, dict(high, width=high["width"] + 16))
    with pytest.raises(ValueError, match="seed"):
        validate(low, dict(high, seed=99))
    a, b = [vm.make(vm.CASES[key], "same.png")[0] for key in (small, big)]
    a["55"]["inputs"].update(width=high["width"], height=high["height"])
    assert a["8"]["class_type"] == "VAEDecode"
    assert b["8"]["class_type"] == "VAEDecodeTiled"
    assert b["8"]["inputs"].items() >= a["8"]["inputs"].items()
    del a["8"], b["8"]
    assert a == b


def test_driver_control_changes_only_frame_count():
    short, long = [vm.make(vm.CASES[key], "driver.png")[0] for key in ("a14-fast", "driver-81")]
    assert short["55"]["inputs"]["length"] == 33
    assert long["55"]["inputs"]["length"] == 81
    short["55"]["inputs"]["length"] = 81
    assert short == long


def test_portrait_direction_only_changes_positive_text():
    a, b = [vm.make(vm.CASES[key], "frame8154.png")[0] for key in ("portrait-81", "portrait-directed-81")]
    assert a["6"]["inputs"].pop("text") != b["6"]["inputs"].pop("text")
    assert a == b
