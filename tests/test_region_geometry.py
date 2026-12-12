"""Mask alpha and letterboxing are preserved without a model."""
import pytest
from PIL import Image
import cf_region


def test_rgba_mask_respects_alpha_and_unmasked_pixels(tmp_path):
    source, mask = tmp_path / 'source.png', tmp_path / 'mask.png'
    Image.new('RGB', (32, 32), 'red').save(source)
    stencil = Image.new('RGBA', (32, 32), (255, 255, 255, 0))
    stencil.putpixel((5, 5), (255, 255, 255, 255))
    stencil.putpixel((6, 5), (0, 0, 0, 255))
    stencil.save(mask)
    original, actual, bounds, reference = cf_region.prepare(source, mask, 512, 0)
    assert bounds == (5, 5, 6, 6)
    changed = cf_region.composite(original, actual, bounds, Image.new('RGB', reference.size, 'blue'), 0,
                                  content=reference.info['region_content'], reference_size=reference.size)
    assert changed.getpixel((5, 5)) == (0, 0, 255)
    assert changed.getpixel((6, 5)) == (255, 0, 0)
    assert changed.getpixel((0, 0)) == (255, 0, 0)


def test_extreme_aspect_fits_without_distortion_and_crops_back(tmp_path):
    source, mask = tmp_path / 'source.png', tmp_path / 'mask.png'
    Image.new('RGB', (32, 1024), 'red').save(source)
    Image.new('L', (32, 1024), 255).save(mask)
    original, stencil, bounds, reference = cf_region.prepare(source, mask, 768, 0)
    x0, y0, x1, y1 = reference.info['region_content']
    assert (x1 - x0, y1 - y0) == (24, 768)
    assert reference.size == (256, 768)
    assert reference.getpixel((0, 300)) == (128, 128, 128)
    output = cf_region.composite(original, stencil, bounds, reference, 0,
                                 content=(x0, y0, x1, y1), reference_size=reference.size)
    assert output.size == original.size and output.getpixel((16, 512)) == (255, 0, 0)
    with pytest.raises(ValueError, match='dimensões'):
        cf_region.composite(original, stencil, bounds, Image.new('RGB', (32, 32)), 0,
                            content=(x0, y0, x1, y1), reference_size=reference.size)
