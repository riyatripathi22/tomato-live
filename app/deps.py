from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.errors import AppError
from app.models import User
from app.security import decode_token

bearer = HTTPBearer(auto_error=False)


async def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    if creds is None:
        raise AppError(401, "unauthenticated", "Missing bearer token")
    payload = decode_token(creds.credentials)
    user = await db.get(User, payload["sub"])
    if user is None:
        raise AppError(401, "invalid_token", "User no longer exists")
    return user


def require_roles(*roles: str):
    async def checker(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise AppError(403, "forbidden", f"Requires role: {', '.join(roles)}")
        return user

    return checker


def can_view_order(user: User, order) -> bool:
    """Who may read an order or follow it live."""
    return (
        user.role == "admin"
        or (user.role == "rider" and order.rider_id == user.id)
        or (user.role == "customer" and order.customer_id == user.id)
        or (user.role == "restaurant" and order.restaurant_id == user.id)
    )