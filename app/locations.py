"""Rider location store (Redis GEO).

Two Redis structures are used:
  riders:geo        GEO set      member = rider_id, position = last known (lng, lat)
  riders:last_seen  sorted set   member = rider_id, score = unix time of the last ping

A rider whose last ping is older than OFFLINE_AFTER_SECONDS counts as offline.
"""
import time

from app.redis_client import get_redis

GEO_KEY = "riders:geo"
SEEN_KEY = "riders:last_seen"
OFFLINE_AFTER_SECONDS = 60


def _now() -> float:
    return time.time()


async def record_ping(rider_id: str, lat: float, lng: float, now: float | None = None) -> float:
    """Store one ping: a single Redis round trip, O(log N)."""
    now = _now() if now is None else now
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.geoadd(GEO_KEY, (lng, lat, rider_id))
        pipe.zadd(SEEN_KEY, {rider_id: now})
        await pipe.execute()
    return now


async def record_pings(points: list[tuple[str, float, float]], now: float | None = None) -> None:
    """Store many riders' positions in ONE Redis round trip. points = [(rider_id, lat, lng), ...]."""
    if not points:
        return
    now = _now() if now is None else now
    flat: list = []
    for rider_id, lat, lng in points:
        flat += [lng, lat, rider_id]
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.geoadd(GEO_KEY, tuple(flat))
        pipe.zadd(SEEN_KEY, {rider_id: now for rider_id, _, _ in points})
        await pipe.execute()


async def get_location(rider_id: str, now: float | None = None) -> dict | None:
    now = _now() if now is None else now
    r = get_redis()
    pos = (await r.geopos(GEO_KEY, rider_id))[0]
    seen = await r.zscore(SEEN_KEY, rider_id)
    if pos is None or seen is None:
        return None
    return {
        "rider_id": rider_id,
        "lng": float(pos[0]),
        "lat": float(pos[1]),
        "last_seen": seen,
        "online": now - seen <= OFFLINE_AFTER_SECONDS,
    }


async def nearest_online_riders(
    lat: float, lng: float, radius_km: float, limit: int = 10, now: float | None = None
) -> list[dict]:
    """Return online riders inside the radius, nearest first."""
    now = _now() if now is None else now
    r = get_redis()
    # Over-fetch, because some riders found by GEO may be offline and get filtered out below.
    found = await r.geosearch(
        GEO_KEY, longitude=lng, latitude=lat, radius=radius_km, unit="km",
        sort="ASC", count=limit * 5, withdist=True,
    )
    if not found:
        return []
    ids = [f[0] for f in found]
    seen_scores = await r.zmscore(SEEN_KEY, ids)
    result = []
    for (rider_id, dist), seen in zip(found, seen_scores):
        if seen is not None and now - seen <= OFFLINE_AFTER_SECONDS:
            result.append({"rider_id": rider_id, "distance_km": round(float(dist), 3)})
        if len(result) == limit:
            break
    return result


async def sweep_offline(now: float | None = None) -> int:
    """Remove riders silent for more than 60 seconds so the stores stay small."""
    now = _now() if now is None else now
    r = get_redis()
    stale = await r.zrangebyscore(SEEN_KEY, "-inf", f"({now - OFFLINE_AFTER_SECONDS}")
    if stale:
        async with r.pipeline(transaction=True) as pipe:
            pipe.zrem(SEEN_KEY, *stale)
            pipe.zrem(GEO_KEY, *stale)
            await pipe.execute()
    return len(stale)