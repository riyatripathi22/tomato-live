from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import Base, engine
from app.errors import register_error_handlers
from app.routers import auth, orders


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title="Tomato Live", version="0.2.0", docs_url="/docs", lifespan=lifespan)
register_error_handlers(app)
app.include_router(auth.router)
app.include_router(orders.router)


@app.get("/health", tags=["meta"])
async def health():
    return {"status": "ok"}