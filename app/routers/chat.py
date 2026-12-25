"""Chat endpoints for Genie: JSON (/api/chat for evals) and SSE (/api/chat/stream for UI)."""
import json
import httpx
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.deps import get_bearer_token, get_current_user
from app.genie.agent import run_turn, run_turn_stream
from app.genie.mcp_client import MCPHttpClient
from app.models import User

router = APIRouter(prefix="/api", tags=["genie"])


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
) -> dict[str, Any]:
    """Non-streaming JSON chat turn (primary contract for evals and multi-turn scripts)."""
    mcp_client = _build_mcp_client(request, raw_token)
    llm_override = getattr(request.app.state, "llm_client_override", None)
    return await run_turn(
        profile=_profile_dict(user),
        user_message=req.message,
        history=[m.model_dump() for m in req.history],
        confirmation_state=req.confirmation_state,
        action=req.action,
        mcp_client=mcp_client,
        llm_client=llm_override,
    )


@router.post("/chat/stream")
async def chat_stream(
    req: ChatRequest,
    request: Request,
    raw_token: str = Depends(get_bearer_token),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Server-Sent Events streaming chat turn (consumed via fetch + ReadableStream reader)."""
    mcp_client = _build_mcp_client(request, raw_token)
    llm_override = getattr(request.app.state, "llm_client_override", None)

    async def event_stream() -> AsyncGenerator[str, None]:
        async for event in run_turn_stream(
            profile=_profile_dict(user),
            user_message=req.message,
            history=[m.model_dump() for m in req.history],
            confirmation_state=req.confirmation_state,
            action=req.action,
            mcp_client=mcp_client,
            llm_client=llm_override,
        ):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )