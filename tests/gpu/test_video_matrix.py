
import pytest

import video_matrix as vm


@pytest.mark.parametrize("name", [key for key in vm.CASES if not key.startswith("ltx")])
def test_wan_keeps_geometry_and_seed(name):
    cfg = vm.CASES[name]
    graph, prepare = vm.make(cfg, "driver.png")
    latent, sampler = graph["55"]["inputs"], graph["3"]["inputs"]
    assert (latent["width"], latent["height"], latent["length"]) == (832, 480, 33)
    assert graph["57"]["inputs"]["fps"] == 16
    assert graph["6"]["inputs"]["text"] == vm.scene.ACTION
    assert graph["7"]["inputs"]["text"] == vm.scene.NEGATIVE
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
