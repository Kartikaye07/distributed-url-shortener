# Distributed URL Shortener

Asynchronous URL shortening service built with **FastAPI**, **PostgreSQL**, **SQLAlchemy (Async)**, and **Redis**.

## Features & Architecture
- **Collision-Free Key Generation & Custom Aliases:** Encodes auto-incremented database primary keys using Base62 (`[0-9a-zA-Z]`) via `db.flush()` when no alias is specified, or supports custom 3–32 character aliases with `409 Conflict` handling on duplicates.
- **Link Expiration (`TTL`):** Supports optional `expires_in_seconds` on creation, returning `410 Gone` on expired redirects and capping Redis cache TTLs to remaining link lifetime.
- **Cache-Aside Read Path:** Checks Redis (`url:{short_code}`) before querying PostgreSQL on `GET /{short_code}` and returns HTTP `307` redirects so click analytics stay accurate.
- **Write-Behind Click Buffering:** Increments `clicks:buffer` in Redis on redirects instead of hitting PostgreSQL per request, draining buffered counts to PostgreSQL every 5 seconds and on shutdown while combining buffered + stored counts on `GET /api/v1/stats/{short_code}`.
- **Atomic Distributed Rate Limiting:** Enforces per-IP sliding-window rate limits using a Redis Lua script (`ZREMRANGEBYSCORE`, `ZCARD`, `ZADD`, `PEXPIRE`) to avoid race conditions under concurrent requests.

## Quickstart
```bash
docker compose up --build
