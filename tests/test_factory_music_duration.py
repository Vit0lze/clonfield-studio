"""Music remains audible after an early end to the voice track."""
import json
import math
import subprocess
from array import array

import pytest

import cf_factory


@pytest.mark.parametrize(('voice_seconds', 'voice_delay'), [(0, 0), (1, 0), (4, 0), (.5, 1.5)])
def test_music_tracks_picture_duration(tmp_path, tmp_path_factory, voice_seconds, voice_delay):
    if cf_factory._state['data'] is None:
        cf_factory.configure(tmp_path_factory.mktemp('factory-music'))
    from factory.voice.audio import mix_music
    video, music, result = (tmp_path / name for name in ('video.mp4', 'music.wav', 'result.mp4'))
    voice = ['-itsoffset', str(voice_delay), '-f', 'lavfi', '-i', f'sine=frequency=440:duration={voice_seconds}', '-c:a', 'aac'] if voice_seconds else []
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=128x96:r=10:d=3',
                    *voice, '-c:v', 'libx264', '-threads', '2', str(video)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=880:duration=3', str(music)], check=True)
    mix_music(video, music, result, 3.0)
    info = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,duration',
                                               '-of', 'json', str(result)]))
    audio = next(s for s in info['streams'] if s['codec_type'] == 'audio')
    picture = next(s for s in info['streams'] if s['codec_type'] == 'video')
    assert float(audio['duration']) == pytest.approx(float(picture['duration']), abs=.04)
    for time in ('0.5', '2.1'):
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', time, '-i', str(result), '-t', '0.3',
                                       '-map', '0:a:0', '-f', 's16le', '-ac', '1', '-ar', '48000', '-'])
        samples = array('h', raw)
        assert len(samples) == 14_400 and math.sqrt(sum(x*x for x in samples) / len(samples)) > 10
    if voice_seconds > 3:
        tail = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '2.85', '-i', str(result), '-t', '0.10',
                                        '-map', '0:a:0', '-f', 's16le', '-ac', '1', '-ar', '48000', '-'])
        assert len(tail) == 9600 and any(tail)
