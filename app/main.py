import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import re
import redis.asyncio as redis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.base62 import encode_id
from app.config import settings
from app.database import AsyncSessionLocal, Base, engine, get_db
from app.models import ShortURL
from app.rate_limiter import RedisRateLimiter

redis_client = redis.from_url(settings.redis_url, decode_responses=True)
rate_limiter = RedisRateLimiter(redis_client)

CLICK_BUFFER_KEY = "clicks:buffer"
FLUSH_INTERVAL_SECONDS = 5
ALIAS_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{3,32}$")

async def flush_click_buffer() -> int:
    """Atomically drain Redis click counters and batch-update PostgreSQL."""
    pending: dict[str, str] = {}
    cursor = 0
    while True:
        cursor, batch = await redis_client.hscan(CLICK_BUFFER_KEY, cursor=cursor, count=100)
        for code, count_str in batch.items():
            # Atomic read-and-delete per field via Lua so concurrent INCRs are never lost
            val = await redis_client.eval(
                "local v = redis.call('HGET', KEYS[1], ARGV[1]); if v then redis.call('HDEL', KEYS[1], ARGV[1]) end; return v",
                1,
                CLICK_BUFFER_KEY,
                code,
            )
            if val and int(val) > 0:
                pending[code] = int(val)
        if cursor == 0:
            break

    if not pending:
        return 0

    async with AsyncSessionLocal() as session:
        for code, delta in pending.items():
            await session.execute(
                update(ShortURL)
                .where(ShortURL.short_code == code)
                .values(clicks=ShortURL.clicks + delta)
            )
        await session.commit()
    return len(pending)

async def periodic_click_flusher():
    while True:
        await asyncio.sleep(FLUSH_INTERVAL_SECONDS)
        try:
            await flush_click_buffer()
        except Exception:
            pass

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    flusher_task = asyncio.create_task(periodic_click_flusher())
    yield
    flusher_task.cancel()
    try:
        await flusher_task
    except asyncio.CancelledError:
        pass
    await flush_click_buffer()  # Final graceful drain on shutdown
    await redis_client.aclose()
    await engine.dispose()

app = FastAPI(title="Distributed URL Shortener", lifespan=lifespan)

class ShortenRequest(BaseModel):
    url: HttpUrl
    custom_alias: str | None = Field(default=None, description="Optional 3-32 char alphanumeric alias")
    expires_in_seconds: int | None = Field(default=None, ge=1, le=31_536_000)

    @field_validator("custom_alias")
    @classmethod
    def validate_alias(cls, v: str | None) -> str | None:
        if v is not None and not ALIAS_PATTERN.match(v):
            raise ValueError("custom_alias must be 3-32 chars (letters, numbers, _, -)")
        return v

class ShortenResponse(BaseModel):
    short_code: str
    short_url: str
    target_url: str
    expires_at: datetime | None = None

@app.post("/api/v1/shorten", response_model=ShortenResponse, status_code=status.HTTP_201_CREATED)
async def create_short_url(
    payload: ShortenRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    await rate_limiter.check(request)

    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=payload.expires_in_seconds)
        if payload.expires_in_seconds
        else None
    )

    entry = ShortURL(
        target_url=str(payload.url),
        short_code=payload.custom_alias,
        expires_at=expires_at,
    )
    db.add(entry)

    try:
        if payload.custom_alias:
            await db.commit()
        else:
            await db.flush()
            entry.short_code = encode_id(entry.id)
            await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Alias '{payload.custom_alias}' is already in use.",
        )

    ttl = min(settings.cache_ttl_seconds, payload.expires_in_seconds) if payload.expires_in_seconds else settings.cache_ttl_seconds
    await redis_client.setex(f"url:{entry.short_code}", ttl, entry.target_url)

    return ShortenResponse(
        short_code=entry.short_code,
        short_url=f"{settings.base_url}/{entry.short_code}",
        target_url=entry.target_url,
        expires_at=entry.expires_at,
    )

@app.get("/{short_code}")
async def redirect_to_url(
    short_code: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    await rate_limiter.check(request)

    cache_key = f"url:{short_code}"
    cached_url = await redis_client.get(cache_key)
    if cached_url:
        # O(1) write-behind click increment in Redis; zero DB writes on hot path
        await redis_client.hincrby(CLICK_BUFFER_KEY, short_code, 1)
        return RedirectResponse(url=cached_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    result = await db.execute(select(ShortURL).where(ShortURL.short_code == short_code))
    entry = result.scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Short URL not found")

    now = datetime.now(timezone.utc)
    if entry.expires_at:
        exp = entry.expires_at if entry.expires_at.tzinfo else entry.expires_at.replace(tzinfo=timezone.utc)
        if exp <= now:
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="Short URL has expired")
        remaining_ttl = max(1, int((exp - now).total_seconds()))
        ttl = min(settings.cache_ttl_seconds, remaining_ttl)
    else:
        ttl = settings.cache_ttl_seconds

    await redis_client.setex(cache_key, ttl, entry.target_url)
    await redis_client.hincrby(CLICK_BUFFER_KEY, short_code, 1)

    return RedirectResponse(url=entry.target_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

@app.get("/api/v1/stats/{short_code}")
async def get_stats(short_code: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ShortURL).where(ShortURL.short_code == short_code))
    entry = result.scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Short URL not found")

    unflushed = await redis_client.hget(CLICK_BUFFER_KEY, short_code)
    total_clicks = entry.clicks + (int(unflushed) if unflushed else 0)

    return {
        "short_code": entry.short_code,
        "target_url": entry.target_url,
        "clicks": total_clicks,
        "created_at": entry.created_at,
        "expires_at": entry.expires_at,
    }
