import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.activity import ActivityMiddleware
from app.db import Base, engine
from app.dispatch import run_worker
from app.errors import register_error_handlers
from app.redis_client import close_redis
from app.routers import auth, eval_hooks, orders, payments, riders, support, tracking
from app.seed import seed_admin


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await seed_admin()

    # The dispatch worker runs in the same process as the API (one deployable).
    stop = asyncio.Event()
    worker = asyncio.create_task(run_worker(stop))
    yield
    stop.set()
    worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await worker

    await close_redis()
    await engine.dispose()


app = FastAPI(title="Tomato Live", version="0.9.0", docs_url="/docs", lifespan=lifespan)
register_error_handlers(app)
app.add_middleware(ActivityMiddleware)
app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(riders.router)
app.include_router(payments.router)
app.include_router(tracking.router)
app.include_router(support.router)
app.include_router(eval_hooks.router)


@app.get("/health", tags=["meta"])
async def health():
    return {"status": "ok"}