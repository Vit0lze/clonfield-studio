"""Display geometry survives stills, fitted cuts and mixed-orientation sequences."""
import subprocess

from PIL import Image, ImageDraw

import cf_finish as finish


def ff(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def test_anamorphic_clip_and_sequence_preserve_circle(tmp_path, monkeypatch):
    path = tmp_path / 'circle.png'
    im = Image.new('RGB', (320, 160), 'blue')
    ImageDraw.Draw(im).ellipse((120, 40, 199, 119), fill='white')
    im.save(path)
    source = tmp_path / 'source.mp4'
    rotated = tmp_path / 'rotated.mp4'
    ff('-loop', '1', '-framerate', '12', '-i', path, '-vf', 'scale=160:160,setsar=2/1', '-t', '1',
       '-c:v', 'libx264', '-pix_fmt', 'yuv420p', source)
    ff('-display_rotation:v:0', '90', '-i', source, '-c', 'copy', rotated)
    still = tmp_path / 'still.png'
    finish.extract_frame(source, 0, still)

    def inspect(path, expected_size, bars=None):
        with Image.open(path) as image:
            assert image.size == expected_size
            bright = image.convert('L').point(lambda v: 255 if v > 190 else 0).getbbox()
            x0, y0, x1, y1 = bright
            assert abs((x1 - x0) - (y1 - y0)) <= 4
            if bars:
                color = image.convert('RGB')
                for point in bars:
                    assert max(color.getpixel(point)) < 8

    inspect(still, (320, 160))
    monkeypatch.setitem(finish.SIZES, 'Teste 1:1', (160, 160))
    for fit in ('Preencher', 'Manter imagem inteira'):
        clip, _, _ = finish.video_edit(source, finish.CLIP, 0, .8, 'Teste 1:1', fit, True, tmp_path)
        frame = tmp_path / 'output.png'
        ff('-i', clip, '-frames:v', '1', '-threads', '1', frame)
        inspect(frame, (160, 160), [(80, 20), (80, 139)] if fit == 'Manter imagem inteira' else None)

    monkeypatch.setitem(finish.SEQUENCE_SIZES, 'Teste 1:1', (160, 160))
    joined, _ = finish.video_sequence([source, rotated], '', 'Teste 1:1', 'Manter imagem inteira', True, tmp_path)
    for time, bars in (('0.25', [(80, 20), (80, 139)]), ('1.25', [(20, 80), (139, 80)])):
        frame = tmp_path / f'joined-{time}.png'
        ff('-ss', time, '-i', joined, '-frames:v', '1', '-threads', '1', frame)
        inspect(frame, (160, 160), bars)
