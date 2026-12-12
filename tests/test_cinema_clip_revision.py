"""Stale index edits cannot target a different clip after a concurrent change."""
import copy

import pytest

import cf_asset_graph as assets
import cf_cinema as cinema


def test_stale_audio_index_is_refused_without_editing_another_clip(tmp_path):
    paths = []
    for name in ('a', 'b', 'c'):
        path = tmp_path / (name + '.wav')
        path.write_bytes(name.encode())
        paths.append(assets.publish(tmp_path, path, [tmp_path], kind='audio')['version']['version_id'])
    timeline = dict(schema='Timeline.v1', fps=24, size=[160, 160],
                    video=[dict(id='s', src={'color': 'black'}, dur=3)],
                    audio={'voice': [dict(src=p, at=i * .5) for i, p in enumerate(paths)]})
    project = cinema.create_project(tmp_path, 'Test', timeline=timeline)
    original_revision = project['revision']
    changed = cinema.update_clip(tmp_path, project['id'], 'voice', 0, {'remove': True}, expected_revision=original_revision)
    assert [c['src'] for c in changed['timeline']['audio']['voice']] == paths[1:]
    before = copy.deepcopy(cinema.load_project(tmp_path, project['id']))
    with pytest.raises(ValueError, match='mudou'):
        cinema.update_clip(tmp_path, project['id'], 'voice', 1, {'remove': True}, expected_revision=original_revision)
    assert cinema.load_project(tmp_path, project['id']) == before
    latest = cinema.update_clip(tmp_path, project['id'], 'voice', 0, {'remove': True}, expected_revision=changed['revision'])
    assert [c['src'] for c in latest['timeline']['audio']['voice']] == [paths[2]]


def test_invalid_expected_revision_does_not_mutate(tmp_path):
    project = cinema.create_project(tmp_path, 'Test')
    with pytest.raises(ValueError, match='Revisão esperada'):
        cinema.update_clip(tmp_path, project['id'], 'voice', 0, {'remove': True}, expected_revision=True)
    assert cinema.load_project(tmp_path, project['id'])['revision'] == project['revision']
