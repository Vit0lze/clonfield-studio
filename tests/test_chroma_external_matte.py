"""External animated mattes use exact picture timing and preserve gray alpha."""
import json
import subprocess

import pytest
from PIL import Image

import cf_chroma


def ff(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def make_clip(path, color, vf="select='not(eq(mod(n,3),1))'", size='160x120', audio=False):
    args = ['-f', 'lavfi', '-i', f'color={color}:s={size}:r=10:d=2']
    if audio:
        args += ['-f', 'lavfi', '-i', 'sine=frequency=440:duration=2', '-c:a', 'aac']
    args += ['-vf', vf, '-fps_mode', 'vfr', '-c:v', 'libx264', path]
    ff(*args)


def extract(path, dst, n):
    ff('-i', path, '-vf', f'select=eq(n\\,{n})', '-fps_mode', 'vfr', '-frames:v', '1', dst)
    return Image.open(dst).convert('RGB')


def test_external_matte_blends_and_moves_with_vfr_timeline(tmp_path):
    source, matte, bg = tmp_path / 'source.mp4', tmp_path / 'matte.mp4', tmp_path / 'bg.png'
    Image.new('RGB', (160, 120), 'blue').save(bg)
    make_clip(source, 'red', audio=True)
    make_clip(matte, 'white', "drawbox=x=0:y=0:w=53:h=120:color=black:t=fill,drawbox=x=53:y=0:w=54:h=120:color=gray:t=fill,select='not(eq(mod(n,3),1))'")
    moving = {'x': .7, 'y': .2, 'w': .2, 'h': .4,
              'keyframes': [{'time': 1, 'x': .1, 'y': .2, 'w': .2, 'h': .4}]}
    video, preview, mask_video = cf_chroma.render(source, bg, tmp_path, external_matte=matte, key_color='ignored',
                                                   exclusion_boxes=[moving], matte_preview=True, matte_video=True)
    mask = Image.open(preview).convert('L')
    assert mask.getpixel((20, 60)) < 20 and 105 < mask.getpixel((70, 60)) < 150
    assert mask.getpixel((120, 60)) < 20
    for index, removed in [(0, 120), (3, 80), (7, 25)]:
        comp = extract(video, tmp_path / f'comp-{index}.png', index)
        outmask = extract(mask_video, tmp_path / f'mask-{index}.png', index)
        pixel = comp.getpixel((removed, 60))
        assert pixel[2] > 180 and pixel[0] < 70
        assert max(outmask.getpixel((removed, 60))) < 35
    # Outside the exclusion, a half-alpha pixel mixes red over blue.
    pixel = extract(video, tmp_path / 'blend.png', 0).getpixel((70, 60))
    assert 80 < pixel[0] < 180 and 80 < pixel[2] < 180
    data = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'json', str(video)]))
    assert {s['codec_type'] for s in data['streams']} == {'video', 'audio'}


@pytest.mark.parametrize('size,vf', [('128x120', "select='not(eq(mod(n,3),1))'"),
                                    ('160x120', "select='not(eq(mod(n,3),2))'")])
def test_external_matte_rejects_size_or_frame_time_mismatch(tmp_path, size, vf):
    source, matte, bg = tmp_path / 'source.mp4', tmp_path / 'matte.mp4', tmp_path / 'bg.png'
    Image.new('RGB', (160, 120), 'blue').save(bg)
    make_clip(source, 'red')
    make_clip(matte, 'white', vf, size=size)
    with pytest.raises(ValueError, match='Máscara externa incompatível'):
        cf_chroma.render(source, bg, tmp_path, external_matte=matte)
    assert not list((tmp_path / 'acabamento').glob('*.mp4')) if (tmp_path / 'acabamento').exists() else True


def test_submillisecond_matte_frame_shift_is_rejected(tmp_path):
    source, matte, bg = tmp_path / 'source.mp4', tmp_path / 'shifted.mp4', tmp_path / 'bg.png'
    Image.new('RGB', (64, 64), 'blue').save(bg)
    for path, expression in [(source, 'settb=1/1000000'),
                             (matte, "settb=1/1000000,setpts='PTS+if(eq(N,1),500,0)'")]:
        ff('-f', 'lavfi', '-i', 'color=red:s=64x64:r=10:d=1', '-vf', expression,
           '-fps_mode', 'passthrough', '-enc_time_base', '1:1000000', '-video_track_timescale', '1000000',
           '-c:v', 'libx264', path)
    with pytest.raises(ValueError, match='timestamps'):
        cf_chroma.render(source, bg, tmp_path, external_matte=matte)


def test_matroska_without_stream_duration_uses_last_frame(tmp_path):
    source, matte, bg = tmp_path / 'source.mkv', tmp_path / 'matte.mkv', tmp_path / 'bg.png'
    Image.new('RGB', (64, 64), 'blue').save(bg)
    for path, color in [(source, 'red'), (matte, 'white')]:
        ff('-f', 'lavfi', '-i', f'color={color}:s=64x64:r=10:d=1', '-c:v', 'libx264', path)
    stream, duration, _ = cf_chroma._frame_timing(source)
    assert stream.get('duration') in (None, 'N/A')
    assert float(duration) == pytest.approx(1)
    assert cf_chroma.render(source, bg, tmp_path, external_matte=matte).is_file()
