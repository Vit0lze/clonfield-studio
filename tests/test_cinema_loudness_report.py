"""Cinema reports only integrated measurements that the delivered signal supports."""
import json
import subprocess

import pytest

import cf_asset_graph as assets
import cf_cinema as cinema


def make_audio(path, source, *options):
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', source, *options, str(path)], check=True)


@pytest.mark.parametrize(('source', 'gain', 'status'), [
    ('anullsrc=r=48000:cl=stereo:d=1', None, 'silent'),
    ('sine=f=1000:r=48000:d=0.25', None, 'too_short'),
    ('sine=f=1000:r=48000:d=1', '-60dB', 'below_gate'),
])
def test_unavailable_loudness_distinguishes_silence_short_and_quiet(tmp_path, source, gain, status):
    path = tmp_path / 'audio.wav'
    make_audio(path, source, *(['-af', f'volume={gain}'] if gain else []))
    measured = cinema.integrated_lufs(path)
    assert measured['I'] is None and measured['status'] == status
    assert (measured['true_peak'] is None) == (status == 'silent')


def test_final_decoded_aac_peak_is_compared_with_delivery_target(tmp_path):
    path = tmp_path / 'hot.m4a'
    make_audio(path, 'aevalsrc=0.99*sin(2*PI*997*t):s=48000:d=1', '-c:a', 'aac', '-b:a', '192k')
    measured = cinema.integrated_lufs(path)
    assert measured['status'] == 'measured' and measured['I'] is not None
    assert measured['true_peak'] > cinema.LOUDNESS['TP'] and measured['peak_over_target'] is True


def test_ab_with_a_silent_cut_has_no_loudness_difference(tmp_path):
    tone = tmp_path / 'music.wav'
    make_audio(tone, 'sine=f=1000:r=48000:d=1.5')
    version = assets.publish(tmp_path, tone, [tmp_path], kind='audio')['version']['version_id']
    timeline = {'schema': 'Timeline.v1', 'size': [160, 160],
                'video': [{'id': 'p', 'src': {'color': 'blue'}, 'dur': 1.5}]}
    project = cinema.create_project(tmp_path, 'Comparação', timeline, cuts={
        'silencio': {'label': 'Silêncio'}, 'musica': {'label': 'Com música', 'music': [{'src': version, 'at': 0}]},
    })
    records, files = cinema.export_project(tmp_path, project, ['silencio', 'musica'], tmp_path / 'out')
    quiet, music = [r['film']['loudness'] for r in records]
    assert quiet == {'I': None, 'status': 'silent', 'true_peak': None, 'peak_over_target': None}
    assert music['status'] == 'measured' and -17 < music['I'] < -15
    report, = [p for p in files if p.name.endswith('.ab.json')]
    parsed = json.loads(report.read_text())
    assert parsed['picture_identical'] is True and parsed['loudness_spread_lu'] is None
