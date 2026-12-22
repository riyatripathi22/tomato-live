import logging

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import dispatch, locations, tracking
from app.db import get_db
from app.deps import require_roles
from app.errors import AppError
from app.models import Offer, User
from app.schemas import AcceptOut, LocationIn, LocationOut, NearbyRider, OffersOut

log = logging.getLogger("riders")
router = APIRouter(prefix="/api/riders", tags=["riders"])


def _only_self(user: User, rider_id: str) -> None:
    # A rider may only act on their own resources; admins may act on anyone's.
    if user.role == "rider" and user.id != rider_id:
        raise AppError(403, "forbidden", "You can only access your own data")


@router.post("/{rider_id}/location", response_model=LocationOut)
async def post_location(
    rider_id: str,
    body: LocationIn,
    user: User = Depends(require_roles("rider", "admin")),
):
    _only_self(user, rider_id)
    seen = await locations.record_ping(rider_id, body.lat, body.lng)
    try:
        await tracking.publish_location(rider_id, body.lat, body.lng)  # live-tracking fan-out
    except Exception:
        log.exception("could not publish location")
    return LocationOut(rider_id=rider_id, lat=body.lat, lng=body.lng, online=True, last_seen=seen)


@router.get("/nearby", response_model=list[NearbyRider])
async def nearby(
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
    radius_km: float = Query(5, gt=0, le=50),
    limit: int = Query(10, ge=1, le=100),
    _: User = Depends(require_roles("admin")),
):
    """Ops/debug view of the nearest online riders (dispatch uses the same function)."""
    return await locations.nearest_online_riders(lat, lng, radius_km, limit)


@router.get("/{rider_id}/location", response_model=LocationOut)
async def get_location(rider_id: str, user: User = Depends(require_roles("rider", "admin"))):
    _only_self(user, rider_id)
    loc = await locations.get_location(rider_id)
    if loc is None:
        raise AppError(404, "location_not_found", "No location recorded for this rider")
    return LocationOut(**loc)


@router.get("/{rider_id}/offers", response_model=OffersOut)
async def list_offers(
    rider_id: str,
    user: User = Depends(require_roles("rider", "admin")),
    db: AsyncSession = Depends(get_db),
):
    """Offers this rider can still accept (pending and not expired)."""
    _only_self(user, rider_id)
    q = select(Offer).where(
        Offer.rider_id == rider_id, Offer.status == "PENDING", Offer.expires_at > dispatch._now()
    ).order_by(Offer.created_at)
    offers = (await db.execute(q)).scalars().all()
    return OffersOut(offers=[{"offer_id": o.id, "order_id": o.order_id} for o in offers])


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=AcceptOut)
async def accept_offer(
    rider_id: str,
    offer_id: str,
    user: User = Depends(require_roles("rider")),
    db: AsyncSession = Depends(get_db),
):
    _only_self(user, rider_id)
    offer = await dispatch.accept_offer(db, rider_id, offer_id)
    try:
        await tracking.track_rider_order(rider_id, offer.order_id)
        await tracking.notify_status(offer.order_id)  # customers now see the assigned rider
    except Exception:
        log.exception("could not publish tracking update")
    return AcceptOut(offer_id=offer.id, order_id=offer.order_id, status="ACCEPTED")