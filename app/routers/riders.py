from fastapi import APIRouter, Depends, Query

from app import locations
from app.deps import require_roles
from app.errors import AppError
from app.models import User
from app.schemas import LocationIn, LocationOut, NearbyRider

router = APIRouter(prefix="/api/riders", tags=["riders"])


@router.post("/{rider_id}/location", response_model=LocationOut)
async def post_location(
    rider_id: str,
    body: LocationIn,
    user: User = Depends(require_roles("rider", "admin")),
):
    # A rider may only report their own position.
    if user.role == "rider" and user.id != rider_id:
        raise AppError(403, "forbidden", "You can only update your own location")
    seen = await locations.record_ping(rider_id, body.lat, body.lng)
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
    if user.role == "rider" and user.id != rider_id:
        raise AppError(403, "forbidden", "You can only read your own location")
    loc = await locations.get_location(rider_id)
    if loc is None:
        raise AppError(404, "location_not_found", "No location recorded for this rider")
    return LocationOut(**loc)