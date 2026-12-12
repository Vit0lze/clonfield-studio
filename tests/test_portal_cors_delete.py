"""Hosted Studio's authenticated delete requests must pass browser preflight."""

import asyncio

from httpx import ASGITransport, AsyncClient

from cf_portal import PortalAPI


def test_hosted_portal_allows_delete_preflight():
    async def engine(_scope, _receive, _send):
        raise AssertionError("O preflight é respondido antes de chamar o motor.")

    async def check():
        api = PortalAPI(engine, "studio", "password")
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://testserver") as client:
            response = await client.options("/clonfield/api/recipes/1", headers={
                "Origin": "https://studio.example",
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "authorization",
            })
            assert response.status_code == 204
            assert "DELETE" in response.headers["Access-Control-Allow-Methods"]
            assert "authorization" in response.headers["Access-Control-Allow-Headers"]

    asyncio.run(check())


def test_upload_limit_rejects_batch_without_leaving_earlier_files(tmp_path, monkeypatch):
    import cf_api
    import cf_factory

    monkeypatch.setattr(cf_factory, "configure", lambda _base: None)
    monkeypatch.setattr(cf_api, "MAX_UPLOAD", 32)
    app = cf_api.build_app(tmp_path, tmp_path / "outputs", lambda t: t == "pw", "secret")

    async def check():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                               headers={"Authorization": "Bearer pw"}) as client:
            response = await client.post("/clonfield/api/upload", files=[
                ("files", ("first.jpg", b"small", "image/jpeg")),
                ("files", ("large.jpg", b"x" * 40, "image/jpeg")),
            ])
            assert response.status_code == 413
            assert not list((tmp_path / "uploads").iterdir())

    asyncio.run(check())
