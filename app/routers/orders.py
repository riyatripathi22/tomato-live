import logging

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import tracking
from app.db import get_db
from app.deps import can_view_order, current_user, require_roles
from app.dispatch import enqueue_dispatch, release_rider_slot
from app.errors import AppError
from app.models import Offer, Order, User, now
from app.schemas import OrderCreateIn, OrderOut, StatusIn
from app.state_machine import check_transition

log = logging.getLogger("orders")
router = APIRouter(prefix="/api/orders", tags=["orders"])


async def _find_by_key(db: AsyncSession, customer_id: str, key: str):
    q = select(Order).where(Order.customer_id == customer_id, Order.idempotency_key == key)
    return (await db.execute(q)).scalar_one_or_none()


async def _get_or_404(db: AsyncSession, order_id: str) -> Order:
    order = await db.get(Order, order_id)
    if order is None:
        raise AppError(404, "order_not_found", "Order not found")
    return order


@router.post("", response_model=OrderOut, status_code=201)
async def create_order(
    body: OrderCreateIn,
    response: Response,
    idempotency_key: str = Header(min_length=1, max_length=100),
    user: User = Depends(require_roles("customer")),
    db: AsyncSession = Depends(get_db),
):
    # 1) If this customer already used this key, return the existing order (no duplicate).
    existing = await _find_by_key(db, user.id, idempotency_key)
    if existing:
        response.status_code = 200
        return existing

    restaurant = await db.get(User, body.restaurant_id)
    if restaurant is None or restaurant.role != "restaurant":
        raise AppError(404, "restaurant_not_found", "Restaurant not found")

    # The server computes the total; the client's value is never trusted.
    total = sum(i.qty * i.price for i in body.items)
    order = Order(
        customer_id=user.id,
        restaurant_id=restaurant.id,
        items=[i.model_dump() for i in body.items],
        total=total,
        pickup_lat=restaurant.lat,
        pickup_lng=restaurant.lng,
        dropoff_lat=body.dropoff_lat,
        dropoff_lng=body.dropoff_lng,
        idempotency_key=idempotency_key,
    )
    db.add(order)
    try:
        await db.commit()
    except IntegrityError:
        # 2) Two parallel requests with the same key: the DB unique constraint
        #    rejected one of them, so return the order that won the race.
        await db.rollback()
        existing = await _find_by_key(db, user.id, idempotency_key)
        if existing:
            response.status_code = 200
            return existing
        raise
    return order


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(order_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    order = await _get_or_404(db, order_id)
    if not can_view_order(user, order):
        raise AppError(403, "forbidden", "Not your order")
    return order


@router.post("/{order_id}/status", response_model=OrderOut)
async def set_status(
    order_id: str,
    body: StatusIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    order = await _get_or_404(db, order_id)
    check_transition(order, body.status, user)

    # Atomic compare-and-set: update only if the status is still what we read.
    # If another request changed it first, rowcount is 0 and we return a conflict.
    result = await db.execute(
        update(Order)
        .where(Order.id == order.id, Order.status == order.status)
        .values(status=body.status, updated_at=now())
    )
    if result.rowcount == 0:
        await db.rollback()
        raise AppError(409, "conflict", "Order was changed by someone else, retry")

    # Re-read inside the same transaction: a rider may have been assigned a moment ago.
    await db.refresh(order)
    if body.status in ("DELIVERED", "CANCELLED") and order.rider_id:
        await release_rider_slot(db, order.rider_id)
    if body.status == "CANCELLED":
        await db.execute(
            update(Offer).where(Offer.order_id == order.id, Offer.status == "PENDING").values(status="EXPIRED")
        )
    await db.commit()

    if body.status == "READY":
        try:
            await enqueue_dispatch(order.id)  # the worker does the dispatching, never this request
        except Exception:
            log.exception("could not enqueue dispatch; the reconcile loop will pick the order up")

    # Tell live-tracking subscribers that the order changed.
    try:
        if body.status in ("DELIVERED", "CANCELLED") and order.rider_id:
            await tracking.untrack_rider_order(order.rider_id, order.id)
        await tracking.notify_status(order.id, body.status)
    except Exception:
        log.exception("could not publish tracking update")
    return order