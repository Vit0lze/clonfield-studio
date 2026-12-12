"""Bound reverse work before launching FFmpeg."""
import subprocess

import pytest
from PIL import Image

import cf_asset_graph
import cf_cinema
import cf_steps


def test_reverse_rejects_large_decoded_work(monkeypatch, tmp_path):
    monkeypatch.setattr(cf_cinema, 'video_motion_clock', lambda path: (20, 30, 3840, 2160))
    monkeypatch.setattr(cf_steps, '_ffmpeg', lambda *a, **k: pytest.fail('FFmpeg must not be launched'))
    with pytest.raises(ValueError, match='memória'):
        cf_steps.run_video_fx({}, None, {'video': {'path': 'unused'}}, {'op': 'reverse'}, tmp_path)


def test_boomerang_rejects_too_few_frames(monkeypatch, tmp_path):
    monkeypatch.setattr(cf_cinema, 'video_motion_clock', lambda path: (1, 2, 128, 96))
    with pytest.raises(ValueError, match='três quadros'):
        cf_steps.run_video_fx({}, None, {'video': {'path': 'unused'}}, {'op': 'boomerang'}, tmp_path)


def test_boomerang_and_cinema_pingpong_omit_turning_point_duplicates(tmp_path):
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)]
    for i, color in enumerate(colors):
        Image.new('RGB', (160, 160), color).save(tmp_path / f'shot-{i}.png')
    source = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-framerate', '12', '-i', str(tmp_path / 'shot-%d.png'),
                    '-f', 'lavfi', '-i', 'sine=f=440:d=3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', str(source)], check=True)
    effect = cf_steps.run_video_fx({}, None, {'video': {'path': str(source)}}, {'op': 'boomerang'}, tmp_path)['video']['path']
    version = cf_asset_graph.publish(tmp_path, source, [tmp_path], kind='video')['version']['version_id']
    timeline = {'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 12, 'video': [{'id': 'p', 'src': version, 'dur': .5, 'pingpong': True}]}
    out = tmp_path / 'cinema-export'
    movie = out / cf_cinema.render(timeline, tmp_path, out)['film']['file']
    loop_timeline = {**timeline, 'name': 'loop', 'video': [{'id': 'p', 'src': version, 'dur': 1.0, 'loop': True}]}
    loop_movie = out / cf_cinema.render(loop_timeline, tmp_path, out)['film']['file']

    for path, expected in ((effect, [0, 1, 2, 3, 2, 1]), (movie, [0, 1, 2, 3, 2, 1]),
                           (loop_movie, [0, 1, 2, 3] * 3)):
        samples = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-vf', 'scale=1:1', '-threads', '1',
                                           '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
        pixels = list(zip(samples[::3], samples[1::3], samples[2::3], strict=True))
        classified = [min(range(len(colors)), key=lambda index: sum((a - b) ** 2 for a, b in zip(pixel, colors[index])))
                      for pixel in pixels]
        assert classified == expected
