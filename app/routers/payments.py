import hashlib
import hmac
import time

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.errors import AppError
from app.models import Order, PaymentEvent, now

router = APIRouter(prefix="/api/payments", tags=["payments"])

# A signed request older than this is rejected, so a captured request cannot be replayed later.
SIGNATURE_TOLERANCE_SECONDS = 300


def _now() -> float:
    return time.time()


class WebhookData(BaseModel):
    order_id: str
    amount: float


class WebhookIn(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    type: str
    data: WebhookData


def verify_signature(raw_body: bytes, header: str | None) -> None:
    """Header format: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>."""
    if not header:
        raise AppError(400, "invalid_signature", "Missing X-Signature header")
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        timestamp = int(parts["t"])
        signature = parts["v1"]
    except (KeyError, ValueError):
        raise AppError(400, "invalid_signature", "Malformed X-Signature header")

    # The HMAC covers the RAW bytes of the body, exactly as received.
    expected = hmac.new(
        settings.webhook_secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256
    ).hexdigest()
    # Constant-time comparison, so response timing leaks nothing about the signature.
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise AppError(400, "invalid_signature", "Signature does not match")
    # Checked after the signature, so the timestamp itself is trusted.
    if abs(_now() - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        raise AppError(400, "stale_signature", "Webhook timestamp is outside the allowed window")


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    raw_body = await request.body()  # must be read raw: the signature is computed over these exact bytes
    verify_signature(raw_body, x_signature)

    try:
        event = WebhookIn.model_validate_json(raw_body)
    except ValidationError:
        raise AppError(422, "invalid_payload", "Webhook body is not valid")

    if event.type != "payment.succeeded":
        return {"status": "ignored"}

    order = await db.get(Order, event.data.order_id)
    if order is None:
        raise AppError(404, "order_not_found", "Order not found")
    if abs(event.data.amount - order.total) > 0.001:
        raise AppError(400, "amount_mismatch", "Paid amount does not match the order total")

    # Idempotency: the event id is a primary key. A replayed event fails this insert and does nothing.
    try:
        db.add(PaymentEvent(id=event.id, order_id=order.id, amount=event.data.amount, received_at=_now()))
        await db.flush()
    except IntegrityError:
        await db.rollback()
        return {"status": "duplicate"}

    await db.execute(update(Order).where(Order.id == order.id).values(paid=True, updated_at=now()))
    await db.commit()
    return {"status": "processed"}