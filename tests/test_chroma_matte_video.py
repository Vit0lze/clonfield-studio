"""Real FFmpeg output matte follows animated masks and source frame times."""
import json
import subprocess

from PIL import Image

import cf_chroma


def ff(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def timestamps(path):
    data = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                    'frame=best_effort_timestamp_time', '-of', 'json', str(path)])
    return [float(frame['best_effort_timestamp_time']) for frame in json.loads(data)['frames']]


def test_matte_video_tracks_animated_exclusion_and_vfr(tmp_path):
    source, background = tmp_path / 'source.mp4', tmp_path / 'blue.png'
    Image.new('RGB', (160, 120), 'blue').save(background)
    ff('-f', 'lavfi', '-i', 'color=red:s=160x120:r=10:d=2', '-vf', "select='not(eq(mod(n,3),1))'",
       '-fps_mode', 'vfr', '-c:v', 'libx264', source)
    box = {'x': .1, 'y': .2, 'w': .2, 'h': .4,
           'keyframes': [{'time': 1, 'x': .7, 'y': .2, 'w': .2, 'h': .4}]}
    composition, still, mask = cf_chroma.render(source, background, tmp_path, despill=False, matte_preview=True,
                                                 matte_video=True, exclusion_boxes=[box])
    assert still.suffix == '.png' and mask.suffix == '.mp4'
    info = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                                               'stream=codec_type,codec_name,pix_fmt', '-of', 'json', str(mask)]))
    assert len(info['streams']) == 1 and info['streams'][0]['codec_type'] == 'video'
    assert info['streams'][0]['codec_name'] == 'h264' and info['streams'][0]['pix_fmt'] == 'yuv420p'
    before, comp_times, mask_times = timestamps(source), timestamps(composition), timestamps(mask)
    assert len(before) == len(comp_times) == len(mask_times)
    assert max(abs(a-b) for a, b in zip(before, mask_times)) < .005
    assert max(abs(a-b) for a, b in zip(before, comp_times)) < .005
    for frame_index, removed, kept in [(0, 32, 128), (3, 80, 32), (7, 128, 32)]:
        images = []
        for path, label in ((composition, 'comp'), (mask, 'mask')):
            frame = tmp_path / f'{label}-{frame_index}.png'
            ff('-i', path, '-vf', f'select=eq(n\\,{frame_index})', '-fps_mode', 'vfr', '-frames:v', '1', frame)
            images.append(Image.open(frame).convert('RGB'))
        comp, matte = images
        assert comp.getpixel((removed, 48))[2] > 180 and comp.getpixel((kept, 48))[0] > 180
        assert max(matte.getpixel((removed, 48))) < 35 and min(matte.getpixel((kept, 48))) > 220
    assert Image.open(still).convert('L').getpixel((32, 48)) == 0


def test_matte_video_return_contract_without_png(tmp_path):
    source, background = tmp_path / 'source.mp4', tmp_path / 'background.png'
    Image.new('RGB', (64, 64), 'blue').save(background)
    ff('-f', 'lavfi', '-i', 'color=green:s=64x64:r=5:d=1', '-c:v', 'libx264', source)
    legacy = cf_chroma.render(source, background, tmp_path, despill=False)
    video, mask = cf_chroma.render(source, background, tmp_path, despill=False, matte_video=True)
    assert legacy.is_file() and video.is_file() and mask.is_file()
