import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

ROLES = ("customer", "restaurant", "rider", "admin")


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # Restaurant location (pickup point). Only set for restaurants.
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Rider capacity. active_orders is the number of orders a rider currently holds.
    rider_capacity: Mapped[int] = mapped_column(Integer, default=2)
    active_orders: Mapped[int] = mapped_column(Integer, default=0)


class Order(Base):
    __tablename__ = "orders"
    # Same customer + same Idempotency-Key = same order (the database itself prevents duplicates)
    __table_args__ = (UniqueConstraint("customer_id", "idempotency_key", name="uq_customer_idem"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    rider_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="PLACED", index=True)
    items: Mapped[list] = mapped_column(JSON)
    total: Mapped[int] = mapped_column(Integer)
    pickup_lat: Mapped[float] = mapped_column(Float)
    pickup_lng: Mapped[float] = mapped_column(Float)
    dropoff_lat: Mapped[float] = mapped_column(Float)
    dropoff_lng: Mapped[float] = mapped_column(Float)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    paid: Mapped[bool] = mapped_column(Boolean, default=False)  # Set to True by the payment webhook
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Offer(Base):
    """An offer of one order to one rider. Statuses: PENDING, ACCEPTED, EXPIRED."""

    __tablename__ = "offers"
    __table_args__ = (
        # The database guarantees at most ONE pending offer per order, even with many workers.
        Index(
            "uq_one_pending_offer_per_order", "order_id", unique=True,
            sqlite_where=text("status = 'PENDING'"), postgresql_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    rider_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(10), default="PENDING", index=True)
    expires_at: Mapped[float] = mapped_column(Float)  # unix seconds
    created_at: Mapped[float] = mapped_column(Float)  # unix seconds


class PaymentEvent(Base):
    """Every webhook event we have processed. The provider's event id is the primary key,
    so processing the same event twice is impossible (idempotency)."""

    __tablename__ = "payment_events"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)  # event id from the provider
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    amount: Mapped[float] = mapped_column(Float)
    received_at: Mapped[float] = mapped_column(Float)  # unix seconds