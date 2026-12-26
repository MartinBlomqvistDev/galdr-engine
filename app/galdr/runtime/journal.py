"""The turn journal: one JSON line per turn, and a replay that checks it.

Every turn the engine runs is written as a ``TurnRecord``: the seed, the
seat, the input, the matched action and how it was found, every die face,
the tier, the effects, the nodes from and to, the guard events and the
spoken segments. A question the engine asked before an action ran has a
record of its own, and so has the answer, a no among them, and so has a
choice in an encounter that was not possible when it was made. When a roll waits for
its player, the read-back and everything said until the die is drawn have records
too, each line with what it meant, so a replay needs no clock. Player lines are
kept in full (decision 20), so journals belong outside the repository and
must be masked before anything from them is published.

``mask_journal`` empties the players' words for publishing: each line a
player said and each answer, unless it is exactly one of the language
package's phrases (a meta phrase, a yes or a no word), the written lines
that inserted a player's words and the guard events that quote such a line.

``replay_journal`` plays a journal again on a fresh session with the same
seed and stops at the first turn whose dice, effects, nodes or encounter differ. What
the engine read out of a line, an action, a walk, whom it talked to or a no,
is replayed from the record and not read again. A masked line is therefore
replayed without its words: an effect that keeps the line is compared on the
flag it writes and the speaker, which its reported change names, and the
replay notes that the words were skipped.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from galdr.core.state import GameState
from galdr.core.turn import (
    GuardEvent,
    InputEvent,
    InputKind,
    Meant,
    NamedRoll,
    RollWindow,
    Signal,
    TurnResult,
    TurnTiming,
    TurnUsage,
)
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
        source: ``declared`` for a die a player rolled and read out, ``rng``
            for one the engine rolled.
    """
    sides: int = 20
    face: int
    ability: str
    dc: int
    modifier: int
    total: int
    source: Literal["rng", "declared"] = "rng"


class JournalEncounter(BaseModel):
    """Where an encounter stood after the turn.

    Attributes:
        id: The encounter.
        round: The round.
        order: The combatants in the order they act.
        seat: The player character it waited for.
    """
    id: str
    round: int
    order: list[str]
    seat: str


