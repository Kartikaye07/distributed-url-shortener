import time
import uuid
import redis.asyncio as redis
from fastapi import HTTPException, Request, status
from app.config import settings

SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)

if count >= limit then
    return 0
end

redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, window)
return 1
"""

class RedisRateLimiter:
    def __init__(self, client: redis.Redis):
        self.client = client
        self.script = self.client.register_script(SLIDING_WINDOW_LUA)

    async def check(self, request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        key = f"rl:{client_ip}:{request.url.path}"
        now_ms = int(time.time() * 1000)
        window_ms = settings.rate_limit_window_seconds * 1000

        allowed = await self.script(
            keys=[key],
            args=[now_ms, window_ms, settings.rate_limit_requests, str(uuid.uuid4())],
        )
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Try again later.",
            )
