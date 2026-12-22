import redis.asyncio as redis

from app.config import settings

_client = None


def get_redis():
    """Return a shared async Redis client.

    REDIS_URL=memory:// uses an in-process fake Redis (local development and tests only).
    Any real URL (redis://... or rediss://...) connects to a real Redis server.
    """
    global _client
    if _client is None:
        if settings.redis_url.startswith("memory://"):
            import fakeredis.aioredis

            _client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        else:
            _client = redis.from_url(settings.redis_url, decode_responses=True)
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None