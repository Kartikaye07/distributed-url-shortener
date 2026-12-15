import asyncio
from httpx import ASGITransport, AsyncClient
import pytest
from app.database import engine
from app.main import app, flush_click_buffer, redis_client

@pytest.fixture(autouse=True)
async def clean_state():
    await redis_client.flushdb()
    yield
    await redis_client.flushdb()
    await redis_client.aclose()
    await engine.dispose()

@pytest.mark.asyncio
async def test_shorten_redirect_and_write_behind_clicks():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post("/api/v1/shorten", json={"url": "https://example.com/some/long/path"})
        assert res.status_code == 201
        code = res.json()["short_code"]

        for _ in range(2):
            redir = await client.get(f"/{code}", follow_redirects=False)
            assert redir.status_code == 307
            assert redir.headers["location"] == "https://example.com/some/long/path"

        stats_before = await client.get(f"/api/v1/stats/{code}")
        assert stats_before.json()["clicks"] == 2

        flushed = await flush_click_buffer()
        assert flushed >= 1
        stats_after = await client.get(f"/api/v1/stats/{code}")
        assert stats_after.json()["clicks"] == 2

@pytest.mark.asyncio
async def test_custom_alias_conflict_and_expiration():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.post(
            "/api/v1/shorten",
            json={"url": "https://rippling.com", "custom_alias": "rippling-demo", "expires_in_seconds": 1},
        )
        assert r1.status_code == 201

        r2 = await client.post(
            "/api/v1/shorten",
            json={"url": "https://rippling.com", "custom_alias": "rippling-demo"},
        )
        assert r2.status_code == 409

        await asyncio.sleep(1.2)
        expired = await client.get("/rippling-demo", follow_redirects=False)
        assert expired.status_code == 410
