"""Finish timestamps follow decoded picture even when audio starts much earlier."""
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

import cf_finish as finish


def ff(*args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def test_delayed_picture_still_board_and_clip(tmp_path):
    source = tmp_path / 'delayed.mkv'
    ff('-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=48000:duration=16',
       '-itsoffset', '15', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=12:d=1',
       '-map', '1:v', '-map', '0:a', '-c:v', 'libx264', '-c:a', 'aac', source)
    assert finish.video_duration(source) == pytest.approx(1, abs=.01)
    _, frame, _ = finish.video_edit(source, finish.STILL, .5, 1, 'Original', 'Preencher', False, tmp_path)
    with Image.open(frame) as image:
        assert image.convert('RGB').getpixel((32, 32))[0] > 200
    _, tail, _ = finish.video_edit(source, finish.STILL, .99, 1, 'Original', 'Preencher', False, tmp_path)
    assert Path(tail).is_file()
    _, board, _ = finish.video_edit(source, finish.BOARD, 0, 1, 'Original', 'Preencher', False, tmp_path)
    assert Path(board).is_file()
    clip, _, _ = finish.video_edit(source, finish.CLIP, .25, .5, 'Original', 'Preencher', False, tmp_path)
    streams = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
        'stream=codec_type,duration', '-of', 'json', clip]))['streams']
    durations = {s['codec_type']: float(s['duration']) for s in streams}
    assert durations['video'] == pytest.approx(.5, abs=.03)
    assert durations['audio'] == pytest.approx(.5, abs=.05)


def test_sequence_uses_picture_duration_and_accepts_silent_video(tmp_path, monkeypatch):
    source = tmp_path / 'delayed.mkv'
    silent = tmp_path / 'silent.mp4'
    ff('-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=48000:duration=3',
       '-itsoffset', '2', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=12:d=1',
       '-map', '1:v', '-map', '0:a', '-c:v', 'libx264', '-c:a', 'aac', source)
    ff('-f', 'lavfi', '-i', 'color=blue:s=64x64:r=12:d=1', '-c:v', 'libx264', silent)
    monkeypatch.setitem(finish.SEQUENCE_SIZES, 'Quadrado · 1:1', (64, 64))
    out, _ = finish.video_sequence([source, silent], '', 'Quadrado · 1:1', 'Preencher', False, tmp_path)
    assert finish.video_duration(out) == pytest.approx(2, abs=.06)
