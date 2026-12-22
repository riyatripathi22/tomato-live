from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import tracking
from app.db import get_db
from app.deps import bearer, can_view_order
from app.errors import AppError
from app.models import Order, User
from app.security import decode_token

router = APIRouter(prefix="/api/orders", tags=["tracking"])


async def stream_user(
    token: str | None = Query(default=None, description="JWT, for browsers: EventSource cannot send headers"),
    creds=Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    raw = creds.credentials if creds else token
    if not raw:
        raise AppError(401, "unauthenticated", "Missing bearer token")
    user = await db.get(User, decode_token(raw)["sub"])
    if user is None:
        raise AppError(401, "invalid_token", "User no longer exists")
    return user


@router.get("/{order_id}/track", response_class=StreamingResponse)
async def track_order(
    order_id: str,
    request: Request,
    user: User = Depends(stream_user),
    db: AsyncSession = Depends(get_db),
):
    """Server-Sent Events stream for one order.

    Events: `snapshot` (first message), `status` (order changed), `location` (rider moved).
    Every event carries status, rider position and eta_seconds. The stream ends when the order
    is DELIVERED or CANCELLED.
    """
    order = await db.get(Order, order_id)
    if order is None:
        raise AppError(404, "order_not_found", "Order not found")
    if not can_view_order(user, order):
        raise AppError(403, "forbidden", "Not your order")
    return StreamingResponse(
        tracking.event_stream(order_id, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )