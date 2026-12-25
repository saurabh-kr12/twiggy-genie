import asyncio
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.mcp_server import build_mcp_asgi_app, create_mcp_server
from app.routers.auth import router as auth_router
from app.routers.chat import router as chat_router
from app.routers.commerce import router as commerce_router

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def create_app() -> FastAPI:
    """Build a fresh FastAPI + mounted MCP app (needed so each test gets a fresh session_manager)."""
    mcp_server = create_mcp_server()
    mcp_asgi_app = build_mcp_asgi_app(mcp_server)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        async with mcp_server.session_manager.run():
            yield

    application = FastAPI(title="Twiggy Genie API", version="0.5.0", lifespan=lifespan)
    application.state.mcp_server = mcp_server

    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id"],
    )

    application.include_router(auth_router)
    application.include_router(commerce_router)
    application.include_router(chat_router)

    @application.get("/", response_model=None)
    def root(request: Request):
        # Serve the single-page Genie UI to browsers; keep JSON health info for API clients/tests.
        accept = request.headers.get("accept", "")
        if "text/html" in accept and STATIC_INDEX.exists():
            return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))
        return JSONResponse({"service": "twiggy-genie", "status": "ok"})

    @application.get("/app", response_class=HTMLResponse)
    def web_app() -> HTMLResponse:
        return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))

    @application.get("/health")
    def health(db: Session = Depends(get_db)) -> dict:
        start = time.perf_counter()
        db.execute(text("SELECT 1"))
        db_ms = round((time.perf_counter() - start) * 1000, 1)
        return {
            "status": "ok",
            "db": "connected",
            "db_latency_ms": db_ms,
            "python": sys.version.split()[0],
        }

    @application.get("/health/sse")
    async def health_sse() -> StreamingResponse:
        async def event_stream() -> AsyncGenerator[str, None]:
            for i in range(1, 4):
                yield f"data: tick {i}\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # Mount LAST so /mcp (and /mcp/) are served with zero 307 redirect after all FastAPI routes.
    application.mount("/", mcp_asgi_app)
    return application


app = create_app()