class JournalSegment(BaseModel):
    """One spoken segment, as source, kind, node and words.

    ``player_text`` marks a written line that inserted a player's words.
    """
    source: str
    kind: str
    node_id: str
    text: str
    player_text: bool = False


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
        away: The player characters whose players were away.
        text: The player's line, in full; for an answer that ran a waiting
            action, the line that asked for the action.
        answer: The line that answered the engine's question and ran the
            action: a yes, or whom the line was for.
        confirmed: The answer was the yes to a read-back.
        action_id: The action id a ``choose`` input named.
        matched: The action the turn resolved to, or empty.
        method: How it was found: ``choose``, ``exact``, ``grammar``, ``intent``,
            ``offline``, ``any``, ``move`` for a walk, ``no`` for a no to the engine's
            question, ``talk`` for a line to the others at the table,
            ``patience`` for a turn that went on without its player, or ``none``.
        addressee: The cast member the line talked to, by id.
        asked: What the engine said in place of running the action, its
            question or why the action is not possible now; the action did
            not run in this turn.
        stopped: The action a no stopped.
        walk_to: The node the line walked the group to.
        window: The roll that waited after the turn.
        waited: The roll that waited as the line was said, which ``meant`` is about.
        meant: What a line said while a roll waited was read as, such as
            ``stop``; None for every other input.
        face: What the player's own die showed, when the line said it.
        confidence: The intent model's confidence, when it decided and gave one.
        declined: The action the intent model named below the confidence
            floor, which the turn did not take; empty otherwise.
        draws: Every die the turn rolled.
        tier: The skill check's tier, if any.
        rolls: The dice rolled for anything but a check, such as the turn
            order's; None in a journal from before they were written.
        encounter: The encounter being played after the turn, or None.
        left: The encounters that ended in the turn, each with its exit.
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
        masked: The player's line or answer was emptied for publishing.
    """
    at: datetime = Field(default_factory=datetime.now)
    session_id: str
    seed: int | None
    player_turns: int
    kind: str
    signal: str = ""
    seat: str = ""
    away: list[str] = Field(default_factory=list)
    text: str = ""
    answer: str = ""
    confirmed: bool = False
    action_id: str = ""
    matched: str = ""
    method: str = ""
    addressee: str = ""
    asked: str = ""
    stopped: str = ""
    walk_to: str = ""
    window: RollWindow | None = None
    waited: RollWindow | None = None
    meant: Meant | None = None
    face: int = 0
    confidence: float | None = None
    declined: str = ""
    draws: list[JournalDraw] = Field(default_factory=list)
    tier: str | None = None
    rolls: list[NamedRoll] | None = None
    encounter: JournalEncounter | None = None
    left: list[tuple[str, str]] = Field(default_factory=list)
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
    masked: bool = False


def record_turn(result: TurnResult, state: GameState, from_node: str) -> TurnRecord:
    """Build the journal record of a finished turn.

    Args:
        result: The turn's result.
        state: The session state after the turn.
        from_node: The node the turn started in.

    Returns:
        The record.
    """
    event, heard = result.event, result.heard
    if heard is not None:  # the record is of what was said while the roll waited
        event = InputEvent.say(heard.text).model_copy(update={"seat": heard.seat}) \
            if heard.text else InputEvent.close_window().model_copy(update={"seat": heard.seat})
    resolution = result.resolution
    fight = state.mode
    draws: list[JournalDraw] = []
    tier = None
    if resolution is not None and resolution.dice is not None:
        dice = resolution.dice
        draws = [
            JournalDraw(
                face=face, ability=dice.ability or "", dc=dice.dc or 0,
                modifier=dice.modifier, total=dice.total,
                source="declared" if dice.declared else "rng",
            )
            for face in dice.faces
        ]
        tier = dice.tier
    return TurnRecord(
        session_id=result.session_id,
        seed=state.rng_seed,
        player_turns=state.player_turns,
        kind=event.kind.value,
        signal=event.signal.value if event.signal else "",
        seat=event.seat,
        away=list(state.away),
        text=event.text,
        answer=event.answer,
        confirmed=event.confirmed,
        action_id=event.action_id,
        matched=resolution.action.id if resolution and resolution.action else "",
        method=resolution.method if resolution else "",
        addressee=resolution.addressee_id if resolution else "",
        asked=resolution.asked if resolution else "",
        stopped=resolution.stopped if resolution else "",
        walk_to=resolution.walk_to if resolution else "",
        window=result.window,
        waited=heard.roll if heard is not None else None,
        meant=heard.meant if heard is not None else None,
        face=heard.face if heard is not None else 0,
        confidence=resolution.confidence if resolution else None,
        declined=resolution.declined if resolution else "",
        draws=draws,
        tier=tier,
        rolls=list(result.rolls),
        encounter=JournalEncounter(id=fight.id, round=fight.round, order=list(fight.order),
                                   seat=fight.seat) if fight is not None else None,
        left=list(result.left),
        effects=list(result.effects),
        from_node=from_node,
        to_node=result.node_id,
        path=list(result.path),
        blocked=list(result.blocked),
        guard_events=list(result.guard_events),
        segments=[
            JournalSegment(
                source=s.source.value, kind=s.kind.value, node_id=s.node_id, text=s.text,
                player_text=s.player_text,
            )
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
    # Not splitlines: a record's words may hold a line separator of their own.
    lines = path.read_text(encoding="utf-8").split("\n")
    return [TurnRecord.model_validate_json(line) for line in lines if line.strip()]


def mask_journal(records: list[TurnRecord], phrases: Collection[str]) -> list[TurnRecord]:
    """The records with the players' words emptied, for publishing (decision 20).

    Args:
        records: The records.
        phrases: Lines left as they are when a player said exactly one of
            them, punctuation and case aside: the language package's meta
            phrases and yes and no words.

    Returns:
        New records. A masked line is empty and its record ``masked``; the
        written lines that inserted a player's words and the guard events
        that quote them are emptied too.
    """
    from galdr.pkg.lang import normalize_phrase

    kept = {normalize_phrase(phrase) for phrase in phrases}
    masked: list[TurnRecord] = []
    for record in records:
        hidden = {name: "" for name in ("text", "answer")
                  if getattr(record, name) and normalize_phrase(getattr(record, name)) not in kept}
        if not hidden:
            masked.append(record)
            continue
        masked.append(record.model_copy(update={
            **hidden,
            "masked": True,
            "segments": [
                s.model_copy(update={"text": ""}) if s.player_text else s
                for s in record.segments
            ],
            "guard_events": [
                e.model_copy(update={"sentence": ""}) if e.player_text else e
                for e in record.guard_events
            ],
        }))
    return masked


class ReplayMismatch(Exception):
    """A replayed turn came out differently from its journal record."""


def replay_event(record: TurnRecord) -> InputEvent:
    """The input to send again for a record, with the record's seat.

    A resolved action is chosen by id, and a line that matched nothing is
    said again without matching, with the walk, the no or the talk it was read as, so
    the replay depends on no intent model: a journal recorded with one
    replays on an engine that has none. What was said while a roll waited
    means again what it meant.
    """
    if record.meant is not None:
        return InputEvent.say(record.text).model_copy(
            update={"seat": record.seat, "meant": record.meant, "face": record.face})
    if record.kind == InputKind.SIGNAL.value:
        return InputEvent.start()
    if record.matched:
        return InputEvent(
            kind=InputKind.CHOOSE, action_id=record.matched,
            text=record.text, seat=record.seat,
            addressee=record.addressee, confirmed=record.confirmed, answer=record.answer,
        )
    if record.kind == InputKind.CHOOSE.value:
        # An id that named no available action resolves to nothing again.
        return InputEvent(
            kind=InputKind.CHOOSE, action_id=record.action_id, text=record.text,
            seat=record.seat, addressee=record.addressee,
        )
    return InputEvent(
        kind=InputKind.SAY, text=record.text, seat=record.seat, match_input=False,
        addressee=record.addressee, walk_to=record.walk_to, refused=record.method == "no",
        talk=record.method == "talk", asked=record.asked, answer=record.answer,
    )


def compare_turns(number: int, record: TurnRecord, again: TurnRecord) -> None:
    """Check a replayed turn against its record.

    Args:
        number: The turn's place in the journal, from 0.
        record: The turn as it was played.
        again: The turn as it was replayed.

    Raises:
        ReplayMismatch: The die faces, effects, nodes, encounter, matched
            action, stopped action or the roll that waits differ.
    """
    for field in ("matched", "draws", "rolls", "effects", "from_node", "to_node", "path",
                  "blocked", "encounter", "left", "stopped", "window"):
        if field == "rolls" and record.rolls is None:
            continue
        if getattr(again, field) != getattr(record, field):
            raise ReplayMismatch(
                f"turn {number} ({record.kind} {record.text!r}): {field} was "
                f"{getattr(record, field)!r}, replay gave {getattr(again, field)!r}"
            )


async def replay_journal(
    engine, records: list[TurnRecord], notes: list[str] | None = None
) -> GameState:
    """Play a journal again and check each turn against its record.

    Args:
        engine: A ``GaldrEngine`` for the same scenario, without a journal of
            its own.
        records: The records of one session, in order.
        notes: Receives a line for each masked turn: what was compared and
            that the words were skipped.

    Returns:
        The replayed session's final state.

    Raises:
        ReplayMismatch: At the first turn whose die faces, effects, nodes,
            encounter, matched action or stopped action differ from the record.
        ValueError: If the records are empty or belong to several sessions.
    """
    if not records:
        raise ValueError("an empty journal has nothing to replay")
    if len({r.session_id for r in records}) != 1:
        raise ValueError("a journal replay takes the records of one session")
    state = engine.create_session(rng_seed=records[0].seed)
    for number, record in enumerate(records):
        if record.signal == Signal.START.value:  # a new evening, if one waits
            engine.begin_next_evening(state)
        from_node = state.current_node_id
        if record.meant is None and engine.waits_for_roll(state.session_id):
            engine.resume(state)  # as it was when somebody took up a saved session here
        state.away = list(record.away)
        result = await engine.process_turn(state.session_id, replay_event(record))
        compare_turns(number, record, record_turn(result, state, from_node))
        if record.masked and notes is not None:
            kept = result.resolution.kept if result.resolution is not None else []
            if kept:
                notes.append(
                    f"turn {number}: the player's line is masked; the kept line "
                    f"({', '.join(kept)}) was compared on its flag and speaker and its words "
                    "were skipped"
                )
            else:
                notes.append(f"turn {number}: the player's line is masked; its words were skipped")
    return state
