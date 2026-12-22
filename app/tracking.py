"""Live order tracking over Server-Sent Events (SSE).

Redis pub/sub carries small "something changed" messages, one channel per order:
  {"type": "status", "status": ".."}      the order changed (status, rider assigned, ...)
  {"type": "location", "lat": .., "lng": ..}   the assigned rider moved

Redis keeps a set rider:<id>:orders (the rider's active orders), so a location ping can be
fanned out to the right orders without touching the SQL database.
"""
import contextlib
import json
import logging
import math
import time

from app import locations
from app.db import SessionLocal
from app.eta import eta_seconds
from app.models import Order
from app.redis_client import get_redis

log = logging.getLogger("tracking")

TERMINAL_STATUSES = {"DELIVERED", "CANCELLED"}
HEARTBEAT_SECONDS = 15


def _channel(order_id: str) -> str:
    return f"track:{order_id}"


def _rider_orders_key(rider_id: str) -> str:
    return f"rider:{rider_id}:orders"


async def track_rider_order(rider_id: str, order_id: str) -> None:
    await get_redis().sadd(_rider_orders_key(rider_id), order_id)


async def untrack_rider_order(rider_id: str, order_id: str) -> None:
    await get_redis().srem(_rider_orders_key(rider_id), order_id)


async def notify_status(order_id: str, status: str | None = None) -> None:
    """Announce a change. The new status travels inside the message, so subscribers see every
    transition in order, even when two changes happen within a few milliseconds."""
    await get_redis().publish(_channel(order_id), json.dumps({"type": "status", "status": status}))


async def publish_location(rider_id: str, lat: float, lng: float) -> None:
    r = get_redis()
    order_ids = await r.smembers(_rider_orders_key(rider_id))
    if not order_ids:
        return
    message = json.dumps({"type": "location", "lat": lat, "lng": lng})
    async with r.pipeline(transaction=False) as pipe:
        for order_id in order_ids:
            pipe.publish(_channel(order_id), message)
        await pipe.execute()


def build_state(event_type: str, order: Order, rider_pos, status: str | None = None) -> dict:
    """Every event carries the full current state, so a client can use any single event."""
    status = status or order.status
    eta = eta_seconds(
        status, rider_pos, (order.pickup_lat, order.pickup_lng), (order.dropoff_lat, order.dropoff_lng)
    )
    rider = None
    if order.rider_id:
        rider = {
            "id": order.rider_id,
            "lat": rider_pos[0] if rider_pos else None,
            "lng": rider_pos[1] if rider_pos else None,
        }
    return {
        "type": event_type,
        "order_id": order.id,
        "status": status,
        "rider": rider,
        "eta_seconds": eta,
        "eta_minutes": None if eta is None else math.ceil(eta / 60),
        "ts": time.time(),
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _load(order_id: str):
    async with SessionLocal() as db:
        order = await db.get(Order, order_id)
    rider_pos = None
    if order is not None and order.rider_id:
        loc = await locations.get_location(order.rider_id)
        if loc:
            rider_pos = (loc["lat"], loc["lng"])
    return order, rider_pos


async def event_stream(order_id: str, request):
    """Async generator behind GET /api/orders/{id}/track. Ends when the order is delivered or cancelled."""
    pubsub = get_redis().pubsub()
    await pubsub.subscribe(_channel(order_id))  # subscribe BEFORE reading state, so no event is missed
    try:
        yield "retry: 30000\n\n"
        order, rider_pos = await _load(order_id)
        yield _sse("snapshot", build_state("snapshot", order, rider_pos))
        if order.status in TERMINAL_STATUSES:
            return
        shown_status = order.status

        last_sent = time.monotonic()
        while True:
            if await request.is_disconnected():
                return
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg is None:
                if time.monotonic() - last_sent >= HEARTBEAT_SECONDS:
                    yield ": keepalive\n\n"  # keeps proxies from closing an idle connection
                    last_sent = time.monotonic()
                continue

            event = json.loads(msg["data"])
            if event["type"] == "location":
                rider_pos = (event["lat"], event["lng"])
            else:
                order, rider_pos = await _load(order_id)
                shown_status = event.get("status") or order.status
            state = build_state(event["type"], order, rider_pos, shown_status)
            yield _sse(event["type"], state)
            last_sent = time.monotonic()
            if state["status"] in TERMINAL_STATUSES:
                return
    finally:
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe(_channel(order_id))
            await pubsub.aclose()