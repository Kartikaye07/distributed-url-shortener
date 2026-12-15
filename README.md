# Distributed URL Shortener

High-throughput URL shortening service built with **FastAPI**, **PostgreSQL**, **SQLAlchemy (Async)**, and **Redis**.

## Architecture Highlights
- **Collision-Free Key Generation:** Encodes auto-incremented database primary keys using Base62 (`[0-9a-zA-Z]`) via `db.flush()`, eliminating hash-collision retries.
- **Cache-Aside Read Path:** Redirect lookups check Redis (`SETEX` with configurable TTL) prior to querying PostgreSQL.
- **Atomic Distributed Rate Limiting:** Enforces per-IP sliding-window rate limits using an atomic Redis Lua script (`ZREMRANGEBYSCORE` + `ZCARD` + `ZADD`), preventing race conditions across concurrent workers.

## Quickstart
```bash
docker compose up --build
```
- Interactive API docs: `http://localhost:8000/docs`
