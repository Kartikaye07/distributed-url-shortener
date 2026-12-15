from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@db:5432/shortener"
    redis_url: str = "redis://redis:6379/0"
    base_url: str = "http://localhost:8000"
    cache_ttl_seconds: int = 3600
    rate_limit_requests: int = 20
    rate_limit_window_seconds: int = 60

settings = Settings()
