"""Asset geometry retains raster dimensions while exposing oriented display size."""
import subprocess

import pytest
from PIL import Image

import cf_asset_graph
import cf_cinema


def test_exif_geometry_and_legacy_probe(tmp_path):
    path = tmp_path / 'rotated.jpg'
    image = Image.new('RGB', (120, 60), 'red')
    exif = image.getexif()
    exif[274] = 6
    image.save(path, exif=exif)
    media = cf_asset_graph._probe_media(path, 'image')
    assert (media['width'], media['height']) == (120, 60)
    assert (media['oriented_width'], media['oriented_height']) == (60, 120)
    assert (media['display_width'], media['display_height']) == (60, 120)
    legacy = {'width': 120, 'height': 60, 'duration_s': None}
    assert cf_asset_graph.oriented_media(path, 'image', legacy)['oriented_width'] == 60
    assert 'oriented_width' not in legacy
    version = cf_asset_graph.publish(tmp_path, path, [tmp_path], kind='image')['version']['version_id']
    timeline = {'schema': 'Timeline.v1', 'size': [160, 160],
                'video': [{'id': 'p', 'src': version, 'dur': .5, 'crop': [0, 0, .025, .5]}]}
    with pytest.raises(ValueError, match='dois pixels'):
        cf_cinema.validate(timeline, tmp_path)


def test_anamorphic_video_geometry(tmp_path):
    path = tmp_path / 'video.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'color=red:s=160x120:r=10:d=1', '-vf', 'setsar=2/1',
                    '-c:v', 'libx264', '-threads', '2', str(path)], check=True)
    media = cf_asset_graph._probe_media(path, 'video')
    assert (media['width'], media['height']) == (160, 120)
    assert (media['oriented_width'], media['oriented_height']) == (160, 120)
    assert (media['display_width'], media['display_height']) == (320, 120)
    rotated = tmp_path / 'rotated.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-display_rotation:v:0', '90', '-i', str(path), '-c', 'copy', str(rotated)], check=True)
    media = cf_asset_graph._probe_media(rotated, 'video')
    assert (media['width'], media['height']) == (160, 120)
    assert (media['oriented_width'], media['oriented_height']) == (120, 160)
    assert (media['display_width'], media['display_height']) == (120, 320)
