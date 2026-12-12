"""Speed changes preserve VFR timestamps and the duration of the final frame."""
import json
import subprocess

import pytest

import cf_cinema
import cf_steps


def make_video(path, count):
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=160x160:r=10:d=1.9',
                    '-vf', "select='eq(n,1)+not(mod(n,3))'", '-frames:v', str(count),
                    '-fps_mode', 'vfr', '-c:v', 'libx264', str(path)], check=True)


def timestamps(path):
    document = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames', '-show_entries',
                                        'frame=best_effort_timestamp_time', '-of', 'json', str(path)])
    return [float(frame['best_effort_timestamp_time']) for frame in json.loads(document)['frames']]


@pytest.mark.parametrize(('count', 'factor'), [(8, 8), (8, .5), (1, 2)])
def test_uses_exact_visual_clock_without_inserting_or_dropping_frames(tmp_path, count, factor):
    source = tmp_path / 'variable.mp4'
    make_video(source, count)
    source_frames = timestamps(source)
    assert len(source_frames) == count
    if count > 1:
        assert source_frames[-1] == pytest.approx(1.8)
    result = cf_steps.run_video_fx({}, None, {'video': {'path': str(source)}}, {'op': 'speed', 'factor': factor}, tmp_path)['video']['path']
    assert timestamps(result) == pytest.approx([time / factor for time in source_frames], abs=1e-6)
    assert cf_cinema._video_duration(result) == pytest.approx(cf_cinema._video_duration(source) / factor, abs=2e-6)
