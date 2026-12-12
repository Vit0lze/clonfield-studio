"""Tracking does not claim a short MKV was cut at twelve seconds."""
import subprocess

import numpy as np

import cf_track


def test_short_mkv_without_stream_duration_does_not_claim_twelve_second_cut(tmp_path, monkeypatch):
    path = tmp_path / 'short.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=160x120:r=12:d=1',
                    '-c:v', 'libx264', '-threads', '1', str(path)], check=True)
    width, height, times, duration = cf_track._probe(path, None)
    assert len(times) == 12 and times[-1] < 1 and duration is None
    monkeypatch.setattr(cf_track, '_match', lambda image, template, x, y: (x, y, 1.0, 1.0))
    result = cf_track.track(path, dict(x=.1, y=.1, w=.5, h=.5))
    assert 'limitado aos primeiros 12' not in (result['warning'] or '')
    assert 'duração total' in result['warning']
