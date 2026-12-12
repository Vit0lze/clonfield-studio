import pytest
from h3_workflow import build


@pytest.mark.parametrize("seconds,frames", [(5, 124), (6, 158), (10, 243), (15, 362)])
def test_h3_duration(seconds, frames):
    graph = build("a quiet beach", seconds=seconds)
    assert graph["7"]["inputs"]["length"] == frames
    assert graph["15"]["inputs"] == {"fps": 24, "images": ["13", 0], "audio": ["14", 0]}
    assert graph["13"]["inputs"]["samples"] == graph["14"]["inputs"]["samples"] == ["12", 0]
    assert graph["12"]["inputs"]["latent_image"] == ["7", 1]
    assert graph["8"]["inputs"]["conditioning"] == ["7", 0]


@pytest.mark.parametrize("turbo", [True, False])
@pytest.mark.parametrize("frame", [None, "start.png"])
def test_h3_links(turbo, frame):
    graph = build("coast", first_frame=frame, turbo=turbo)
    assert graph["11"]["inputs"]["steps"] == (8 if turbo else 20)
    assert graph["11"]["inputs"]["model"] == graph["8"]["inputs"]["model"] == ["2" if turbo else "1", 0]
    assert ("first_frame" in graph["7"]["inputs"]) == bool(frame)
    for node in graph.values():
        for v in node["inputs"].values():
            if isinstance(v, list):
                assert v[0] in graph


@pytest.mark.parametrize("kw", [{"first_frame": "../x"}, {"seed": -1}, {"seconds": 4}, {"seconds": 16}])
def test_invalid(kw):
    with pytest.raises(ValueError):
        build("test", **kw)
