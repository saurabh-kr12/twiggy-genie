import asyncio
import sys
import time
from collections.abc import AsyncGenerator

from fastapi import Depends, FastAPI
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.routers.auth import router as auth_router
from app.routers.commerce import router as commerce_router

app = FastAPI(title="Twiggy Genie API", version="0.3.0")
app.include_router(auth_router)
app.include_router(commerce_router)


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "twiggy-genie", "status": "ok"}


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    """Verify Postgres connectivity and measure wake/query latency."""
    start = time.perf_counter()
    db.execute(text("SELECT 1"))
    db_ms = round((time.perf_counter() - start) * 1000, 1)
    return {
        "status": "ok",
        "db": "connected",
        "db_latency_ms": db_ms,
        "python": sys.version.split()[0],
    }


@app.get("/health/sse")
async def health_sse() -> StreamingResponse:
    """Smoke-test Server-Sent Events streaming on Vercel before building Genie."""
    async def event_stream() -> AsyncGenerator[str, None]:
        for i in range(1, 4):
            yield f"data: tick {i}\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )