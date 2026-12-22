from app.errors import AppError

# Allowed transitions: current status -> set of next statuses
ALLOWED = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}

# Which roles may set which status
ACTORS = {
    "ACCEPTED": {"restaurant", "admin"},
    "READY": {"restaurant", "admin"},
    "PICKED_UP": {"rider", "admin"},
    "DELIVERED": {"rider", "admin"},
}

# A customer may cancel only before the restaurant starts preparing
CUSTOMER_CAN_CANCEL_FROM = {"PLACED", "ACCEPTED"}


def check_transition(order, new_status: str, user) -> None:
    current = order.status
    if new_status not in ALLOWED[current]:
        raise AppError(409, "illegal_transition", f"Cannot move order from {current} to {new_status}")

    if new_status == "CANCELLED":
        if user.role == "admin":
            return
        if user.role == "restaurant" and order.restaurant_id == user.id:
            return
        if user.role == "customer" and order.customer_id == user.id and current in CUSTOMER_CAN_CANCEL_FROM:
            return
        raise AppError(403, "forbidden", "You cannot cancel this order")

    if user.role not in ACTORS[new_status]:
        raise AppError(403, "forbidden", f"Role {user.role} cannot set {new_status}")
    if user.role == "restaurant" and order.restaurant_id != user.id:
        raise AppError(403, "forbidden", "Not your restaurant's order")
    # The restaurant can only accept an order after the payment webhook has confirmed payment.
    if new_status == "ACCEPTED" and not order.paid:
        raise AppError(402, "payment_required", "The order must be paid before it can be accepted")
    # Only the rider who accepted the order may pick it up or deliver it.
    if user.role == "rider" and order.rider_id != user.id:
        raise AppError(403, "forbidden", "This order is not assigned to you")