"""The turn journal: one JSON line per turn, and a replay that checks it.

Every turn the engine runs is written as a ``TurnRecord``: the seed, the
seat, the input, the matched action and how it was found, every die face,
the tier, the effects, the nodes from and to, the guard events and the
spoken segments. Player lines are kept in full (decision 20), so journals
belong outside the repository and must be masked before anything from them
is published.

``replay_journal`` plays a journal again on a fresh session with the same
seed and stops at the first turn whose dice, effects or nodes differ.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from galdr.core.state import GameState
from galdr.core.turn import GuardEvent, InputEvent, InputKind, TurnResult, TurnTiming, TurnUsage
from galdr.runtime.metering import BudgetSwitch


class JournalDraw(BaseModel):
    """One die the turn rolled.

    Attributes:
        sides: The die, 20 for a skill check.
        face: The face it showed.
        ability: The ability the check used.
        dc: The difficulty.
        modifier: The ability modifier added.
        total: Face plus modifier.
    """
    sides: int = 20
    face: int
    ability: str
    dc: int
    modifier: int
    total: int


class JournalSegment(BaseModel):
    """One spoken segment, as source, kind, node and words."""
    source: str
    kind: str
    node_id: str
    text: str


class TurnRecord(BaseModel):
    """One line of the journal.

    Attributes:
        at: When the turn ended.
        session_id: The session.
        seed: The session's dice seed.
        player_turns: The session's player turn count after the turn.
        kind: ``say``, ``choose`` or ``signal``.
        signal: The signal, for a signal input.
        seat: Who spoke; empty for the single player.
        text: The player's line, in full.
        action_id: The action id a ``choose`` input named.
        matched: The action the turn resolved to, or empty.
        method: How it was found: ``choose``, ``exact``, ``intent``, ``offline``
            or ``none``.
        confidence: The intent model's confidence, when it decided and gave one.
        declined: The action the intent model named below the confidence
            floor, which the turn did not take; empty otherwise.
        draws: Every die the turn rolled.
        tier: The skill check's tier, if any.
        effects: The state changes in order.
        from_node: The node the turn started in.
        to_node: The node the turn ended in.
        path: The nodes entered during the turn.
        blocked: Nodes whose entry conditions refused the player.
        guard_events: Generated sentences the output guard replaced, and an
            intent answer that missed (``intent_miss``).
        segments: What was said.
        checkpoint: Whether a checkpoint node was entered.
        ended: Whether the session stands on an end node.
        usage: Model calls, tokens and speech characters of the turn.
        timing: When the parts of the turn were done.
        profile: The runtime profile the turn ran on, as the runner named
            it; ``galdr cost`` prices the turn with it. Empty without metering.
        budget_switch: The budget guard's switch to the fallback profile,
            on the turn after which it happened.
    """
    at: datetime = Field(default_factory=datetime.now)
    session_id: str
    seed: int | None
    player_turns: int
    kind: str
    signal: str = ""
    seat: str = ""
    text: str = ""
    action_id: str = ""
    matched: str = ""
    method: str = ""
    confidence: float | None = None
    declined: str = ""
    draws: list[JournalDraw] = Field(default_factory=list)
    tier: str | None = None
    effects: list[str] = Field(default_factory=list)
    from_node: str
    to_node: str
    path: list[str] = Field(default_factory=list)
    blocked: list[str] = Field(default_factory=list)
    guard_events: list[GuardEvent] = Field(default_factory=list)
    segments: list[JournalSegment] = Field(default_factory=list)
    checkpoint: bool = False
    ended: bool = False
    usage: TurnUsage = Field(default_factory=TurnUsage)
    timing: TurnTiming | None = None
    profile: str = ""
    budget_switch: BudgetSwitch | None = None


def record_turn(result: TurnResult, state: GameState, from_node: str) -> TurnRecord:
    """Build the journal record of a finished turn.

    Args:
        result: The turn's result.
        state: The session state after the turn.
        from_node: The node the turn started in.

    Returns:
        The record.
    """
    event = result.event
    resolution = result.resolution
    draws: list[JournalDraw] = []
    tier = None
    if resolution is not None and resolution.dice is not None:
        dice = resolution.dice
        draws = [
            JournalDraw(
                face=face, ability=dice.ability.value, dc=dice.dc,
                modifier=dice.ability_modifier, total=dice.total,
            )
            for face in dice.roll.rolls
        ]
        tier = dice.narrative_quality
    return TurnRecord(
        session_id=result.session_id,
        seed=state.rng_seed,
        player_turns=state.player_turns,
        kind=event.kind.value,
        signal=event.signal.value if event.signal else "",
        seat=event.seat,
        text=event.text,
        action_id=event.action_id,
        matched=resolution.action.id if resolution and resolution.action else "",
        method=resolution.method if resolution else "",
        confidence=resolution.confidence if resolution else None,
        declined=resolution.declined if resolution else "",
        draws=draws,
        tier=tier,
        effects=list(result.effects),
        from_node=from_node,
        to_node=result.node_id,
        path=list(result.path),
        blocked=list(result.blocked),
        guard_events=list(result.guard_events),
        segments=[
            JournalSegment(source=s.source.value, kind=s.kind.value, node_id=s.node_id, text=s.text)
            for s in result.segments
        ],
        checkpoint=result.checkpoint,
        ended=result.ended,
        usage=result.usage,
        timing=result.timing,
    )


class TurnJournal:
    """Appends one JSON line per turn to a file.

    Args:
        path: The JSONL file; it and its folder are created when missing.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    async def append(self, record: TurnRecord) -> None:
        """Write one record as a line, off the event loop."""
        await asyncio.to_thread(self._append_sync, record.model_dump_json() + "\n")

    def _append_sync(self, line: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)


