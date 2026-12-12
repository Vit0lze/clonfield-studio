"""A square-pixel scenario retains its display geometry on anamorphic footage."""
import json
import subprocess

from PIL import Image, ImageDraw
import pytest

import cf_asset_graph
import cf_chroma
import cf_cinema


@pytest.mark.parametrize('video_background', [False, True])
@pytest.mark.parametrize('rotation', [0, 90])
def test_anamorphic_source_preserves_background_circle(tmp_path, video_background, rotation):
    source = tmp_path / 'source.mp4'
    background = tmp_path / 'background.png'
    im = Image.new('RGB', (320, 240), 'black')
    ImageDraw.Draw(im).ellipse((120, 80, 199, 159), fill='white')
    im.save(background)
    if video_background:
        source_image = background
        background = tmp_path / 'background.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-loop', '1', '-framerate', '10', '-i', str(source_image),
                        '-vf', 'scale=160:240,setsar=2/1,format=yuv420p', '-t', '1', '-c:v', 'libx264', str(background)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'color=green:s=160x120:r=10:d=1', '-vf', 'setsar=2/1',
                    '-c:v', 'libx264', str(source)], check=True)
    if rotation:
        original = source
        source = tmp_path / 'rotated.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-display_rotation:v:0', str(rotation), '-i', str(original),
                        '-c', 'copy', str(source)], check=True)
    # Keep the circle inside the narrow portrait viewport while exercising re-sampling.
    motion = {'start_zoom': 1.05, 'end_zoom': 1.08} if rotation else None
    result = cf_chroma.render(source, background, tmp_path, key_color='#008000', despill=False,
                              background_motion=motion)
    info = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=sample_aspect_ratio', '-of', 'json', str(result)]))
    assert info['streams'][0]['sample_aspect_ratio'] == ('1:2' if rotation else '2:1')
    frame = tmp_path / 'display.png'
    display_size = '120:320' if rotation else '320:120'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(result), '-vf',
                    f'scale={display_size},setsar=1', '-frames:v', '1', str(frame)], check=True)
    def assert_round(path):
        with Image.open(path) as frame_image:
            bounds = frame_image.convert('L').point(lambda value: 255 if value > 180 else 0).getbbox()
        assert bounds
        left, top, right, bottom = bounds
        assert abs((right - left) - (bottom - top)) <= 4

    assert_round(frame)
    version = cf_asset_graph.publish(tmp_path, result, [tmp_path], kind='video')['version']['version_id']
    canvas = [180, 384] if rotation else [384, 160]
    timeline = {'schema': 'Timeline.v1', 'size': canvas, 'video': [{'id': 'chroma', 'src': version, 'dur': .75}]}
    output = tmp_path / 'cinema-render'
    movie = cf_cinema.render(timeline, tmp_path, output)['film']['file']
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(output / movie), '-frames:v', '1', '-threads', '1', str(frame)], check=True)
    assert_round(frame)
