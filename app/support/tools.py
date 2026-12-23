"""Tools the support assistant can call. Each one reads real data and enforces ownership itself,
so the model can never read an order that the logged-in user is not allowed to see."""
from sqlalchemy.ext.asyncio import AsyncSession

from app import locations
from app.eta import eta_seconds
from app.models import Order, User
from app.support.delays import classify, gather_facts

ORDER_ID_SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "string", "description": "The order id"}},
    "required": ["order_id"],
}

TOOLS = [
    {
        "name": "get_order_details",
        "description": "Get the current status of an order (PLACED, ACCEPTED, READY, PICKED_UP, DELIVERED or "
                       "CANCELLED), whether it is paid, and when it was last updated.",
        "input_schema": ORDER_ID_SCHEMA,
    },
    {
        "name": "get_live_tracking",
        "description": "Get the delivery rider's current position and the estimated time of arrival (ETA) "
                       "for an order.",
        "input_schema": ORDER_ID_SCHEMA,
    },
    {
        "name": "get_delay_analysis",
        "description": "Check whether an order is delayed and why. Returns a reason code and explanation "
                       "computed from real data. Use it for questions like 'why is it late?'.",
        "input_schema": ORDER_ID_SCHEMA,
    },
]


class ToolError(Exception):
    pass


async def load_order(db: AsyncSession, user: User, order_id: str | None) -> Order:
    """Find an order the user may see. Not found and not allowed look identical on purpose."""
    order = await db.get(Order, order_id) if order_id else None
    if order is None or (user.role == "customer" and order.customer_id != user.id):
        raise ToolError("Order not found")
    return order


def _iso(dt) -> str:
    return dt.isoformat()


async def run_tool(name: str, args: dict, user: User, db: AsyncSession) -> dict:
    """Execute one tool. Errors are returned as data, so the model can say it could not find the answer."""
    try:
        order = await load_order(db, user, args.get("order_id"))
        if name == "get_order_details":
            return {
                "order_id": order.id, "status": order.status, "paid": order.paid, "total": order.total,
                "rider_assigned": order.rider_id is not None,
                "created_at": _iso(order.created_at), "last_updated_at": _iso(order.updated_at),
            }
        if name == "get_live_tracking":
            pos, online = None, None
            if order.rider_id:
                loc = await locations.get_location(order.rider_id)
                if loc:
                    pos, online = {"lat": loc["lat"], "lng": loc["lng"]}, loc["online"]
            eta = eta_seconds(
                order.status, (pos["lat"], pos["lng"]) if pos else None,
                (order.pickup_lat, order.pickup_lng), (order.dropoff_lat, order.dropoff_lng),
            )
            return {
                "status": order.status, "rider_assigned": order.rider_id is not None,
                "rider_position": pos, "rider_online": online,
                "eta_seconds": eta, "eta_minutes": None if eta is None else -(-eta // 60),
            }
        if name == "get_delay_analysis":
            facts = await gather_facts(db, order)
            return {**classify(facts), "status": order.status, "facts": facts}
        return {"error": f"Unknown tool {name}"}
    except ToolError as e:
        return {"error": str(e)}