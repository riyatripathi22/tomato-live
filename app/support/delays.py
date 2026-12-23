"""Facts about an order and the delay classifier.

Everything here is computed from real data (database + Redis). The classifier is plain code,
not an LLM, so the delay reasons that ops sees are always grounded and repeatable.
"""
import time
from datetime import timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import locations
from app.dispatch import DISPATCH_RADIUS_KM
from app.models import Offer, Order

# How long an order may stay in one stage before it counts as delayed (seconds).
PAYMENT_WAIT = 300
RESTAURANT_ACCEPT_WAIT = 300
PREPARING_WAIT = 1200
RIDER_SEARCH_WAIT = 120
PICKUP_WAIT = 900
DELIVERY_WAIT = 1800

REASONS = {
    "PAYMENT_PENDING": "We have not received the payment confirmation for this order yet.",
    "RESTAURANT_NOT_ACCEPTING": "The restaurant has not accepted the order yet.",
    "RESTAURANT_PREPARING_SLOW": "The restaurant is taking longer than usual to prepare the food.",
    "NO_RIDER_AVAILABLE": "No delivery rider is available near the restaurant right now.",
    "RIDER_NOT_RESPONDING": "The riders we offered this order to did not respond in time, so we are trying others.",
    "RIDER_SEARCH_IN_PROGRESS": "We are still finding a rider for your order.",
    "RIDER_SLOW_TO_RESTAURANT": "The assigned rider is taking longer than usual to reach the restaurant.",
    "DELIVERY_SLOW": "The delivery is taking longer than usual.",
}


def _now() -> float:
    return time.time()


def _epoch(dt) -> float:
    if dt.tzinfo is None:  # SQLite returns naive datetimes; they are stored as UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


async def gather_facts(db: AsyncSession, order: Order) -> dict:
    now = _now()
    facts = {
        "order_id": order.id,
        "status": order.status,
        "paid": order.paid,
        "total": order.total,
        "age_seconds": int(max(0, now - _epoch(order.created_at))),
        "seconds_in_current_stage": int(max(0, now - _epoch(order.updated_at))),
        "rider_assigned": order.rider_id is not None,
        "rider_online": None,
        "expired_offers": 0,
        "pending_offers": 0,
        "riders_available_nearby": None,
    }
    if order.status == "READY" and order.rider_id is None:
        rows = await db.execute(
            select(Offer.status, func.count()).where(Offer.order_id == order.id).group_by(Offer.status)
        )
        counts = dict(rows.all())
        facts["expired_offers"] = counts.get("EXPIRED", 0)
        facts["pending_offers"] = counts.get("PENDING", 0)
        nearby = await locations.nearest_online_riders(order.pickup_lat, order.pickup_lng, DISPATCH_RADIUS_KM, limit=1)
        facts["riders_available_nearby"] = bool(nearby)
    if order.rider_id:
        loc = await locations.get_location(order.rider_id)
        facts["rider_online"] = bool(loc and loc["online"])
    return facts


def classify(facts: dict) -> dict:
    """Return {is_delayed, reason_code, reason, waiting_seconds}."""
    status, stage = facts["status"], facts["seconds_in_current_stage"]
    code = None
    if status == "PLACED" and not facts["paid"]:
        if stage > PAYMENT_WAIT:
            code = "PAYMENT_PENDING"
    elif status == "PLACED":
        if stage > RESTAURANT_ACCEPT_WAIT:
            code = "RESTAURANT_NOT_ACCEPTING"
    elif status == "ACCEPTED":
        if stage > PREPARING_WAIT:
            code = "RESTAURANT_PREPARING_SLOW"
    elif status == "READY" and not facts["rider_assigned"]:
        if stage > RIDER_SEARCH_WAIT:
            if facts["riders_available_nearby"] is False:
                code = "NO_RIDER_AVAILABLE"
            elif facts["expired_offers"] > 0:
                code = "RIDER_NOT_RESPONDING"
            else:
                code = "RIDER_SEARCH_IN_PROGRESS"
    elif status == "READY":
        if stage > PICKUP_WAIT:
            code = "RIDER_SLOW_TO_RESTAURANT"
    elif status == "PICKED_UP":
        if stage > DELIVERY_WAIT:
            code = "DELIVERY_SLOW"
    return {
        "is_delayed": code is not None,
        "reason_code": code,
        "reason": REASONS[code] if code else None,
        "waiting_seconds": stage,
    }