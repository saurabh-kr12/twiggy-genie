"""Chat & live order-tracking SSE endpoints for Genie."""
import asyncio
import json
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.deps import get_bearer_token, get_current_user
from app.genie.agent import run_turn, run_turn_stream
from app.genie.context import build_context_summary
from app.genie.mcp_client import MCPHttpClient
from app.genie.memory import build_user_memory
from app.models import User

router = APIRouter(prefix="/api", tags=["genie"])

_TERMINAL_ORDER_STATUSES = {"DELIVERED", "CANCELLED"}


class ChatMessageIn(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str = ""
    history: list[ChatMessageIn] = Field(default_factory=list)
    confirmation_state: dict[str, Any] | None = None
    action: dict[str, Any] | None = None


def _profile_dict(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "city": user.city,
        "diet": user.diet,
        "allergens": list(user.allergens or []),
        "budget": user.budget,
        "address": user.address,
    }


def _build_mcp_client(request: Request, raw_token: str) -> MCPHttpClient:
    explicit_transport = getattr(request.app.state, "mcp_client_transport", None)
    if explicit_transport is not None:
        return MCPHttpClient("http://testserver/mcp", raw_token, transport=explicit_transport)
    if settings.use_inprocess_mcp:
        return MCPHttpClient(
            "http://inprocess/mcp",
            raw_token,
            transport=httpx.ASGITransport(app=request.app),
        )
    mcp_url = settings.mcp_base_url or f"{str(request.base_url).rstrip('/')}/mcp"
    return MCPHttpClient(mcp_url, raw_token)


@router.post("/chat")
async def chat_json(
    req: ChatRequest,
    request: Request,
    raw_token: str = Depends(get_bearer_token),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Non-streaming JSON chat turn (primary contract for evals and multi-turn scripts)."""
    mcp_client = _build_mcp_client(request, raw_token)
    llm_override = getattr(request.app.state, "llm_client_override", None)
    memory_summary = build_user_memory(db, user)
    context_summary = await build_context_summary(user.city, user.lat, user.lng)
    return await run_turn(
        profile=_profile_dict(user),
        user_message=req.message,
        history=[m.model_dump() for m in req.history],
        confirmation_state=req.confirmation_state,
        action=req.action,
        mcp_client=mcp_client,
        llm_client=llm_override,
        memory_summary=memory_summary,
        context_summary=context_summary,
    )


@router.post("/chat/stream")
async def chat_stream(
    req: ChatRequest,
    request: Request,
    raw_token: str = Depends(get_bearer_token),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Server-Sent Events streaming chat turn (consumed via fetch + ReadableStream reader)."""
    mcp_client = _build_mcp_client(request, raw_token)
    llm_override = getattr(request.app.state, "llm_client_override", None)
    memory_summary = build_user_memory(db, user)
    context_summary = await build_context_summary(user.city, user.lat, user.lng)

    async def event_stream() -> AsyncGenerator[str, None]:
        async for event in run_turn_stream(
            profile=_profile_dict(user),
            user_message=req.message,
            history=[m.model_dump() for m in req.history],
            confirmation_state=req.confirmation_state,
            action=req.action,
            mcp_client=mcp_client,
            llm_client=llm_override,
            memory_summary=memory_summary,
            context_summary=context_summary,
        ):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/orders/{order_id}/stream")
async def stream_order_status(
    order_id: str,
    request: Request,
    interval: float = Query(default=2.0, ge=0.2, le=10.0),
    max_seconds: float = Query(default=25.0, ge=0.5, le=30.0),
    raw_token: str = Depends(get_bearer_token),
    _user: User = Depends(get_current_user),
) -> StreamingResponse:
    """G3: Push live order lifecycle transitions over SSE using MCP track_order (Vercel-safe window)."""
    mcp_client = _build_mcp_client(request, raw_token)
    first = await mcp_client.call_tool("track_order", {"order_id": order_id})
    if first.is_error or not isinstance(first.structured, dict):
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": first.text or "Order not found"})

    first_order = first.structured

    async def event_stream() -> AsyncGenerator[str, None]:
        last_status = first_order.get("status")
        yield f"data: {json.dumps({'type': 'order_status', 'order': first_order})}\n\n"
        if last_status in _TERMINAL_ORDER_STATUSES:
            yield f"data: {json.dumps({'type': 'stream_end', 'terminal': True, 'status': last_status})}\n\n"
            return

        deadline = time.monotonic() + max_seconds
        while time.monotonic() < deadline:
            if await request.is_disconnected():
                return
            await asyncio.sleep(interval)
            res = await mcp_client.call_tool("track_order", {"order_id": order_id})
            if res.is_error or not isinstance(res.structured, dict):
                break
            order_data = res.structured
            status = order_data.get("status")
            if status != last_status:
                last_status = status
                yield f"data: {json.dumps({'type': 'order_status', 'order': order_data})}\n\n"
                if status in _TERMINAL_ORDER_STATUSES:
                    yield f"data: {json.dumps({'type': 'stream_end', 'terminal': True, 'status': status})}\n\n"
                    return
            else:
                yield ": ping\n\n"

        yield f"data: {json.dumps({'type': 'stream_end', 'terminal': False, 'status': last_status})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )