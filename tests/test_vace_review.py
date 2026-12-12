import pytest
from PIL import Image

import cf_cast
import cf_vace_review as review


def test_choose_one_picture_and_expand_text(tmp_path):
    path = tmp_path / "blue.png"
    Image.new("RGB", (64, 64), "blue").save(path)
    first = cf_cast.add(tmp_path, "Carro", "azul", str(path))
    cf_cast.add(tmp_path, "Moto", "vermelha", str(path))
    guide = review.resolve(tmp_path, dict(prompt="@Carro e @Carro @@"))
    assert guide.origin == "cast" and guide.image == cf_cast.image_path(tmp_path, first)
    assert guide.prompt == "Carro (azul) e Carro @"
    both = dict(prompt="@Carro e @Moto")
    with pytest.raises(ValueError, match="mais de uma"):
        review.resolve(tmp_path, both)
    override = review.resolve(tmp_path, dict(**both, reference=[path]))
    assert override.origin == "upload" and override.image == path
    assert override.prompt == "Carro (azul) e Moto (vermelha)"
    assert review.resolve(tmp_path, dict(prompt="azul")).image is None


def test_transparent_portrait_preserved(tmp_path):
    path, out = tmp_path / "source.png", tmp_path / "guide.png"
    image = Image.new("RGBA", (8, 16), "blue")
    image.putpixel((0, 0), (0, 0, 0, 0))
    image.save(path)
    digest = review.prepare_image(path, out, (32, 16))
    with Image.open(out) as result:
        assert result.size == (32, 16) and result.mode == "RGB"
        assert result.getpixel((12, 0)) == result.getpixel((0, 0)) == (128, 128, 128)
        assert result.getpixel((12, 15)) == (0, 0, 255)
    assert len(digest) == 64


def test_empty_mask_and_two_frame_preview(tmp_path, monkeypatch):
    from types import SimpleNamespace
    def samples(path, indices, size, gray=False):
        assert indices == [0, 1]
        if gray:
            return [Image.new("L", size, v) for v in (0, 255)]
        return [Image.new("RGB", size, path) for _ in indices]

    monkeypatch.setattr(review, "_samples", samples)
    preview = tmp_path / "review.png"
    rows = review.compare("black", "mask", "red", SimpleNamespace(width=32, height=16, frames=2),
                          preview, lambda: None)
    assert rows == [dict(frame=1, inside=None, outside=85), dict(frame=2, inside=85, outside=None)]
    with Image.open(preview) as image:
        assert image.size == (64, 32)
        assert image.getpixel((0, 0)) == (0, 0, 0)
        assert image.getpixel((32, 16)) == (255, 0, 0)
