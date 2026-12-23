import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.deps import require_roles
from app.errors import AppError
from app.models import Order, User
from app.support.agent import AnthropicLLM, is_grounded, rule_based_answer, run_agent
from app.support.delays import classify, gather_facts
from app.support.tools import ToolError, load_order, run_tool

log = logging.getLogger("support")
router = APIRouter(prefix="/api", tags=["support"])


def get_llm():
    """The LLM client, or None when no API key is configured (tests replace this dependency)."""
    if settings.anthropic_api_key:
        return AnthropicLLM(settings.anthropic_api_key, settings.llm_model)
    return None


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    order_id: str | None = Field(default=None, description="Defaults to the customer's most recent order")


class AskOut(BaseModel):
    answer: str
    order_id: str | None
    status: str | None
    eta_seconds: int | None
    delay: dict | None
    tool_calls: list
    source: str  # "llm" or "rules"


@router.post("/support/ask", response_model=AskOut)
async def ask(
    body: AskIn,
    user: User = Depends(require_roles("customer", "admin")),
    db: AsyncSession = Depends(get_db),
    llm=Depends(get_llm),
):
    """Answer 'where is my order?' and 'why is it late?' from real order data."""
    order_id = body.order_id
    if order_id is None:
        if user.role == "admin":
            raise AppError(422, "order_id_required", "Admins must provide an order_id")
        latest = (
            await db.execute(select(Order.id).where(Order.customer_id == user.id).order_by(Order.created_at.desc()).limit(1))
        ).scalar_one_or_none()
        if latest is None:
            return AskOut(answer="You do not have any orders yet.", order_id=None, status=None, eta_seconds=None,
                          delay=None, tool_calls=[], source="rules")
        order_id = latest
    try:
        await load_order(db, user, order_id)
    except ToolError:
        raise AppError(404, "order_not_found", "Order not found")

    # Real data first: this is what the response fields and the fallback answer are built from.
    details = await run_tool("get_order_details", {"order_id": order_id}, user, db)
    tracking = await run_tool("get_live_tracking", {"order_id": order_id}, user, db)
    delay = await run_tool("get_delay_analysis", {"order_id": order_id}, user, db)

    answer, tool_calls, source = None, [], "rules"
    if llm is not None:
        try:
            text, calls = await run_agent(llm, body.question, order_id, user, db)
            if is_grounded(text, calls, details["status"]):
                answer, tool_calls, source = text, calls, "llm"
            else:
                log.warning("LLM answer rejected (ungrounded); using rule-based answer")
        except Exception:
            log.exception("LLM failed; using rule-based answer")
    if answer is None:
        answer = rule_based_answer(body.question, details, tracking, delay)

    return AskOut(
        answer=answer, order_id=order_id, status=details["status"], eta_seconds=tracking["eta_seconds"],
        delay={k: delay[k] for k in ("is_delayed", "reason_code", "reason", "waiting_seconds")},
        tool_calls=tool_calls, source=source,
    )


@router.get("/ops/delays")
async def ops_delays(_: User = Depends(require_roles("admin")), db: AsyncSession = Depends(get_db)):
    """For ops: every active order that is delayed, with a reason code, plus counts per reason."""
    orders = (
        await db.execute(select(Order).where(Order.status.not_in(["DELIVERED", "CANCELLED"])).limit(500))
    ).scalars().all()
    counts, delayed = {}, []
    for order in orders:
        result = classify(await gather_facts(db, order))
        if result["is_delayed"]:
            counts[result["reason_code"]] = counts.get(result["reason_code"], 0) + 1
            delayed.append({"order_id": order.id, "status": order.status, "reason_code": result["reason_code"],
                            "reason": result["reason"], "waiting_seconds": result["waiting_seconds"]})
    delayed.sort(key=lambda d: d["waiting_seconds"], reverse=True)
    return {"active_orders": len(orders), "delayed_orders": len(delayed), "counts_by_reason": counts, "delayed": delayed}