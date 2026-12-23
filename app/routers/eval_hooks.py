"""Test hooks for the automated evaluation. Enabled only when ENABLE_EVAL=true."""
import random
import secrets
import uuid

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import locations
from app.config import settings
from app.db import get_db
from app.errors import AppError
from app.models import User
from app.security import create_token, hash_password

router = APIRouter(prefix="/api/eval", tags=["eval"], include_in_schema=settings.enable_eval)


class Near(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorsIn(BaseModel):
    riders: int = Field(default=0, ge=0, le=500)
    restaurants: int = Field(default=0, ge=0, le=200)
    customers: int = Field(default=0, ge=0, le=1000)
    near: Near = Near(lat=28.4595, lng=77.0266)
    rider_capacity: int = Field(default=2, ge=1, le=10)


@router.post("/actors")
async def create_actors(body: ActorsIn, db: AsyncSession = Depends(get_db)):
    """Create riders, restaurants and customers around a point and return a login token for each.

    Riders get their first location ping right away, so they are online and can receive offers.
    """
    if not settings.enable_eval:
        raise AppError(404, "not_found", "Not found")

    # One password hash is shared by all generated users: nobody knows the password (tokens are
    # returned instead), and hashing hundreds of passwords with bcrypt would take far too long.
    shared_hash = await run_in_threadpool(hash_password, secrets.token_hex(16))
    run = uuid.uuid4().hex[:8]

    def jitter(spread: float) -> float:
        return random.uniform(-spread, spread)

    riders, restaurants, customers = [], [], []
    for i in range(body.riders):
        riders.append(User(email=f"eval-rider-{run}-{i}@eval.local", name=f"Eval rider {i}", role="rider",
                           password_hash=shared_hash, rider_capacity=body.rider_capacity))
    for i in range(body.restaurants):
        restaurants.append(User(email=f"eval-restaurant-{run}-{i}@eval.local", name=f"Eval restaurant {i}",
                                role="restaurant", password_hash=shared_hash,
                                lat=body.near.lat + jitter(0.005), lng=body.near.lng + jitter(0.005)))
    for i in range(body.customers):
        customers.append(User(email=f"eval-customer-{run}-{i}@eval.local", name=f"Eval customer {i}",
                              role="customer", password_hash=shared_hash))
    db.add_all(riders + restaurants + customers)
    await db.commit()

    await locations.record_pings(
        [(r.id, body.near.lat + jitter(0.01), body.near.lng + jitter(0.01)) for r in riders]
    )
    return {
        "riders": [{"id": r.id, "token": create_token(r.id, "rider"), "capacity": r.rider_capacity} for r in riders],
        "restaurants": [{"id": r.id, "token": create_token(r.id, "restaurant")} for r in restaurants],
        "customers": [{"id": c.id, "token": create_token(c.id, "customer")} for c in customers],
    }