def read_journal(path: Path) -> list[TurnRecord]:
    """Read every record of a journal file.

    Args:
        path: The JSONL file.

    Returns:
        The records in order.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    return [TurnRecord.model_validate_json(line) for line in lines if line.strip()]


class ReplayMismatch(Exception):
    """A replayed turn came out differently from its journal record."""


def _replay_event(record: TurnRecord) -> InputEvent:
    """The input to send again for a record, with the record's seat.

    A resolved action is chosen by id and a line that matched nothing is said
    again without matching, so the replay depends on no intent model: a
    journal recorded with one replays on an engine that has none.
    """
    if record.kind == InputKind.SIGNAL.value:
        return InputEvent.start()
    if record.matched:
        return InputEvent(
            kind=InputKind.CHOOSE, action_id=record.matched,
            text=record.text or record.matched, seat=record.seat,
        )
    if record.kind == InputKind.CHOOSE.value:
        # An id that named no available action resolves to nothing again.
        return InputEvent(
            kind=InputKind.CHOOSE, action_id=record.action_id, text=record.text, seat=record.seat,
        )
    return InputEvent(kind=InputKind.SAY, text=record.text, seat=record.seat, match_input=False)


async def replay_journal(engine, records: list[TurnRecord]) -> GameState:
    """Play a journal again and check each turn against its record.

    Args:
        engine: A ``GaldrEngine`` for the same scenario, without a journal of
            its own.
        records: The records of one session, in order.

    Returns:
        The replayed session's final state.

    Raises:
        ReplayMismatch: At the first turn whose die faces, effects, nodes or
            matched action differ from the record.
        ValueError: If the records are empty or belong to several sessions.
    """
    if not records:
        raise ValueError("an empty journal has nothing to replay")
    if len({r.session_id for r in records}) != 1:
        raise ValueError("a journal replay takes the records of one session")
    state = engine.create_session(rng_seed=records[0].seed)
    for number, record in enumerate(records):
        from_node = state.current_node_id
        result = await engine.process_turn(state.session_id, _replay_event(record))
        again = record_turn(result, state, from_node)
        for field in ("matched", "draws", "effects", "from_node", "to_node", "path", "blocked"):
            if getattr(again, field) != getattr(record, field):
                raise ReplayMismatch(
                    f"turn {number} ({record.kind} {record.text!r}): {field} was "
                    f"{getattr(record, field)!r}, replay gave {getattr(again, field)!r}"
                )
    return state
