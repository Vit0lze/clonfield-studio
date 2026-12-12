"""A dissolve overlaps shots without losing frames or changing editorial playback."""
import json
import math
import subprocess
import wave
import zipfile
from array import array

import pytest
from httpx import ASGITransport, AsyncClient

import cf_api
import cf_asset_graph
import cf_cinema as cinema
import cf_factory


def pixels(path):
    raw = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:v:0',
        '-vf', 'scale=1:1', '-pix_fmt', 'rgb24', '-threads', '1', '-f', 'rawvideo', '-'])
    return [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_dissolve_render_cache_and_editorial(tmp_path, monkeypatch, asgi_loop_tick):
    base = tmp_path / 'studio'
    timeline = {'schema': 'Timeline.v1', 'name': 'dissolve', 'fps': 24, 'size': [160, 160],
                'video': [{'id': 'red', 'src': {'color': 'red'}, 'dur': 1},
                          {'id': 'blue', 'src': {'color': 'blue'}, 'dur': 1},
                          {'id': 'green', 'src': {'color': 'green'}, 'dur': 1}]}
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    app = cf_api.build_app(base, base / 'output', lambda v: v == 'test', 'test')
    out = tmp_path / 'render'
    before = cinema.render(timeline, base, out)
    assert before['frames'] == 72
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver',
                           headers={'Authorization': 'Bearer test'}) as client:
        route = '/clonfield/api/cinema/projects'
        project = (await client.post(route, json={'title': 'Dissolve', 'timeline': timeline})).raise_for_status().json()
        shot = f"{route}/{project['id']}/shots"
        for ident, invalid in [('red', 6), ('blue', -1), ('blue', 24), ('blue', 1.5), ('blue', True)]:
            response = await client.post(f'{shot}/{ident}', json={'dissolve_frames': invalid, 'expected_revision': project['revision']})
            assert response.status_code == 400
        response = await client.post(f'{shot}/blue', json={'dissolve_frames': 6, 'expected_revision': project['revision']})
        project = response.raise_for_status().json()
        assert project['shots'][1]['dissolve_frames'] == 6
        assert (project['shots'][1]['start'], project['shots'][1]['end'], project['duration_s']) == (.75, 1.75, 2.75)
        assert project['shots'][0]['spec'] != cinema.shot_spec(timeline['video'][0])
        assert project['shots'][2]['spec'] == cinema.shot_spec(timeline['video'][2])
        assert (await client.post(f'{shot}/blue', json={'dissolve_frames': 0, 'expected_revision': 1})).status_code == 409
        assert (await client.post(f'{shot}/green', json={'dissolve_frames': 18, 'expected_revision': project['revision']})).status_code == 400
        project_route = f"{route}/{project['id']}"
        moved = (await client.post(f'{project_route}/order', json={'order': ['green', 'red', 'blue']})).raise_for_status().json()
        assert moved['shots'][2]['dissolve_frames'] == 6
        moved = (await client.post(f'{project_route}/order', json={'order': ['blue', 'red', 'green']})).raise_for_status().json()
        assert moved['duration_s'] == 3 and all(s['dissolve_frames'] == 0 for s in moved['shots'])
    edited = cinema.compose(project, project['cut'])
    result = cinema.render(edited, base, out)
    assert result['frames'] == 66
    assert result['segments'][2]['key'] == before['segments'][2]['key']
    repeat = cinema.render(edited, base, out)
    assert repeat['rendered'] == []
    assert repeat['film']['sha256'] == result['film']['sha256']

    frames = pixels(out / result['film']['file'])
    assert len(frames) == 66
    assert frames[17][0] > 200 and frames[17][2] < 30
    assert frames[24][2] > 200 and frames[24][0] < 30
    assert all(r > 10 and b > 10 for r, _, b in frames[18:24])
    assert frames[20][0] > 30 and frames[20][2] > 30
    assert frames[19][0] > frames[22][0] and frames[19][2] < frames[22][2]

    package = cinema.editorial_package(base, result, out)
    with zipfile.ZipFile(package) as archive:
        otio = json.loads(archive.read('timeline.otio'))
        clips = otio['tracks']['children'][0]['children']
        assert [c['source_range']['duration']['value'] for c in clips] == [18, 24, 24]
        for i, clip in enumerate(clips):
            ref = clip['media_references'][clip['active_media_reference_key']]['target_url']
            assert ref == f'planos/{i + 1:03d}.mp4'
            media = tmp_path / f'editorial-{i}.mp4'
            media.write_bytes(archive.read(ref))
            conformed = pixels(media)
            offset = sum(c['source_range']['duration']['value'] for c in clips[:i])
            assert len(conformed) == clip['source_range']['duration']['value']
            # Allow a small codec difference if the film was joined by re-encoding.
            assert all(abs(a - b) <= 8 for a, b in zip(conformed[2], frames[offset + 2]))
        assembly = json.loads(archive.read('timeline-montagem.otio'))
        remix = json.loads(archive.read('timeline-remix.otio'))
        assert remix['tracks']['children'][0] == assembly['tracks']['children'][0]
        assert len(assembly['tracks']['children']) == 2
        assert len(remix['tracks']['children']) == 4
        assert otio['metadata']['clonfield']['editable_dissolves'] == 'timeline-montagem.otio'
        a, transition, b, c = assembly['tracks']['children'][0]['children']
        assert transition['OTIO_SCHEMA'] == 'Transition.1'
        assert transition['in_offset']['value'] == transition['out_offset']['value'] == 3
        assert [item['source_range']['duration']['value'] for item in (a, b, c)] == [21, 21, 24]
        assert b['source_range']['start_time']['value'] == 3
        for item, rgb in [(a, 0), (b, 2)]:
            path = item['media_references']['DEFAULT_MEDIA']['target_url']
            media = tmp_path / path.replace('/', '-')
            media.write_bytes(archive.read(path))
            plate = pixels(media)
            assert len(plate) == 24 and plate[0][rgb] > 200 and plate[-1][rgb] > 200
            assert min(plate[0][0], plate[0][2]) < 30


