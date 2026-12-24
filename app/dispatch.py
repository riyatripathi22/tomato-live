"""Dispatch: offers READY orders to the nearest available rider.

How double assignment is prevented (all enforced by the database, so it stays safe
with several workers or several app instances):
  1. At most ONE pending offer per order (partial unique index on offers).
  2. Accepting an offer is a compare-and-set: UPDATE ... WHERE status = 'PENDING' AND expires_at > now.
  3. A rider's capacity is an atomic counter: UPDATE users SET active_orders = active_orders + 1
     WHERE active_orders < rider_capacity.
  4. An order is claimed with UPDATE ... WHERE rider_id IS NULL AND status = 'READY'.
Steps 2-4 run in ONE transaction: if any step fails, everything is rolled back.
"""
import asyncio
import logging
import time

from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import activity, locations
from app.db import SessionLocal
from app.errors import AppError
from app.models import Offer, Order, User, now as now_dt
from app.redis_client import get_redis

log = logging.getLogger("dispatch")

DISPATCH_RADIUS_KM = 5.0
OFFER_TTL_SECONDS = 30
QUEUE_KEY = "dispatch:queue"
TICK_EVERY_SECONDS = 1.0
SWEEP_EVERY_SECONDS = 10.0


def _now() -> float:
    return time.time()


async def enqueue_dispatch(order_id: str) -> None:
    """Called when an order becomes READY. Only pushes an id to the queue; the worker does the real work."""
    await get_redis().lpush(QUEUE_KEY, order_id)


async def try_offer(order_id: str) -> bool:
    """Offer the order to the nearest eligible rider. Returns True if a new offer was created."""
    now = _now()
    async with SessionLocal() as db:
        order = await db.get(Order, order_id)
        if order is None or order.status != "READY" or order.rider_id is not None:
            return False
        has_pending = (
            await db.execute(select(Offer.id).where(Offer.order_id == order_id, Offer.status == "PENDING"))
        ).first()
        if has_pending:
            return False

        nearby = await locations.nearest_online_riders(
            order.pickup_lat, order.pickup_lng, DISPATCH_RADIUS_KM, limit=20, now=now
        )
        if not nearby:
            return False
        ids = [n["rider_id"] for n in nearby]  # already sorted nearest first

        riders = {u.id: u for u in (await db.execute(select(User).where(User.id.in_(ids)))).scalars()}
        pending_rows = await db.execute(
            select(Offer.rider_id, func.count())
            .where(Offer.status == "PENDING", Offer.rider_id.in_(ids))
            .group_by(Offer.rider_id)
        )
        pending_counts = dict(pending_rows.all())
        tried = set((await db.execute(select(Offer.rider_id).where(Offer.order_id == order_id))).scalars())

        # Eligible = has free capacity, counting orders already held plus offers still pending.
        eligible = [
            rid for rid in ids
            if rid in riders and riders[rid].active_orders + pending_counts.get(rid, 0) < riders[rid].rider_capacity
        ]
        # Prefer riders who have not been offered this order yet; if everyone was tried, start over.
        fresh = [rid for rid in eligible if rid not in tried]
        chosen = (fresh or eligible)[:1]
        if not chosen:
            return False

        db.add(Offer(order_id=order_id, rider_id=chosen[0], status="PENDING",
                     expires_at=now + OFFER_TTL_SECONDS, created_at=now))
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()  # another worker created an offer for this order first
            return False
        return True


async def expire_offers() -> int:
    """Pending offers older than 30 seconds become EXPIRED so the order can move to the next rider."""
    async with SessionLocal() as db:
        res = await db.execute(
            update(Offer).where(Offer.status == "PENDING", Offer.expires_at <= _now()).values(status="EXPIRED")
        )
        await db.commit()
        return res.rowcount


async def reconcile() -> int:
    """Safety net: offer every READY, unassigned order that has no pending offer.

    This also covers orders that found no rider earlier and orders whose queue message was lost.
    """
    async with SessionLocal() as db:
        has_pending = exists().where(Offer.order_id == Order.id, Offer.status == "PENDING")
        order_ids = (
            await db.execute(
                select(Order.id).where(Order.status == "READY", Order.rider_id.is_(None), ~has_pending).limit(200)
            )
        ).scalars().all()
    created = 0
    for oid in order_ids:
        if await try_offer(oid):
            created += 1
    return created


async def _close_offer(offer_id: str) -> None:
    async with SessionLocal() as db:
        await db.execute(update(Offer).where(Offer.id == offer_id, Offer.status == "PENDING").values(status="EXPIRED"))
        await db.commit()


async def accept_offer(db: AsyncSession, rider_id: str, offer_id: str) -> Offer:
    offer = await db.get(Offer, offer_id)
    if offer is None or offer.rider_id != rider_id:
        raise AppError(404, "offer_not_found", "Offer not found")
    if offer.status == "ACCEPTED":
        return offer  # retrying an accept is safe

    # Step 1: claim the offer. Fails if it expired (the late-accept case) or is no longer pending.
    claimed = await db.execute(
        update(Offer)
        .where(Offer.id == offer_id, Offer.status == "PENDING", Offer.expires_at > _now())
        .values(status="ACCEPTED")
    )
    if claimed.rowcount == 0:
        await db.rollback()
        await db.refresh(offer)
        if offer.status == "ACCEPTED":  # a parallel retry of the same accept won
            return offer
        raise AppError(409, "offer_expired", "This offer has expired or is no longer available")

    # Step 2: take one capacity slot, atomically.
    slot = await db.execute(
        update(User)
        .where(User.id == rider_id, User.active_orders < User.rider_capacity)
        .values(active_orders=User.active_orders + 1)
    )
    if slot.rowcount == 0:
        await db.rollback()
        await _close_offer(offer_id)
        raise AppError(409, "rider_at_capacity", "You are already carrying the maximum number of orders")

    # Step 3: claim the order. Fails if it was cancelled or already assigned.
    assigned = await db.execute(
        update(Order)
        .where(Order.id == offer.order_id, Order.rider_id.is_(None), Order.status == "READY")
        .values(rider_id=rider_id, updated_at=now_dt())
    )
    if assigned.rowcount == 0:
        await db.rollback()
        await _close_offer(offer_id)
        raise AppError(409, "order_unavailable", "This order is no longer available")

    await db.commit()  # steps 1-3 become visible together, or not at all
    return offer


async def release_rider_slot(db: AsyncSession, rider_id: str) -> None:
    """Give the capacity slot back when an order is delivered or cancelled."""
    await db.execute(
        update(User).where(User.id == rider_id, User.active_orders > 0).values(active_orders=User.active_orders - 1)
    )


async def run_worker(stop: asyncio.Event) -> None:
    """Background worker: consumes the queue and runs the periodic jobs. Started in app lifespan."""
    last_tick = 0.0
    last_sweep = 0.0
    while not stop.is_set():
        try:
            item = await get_redis().brpop(QUEUE_KEY, timeout=1)
            if item:
                await try_offer(item[1])
            t = time.monotonic()
            if t - last_tick >= TICK_EVERY_SECONDS:
                last_tick = t
                if activity.is_recent():  # an idle API must not keep the database awake
                    await expire_offers()
                    await reconcile()
            if t - last_sweep >= SWEEP_EVERY_SECONDS:
                last_sweep = t
                await locations.sweep_offline()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("dispatch worker error")
            await asyncio.sleep(1)