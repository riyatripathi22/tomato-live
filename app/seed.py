from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import User
from app.security import hash_password


async def seed_admin() -> None:
    """Create the admin user from ADMIN_EMAIL / ADMIN_PASSWORD if it does not exist yet."""
    if not (settings.admin_email and settings.admin_password):
        return
    email = settings.admin_email.lower()
    async with SessionLocal() as db:
        existing = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if existing is None:
            db.add(User(email=email, name="Admin", password_hash=hash_password(settings.admin_password), role="admin"))
            await db.commit()