def test_dissolve_moves_and_crossfades_original_sound(tmp_path):
    base = tmp_path / 'studio'
    video = []
    for color, frequency in [('red', 480), ('blue', 960)]:
        source = tmp_path / f'{color}.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color={color}:s=160x160:r=24:d=1',
                        '-f', 'lavfi', '-i', f'sine=f={frequency}:r=48000:d=1',
                        '-c:v', 'libx264', '-c:a', 'aac', str(source)], check=True)
        version = cf_asset_graph.publish(base, source, [tmp_path], kind='video')['version']['version_id']
        video.append({'id': color, 'src': version, 'dur': 1, 'source_audio': True})
    video[1]['dissolve_frames'] = 6
    timeline = {'schema': 'Timeline.v1', 'fps': 24, 'size': [160, 160], 'video': video}
    out = tmp_path / 'render'
    record = cinema.render(timeline, base, out)
    # Decode the float stem to signed PCM for the standard-library WAV reader.
    wav = tmp_path / 'audition.wav'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(out / record['stems'][2]), '-ac', '1', str(wav)], check=True)
    with wave.open(str(wav), 'rb') as stream:
        assert stream.getnframes() == 84_000
        samples = array('h', stream.readframes(stream.getnframes()))

    def level(at, hz):
        start = round(at * 48000)
        window = samples[start:start + 2400]
        return abs(sum(value * math.sin(2 * math.pi * hz * i / 48000) for i, value in enumerate(window)))

    early = level(.5, 480)
    late = level(1.25, 960)
    assert level(.5, 960) < early / 10 and level(1.25, 480) < late / 10
    assert .35 < level(.85, 480) / early < .65
    assert .35 < level(.85, 960) / late < .65
    assert level(.76, 480) > level(.94, 480) * 2
    assert level(.94, 960) > level(.76, 960) * 2
