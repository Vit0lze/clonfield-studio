"""DAG rendering and publication have distinct failure and cancellation boundaries."""
import asyncio
import threading

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

import cf_agent
import cf_api
import cf_asset_graph as assets
import cf_capabilities
import cf_dag as dag
import cf_factory
import cf_jobs


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
@pytest.mark.parametrize('kind', ['cancel', 'incomplete'])
async def test_rendered_dag_stays_unpublished_until_job_commits(tmp_path, monkeypatch, asgi_loop_tick, kind):
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    image = tmp_path / 'shot.png'
    Image.new('RGB', (24, 24), 'green').save(image)
    source = assets.publish(tmp_path, image, [tmp_path], kind='image')['version']['version_id']
    out = tmp_path / 'out'
    app = cf_api.build_app(tmp_path, out, lambda t: t == 'test', 'secret')
    manager = app.state.manager
    waiting, go = threading.Event(), threading.Event()
    original = manager._publish

    def pause(job, files):
        waiting.set()
        assert go.wait(5)
        published = original(job, files)
        return published if kind == 'cancel' else published[:-1]

    monkeypatch.setattr(manager, '_publish', pause)
    graph = {'nodes': [{'id': 'shots', 'cap': 'take_images', 'inputs': {'images': [{'media': source}, {'media': source}]}}]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        job = (await client.post('dag/run', json={'graph': graph})).raise_for_status().json()
        run_path = 'dag/runs/' + job['run']
        try:
            for _ in range(150):
                if waiting.is_set():
                    break
                await asyncio.sleep(.02)
            assert waiting.is_set()
            state = (await client.get(run_path)).raise_for_status().json()
            assert state['status'] == 'publicando' and 'final' not in state
            if kind == 'cancel':
                assert (await client.post(f"jobs/{job['id']}/cancel")).is_success
        finally:
            go.set()
        for _ in range(100):
            final = (await client.get(f"jobs/{job['id']}")).raise_for_status().json()
            if final['status'] in cf_jobs.FINAL:
                break
            await asyncio.sleep(.04)
        target = 'cancelado' if kind == 'cancel' else 'falhou'
        assert final['status'] == target and not final['results']
        saved = (await client.get(run_path)).raise_for_status().json()
        assert saved['status'] == target and 'final' not in saved
        assert saved['nodes']['shots']['status'] == 'concluído'
        # Rebuild the queue from disk and check the same result without the original callback.
        reopened = cf_jobs.Manager(out, cpu_workers=0)
        assert dag.published_run(dag.load_run(dag.Env(tmp_path, out, None, None), job['run']),
                                 reopened.get(job['id']).snapshot())['status'] == target


def test_agent_adopts_only_published_files_and_handles_list_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    image = tmp_path / 'shot.png'
    Image.new('RGB', (24, 24), 'green').save(image)
    outputs = tmp_path / 'out'
    app = cf_api.build_app(tmp_path, outputs, lambda _: True, 'secret')
    manager = app.state.manager
    env = dag.Env(tmp_path, outputs, None, lambda ident: {'type': 'image', 'path': str(image)} if ident == 'shot' else None)
    registry = cf_capabilities.Registry({}, None)
    adopted = []

    def adoption(files, job):
        assert job.status == 'concluído'
        assert files and all(path.is_file() for path in files)
        adopted.append(files)

    host = cf_agent.LocalHost(registry, env, manager, lambda: [], on_result=adoption, wait=4)
    graph = {'nodes': [{'id': 'shots', 'cap': 'take_images', 'inputs': {'images': [{'media': 'shot'}, {'media': 'shot'}]}}]}
    valid = host.run(graph, [], {'lane': 'cpu'})
    assert valid['status'] == 'concluído' and len(valid['outputs']) == 2 and len(adopted) == 1

    def cancelled(job, files):
        assert manager.cancel(job.id)
        return [{'path': file.relative_to(outputs).as_posix()} for file in files]

    monkeypatch.setattr(manager, '_publish', cancelled)
    failed = host.run(graph, [], {'lane': 'cpu'})
    assert failed['status'] == 'cancelado' and len(adopted) == 1
