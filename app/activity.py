"""Tracks whether the API has been used recently.

The background worker polls the database every second while orders are moving. When nobody
uses the API, that polling is pointless, and on a serverless database (Neon) it would keep
the database awake all day and use up the free compute hours. So the worker only polls the
database while the API has seen traffic in the last few minutes.
"""
import time

ACTIVE_WINDOW_SECONDS = 300

# Starting the app counts as activity, so orders left over from before a restart are picked up.
_last_activity = time.monotonic()


def touch() -> None:
    global _last_activity
    _last_activity = time.monotonic()


def is_recent() -> bool:
    return time.monotonic() - _last_activity < ACTIVE_WINDOW_SECONDS


class ActivityMiddleware:
    """Plain ASGI middleware (cheap, and safe for streaming responses)."""

    IGNORED_PATHS = {"/health", "/docs", "/openapi.json", "/favicon.ico"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # Health checks from an uptime monitor must not count, or the database would never sleep.
        if scope["type"] == "http" and scope["path"] not in self.IGNORED_PATHS:
            touch()
        await self.app(scope, receive, send)