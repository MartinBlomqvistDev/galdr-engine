"""REST API routes for the GALDR engine."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from galdr.core.engine import SESSION_NOT_FOUND, EngineResponse, GaldrEngine
from galdr.rules.checks import CheckResult

router = APIRouter(prefix="/api/v1", tags=["galdr"])

# Set by main.py at startup
_engine: GaldrEngine | None = None


def set_engine(engine: GaldrEngine) -> None:
    global _engine
    _engine = engine


def get_engine() -> GaldrEngine:
    if _engine is None:
        raise HTTPException(500, "Engine not initialised")
    return _engine


def is_session_id(session_id: str) -> bool:
    """Tell whether a string has the form of a session id the engine issues.

    Sessions are keyed by a UUID in its canonical lower-case, hyphenated form,
    so anything else, a path fragment included, can never name a session.

    Args:
        session_id: The id taken from the request path.

    Returns:
        True if the string is a canonical UUID.
    """
    try:
        return str(uuid.UUID(session_id)) == session_id
    except ValueError:
        return False


def require_session(engine: GaldrEngine, session_id: str) -> None:
    """Answer 404 for a malformed session id or one the engine does not know.

    Args:
        engine: The running engine.
        session_id: The id taken from the request path.

    Raises:
        HTTPException: 404 if the id is not a UUID or the session does not exist.
    """
    if not is_session_id(session_id) or engine.get_session(session_id) is None:
        raise HTTPException(404, "Session not found")


def raise_engine_error(response: EngineResponse) -> None:
    """Answer an engine error code as an HTTP error instead of an empty turn.

    Args:
        response: The engine's answer to the request.

    Raises:
        HTTPException: 404 for ``session_not_found``, 500 for any other
            code, with the code as the detail.
    """
    if response.error:
        status = 404 if response.error == SESSION_NOT_FOUND else 500
        raise HTTPException(status, response.error)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class CreateSessionRequest(BaseModel):
    character_name: str = "Traveler"


class CreateSessionResponse(BaseModel):
    session_id: str
    character_name: str
    current_node: str


class PlayerInputRequest(BaseModel):
    text: str
    lat: float | None = None
    lon: float | None = None


class EngineResponseModel(BaseModel):
    text: str
    node_id: str
    available_actions: list[dict[str, str]]
    dice_result: dict | None = None
    state_changes: list[str]
    checkpoint: bool = False
    ended: bool = False
    latency_ms: int
    has_audio: bool = False


class SessionStateResponse(BaseModel):
    session_id: str
    character_name: str
    hp: int
    max_hp: int
    current_node: str
    player_turns: int
    inventory: list[str]
    flags: dict


def _dice(result: CheckResult | None) -> dict | None:
    """A scene's check as a client gets it; only an encounter's attack roll can be critical."""
    return result.model_dump(exclude={"crit"}) if result is not None else None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/health")
async def health():
    return {"status": "ok", "engine": "galdr", "version": "0.1.0"}


@router.post("/sessions", response_model=CreateSessionResponse)
async def create_session(req: CreateSessionRequest):
    """Create a new game session."""
    engine = get_engine()
    state = engine.create_session(req.character_name)
    return CreateSessionResponse(
        session_id=state.session_id,
        character_name=state.pc().name,
        current_node=state.current_node_id,
    )


@router.post("/sessions/{session_id}/enter", response_model=EngineResponseModel)
async def enter_current_node(session_id: str):
    """Trigger the current node's opening text."""
    engine = get_engine()
    require_session(engine, session_id)
    response = await engine.enter_node(session_id)
    raise_engine_error(response)
    return EngineResponseModel(
        text=response.text,
        node_id=response.node_id,
        available_actions=response.available_actions,
        dice_result=_dice(response.dice_result),
        state_changes=response.state_changes,
        checkpoint=response.checkpoint,
        ended=response.ended,
        latency_ms=response.latency_ms,
        has_audio=len(response.audio) > 0,
    )


@router.post("/sessions/{session_id}/input", response_model=EngineResponseModel)
async def process_input(session_id: str, req: PlayerInputRequest):
    """Submit player text input and receive the engine response."""
    engine = get_engine()
    require_session(engine, session_id)
    response = await engine.process_input(session_id, req.text, req.lat, req.lon)
    raise_engine_error(response)
    return EngineResponseModel(
        text=response.text,
        node_id=response.node_id,
        available_actions=response.available_actions,
        dice_result=_dice(response.dice_result),
        state_changes=response.state_changes,
        checkpoint=response.checkpoint,
        ended=response.ended,
        latency_ms=response.latency_ms,
        has_audio=len(response.audio) > 0,
    )


@router.get("/sessions/{session_id}/state", response_model=SessionStateResponse)
async def get_session_state(session_id: str):
    """Return a snapshot of the current session state."""
    engine = get_engine()
    require_session(engine, session_id)
    state = engine.get_session(session_id)
    return SessionStateResponse(
        session_id=state.session_id,
        character_name=state.pc().name,
        hp=state.pc().hp,
        max_hp=state.pc().max_hp,
        current_node=state.current_node_id,
        player_turns=state.player_turns,
        inventory=[i.name for i in state.pc().inventory],
        flags=state.narrative_flags.flags,
    )


@router.get("/scenario")
async def get_scenario_info():
    """Return basic metadata about the loaded scenario."""
    engine = get_engine()
    s = engine.scenario
    return {
        "id": s.id,
        "title": s.title,
        "description": s.description,
        "node_count": len(s.nodes),
        "start_node": s.start_node,
    }
