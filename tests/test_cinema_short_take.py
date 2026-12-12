"""Swap validation uses picture duration and keeps the prior project on failure."""
import subprocess

import pytest

import cf_asset_graph as assets
import cf_cinema as cinema


def make_take(path, video_s, audio_s):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=red:s=160x160:r=12:d={video_s}',
                    '-f', 'lavfi', '-i', f'sine=frequency=440:duration={audio_s}', '-c:v', 'libx264', '-c:a', 'aac', str(path)], check=True)


def test_shorter_version_rejects_in_after_video_even_if_audio_is_long(tmp_path):
    source, short = tmp_path / 'long.mp4', tmp_path / 'short.mp4'
    make_take(source, 2, 2)
    make_take(short, 1, 3)
    original = assets.publish(tmp_path, source, [tmp_path], kind='video')
    new = assets.add_version(tmp_path, original['asset']['asset_id'], short, [tmp_path])
    timeline = dict(schema='Timeline.v1', fps=12, size=[160, 160],
                    video=[dict(id='s', src=original['version']['version_id'], dur=1, **{'in': 1.25})], audio={})
    project = cinema.create_project(tmp_path, 'Corte', timeline=timeline)
    with pytest.raises(ValueError, match='após a tomada'):
        cinema.set_shot_version(tmp_path, project['id'], 's', new['version']['version_id'])
    saved = cinema.load_project(tmp_path, project['id'])
    assert saved['revision'] == project['revision']
    assert saved['timeline']['video'][0]['src'] == original['version']['version_id']


def test_partial_tail_and_unknown_duration_preserve_existing_behavior(tmp_path, monkeypatch):
    source = tmp_path / 'short.mp4'
    make_take(source, 1, 1)
    version = assets.publish(tmp_path, source, [tmp_path], kind='video')['version']['version_id']
    timeline = dict(schema='Timeline.v1', fps=12, size=[160, 160],
                    video=[dict(id='s', src=version, dur=1, **{'in': .5})], audio={})
    assert cinema.validate(timeline, tmp_path)  # remaining half-second is allowed to freeze
    timeline['video'][0]['in'] = 2
    monkeypatch.setattr(cinema, '_video_duration', lambda _: None)
    assert cinema.validate(timeline, tmp_path)  # legacy media with no stream duration remains usable
