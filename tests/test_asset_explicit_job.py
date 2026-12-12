"""An explicit job disambiguates identical DAG cache result paths."""
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

import cf_api
import cf_factory
import cf_jobs


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_publish_uses_requested_completed_job(tmp_path, monkeypatch, asgi_loop_tick):
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    output = tmp_path / 'outputs'
    app = cf_api.build_app(tmp_path, output, lambda token: token == 'test', 'test')
    path = output / 'dag' / 'shared.png'
    path.parent.mkdir(parents=True)
    Image.new('RGB', (16, 16), 'red').save(path)
    rel = path.relative_to(output).as_posix()
    manager = app.state.manager
    jobs = []
    for run in ('first-run', 'second-run', 'third-run'):
        job = cf_jobs.Job('dag', run, {'run': run, '_asset_versions': {'source': run}}, 'cpu')
        job.update(status='concluído', results=[{'path': rel, 'name': path.name, 'kind': 'image'}])
        manager.jobs[job.id] = job
        manager.order.append(job.id)
        jobs.append(job)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        mismatch = await client.post('assets', json={'from': {'result': rel}, 'job_id': 'job_missing'})
        assert mismatch.status_code == 400
        assert not (await client.get('assets')).json()
        pending = cf_jobs.Job('dag', 'pending', {}, 'cpu')
        pending.update(results=[{'path': rel}])
        manager.jobs[pending.id] = pending
        rejected = await client.post('assets', json={'from': {'result': rel}, 'job_id': pending.id})
        assert rejected.status_code == 400
        response = await client.post('assets', json={'from': {'result': rel}, 'job_id': jobs[0].id})
        assert response.status_code == 201, response.text
        producer = response.json()['version']['producer']
        assert producer['job_id'] == jobs[0].id
        assert producer['graph_run_id'] == 'first-run'
        initial = response.json()['version']
        asset_id = initial['asset_id']
        for _ in range(2):
            repeated = await client.post('assets', json={'from': {'result': rel}, 'job_id': jobs[1].id})
            assert repeated.status_code == 200 and repeated.json()['deduplicated'] is True
            assert repeated.json()['version']['version_id'] == initial['version_id']
        append_same = await client.post(f'assets/{asset_id}/versions', json={'from': {'result': rel}, 'job_id': jobs[2].id})
        assert append_same.status_code == 200
        reloaded = (await client.get(f'assets/{asset_id}')).raise_for_status().json()
        version, = reloaded['versions']
        assert reloaded['current'] == initial['version_id']
        assert version['producer'] == producer and version['recipe'] == initial['recipe']
        assert [(x['producer']['job_id'], x['producer']['graph_run_id']) for x in version['publications']] == [
            (jobs[1].id, 'second-run'), (jobs[2].id, 'third-run'),
        ]
        assert version['publications'][0]['recipe']['asset_versions'] == {'source': 'second-run'}
        assert len(list((tmp_path / 'assets' / 'blobs').iterdir())) == 1

        other = path.with_name('legacy.png')
        Image.new('RGB', (16, 16), 'blue').save(other)
        other_rel = other.relative_to(output).as_posix()
        for job in jobs[:2]:
            job.update(results=[*job.results, {'path': other_rel, 'name': other.name, 'kind': 'image'}])
        unknown = await client.post('assets', json={'from': {'result': other_rel}})
        assert unknown.status_code == 201
        assert unknown.json()['version']['producer']['kind'] == 'import'
