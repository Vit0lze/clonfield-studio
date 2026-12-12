"""Transactional chat edits preserve concurrent work and deletions."""
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import cf_chat


def test_delete_waits_for_edit_and_cannot_resurrect(tmp_path):
    session = cf_chat.create(tmp_path)
    entered, release, deleting = threading.Event(), threading.Event(), threading.Event()
    def change(current):
        entered.set()
        assert release.wait(5)
        cf_chat.add_message(current, 'assistant', text='finished')
    def delete():
        deleting.set()
        cf_chat.delete(tmp_path, session['id'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        write = pool.submit(cf_chat.update, tmp_path, session['id'], change)
        assert entered.wait(5)
        removal = pool.submit(delete)
        assert deleting.wait(5)
        release.set()
        assert write.result(timeout=5)['messages'][0]['text'] == 'finished'
        removal.result(timeout=5)
    assert cf_chat.update(tmp_path, session['id'], lambda s: None) is None
    assert not cf_chat.path_of(tmp_path, session['id']).exists()


def test_concurrent_updates_keep_both_messages_and_media(tmp_path):
    session = cf_chat.create(tmp_path)
    gate = threading.Barrier(2)
    def add(n):
        gate.wait(timeout=5)
        def mutate(current):
            cf_chat.add_message(current, 'user', text=str(n))
            cf_chat.add_media(current, [{'id': str(n), 'name': str(n), 'kind': 'image'}], 'upload')
        return cf_chat.update(tmp_path, session['id'], mutate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(add, 1), pool.submit(add, 2)
        a.result(timeout=5)
        b.result(timeout=5)
    saved = cf_chat.load(tmp_path, session['id'])
    assert {m['text'] for m in saved['messages']} == {'1', '2'}
    assert {m['id'] for m in saved['media']} == {'1', '2'}


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_rename_and_delete_during_routing_are_not_lost(tmp_path, monkeypatch):
    """The blocked router is a deliberately scripted boundary; storage and HTTP are real."""
    from httpx import ASGITransport, AsyncClient
    import cf_api
    import cf_factory
    import cf_llm
    import cf_router

    monkeypatch.setenv('CLONFIELD_FAKE_VRAM', '15')
    monkeypatch.setenv('CLONFIELD_AGENT', '0')
    monkeypatch.setattr(cf_llm, 'available', lambda: False)
    entered, release = threading.Event(), threading.Event()
    def plan(*args):
        entered.set()
        assert release.wait(5)
        return {'conversation': True, 'steps': []}
    monkeypatch.setattr(cf_router, 'plan', plan)

    async def wait_until(ready):
        for _ in range(250):
            if ready():
                return
            await asyncio.sleep(0.02)
        pytest.fail("A tarefa não avançou em cinco segundos.")

    async def route_in_thread(fn, *args):
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(fn, *args)
            await wait_until(result.done)
            return result.result()

    monkeypatch.setattr(cf_api, 'run_in_threadpool', route_in_thread)
    base = cf_factory.data().parent if cf_factory._state['data'] is not None else tmp_path
    app = cf_api.build_app(base, tmp_path / 'outputs', lambda t: t == 'pw', 'secret')
    root = '/clonfield/api/sessions'
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver',
                           headers={'Authorization': 'Bearer pw'}) as client:
        sid = (await client.post(root, json={})).raise_for_status().json()['id']
        route = f'{root}/{sid}'
        pending = asyncio.create_task(client.post(f'{route}/message', json={'text': 'Olá'}))
        try:
            await wait_until(entered.is_set)
            assert (await client.post(f'{route}/rename', json={'title': 'Renomeada'})).status_code == 200
        finally:
            release.set()
        assert (await asyncio.wait_for(pending, 5)).raise_for_status().json()['title'] == 'Renomeada'
        assert (await client.get(route)).raise_for_status().json()['title'] == 'Renomeada'

        entered.clear()
        release.clear()
        pending = asyncio.create_task(client.post(f'{route}/message', json={'text': 'Mais uma'}))
        try:
            await wait_until(entered.is_set)
            assert (await client.post(f'{route}/delete')).status_code == 200
        finally:
            release.set()
        assert (await asyncio.wait_for(pending, 5)).status_code == 404
        assert (await client.get(route)).status_code == 404


def test_manual_job_links_to_exact_plan_step(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    import cf_api
    import cf_factory
    import cf_jobs

    base = cf_factory.data().parent if cf_factory._state["data"] is not None else tmp_path
    monkeypatch.setenv("CLONFIELD_FAKE_VRAM", "15")
    app = cf_api.build_app(base, tmp_path / "outputs", lambda t: t == "pw", "secret")
    session = cf_chat.create(base)
    old = cf_chat.add_message(session, "assistant", plan={"steps": [{"app": "create"}, {"app": "create"}]})
    cf_chat.add_message(session, "assistant", plan={"steps": [{"app": "create"}]})
    cf_chat.save(base, session)
    queued = []

    def submit(self, app, title, params, lane, runner, *, prepare):
        job = cf_jobs.Job(app, title, params, lane)
        prepare(job)
        queued.append(job)
        return job

    monkeypatch.setattr(cf_jobs.Manager, "submit", submit)

    async def check():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                               headers={"Authorization": "Bearer pw"}) as client:
            path = f"/clonfield/api/sessions/{session['id']}/run"
            args = {"app": "create", "text": "Imagem original", "plan_id": old["id"]}
            bad = await client.post(path, json={**args, "step_index": True})
            assert bad.status_code == 400 and queued == []
            response = await client.post(path, json={**args, "step_index": 1})
            assert response.status_code == 202, response.text
            saved = cf_chat.load(base, session["id"])["messages"][-1]
            assert (saved["job"], saved["plan_id"], saved["step_index"]) == (queued[0].id, old["id"], 1)

    asyncio.run(check())
