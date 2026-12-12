"""Picture edits preserve the saved sound and caption edits outside the new end."""
import array
import subprocess

from httpx import ASGITransport, AsyncClient
import pytest

import cf_api
import cf_asset_graph
import cf_cinema
import cf_factory
import cf_subtitles


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_dissolve_parks_late_sound_and_captions_until_the_film_is_extended(tmp_path, monkeypatch, asgi_loop_tick):
    source = tmp_path / 'tone.wav'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=400:duration=2:sample_rate=48000',
                    str(source)], check=True)
    base = tmp_path / 'studio'
    ident = cf_asset_graph.publish(base, source, [tmp_path], kind='audio')['version']['version_id']
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    app = cf_api.build_app(base, base / 'output', lambda value: value == 'test', 'test')
    timeline = {
        'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 24,
        'video': [{'id': 'a', 'src': {'color': 'black'}, 'dur': 2}, {'id': 'b', 'src': {'color': 'red'}, 'dur': 3}],
        'audio': {'voice': [{'src': ident, 'at': 0, 'in': 1, 'dur': 4, 'note': 'Fala'}],
                  'sfx': [{'src': ident, 'at': 4.75}]},
        'captions': [{'start': 4.2, 'end': 4.8, 'text': 'Parcial'}, {'start': 4.75, 'end': 4.95, 'text': 'Fim'}],
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        made = (await client.post('cinema/projects', json={'title': 'Cauda da montagem', 'timeline': timeline})).raise_for_status().json()
        url = f"cinema/projects/{made['id']}"
        shortened = (await client.post(url + '/shots/b', json={'dissolve_frames': 12,
                      'expected_revision': made['revision']})).raise_for_status().json()
        assert shortened['duration_s'] == 4.5
        cuts = shortened['cuts_view'][shortened['cut']]['lanes']
        voice, = cuts['voice']
        assert (voice['dur'], voice['set_dur'], voice['coverage'], voice['source_in']) == (1, 4, 'source_short', 1)
        parked, = cuts['sfx']
        assert (parked['at'], parked['dur'], parked['coverage'], parked['index']) == (4.75, 0, 'outside', 0)
        assert shortened['caption_coverage'] == ['trimmed', 'outside']
        assert shortened['timeline']['captions'] == timeline['captions']

        revised = [dict(cue) for cue in shortened['timeline']['captions']]
        revised[-1]['text'] = 'Fim revisado'
        response = await client.post(url + '/captions', json={'cues': revised, 'expected_revision': shortened['revision']})
        saved = response.raise_for_status().json()
        assert saved['timeline']['captions'] == revised
        invalid = await client.post(url + '/captions', json={'cues': [*revised, {'start': 4.51, 'end': 4.65, 'text': 'Novo'}]})
        assert invalid.status_code == 400

        restored = (await client.post(url + '/shots/b', json={'dissolve_frames': 0,
                     'expected_revision': saved['revision']})).raise_for_status().json()
        assert restored['caption_coverage'] == ['full', 'full']
        recovered, = restored['cuts_view'][restored['cut']]['lanes']['sfx']
        assert (recovered['at'], recovered['dur'], recovered['coverage']) == (4.75, .25, 'film_short')
        assert restored['timeline']['captions'] == revised

    for project, label, expected in [(saved, 'short', [(4.2, 4.5, 'Parcial')]),
                                     (restored, 'long', [(4.2, 4.8, 'Parcial'), (4.75, 4.95, 'Fim revisado')])]:
        out = tmp_path / label
        record = cf_cinema.render(cf_cinema.compose(project, project['cut']), base, out)
        cues = cf_subtitles.parse((out / record['subtitles']['srt']['file']).read_text(), 'srt')
        assert [(cue['start'], cue['end'], cue['text']) for cue in cues] == expected
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '4.2', '-i', str(out / record['stems'][2]),
                                       '-ac', '1', '-f', 'f32le', '-'])
        assert raw
        assert any(abs(sample) > .01 for sample in array.array('f', raw)) == (label == 'long')
        voice_tail = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '1.2', '-i', str(out / record['stems'][0]),
                                              '-ac', '1', '-f', 'f32le', '-'])
        assert voice_tail and not any(array.array('f', voice_tail))
