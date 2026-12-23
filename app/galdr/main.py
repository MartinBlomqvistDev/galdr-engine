"""GALDR Engine: FastAPI application entry point.

Run from ``app/`` with ``SCENARIO_PATH`` and ``RUNTIME_PROFILE`` set in
``app/.env`` or the environment:
    uvicorn galdr.main:app --reload

Or, with HOST, PORT and DEBUG from the settings:
    python -m galdr.main
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from galdr.api.access import PAGE, Access
from galdr.api.middleware import TelemetryMiddleware
from galdr.api.routes import is_session_id, router
from galdr.api.tables import Tables
from galdr.api.websocket import admitted, handle_websocket
from galdr.config import load_settings
from galdr.pkg.game import Game, load_game
from galdr.runtime.profiles import RuntimeProfile, load_profile

# The server is an entry point: it reads app/.env once, here, and passes on
# what each part needs. A key that no setting reads stops the start.
settings = load_settings()

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# The page runs its own files alone and talks to this server alone. A browser asks for it
# anew each time, so that nobody plays on the client of an older server.
PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; "
                               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


def load_served_game() -> Game:
    """Load the game named by the ``SCENARIO_PATH`` setting.

    A relative path is resolved against the working directory the server was
    started from.

    Raises:
        RuntimeError: If ``SCENARIO_PATH`` is not set.
        PackageError: If the package has issues.
    """
    if settings.scenario_path is None:
        raise RuntimeError(
            "SCENARIO_PATH is not set. Point it at a game package's folder or a scenario JSON "
            "in app/.env or the environment, e.g. SCENARIO_PATH=../packages/games/<game>"
        )
    path = settings.scenario_path.expanduser().resolve()
    logger.info("Loading game: %s", path)
    return load_game(path)


def load_runtime_profile() -> RuntimeProfile:
    """Load the runtime profile named by the ``RUNTIME_PROFILE`` setting.

    Returns:
        The loaded profile.

    Raises:
        RuntimeError: If ``RUNTIME_PROFILE`` is not set.
        PackageError: If the profile cannot be loaded.
    """
    if settings.runtime_profile is None:
        raise RuntimeError(
            "RUNTIME_PROFILE is not set. Name a profile in config/runtime or give the path "
            "to one in app/.env or the environment, e.g. RUNTIME_PROFILE=mock"
        )
    return load_profile(settings.runtime_profile)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    logger.info("=== GALDR Engine starting ===")
    game = load_served_game()
    app.state.tables = Tables(
        game, load_runtime_profile(), profile_name=settings.runtime_profile or "",
        settings=settings, most=settings.max_concurrent_sessions,
        idle_minutes=settings.session_idle_minutes,
    )
    logger.info("Game loaded: %s (%d scenes)", game.scenario.title, len(game.scenario.nodes))
    logger.info("Runtime profile: %s", settings.runtime_profile)
    logger.info("Served to: %s", "whoever has the access token" if settings.access_token
                else "this computer alone, without ACCESS_TOKEN")
    logger.info("API: http://%s:%s, docs at /docs", settings.host, settings.port)
    sweeping = asyncio.create_task(app.state.tables.keep_swept())

    yield

    sweeping.cancel()
    logger.info("=== GALDR Engine shutting down ===")


app = FastAPI(
    title="GALDR Engine",
    description="Voice-based narrative engine for interactive storytelling",
    version="0.1.0",
    lifespan=lifespan,
)

# The last one added is the first a request meets: a refusal has its CORS headers too.
app.add_middleware(Access, token=settings.access_token, origins=settings.cors_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TelemetryMiddleware)

app.include_router(router)


@app.exception_handler(RequestValidationError)
async def refuse_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """Say what is wrong with a request without repeating it: it may hold a group's keys."""
    return JSONResponse({"detail": [
        {"loc": one["loc"][:-1] if one["type"] == "extra_forbidden" else one["loc"],
         "msg": one["msg"], "type": one["type"]} for one in error.errors()
    ]}, 422)


# The browser client's files are named one by one: a path from a request never reaches the disk.
static_dir = Path(__file__).parent.parent / "static"


async def serve_page(request: Request) -> FileResponse:
    """The browser client's page, or one of the files it loads."""
    name, kind = PAGE[request.scope["path"]]
    return FileResponse(static_dir / name, media_type=kind, headers=PAGE_HEADERS)


for path in PAGE:
    app.add_api_route(path, serve_page, methods=["GET", "HEAD"], include_in_schema=False)


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str) -> None:
    """Take one client's messages to a session over a WebSocket.

    A client the server does not know is refused with close code 1008, and
    so is a session it does not have.

    Args:
        websocket: The incoming connection.
        session_id: The id taken from the path.
    """
    if not await admitted(websocket):
        return
    table = websocket.app.state.tables.get(session_id) if is_session_id(session_id) else None
    if table is None:
        await websocket.close(code=1008, reason="Session not found")
        return
    await handle_websocket(websocket, table)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "galdr.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
