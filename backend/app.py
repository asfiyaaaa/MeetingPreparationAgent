"""Backend API — orchestrates briefings by driving the MCP server over SSE.

Runs as its own process on BACKEND_PORT (default 8000). It holds no Microsoft
Graph credentials; every M365 operation goes through the MCP server.

    python backend/app.py       (or: python -m backend.app)
"""
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

# Running a file directly puts that file's own folder on sys.path, not the
# project root, so `import backend...` below would fail with
# ModuleNotFoundError. Add the root ourselves. Harmless under -m, where the
# root is already present.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.agent.orchestrator import MeetingPrepOrchestrator
from backend.agent.prompts import EXECUTION_PLAN_TEMPLATE
from backend.config import (
    BACKEND_BIND_HOST,
    BACKEND_PORT,
    CORS_ORIGINS,
    MCP_SSE_URL,
)
from backend.mcp_client import mcp_client
from backend.scheduler import ReminderScheduler
from common.logging_config import setup_logging

logger = setup_logging("backend")


scheduler = ReminderScheduler(mcp_client)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        await mcp_client.connect()
    except Exception:
        # Don't block boot on a cold MCP server — reconnect lazily per request.
        logger.exception("MCP server unreachable at %s; will retry on demand", MCP_SSE_URL)

    # Started even if the MCP server is cold: the scheduler's own client
    # reconnects, so a late-starting MCP server does not disable reminders.
    scheduler.start()

    yield

    await scheduler.stop()
    await mcp_client.close()


app = FastAPI(title="Meeting Preparation Agent API", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    """Reports whether the MCP handshake succeeded and which tools were discovered."""
    try:
        await mcp_client.ping()
        return {
            "status": "ok",
            "mcp_server": MCP_SSE_URL,
            "mcp_connected": True,
            "reminders": scheduler.status(),
            "tools": mcp_client.tool_names(),
        }
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={
                "status": "degraded",
                "reminders": scheduler.status(),
                "mcp_server": MCP_SSE_URL,
                "mcp_connected": False,
                "detail": str(exc),
            },
        )


@app.post("/api/briefing")
async def create_briefing() -> Any:
    started = time.time()
    # Local date, not UTC: "today" means the mailbox's day. In IST a 2am meeting
    # falls on the previous UTC date and would be missed entirely.
    today = datetime.now().strftime("%Y-%m-%d")
    target_window = f"{today}T00:00:00 to {today}T23:59:59"

    try:
        orchestrator = await MeetingPrepOrchestrator.create(mcp_client)

        logger.info("Compiling briefing for %s ...", target_window)
        briefing = await orchestrator.generate_briefing(
            EXECUTION_PLAN_TEMPLATE.format(target_window=target_window)
        )
        logger.info("Briefing compiled in %.2fs", time.time() - started)
    except Exception as exc:
        logger.exception("Failed to compile briefing")
        return JSONResponse(
            status_code=500,
            content={"error": f"Failed to compile the briefing: {_root_cause(exc)}"},
        )

    # Deliberately does not send email. The scheduler owns delivery, so viewing
    # a briefing — however many times — never mails anyone.
    return {"briefing": briefing, "target_window": target_window}


def _root_cause(exc: BaseException) -> str:
    """Unwrap nested wrappers so the dashboard shows the actual failure.

    Semantic Kernel buries the real error (an HTTP 404, a bad key) three or four
    layers deep; reporting only the outermost class name hides everything useful.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    deepest = exc

    while current is not None and id(current) not in seen:
        seen.add(id(current))
        deepest = current
        current = current.__cause__ or current.__context__

    return f"{type(deepest).__name__}: {deepest}"


if __name__ == "__main__":
    import uvicorn

    logger.info("Backend API binding %s:%s", BACKEND_BIND_HOST, BACKEND_PORT)
    logger.info("MCP server (SSE): %s", MCP_SSE_URL)
    # log_config=None stops uvicorn calling dictConfig, which would attach its
    # own handlers to uvicorn.* and set propagate=False — request logs would
    # then print to the console but never reach the log file. Left untouched,
    # those loggers propagate to the root handlers configured above.
    uvicorn.run(
        app,
        host=BACKEND_BIND_HOST,
        port=BACKEND_PORT,
        log_config=None,
    )
