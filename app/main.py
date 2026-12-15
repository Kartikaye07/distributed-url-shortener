from contextlib import asynccontextmanager
import redis.asyncio as redis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, HttpUrl
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.base62 import encode_id
from app.config import settings
from app.database import Base, engine, get_db
from app.models import ShortURL
from app.rate_limiter import RedisRateLimiter

redis_client = redis.from_url(settings.redis_url, decode_responses=True)
rate_limiter = RedisRateLimiter(redis_client)

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await redis_client.aclose()
    await engine.dispose()

app = FastAPI(title="Distributed URL Shortener", lifespan=lifespan)

class ShortenRequest(BaseModel):
    url: HttpUrl

class ShortenResponse(BaseModel):
    short_code: str
    short_url: str
    target_url: str

@app.post("/api/v1/shorten", response_model=ShortenResponse, status_code=status.HTTP_201_CREATED)
async def create_short_url(
    payload: ShortenRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    await rate_limiter.check(request)

    entry = ShortURL(target_url=str(payload.url))
    db.add(entry)
    await db.flush()

    entry.short_code = encode_id(entry.id)
    await db.commit()

    await redis_client.setex(f"url:{entry.short_code}", settings.cache_ttl_seconds, entry.target_url)

    return ShortenResponse(
        short_code=entry.short_code,
        short_url=f"{settings.base_url}/{entry.short_code}",
        target_url=entry.target_url,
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
        await db.execute(
            update(ShortURL).where(ShortURL.short_code == short_code).values(clicks=ShortURL.clicks + 1)
        )
        await db.commit()
        return RedirectResponse(url=cached_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    result = await db.execute(select(ShortURL).where(ShortURL.short_code == short_code))
    entry = result.scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Short URL not found")

    entry.clicks += 1
    await db.commit()
    await redis_client.setex(cache_key, settings.cache_ttl_seconds, entry.target_url)

    return RedirectResponse(url=entry.target_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

@app.get("/api/v1/stats/{short_code}")
async def get_stats(short_code: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ShortURL).where(ShortURL.short_code == short_code))
    entry = result.scalar_one_or_none()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Short URL not found")
    return {
        "short_code": entry.short_code,
        "target_url": entry.target_url,
        "clicks": entry.clicks,
        "created_at": entry.created_at,
    }
