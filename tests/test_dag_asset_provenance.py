"""DAG runs keep exact assets across enqueueing, execution and revision."""
import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

import cf_api
import cf_asset_graph as assets
import cf_dag as dag
import cf_factory
import cf_jobs
import cf_recipes


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_dag_revision_survives_publication_of_a_new_asset_version(tmp_path, monkeypatch, asgi_loop_tick):
    old, new = tmp_path / 'red.png', tmp_path / 'blue.png'
    Image.new('RGB', (32, 32), 'red').save(old)
    Image.new('RGB', (32, 32), 'blue').save(new)
    original = assets.publish(tmp_path, old, [tmp_path], kind='image')
    asset, first = original['asset']['asset_id'], original['version']['version_id']
    graph = {'nodes': [{'id': 'take', 'cap': 'take_images', 'inputs': {'images': [{'media': asset}, {'media': asset}]}}]}
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    output = tmp_path / 'output'
    app = cf_api.build_app(tmp_path, output, lambda t: t == 'test', 'test')
    submit = cf_jobs.Manager.submit
    second = None

    def publish_before_queue(manager, *args, **kwargs):
        nonlocal second
        if second is None:
            second = assets.add_version(tmp_path, asset, new, [tmp_path])['version']['version_id']
        return submit(manager, *args, **kwargs)

    monkeypatch.setattr(cf_jobs.Manager, 'submit', publish_before_queue)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        async def completed(response):
            job = response.raise_for_status().json()
            for _ in range(100):
                seen = (await client.get('jobs/' + job['id'])).raise_for_status().json()
                if seen['status'] == 'concluído':
                    return (await client.get('dag/runs/' + job['run'])).raise_for_status().json(), job
                assert seen['status'] in ('fila', 'executando'), seen
                await asyncio.sleep(.04)
            pytest.fail('job continuou ativo')

        run, job = await completed(await client.post('dag/run', json={'graph': graph}))
        assert job['asset_versions'] == run['asset_versions'] == {asset: first}
        assert run['graph']['nodes'][0]['inputs']['images'] == [{'media': first}, {'media': first}]
        assert second and second != first
        revised, _ = await completed(await client.post(f"dag/runs/{run['id']}/revise", json={'force': ['take']}))
        assert revised['graph'] == run['graph']
        assert revised['nodes']['take']['inputs'] == run['nodes']['take']['inputs']
        fresh, _ = await completed(await client.post('dag/run', json={'graph': graph}))
        assert fresh['asset_versions'] == {asset: second}
        assert fresh['nodes']['take']['inputs'] != run['nodes']['take']['inputs']

        legacy = {**run, 'id': 'legacy', 'graph': graph}
        legacy.pop('asset_versions')
        dag.write_run(dag.Env(tmp_path, output, None, None), legacy)
        url = 'dag/runs/legacy/revise'
        rejected = await client.post(url, json={'confirm': True})
        assert rejected.status_code == 409 and rejected.json()['needs_asset_confirmation'] is True
        accepted, _ = await completed(await client.post(url, json={'use_current_assets': True}))
        assert accepted['asset_versions'] == {asset: second}

        recipe = cf_recipes.Recipe('asset-test', 'Ativo fixo', '', '', [], lambda _: graph)
        monkeypatch.setattr(cf_recipes, 'get', lambda *_: recipe)
        third = None

        def publish_during_batch(manager, *args, **kwargs):
            nonlocal third
            if third is None:
                next_image = tmp_path / 'green.png'
                Image.new('RGB', (32, 32), 'green').save(next_image)
                third = assets.add_version(tmp_path, asset, next_image, [tmp_path])['version']['version_id']
            return submit(manager, *args, **kwargs)

        monkeypatch.setattr(cf_jobs.Manager, 'submit', publish_during_batch)
        batch = (await client.post('recipes/asset-test/run', json={'batch': [{}, {}]})).raise_for_status().json()
        assert third and third != second
        assert [entry['asset_versions'] for entry in batch['jobs']] == [{asset: second}, {asset: second}]


def test_scoped_resolver_grants_only_inputs_authorized_before_queue(tmp_path):
    path = tmp_path / 'source.png'
    artifact = {'type': 'image', 'path': str(path), 'version_id': 'v_authorized'}
    requests = []

    def resolver(ident):
        requests.append(ident)
        return artifact if ident == 'a_allowed' else None

    env = dag.Env(tmp_path, tmp_path, None, resolver)
    graph = {'nodes': [{'inputs': {'images': [{'media': 'a_allowed'}, {'media': 'a_allowed'}, {'from': 'prev.images'}]},
                        'params': {'text': 'a_allowed'}}]}
    pinned, scoped = env.pin_media(graph)
    assert requests == ['a_allowed']
    assert graph['nodes'][0]['inputs']['images'][0] == {'media': 'a_allowed'}
    assert pinned['nodes'][0]['inputs']['images'] == [{'media': 'v_authorized'}, {'media': 'v_authorized'}, {'from': 'prev.images'}]
    assert pinned['nodes'][0]['params'] == {'text': 'a_allowed'}
    assert scoped.resolve_media('v_authorized') == artifact
    assert scoped.resolve_media('v_other') is None
    graph['nodes'][0]['inputs']['images'].append({'media': 'v_authorized'})
    _, rejected = env.pin_media(graph)
    assert rejected.resolve_media('v_authorized') is None
