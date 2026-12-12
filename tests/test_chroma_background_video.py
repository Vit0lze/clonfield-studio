"""Video backgrounds retain source timing/audio and never freeze unexpectedly."""
import json
import subprocess

import numpy as np
import pytest
from PIL import Image

import cf_chroma


def ff(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def plate(path, seconds=2, variable=False):
    args = ['-f', 'lavfi', '-i', f'color=green:s=64x64:r=10:d={seconds}',
            '-f', 'lavfi', '-i', f'sine=frequency=660:sample_rate=48000:duration={seconds}']
    if variable:
        args += ['-vf', "select='not(eq(mod(n,3),1))'", '-fps_mode', 'vfr']
    ff(*args, '-c:v', 'libx264', '-c:a', 'aac', path)


def scene(path, seconds=1, sound_seconds=None):
    half = seconds / 2
    args = ['-f', 'lavfi', '-i', f'color=red:s=96x64:r=10:d={half}',
            '-f', 'lavfi', '-i', f'color=blue:s=96x64:r=10:d={half}']
    if sound_seconds:
        args += ['-f', 'lavfi', '-i', f'sine=frequency=200:duration={sound_seconds}']
    args += ['-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]']
    if sound_seconds:
        args += ['-map', '2:a', '-c:a', 'aac']
    ff(*args, '-c:v', 'libx264', path)


def frame(path, at, dest):
    ff('-ss', at, '-i', path, '-frames:v', '1', dest)
    return Image.open(dest).convert('RGB').getpixel((32, 32))


def test_video_background_loop_follows_picture_and_source_audio(tmp_path):
    src, bg = tmp_path / 'source.mp4', tmp_path / 'bg.mp4'
    plate(src, variable=True)
    scene(bg, sound_seconds=2)  # background audio outlasts its video and must not extend the loop
    out = cf_chroma.render(src, bg, tmp_path, despill=False, background_loop=True)
    for at, channel in [(.2, 0), (.7, 2), (1.2, 0), (1.7, 2)]:
        pixel = frame(out, at, tmp_path / f'{at}.png')
        assert pixel[channel] > 180 and pixel[2-channel] < 60
    def timestamps(path):
        result = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                          'frame=best_effort_timestamp_time', '-of', 'json', str(path)])
        return [float(f['best_effort_timestamp_time']) for f in json.loads(result)['frames']]
    original, rendered = timestamps(src), timestamps(out)
    assert len(original) == len(rendered) and max(abs(a-b) for a, b in zip(original, rendered)) < .005
    audio = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(out), '-map', '0:a:0', '-ac', '1',
                                     '-ar', '48000', '-t', '1', '-f', 'f32le', '-'])
    samples = np.frombuffer(audio, dtype='<f4')
    frequency = np.argmax(abs(np.fft.rfft(samples))) * 48000 / len(samples)
    assert abs(frequency - 660) < 5


def test_background_in_and_explicit_short_clip_policy(tmp_path):
    src, bg, short = tmp_path / 'source.mp4', tmp_path / 'bg.mp4', tmp_path / 'short.mp4'
    plate(src, seconds=1)
    scene(bg, seconds=2)
    scene(short, seconds=.5)
    out = cf_chroma.render(src, bg, tmp_path, despill=False, background_in=.5)
    assert frame(out, .2, tmp_path / 'early.png')[0] > 180
    assert frame(out, .8, tmp_path / 'late.png')[2] > 180
    with pytest.raises(ValueError, match='curto'):
        cf_chroma.render(src, short, tmp_path, despill=False)
    with pytest.raises(ValueError, match='início em zero'):
        cf_chroma.render(src, bg, tmp_path, despill=False, background_in=.5, background_loop=True)


@pytest.mark.parametrize('extension,codec', [('.mp4', 'libx264'), ('.mov', 'libx264'),
                                              ('.mkv', 'libx264'), ('.webm', 'libvpx-vp9')])
def test_background_video_container_formats(tmp_path, extension, codec):
    src, bg = tmp_path / 'source.mp4', tmp_path / ('background' + extension)
    plate(src, seconds=1)
    ff('-f', 'lavfi', '-i', 'color=blue:s=64x64:r=10:d=1', '-c:v', codec, bg)
    out = cf_chroma.render(src, bg, tmp_path, despill=False)
    assert frame(out, .3, tmp_path / 'result.png')[2] > 180


def test_delayed_matroska_uses_picture_clock_for_audio_and_duration(tmp_path):
    source = tmp_path / 'delayed.mkv'
    still = tmp_path / 'still.png'
    ff('-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=48000:duration=16',
       '-itsoffset', '15', '-f', 'lavfi', '-i', 'color=green:s=64x64:r=12:d=1',
       '-map', '1:v', '-map', '0:a', '-c:v', 'libx264', '-c:a', 'aac', source)
    Image.new('RGB', (64, 64), 'blue').save(still)
    timing = {}
    out = cf_chroma.render(source, still, tmp_path, despill=False, timing=timing)
    streams = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,duration',
        '-of', 'json', str(out)]))['streams']
    durations = {s['codec_type']: float(s['duration']) for s in streams}
    assert 14.9 < timing['source_picture_start'] < 15.1
    assert abs(timing['picture_duration'] - 1) < .01
    assert abs(durations['video'] - 1) < .02
    assert abs(durations['audio'] - 1) < .05
