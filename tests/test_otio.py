import json

import pytest

import cf_otio


def example():
    return cf_otio.build('Filme', 24, [
        {'name': 'A', 'path': 'shots/a 1.mp4', 'frames': 24, 'metadata': {'shot_id': 'a'}},
        {'name': 'B', 'path': 'shots/b.mp4', 'frames': 48}],
        [{'name': 'Música', 'path': 'audio/music.wav'}, {'name': 'Efeitos', 'path': 'audio/fx.wav'}])


def test_structure_and_editorial_ranges():
    result = json.loads(json.dumps(example()))
    assert result['OTIO_SCHEMA'] == 'Timeline.1'
    stack = result['tracks']
    assert stack['OTIO_SCHEMA'] == 'Stack.1'
    video, music, fx = stack['children']
    assert [track['kind'] for track in (video, music, fx)] == ['Video', 'Audio', 'Audio']
    a, b = video['children']
    assert a['OTIO_SCHEMA'] == 'Clip.2'
    assert a['metadata']['clonfield'] == {'shot_id': 'a'}
    assert a['source_range']['duration']['value'] == 24
    assert b['source_range']['duration']['value'] == 48
    assert music['children'][0]['source_range']['duration']['value'] == 72
    assert fx['children'][0]['source_range']['duration']['rate'] == 24
    assert a['media_references']['DEFAULT_MEDIA']['target_url'] == 'shots/a%201.mp4'


@pytest.mark.parametrize('path', ['/absolute', '../secret', 'x/../y', 'file:secret', 'x\\y', ''])
def test_unsafe_paths_rejected(path):
    with pytest.raises(ValueError):
        cf_otio.build('x', 24, [{'name': 'x', 'path': path, 'frames': 1}], [])


def test_otio_sdk_when_installed():
    otio = pytest.importorskip('opentimelineio')
    timeline = otio.adapters.read_from_string(json.dumps(example()), adapter_name='otio_json')
    assert len(timeline.tracks) == 3
    assert timeline.duration().value == 72
    assert timeline.tracks[0][0].media_reference.target_url == 'shots/a%201.mp4'

    data = cf_otio.build('Dissolvência', 24, [
        {'name': 'A', 'path': 'a.mp4', 'frames': 12},
        {'name': 'B', 'path': 'b.mp4', 'frames': 12, 'dissolve_frames': 5},
    ], [])
    timeline = otio.adapters.read_from_string(json.dumps(data), adapter_name='otio_json')
    track = timeline.tracks[0]
    transition = track[1]
    assert isinstance(transition, otio.schema.Transition)
    assert timeline.duration() == otio.opentime.RationalTime(19, 24)
    assert track.range_of_child(transition) == otio.opentime.TimeRange(
        otio.opentime.RationalTime(7, 24), otio.opentime.RationalTime(5, 24))


def test_odd_and_one_frame_dissolves_have_exact_source_handles():
    picture = [
        {'name': 'A', 'path': 'a.mp4', 'frames': 12},
        {'name': 'B', 'path': 'b.mp4', 'frames': 8, 'dissolve_frames': 5},
        {'name': 'C', 'path': 'c.mp4', 'frames': 7, 'dissolve_frames': 1},
    ]
    result = cf_otio.build('Corte', 24, picture, [{'name': 'Mix', 'path': 'mix.wav'}])
    video, sound = result['tracks']['children']
    a, ab, b, bc, c = video['children']
    assert [(item['in_offset']['value'], item['out_offset']['value']) for item in (ab, bc)] == [(2, 3), (0, 1)]
    assert all(item['transition_type'] == 'SMPTE_Dissolve' for item in (ab, bc))
    assert [(item['source_range']['start_time']['value'], item['source_range']['duration']['value'])
            for item in (a, b, c)] == [(0, 9), (2, 5), (0, 7)]
    assert sound['children'][0]['source_range']['duration']['value'] == 21
    picture[2]['dissolve_frames'] = 3
    with pytest.raises(ValueError, match='quadro fora'):
        cf_otio.build('Sobreposição inválida', 24, picture, [])
