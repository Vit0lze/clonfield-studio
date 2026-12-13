import pytest
from h3_workflow import build


@pytest.mark.parametrize("seconds,frames", [(5, 124), (6, 158), (10, 243), (15, 362)])
def test_h3_duration(seconds, frames):
    graph = build("a quiet beach", seconds=seconds)
    assert graph["7"]["inputs"]["length"] == frames
    assert graph["15"]["inputs"] == {"fps": 24, "images": ["13", 0], "audio": ["14", 0]}
    assert (
        graph["13"]["inputs"]["samples"]
        == graph["14"]["inputs"]["samples"]
        == ["12", 0]
    )
    assert graph["12"]["inputs"]["latent_image"] == ["7", 1]
    assert graph["8"]["inputs"]["conditioning"] == ["7", 0]


@pytest.mark.parametrize("turbo", [True, False])
@pytest.mark.parametrize("frame", [None, "start.png"])
def test_h3_links(turbo, frame):
    graph = build("coast", first_frame=frame, turbo=turbo)
    assert graph["11"]["inputs"]["steps"] == (8 if turbo else 20)
    assert (
        graph["11"]["inputs"]["model"]
        == graph["8"]["inputs"]["model"]
        == ["2" if turbo else "1", 0]
    )
    assert ("first_frame" in graph["7"]["inputs"]) == bool(frame)
    for node in graph.values():
        for v in node["inputs"].values():
            if isinstance(v, list):
                assert v[0] in graph


@pytest.mark.parametrize(
    "kw", [{"first_frame": "../x"}, {"seed": -1}, {"seconds": 4}, {"seconds": 16}]
)
def test_invalid(kw):
    with pytest.raises(ValueError):
        build("test", **kw)


def test_h3_portrait_keeps_sync_and_uses_only_filename():
    from h3_take import take_graph

    g = take_graph("/input/portrait.png")
    assert g["6"]["inputs"]["image"] == "portrait.png"
    assert g["7"]["inputs"]["first_frame"] == ["6", 0]
    assert g["7"]["inputs"]["length"] == 124
    assert g["15"]["inputs"]["fps"] == 24
    assert g["16"]["inputs"]["format"] == "mp4"
    assert g["16"]["inputs"]["video"] == ["15", 0]


def test_h3_car_records_provenance_and_refuses_overwrite(monkeypatch, tmp_path):
    import hashlib
    import json
    import sys
    from types import SimpleNamespace

    import h3_take

    source = tmp_path / "car.png"
    source.write_bytes(b"input")
    dest = tmp_path / "take"

    def run(graph, output, progress, files, family, stall):
        assert family == "h3" and files == [source]
        assert graph["7"]["inputs"]["prompt"] == h3_take.CAR_PROMPT
        (output / "job").mkdir()
        (output / "job" / "output.mp4").write_bytes(b"result")
        return {"id": "job", "status": "concluído", "results": ["output.mp4"]}

    monkeypatch.setitem(sys.modules, "cf_workflows", SimpleNamespace(run=run))
    h3_take.render(source, dest, h3_take.CAR_PROMPT)
    report = json.loads((dest / "run.json").read_text())
    assert report["image_sha256"] == hashlib.sha256(b"input").hexdigest()
    assert report["video_sha256"] == hashlib.sha256(b"result").hexdigest()
    assert (dest / "h3.mp4").read_bytes() == b"result"
    assert (dest / "flux.png").read_bytes() == b"input"
    with pytest.raises(FileExistsError):
        h3_take.render(source, dest)
