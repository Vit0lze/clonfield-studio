"""Cinema timing is measured from decoded frames, including misleading MKV metadata."""
import array
import math
import subprocess

import pytest

import cf_asset_graph as assets
import cf_cinema as cinema


def rms(path, start, seconds):
    out = subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(start), '-t', str(seconds), '-i', str(path),
                          '-ac', '1', '-f', 'f32le', '-'], capture_output=True, check=True).stdout
    samples = array.array('f', out)
    return math.sqrt(sum(x*x for x in samples) / len(samples))


def test_mkv_video_clock_comes_from_frames_not_stream_metadata(tmp_path):
    path = tmp_path / 'delayed.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-itsoffset', '15', '-f', 'lavfi', '-i', 'color=red:s=160x160:r=12:d=1',
                    '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=16', '-filter_complex', "[1:a]volume=0:enable='lt(t,15.3)'[a]",
                    '-map', '0:v', '-map', '[a]', '-c:v', 'libx264', '-threads', '1', '-fps_mode', 'passthrough',
                    '-c:a', 'aac', str(path)], check=True)
    offset, length = cinema._source_audio_probe(path, 's')
    assert -15.1 < offset < -14.9 and length > 15
    assert .95 < cinema._video_duration(path) < 1.05
    version = assets.publish(tmp_path, path, [tmp_path], kind='video')['version']['version_id']
    timeline = dict(schema='Timeline.v1', name='mkv', fps=12, size=[160, 160],
                    video=[dict(id='s', src=version, dur=.75, source_audio=True)], audio={})
    cinema.render(timeline, tmp_path, tmp_path / 'out')
    stem = tmp_path / 'out' / 'mkv-efeitos.wav'
    assert rms(stem, .05, .12) < .005
    assert rms(stem, .45, .15) > .02
    timeline['video'][0]['in'] = 1.5
    with pytest.raises(ValueError, match='após a tomada'):
        cinema.validate(timeline, tmp_path)
