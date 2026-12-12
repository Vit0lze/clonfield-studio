"""A Cinema export can enter the continuity recipe with its original job and version."""
import asyncio
import hashlib

import pytest
from httpx import ASGITransport, AsyncClient

import cf_api
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_exported_film_flows_into_continuity_recipe(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    out = tmp_path / 'output'
    app = cf_api.build_app(tmp_path, out, lambda v: v == 'test', 'secret')
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        async def done(response):
            job = response.raise_for_status().json()
            for _ in range(160):
                job = (await client.get(f"jobs/{job['id']}")).raise_for_status().json()
                if job['status'] == 'concluído':
                    return job
                assert job['status'] in ('fila', 'executando'), job
                await asyncio.sleep(.025)
            pytest.fail('O job não terminou.')

        timeline = {'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 24,
                    'video': [{'id': 'plate', 'src': {'color': 'black'}, 'dur': 1}]}
        project = (await client.post('cinema/projects', json={'title': 'Conferência', 'timeline': timeline})).raise_for_status().json()
        export = await done(await client.post(f"cinema/projects/{project['id']}/export", json={}))
        movie, = [result for result in export['results'] if result['kind'] == 'video']
        asset = (await client.post('assets', json={'job_id': export['id'], 'from': {'result': movie['path']}})).raise_for_status().json()
        version = asset['version']
        assert version['producer']['job_id'] == export['id']
        options = {'vars': {'video': version['version_id']}}
        preview = (await client.post('recipes/conferir_continuidade/preview', json=options)).raise_for_status().json()
        assert preview['ok'] and preview['steps'][0]['cap'] == 'video_quality_gate'
        batch = (await client.post('recipes/conferir_continuidade/run', json=options)).raise_for_status().json()
        submitted, = batch['jobs']
        for _ in range(160):
            job = (await client.get(f"jobs/{submitted['id']}")).raise_for_status().json()
            if job['status'] not in ('fila', 'executando'):
                break
            await asyncio.sleep(.025)
        assert job['status'] == 'concluído', job
        run = (await client.get(f"dag/runs/{job['run']}")).raise_for_status().json()
        assert run['status'] == 'concluído'
        assert run['asset_versions'] == {version['version_id']: version['version_id']}
        outputs = run['final']['continuity']
        assert outputs['video']['sha256'] == version['sha256'] == hashlib.sha256((out / movie['path']).read_bytes()).hexdigest()
        assert outputs['report']['value']['passed'] is False
        assert outputs['report']['value']['black'] == [{'start': 0, 'end': 1, 'duration': 1}]
