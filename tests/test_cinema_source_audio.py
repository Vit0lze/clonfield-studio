"""Source audio is opt-in, aligned to shot frames and mixed into the effects stem."""
import copy
import subprocess

import pytest

import cf_asset_graph as assets
import cf_cinema as cinema


def ff(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def rms(path, start, end):
    # Decode a window to mono float and measure its energy.
    import array
    import math
    data = subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(start), '-t', str(end-start), '-i', str(path),
                           '-ac', '1', '-f', 'f32le', '-'], check=True, capture_output=True).stdout
    samples = array.array('f', data)
    return math.sqrt(sum(x*x for x in samples) / len(samples))


def test_original_audio_alignment_speed_and_cache(tmp_path):
    media = tmp_path / 'media'
    media.mkdir()
    # Tone begins one second into the source; trim .5 and play at 2x: tone begins .25s into shot.
    ff('-f', 'lavfi', '-i', 'color=c=red:s=160x160:r=12:d=3', '-f', 'lavfi', '-i',
       'sine=f=440:r=48000:d=2', '-filter_complex', '[1:a]adelay=1000|1000[a]',
       '-map', '0:v', '-map', '[a]', '-c:v', 'libx264', '-c:a', 'aac', '-t', '3', media / 'tone.mp4')
    ff('-f', 'lavfi', '-i', 'color=c=blue:s=160x160:r=12:d=1', '-c:v', 'libx264', media / 'silent.mp4')
    pub = lambda file: assets.publish(tmp_path, media / file, [media], kind='video')['version']['version_id']
    tone, silent = pub('tone.mp4'), pub('silent.mp4')
    timeline = dict(schema='Timeline.v1', name='test', fps=12, size=[160, 160],
                    video=[dict(id='a', src={'color': 'black'}, dur=1),
                           dict(id='b', src=tone, dur=1, **{'in': .5, 'speed': 2})], audio={})
    old = cinema.render(timeline, tmp_path, tmp_path / 'old')
    enabled = copy.deepcopy(timeline)
    enabled['video'][1]['source_audio'] = True
    done = cinema.render(enabled, tmp_path, tmp_path / 'new')
    assert done['rendered'] == ['stem:sfx', 'mix']
    assert set(done['reused']) >= {'video:a', 'video:b', 'picture', 'stem:voice', 'stem:music'}
    stem = tmp_path / 'new' / 'test-efeitos.wav'
    assert abs(float(cinema._probe(stem)['format']['duration']) - 2) < 2 / 48000
    assert abs(float(cinema._probe(tmp_path / 'new' / 'test.mp4')['format']['duration']) - 2) < .05
    assert rms(stem, .3, .8) < .001
    assert rms(stem, 1.05, 1.18) < .005
    assert rms(stem, 1.4, 1.8) > .02
    assert len([s for s in done['film']['probe']['streams'] if s['codec_type'] == 'audio']) == 4
    assert cinema.render(timeline, tmp_path, tmp_path / 'again')['rendered'] == []
    invalid = copy.deepcopy(enabled)
    invalid['video'][1]['src'] = silent
    with pytest.raises(ValueError, match='não possui áudio'):
        cinema.validate(invalid, tmp_path)
    invalid = copy.deepcopy(enabled)
    invalid['video'][1]['pingpong'] = True
    with pytest.raises(ValueError, match='pingpong'):
        cinema.validate(invalid, tmp_path)
    project = cinema.create_project(tmp_path, 'Teste', timeline=timeline)
    pid = project['id']
    project = cinema.set_shot_source_audio(tmp_path, pid, 'b', True)
    assert cinema.load_project(tmp_path, pid)['timeline']['video'][1]['source_audio'] is True
    assert project['revision'] == 2
    project = cinema.set_shot_source_audio(tmp_path, pid, 'b', False)
    assert 'source_audio' not in project['timeline']['video'][1]
    with pytest.raises(ValueError, match='verdadeiro ou falso'):
        cinema.set_shot_source_audio(tmp_path, pid, 'b', 'true')


def test_unbounded_ffmpeg_output_is_stopped_without_cache_stamp(tmp_path):
    out = tmp_path / 'unsafe.wav'
    def endless(part):
        return ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-c:a', 'pcm_f32le', '-f', 'wav', part]
    with pytest.raises(ValueError, match='limite|Duração'):
        cinema._step(out, 'unsafe', endless, None, [], 'stem:sfx', wav=(.5, 4))
    assert not out.exists()
    assert not out.with_name(out.name + '.key').exists()
    assert not out.with_name(out.name + '.part').exists()


def test_delayed_audio_keeps_offset_after_trim(tmp_path):
    media = tmp_path / 'media'
    media.mkdir()
    ff('-f', 'lavfi', '-i', 'color=c=red:s=160x160:r=12:d=3', '-itsoffset', '1',
       '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=1.5', '-map', '0:v', '-map', '1:a',
       '-c:v', 'libx264', '-c:a', 'aac', '-t', '3', media / 'delayed.mp4')
    version = assets.publish(tmp_path, media / 'delayed.mp4', [media], kind='video')['version']['version_id']
    timeline = dict(schema='Timeline.v1', name='delayed', fps=12, size=[160, 160],
                    video=[dict(id='s', src=version, dur=2, **{'in': .5, 'source_audio': True})], audio={})
    offset, _ = cinema._source_audio_probe(media / 'delayed.mp4', 's')
    assert .95 < offset < 1.05
    cinema.render(timeline, tmp_path, tmp_path / 'out')
    stem = tmp_path / 'out' / 'delayed-efeitos.wav'
    assert rms(stem, .05, .35) < .005
    assert rms(stem, .7, 1.2) > .02
    timeline['video'][0]['loop'] = True
    with pytest.raises(ValueError, match='loop'):
        cinema.validate(timeline, tmp_path)


def test_audio_starting_before_video_is_trimmed_to_video_clock(tmp_path):
    media = tmp_path / 'media'
    media.mkdir()
    source = media / 'early-audio.mp4'
    # Audio starts at t=0; the first video frame starts at t=1. Audio becomes
    # silent at container t=2, i.e. one second into the video.
    ff('-itsoffset', '1', '-f', 'lavfi', '-i', "color=c=blue:s=160x160:r=12:d=2,drawbox=x=0:y=0:w=iw:h=ih:color=red:t=fill:enable='gte(t,0.5)'",
       '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=3',
       '-filter_complex', "[1:a]volume=0:enable='gte(t,2)'[a]",
       '-map', '0:v', '-map', '[a]', '-c:v', 'libx264', '-fps_mode', 'passthrough', '-c:a', 'aac', source)
    version = assets.publish(tmp_path, source, [media], kind='video')['version']['version_id']
    offset, _ = cinema._source_audio_probe(source, 's')
    assert offset == pytest.approx(-1.0, abs=0.05)
    timeline = dict(schema='Timeline.v1', name='early', fps=12, size=[160, 160],
                    video=[dict(id='s', src=version, dur=0.75, **{'in': .5, 'speed': 2, 'source_audio': True})], audio={})
    cinema.render(timeline, tmp_path, tmp_path / 'out')
    stem = tmp_path / 'out' / 'early-efeitos.wav'
    assert rms(stem, .03, .18) > .02
    assert rms(stem, .4, .65) < .005
    frame = tmp_path / 'frame.png'
    ff('-i', tmp_path / 'out' / 'early.mp4', '-frames:v', '1', frame)
    from PIL import Image
    red, _, blue = Image.open(frame).convert('RGB').getpixel((80, 80))
    assert red > 180 and blue < 70
