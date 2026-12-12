"""Technical checks report incomplete work and detect trailing freezes."""
import subprocess
from types import SimpleNamespace

from PIL import Image

import cf_capabilities
import cf_recipes
import cf_refine


def test_image_unavailable_check_is_incomplete(tmp_path):
    image = tmp_path / 'image.png'
    Image.new('RGB', (32, 32), 'red').save(image)
    result = cf_capabilities.run_quality_gate({}, None, {'image': {'path': str(image)}},
                                              {'checks': ['structure']}, tmp_path)['report']['value']
    assert result['passed'] is False
    assert result['status'] == 'incomplete'
    assert result['reasons'][0]['line'] == 'structure'


def test_video_gate_detects_freeze_after_motion(tmp_path):
    path = tmp_path / 'freeze.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=128x96:r=12:d=1',
                    '-vf', 'tpad=stop_mode=clone:stop_duration=2', '-c:v', 'libx264', '-threads', '2', str(path)], check=True)
    ctx = SimpleNamespace(check=lambda: None)
    result = cf_capabilities.run_video_quality_gate({}, ctx, {'video': {'path': str(path)}}, {}, tmp_path)['report']['value']
    assert result['passed'] is False
    assert result['freeze'] and .7 < result['freeze'][0]['start'] < 1.2
    assert abs(result['freeze'][0]['end'] - 3) < .15


def test_video_review_recipe_reports_dark_interval_and_clean_motion(tmp_path):
    path = tmp_path / 'dark.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=128x96:r=12:d=4', '-vf',
                    "drawbox=color=black:t=fill:enable='between(t,1,2.5)'", '-c:v', 'libx264', '-threads', '2', str(path)], check=True)
    recipe = cf_recipes.get('conferir_continuidade')
    values = cf_recipes.resolve(recipe, {'video': 'uploaded', 'freeze_seconds': 3, 'black_seconds': 1})
    node, = recipe.build(values)['nodes']
    ctx = SimpleNamespace(check=lambda: None)
    step = cf_capabilities.Registry({}, None).get(node['cap'])
    report = step.run({}, ctx, {'video': {'path': str(path)}}, node['params'], tmp_path)['report']['value']
    assert report['status'] == 'fail' and not report['freeze']
    interval, = report['black']
    assert .95 <= interval['start'] <= 1.05 and 2.5 <= interval['end'] <= 2.65
    assert cf_refine.video_quality(path, ctx.check, freeze_seconds=3, black_seconds=2)['passed']


def test_terminal_black_and_freeze_at_exact_threshold(tmp_path):
    path = tmp_path / 'black.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'color=black:s=128x96:r=10:d=1', '-c:v', 'libx264', '-threads', '2', str(path)], check=True)
    ctx = SimpleNamespace(check=lambda: None)
    report = cf_capabilities.run_video_quality_gate({}, ctx, {'video': {'path': str(path)}}, {}, tmp_path)['report']['value']
    assert not report['passed']
    assert report['black'][0]['start'] == 0 and report['black'][0]['end'] == 1
    assert report['freeze'][0]['start'] == 0 and report['freeze'][0]['end'] == 1


def test_last_frame_change_closes_black_interval_before_eof(tmp_path):
    path = tmp_path / 'vfr.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    "color=black:s=128x96:r=10:d=1.1,drawbox=color=red:w=iw:h=ih:t=fill:enable='gte(t,1)'",
                    '-vf', "select='not(mod(n,2))+eq(n,3)'", '-fps_mode', 'vfr', '-c:v', 'libx264', '-threads', '2', str(path)], check=True)
    report = cf_refine.video_quality(path, lambda: None, freeze_seconds=3, black_seconds=1)
    interval, = report['black']
    assert interval['start'] == 0 and interval['end'] == 1
    assert report['duration'] > interval['end']


def test_single_frame_hold_is_reported(tmp_path):
    path = tmp_path / 'held.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=128x96:r=1:d=1',
                    '-c:v', 'libx264', '-threads', '2', str(path)], check=True)
    report = cf_refine.video_quality(path, lambda: None)
    assert report['freeze'] == [{'start': 0, 'end': 1, 'duration': 1}]
    assert not report['black']


def test_rapid_global_luma_alternation_has_actionable_timestamps(tmp_path):
    def render(path, expression):
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=128x96:r=12:d=2',
                        '-vf', f"drawbox=color=white:t=fill:enable='{expression}'",
                        '-c:v', 'libx264', '-threads', '1', str(path)], check=True)

    flicker, cut = tmp_path / 'flicker.mp4', tmp_path / 'cut.mp4'
    render(flicker, 'not(mod(n,2))')
    render(cut, 'gte(t,1)')
    report = cf_refine.video_quality(flicker, lambda: None)
    assert report['passed'] and not report['freeze'] and not report['black']
    assert report['frame_count'] == 24
    interval, = report['flicker']
    assert interval['start'] == 0 and 1.8 < interval['end'] < 2
    assert interval['changes'] == 23 and interval['peak_luma_delta'] > .5
    assert cf_refine.video_quality(cut, lambda: None)['flicker'] == []


def test_long_vfr_step_and_early_audio_are_reported_on_separate_clocks(tmp_path):
    path = tmp_path / 'cadencia.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-itsoffset', '0.5', '-f', 'lavfi', '-i',
                    'testsrc2=s=128x96:r=10:d=2', '-f', 'lavfi', '-i', 'sine=d=3',
                    '-map', '0:v', '-map', '1:a', '-vf', "select='not(between(n,5,12))'",
                    '-fps_mode', 'vfr', '-c:v', 'libx264', '-threads', '1', '-c:a', 'pcm_s16le', str(path)], check=True)
    report = cf_refine.video_quality(path, lambda: None, freeze_seconds=3)
    assert report['picture_start'] == .5
    assert report['frame_count'] == 12 and report['passed']
    gap, = report['gaps']
    assert .39 < gap['start'] < .41 and 1.29 < gap['end'] < 1.31
    assert not report['flicker']


def test_clock_terminates_probe_on_cancel(tmp_path, monkeypatch):
    import cf_refine
    path = tmp_path / 'source'
    path.write_bytes(b'x')
    class Cancel(Exception):
        pass
    class Probe:
        killed = False
        def wait(self, timeout=None):
            if not self.killed:
                raise subprocess.TimeoutExpired('ffprobe', timeout)
            return -9
        def poll(self):
            return -9 if self.killed else None
        def kill(self):
            self.killed = True
    probe = Probe()
    monkeypatch.setattr(subprocess, 'Popen', lambda *args, **kwargs: probe)
    calls = 0
    def check():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Cancel()
    import pytest
    with pytest.raises(Cancel):
        cf_refine._video_clock(path, check)
    assert probe.killed
