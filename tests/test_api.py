import asyncio
from httpx import ASGITransport, AsyncClient
import pytest
from app.main import app, flush_click_buffer, redis_client

@pytest.fixture(autouse=True)
async def clean_redis():
    await redis_client.flushdb()
    yield
    await redis_client.flushdb()

async def test_shorten_redirect_and_write_behind_clicks():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post("/api/v1/shorten", json={"url": "https://example.com/some/long/path"})
        assert res.status_code == 201
        code = res.json()["short_code"]

        # Two redirects hit Redis cache-aside + write-behind buffer
        for _ in range(2):
            redir = await client.get(f"/{code}", follow_redirects=False)
            assert redir.status_code == 307
            assert redir.headers["location"] == "https://example.com/some/long/path"

        # Real-time stats combine DB + unflushed Redis buffer
        stats_before = await client.get(f"/api/v1/stats/{code}")
        assert stats_before.json()["clicks"] == 2

        # Flush Redis buffer to DB and confirm persistence
        flushed = await flush_click_buffer()
        assert flushed >= 1
        stats_after = await client.get(f"/api/v1/stats/{code}")
        assert stats_after.json()["clicks"] == 2

async def test_custom_alias_conflict_and_expiration():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.post(
            "/api/v1/shorten",
            json={"url": "https://rippling.com", "custom_alias": "rippling-demo", "expires_in_seconds": 1},
        )
        assert r1.status_code == 201

        # Duplicate alias returns 409 Conflict
        r2 = await client.post(
            "/api/v1/shorten",
            json={"url": "https://rippling.com", "custom_alias": "rippling-demo"},
        )
        assert r2.status_code == 409

        # Wait for TTL expiration -> 410 Gone
        await asyncio.sleep(1.2)
        expired = await client.get("/rippling-demo", follow_redirects=False)
        assert expired.status_code == 410
