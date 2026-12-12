"""Cinema exports editable subtitle sidecars without changing the picture or mix cache."""
import asyncio
import array
import hashlib
import io
import json
import subprocess
import zipfile

import pytest
from httpx import ASGITransport, AsyncClient

import cf_api
import cf_asset_graph
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_cinema_subtitles_edit_and_export(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    out = tmp_path / 'out'
    app = cf_api.build_app(tmp_path, out, lambda t: t == 'test', 'secret')
    tone = tmp_path / 'voice.wav'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=0.4', str(tone)], check=True)
    voice = cf_asset_graph.publish(tmp_path, tone, [tmp_path], kind='audio')['version']['version_id']
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        async def export(route, editorial=False):
            job = (await client.post(route + '/export', json={'editorial': editorial})).raise_for_status().json()
            for _ in range(160):
                job = (await client.get(f"jobs/{job['id']}")).raise_for_status().json()
                if job['status'] == 'concluído':
                    return {r['name'].split('.', 1)[1]: r for r in job['results'] if '.' in r['name']}
                assert job['status'] in ('fila', 'executando'), job
                await asyncio.sleep(.03)
            pytest.fail('A exportação não terminou.')

        empty = (await client.post('cinema/projects', json={'title': 'Vazio'})).raise_for_status().json()
        assert (await client.get(f"cinema/projects/{empty['id']}")).status_code == 200
        timeline = {'schema': 'Timeline.v1', 'fps': 24, 'size': [160, 160],
                    'video': [{'id': 'plate', 'src': {'color': 'blue'}, 'dur': 1}],
                    'audio': {'voice': [{'src': voice, 'at': .2, 'in': .1, 'dur': .6, 'note': 'Olá, mundo.'}]}}
        project = (await client.post('cinema/projects', json={'title': 'Legendas', 'timeline': timeline})).raise_for_status().json()
        route = f"cinema/projects/{project['id']}"
        before = await export(route)
        assert 'srt' not in before and 'vtt' not in before
        before_record = json.loads((out / before['render.json']['path']).read_bytes())
        assert 'subtitle' not in before_record['film']
        seed = (await client.post(route + '/captions', json={'from_voice': True, 'expected_revision': project['revision']})).raise_for_status().json()
        cue, = seed['timeline']['captions']
        assert cue['text'] == 'Olá, mundo.' and cue['timing'] == 'voice_clip' and cue['end'] == pytest.approx(.5)
        assert (await client.post(route + '/captions', json={'from_voice': True})).status_code == 400
        assert (await client.post(route + '/captions', json={'cues': [], 'expected_revision': 1})).status_code == 409
        assert (await client.post(route + '/captions', json={'cues': [{'start': 0, 'end': 3, 'text': 'fora'}]})).status_code == 400
        edited = (await client.post(route + '/captions', json={'cues': [cue, {'start': .4, 'end': 1, 'text': 'Ação & revisão', 'timing': 'manual'}]})).raise_for_status().json()
        assert edited['cuts_view']['principal']['signature'] != project['cuts_view']['principal']['signature']
        after = await export(route, True)
        assert 'srt' in after and 'vtt' in after
        record = json.loads((out / after['render.json']['path']).read_bytes())
        assert record['rendered'] == []
        assert record['film']['subtitle'] == {'status': 'embedded', 'codec': 'mov_text', 'samples': 3}
        movie = out / after['mp4']['path']
        probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(movie)]))
        assert [s['codec_type'] for s in probe['streams']] == ['video', 'audio', 'audio', 'audio', 'audio', 'subtitle']
        track = probe['streams'][-1]
        assert track['codec_name'] == 'mov_text' and track['tags']['handler_name'] == 'Legendas'
        assert track['disposition']['forced'] == 0
        extracted = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(movie), '-map', '0:s:0', '-f', 'srt', '-']).decode()
        assert '00:00:00,400 --> 00:00:00,500\nOlá, mundo.\r\nAção & revisão' in extracted
        assert '00:00:00,500 --> 00:00:01,000\nAção & revisão' in extracted
        stem = (out / after['render.json']['path']).parent / record['stems'][0]
        audio = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(stem), '-ac', '1', '-f', 'f32le', '-'])
        samples = array.array('f', audio)
        assert len(samples) == 48_000
        assert max(map(abs, samples[:4800])) == 0 and max(map(abs, samples[12000:18000])) > .01
        assert max(map(abs, samples[28800:])) == 0
        srt = (out / after['srt']['path']).read_bytes()
        vtt = (out / after['vtt']['path']).read_bytes()
        request = client.build_request('GET', 'http://testserver' + after['vtt']['url'],
                                       headers={'Origin': 'https://studio.example'})
        del request.headers['Authorization']
        browser_vtt = (await client.send(request)).raise_for_status()
        assert browser_vtt.content == vtt
        assert browser_vtt.headers['content-type'].startswith('text/vtt')
        assert browser_vtt.headers['access-control-allow-origin'] == '*'
        assert '00:00:00,200 --> 00:00:00,500' in srt.decode()
        assert '00:00:00.400 --> 00:00:01.000' in vtt.decode()
        assert record['subtitles']['srt']['sha256'] == hashlib.sha256(srt).hexdigest()
        with zipfile.ZipFile(io.BytesIO((out / after['zip']['path']).read_bytes())) as package:
            assert package.read('legendas/legendas.srt') == srt
            assert package.read('legendas/legendas.vtt') == vtt
        vtt_import = {'import_text': vtt.decode(), 'import_format': 'vtt', 'expected_revision': edited['revision']}
        reimported = (await client.post(route + '/captions', json=vtt_import)).raise_for_status().json()
        assert reimported['timeline']['captions'] == [
            {'start': .2, 'end': .5, 'text': 'Olá, mundo.', 'timing': 'manual'},
            {'start': .4, 'end': 1, 'text': 'Ação & revisão', 'timing': 'manual'},
        ]
        assert (await client.post(route + '/captions', json=vtt_import)).status_code == 409
        assert (await client.post(route + '/captions', json={**vtt_import, 'cues': []})).status_code == 400
        assert (await client.post(route + '/captions', json={**vtt_import, 'import_text': 'WEBVTT\n\n'})).status_code == 400
        assert (await client.get(route)).raise_for_status().json()['timeline']['captions'] == reimported['timeline']['captions']
        srt_import = {'import_text': srt.decode().replace('Ação &amp; revisão', 'Som &lt;vento&gt;'),
                      'import_format': 'srt', 'expected_revision': reimported['revision']}
        revised = (await client.post(route + '/captions', json=srt_import)).raise_for_status().json()
        assert revised['timeline']['captions'][1] == {'start': .4, 'end': 1, 'text': 'Som <vento>', 'timing': 'manual'}
        reexport = await export(route)
        assert 'Som &lt;vento&gt;' in (out / reexport['vtt']['path']).read_text()
        literal_movie = out / reexport['mp4']['path']
        extracted = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(literal_movie), '-map', '0:s:0', '-f', 'srt', '-']).decode()
        assert 'Som <vento>' in extracted
        (await client.post(route + '/captions', json={'cues': [{'start': .25, 'end': .75, 'text': 'A {placa}'}]})).raise_for_status()
        fallback = await export(route)
        fallback_record = json.loads((out / fallback['render.json']['path']).read_bytes())
        assert fallback_record['film']['subtitle']['status'] == 'sidecars_only'
        assert 'A {placa}' in (out / fallback['vtt']['path']).read_text()
        history = (await client.get(route)).raise_for_status().json()['exports']
        assert history[-1]['summary']['principal']['subtitle'] == 'sidecars_only'
