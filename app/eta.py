"""ETA estimation from straight-line distance (no routing service needed)."""
import math

AVERAGE_SPEED_KMPH = 20.0  # typical city delivery speed
ROAD_FACTOR = 1.3          # roads are longer than the straight line


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_seconds(a: tuple[float, float], b: tuple[float, float]) -> float:
    return haversine_km(a[0], a[1], b[0], b[1]) * ROAD_FACTOR / AVERAGE_SPEED_KMPH * 3600


def eta_seconds(status: str, rider_pos, pickup, dropoff) -> int | None:
    """Seconds until delivery, or None when it cannot be estimated yet."""
    if status == "DELIVERED":
        return 0
    if rider_pos is None:
        return None
    if status == "READY":  # rider still has to reach the restaurant, then the customer
        return round(travel_seconds(rider_pos, pickup) + travel_seconds(pickup, dropoff))
    if status == "PICKED_UP":
        return round(travel_seconds(rider_pos, dropoff))
    return None