import hunyuan_take as hy
import pytest


@pytest.mark.parametrize("steps", [8, 12])
def test_step_distilled_profile(steps):
    graph = hy.build("/tmp/portrait.png", "A woman looks up", steps=steps)
    assert graph["1"]["inputs"]["image"] == "portrait.png"
    assert graph["8"]["inputs"]["length"] == 121
    assert graph["8"]["inputs"]["clip_vision_output"] == ["3", 0]
    assert "480p_i2v_step_distilled" in graph["9"]["inputs"]["unet_name"]
    assert graph["10"]["inputs"]["shift"] == 7
    sampler = graph["11"]["inputs"]
    assert (sampler["cfg"], sampler["steps"], sampler["latent_image"]) == (
        1,
        steps,
        ["8", 2],
    )
    assert graph["13"]["inputs"]["fps"] == 24
    assert all(len(digest) == 64 for _, _, digest in hy.FILES)


def test_wrong_checkpoint_recipe():
    with pytest.raises(ValueError):
        hy.build("portrait.png", "A woman", steps=50)
