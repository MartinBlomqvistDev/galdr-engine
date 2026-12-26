"""REST API routes for the GALDR engine. A turn goes through ``galdr.api.tables``."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from galdr.api.access import GroupKeys
from galdr.api.tables import Refused, Reply, Table, Tables
from galdr.core.engine import SESSION_NOT_FOUND

router = APIRouter(prefix="/api/v1", tags=["galdr"])

# The longest line a client can send, in characters.
LONGEST_LINE = 2000

# What each refusal is answered with; a question to the players is a conflict.
_STATUS = {"group_name": 422, "server_full": 503, "no_such_line": 404, "no_speech": 404, "speech_failed": 502,
           "missing_key": 422, "keys_need_eu": 422, "group_playing": 403}


def get_tables(request: Request) -> Tables:
    """The server's tables, which it makes as it starts."""
    tables: Tables | None = getattr(request.app.state, "tables", None)
    if tables is None:
        raise HTTPException(500, "Engine not initialised")
    return tables


TheTables = Annotated[Tables, Depends(get_tables)]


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


def get_table(session_id: str, tables: TheTables) -> Table:
    """The table of a session.

    Raises:
        HTTPException: 404 if the id is not a UUID or the server has no such session.
    """
    table = tables.get(session_id) if is_session_id(session_id) else None
    if table is None:
        raise HTTPException(404, "Session not found")
    return table


TheTable = Annotated[Table, Depends(get_table)]


def _answered(reply: Reply) -> Reply:
    """Answer an engine error code as an HTTP error instead of an empty turn.

    Raises:
        HTTPException: 404 for ``session_not_found``, 500 for any other
            code, with the code as the detail.
    """
    if reply.error:
        raise HTTPException(404 if reply.error == SESSION_NOT_FOUND else 500, reply.error)
    return reply


def _refusal(refused: Refused) -> HTTPException:
    return HTTPException(_STATUS.get(refused.code, 409),
                         {"code": refused.code, "text": refused.text})


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class CreateSessionRequest(BaseModel):
    """A new session, or a group's saved one.

    Attributes:
        character_name: The character's name, in a scenario file.
        group: Whose evening it is, in a package: it is saved under this name.
            A group that is playing already is joined at its table.
        answers: What the players answered to the questions the server has
            asked about their save, by the question's code.
        seed: The dice seed, or None to draw one.
        keys: The group's own keys, held in memory until the session is over.
        away: The player characters whose players are not here this evening,
            by name. Whoever opens the table says so; a client that joins one
            has no say in it.
    """

    character_name: str = Field(default="Traveler", max_length=80)
    group: str = Field(default="", max_length=80)
    answers: dict[str, str] = Field(default_factory=dict, max_length=8)
    seed: int | None = None
    keys: GroupKeys | None = None
    away: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list, max_length=8)


class CreateSessionResponse(BaseModel):
    session_id: str
    current_node: str
    seats: list[str]


class PlayerInputRequest(BaseModel):
    """One input: a line, or an action by its id.

    Attributes:
        text: What the player said. A quit phrase ends the session; an empty
            line lets a waiting roll go.
        seat: Which player character's player it was.
        action_id: The chosen action, by its ``id`` in ``available_actions``.
    """

    text: str = Field(default="", max_length=LONGEST_LINE)
    seat: str = Field(default="", max_length=80)
    action_id: str = Field(default="", max_length=400)
    lat: float | None = None
    lon: float | None = None


class CharacterState(BaseModel):
    name: str
    hp: int
    max_hp: int
    inventory: list[str]


class SessionStateResponse(BaseModel):
    """Where a session stands, also for a client that comes to it later.

    Attributes:
        characters: The player characters.
        seats: The ones a client can choose between, by name; none for one alone.
        evening: The evening the group is on, by id; empty in a game without evenings.
        begun: The evening has begun at this table: ``enter`` need not be asked for.
        replies: The replies since the one the client has, or the last one
            alone for a client that has none.
    """

    session_id: str
    current_node: str
    player_turns: int
    characters: list[CharacterState]
    seats: list[str]
    flags: dict[str, Any]
    evening: str
    begun: bool
    replies: list[Reply]

    @classmethod
    def of(cls, table: Table, after: int | None = None) -> SessionStateResponse:
        """The state of a table's session as it is now, for a client that has replies up to a number."""
        state, replies = table.state, list(table.replies)
        return cls(
            session_id=state.session_id,
            current_node=state.current_node_id,
            player_turns=state.player_turns,
            characters=[CharacterState(name=pc.name, hp=pc.hp, max_hp=pc.max_hp,
                                       inventory=[item.name for item in pc.inventory])
                        for pc in state.party.values()],
            seats=table.seats,
            flags=state.narrative_flags.flags,
            evening=state.evening,
            begun=bool(replies),
            replies=replies[-1:] if after is None else [one for one in replies if one.number > after],
        )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "engine": "galdr", "version": "0.1.0"}


@router.post("/sessions", response_model=CreateSessionResponse)
async def create_session(req: CreateSessionRequest, tables: TheTables) -> CreateSessionResponse:
    """Create a session, join the one a group is playing or go on with the one it has saved.

    409 carries a question for the players, with its ``code`` and its ``text``
    in the game's language: send the request again with the answer under that
    code in ``answers``.
    """
    try:
        table = await tables.open(req.character_name, req.group, req.answers, req.seed,
                                  req.keys, req.away)
    except Refused as refused:
        raise _refusal(refused) from refused
    return CreateSessionResponse(
        session_id=table.state.session_id,
        current_node=table.state.current_node_id,
        seats=table.seats,
    )


@router.post("/sessions/{session_id}/enter", response_model=Reply)
async def enter_current_node(table: TheTable) -> Reply:
    """Begin the session, or say where it stands."""
    return _answered(await table.enter())


@router.post("/sessions/{session_id}/input", response_model=Reply)
async def process_input(req: PlayerInputRequest, table: TheTable) -> Reply:
    """Play a player's input and return everything it led to."""
    return _answered(await table.hear(
        req.text, seat=req.seat, action_id=req.action_id, lat=req.lat, lon=req.lon))


@router.get("/sessions/{session_id}/speech/{number}", response_class=Response)
async def speech(number: int, table: TheTable) -> Response:
    """The speech of a line that was said, by its ``number``, as a WAV file."""
    try:
        return Response(await table.speech(number), media_type="audio/wav")
    except Refused as refused:
        raise _refusal(refused) from refused


@router.get("/sessions/{session_id}/state", response_model=SessionStateResponse)
async def get_session_state(table: TheTable, after: int | None = None) -> SessionStateResponse:
    """Where the session stands, with the replies after the one numbered ``after``."""
    return SessionStateResponse.of(table, after)


@router.get("/scenario")
async def get_scenario_info(tables: TheTables) -> dict[str, Any]:
    """What a client needs to know of the game before a session begins.

    Anyone may ask, and players read the answer, so nothing of the story is
    in it: a scenario file's description is its author's notes.
    """
    package = tables.game.package.compiled if tables.game.package is not None else None
    return {
        "id": tables.game.scenario.id,
        "title": tables.game.scenario.title,
        "can_be_away": [package.party.pcs[actor].name for actor in package.can_be_away]
                       if package is not None else [],
        "language": tables.lang.pack.locale,
        "saves_groups": tables.game.package is not None,
        "speaks": tables.speaks,
        "listens": tables.listens,
        "needs_keys": tables.keys_needed,
        "texts": tables.lang.under("client"),
    }
