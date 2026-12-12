"""Image catalog and installer preserve incomplete local weights."""
import json

import pytest

import cf_apps
import cf_model_lab


def test_truncated_weight_is_not_installed_or_overwritten(tmp_path, monkeypatch):
    monkeypatch.setenv("CLONFIELD_COMFY_MODELS", str(tmp_path / "models"))
    monkeypatch.setitem(cf_apps.ENV, "base", tmp_path)
    preset = cf_model_lab.PRESETS["flux2"]
    repo, filename = next(iter(preset.files.values()))[:2]
    target = tmp_path / "models" / __import__("pathlib").Path(filename).parts[-2] / __import__("pathlib").Path(filename).name
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    card = cf_apps.model_card("flux2", sizes={f"{repo}/{filename}": 100})
    assert not card["files"][0]["installed"]
    class Context:
        def check(self):
            pass
    with pytest.raises(cf_apps.JobError, match="preservado"):
        cf_apps.install_model(Context(), "flux2")
    assert target.read_bytes() == b"x"


def test_safetensors_layout_and_expected_size(tmp_path):
    path = tmp_path / "model.safetensors"
    header = json.dumps({"tensor": {"dtype": "U8", "shape": [3], "data_offsets": [0, 3]}}).encode()
    path.write_bytes(len(header).to_bytes(8, "little") + header + b"abc")
    assert cf_model_lab.weight_complete(path, path.stat().st_size)
    assert not cf_model_lab.weight_complete(path, path.stat().st_size + 1)
    path.write_bytes(path.read_bytes()[:-1])
    assert not cf_model_lab.weight_complete(path)
