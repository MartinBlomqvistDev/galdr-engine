"""An evening of turns, for a client that plays a whole game.

The text runner, the voice loop and the server differ in how a line reaches the
engine and how what comes back is told. The order of the turns is the same and is
kept here: the start signal, one turn per line, what was said while a roll
waited played once the roll is made, and the end. So is the save an evening
goes on from, a group's in a package or a scenario file's own.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Protocol

from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.saves import CheckpointError
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, PlaysSounds, Segment, SegmentSink, TurnResult
from galdr.pkg.lang import Lang
from galdr.runtime.metering import TurnClock

logger = logging.getLogger(__name__)


class Save(Protocol):
    """Where an evening is saved.

    Attributes:
        asks_again: An answer about the save that is neither yes nor no is asked for again.
    """

    asks_again: bool

    def load(self) -> GameState | None:
        """The session to go on with, taken in by the engine, or None when there is none.

        One whose evening is over stands at the start of the next one, not yet begun
        (``GameState.started``).

        Raises:
            CheckpointError: There is a save, but it cannot be gone on from.
        """
        ...

    def begin(self, rng_seed: int | None) -> GameState:
        """A new session."""
        ...

    def start_over(self) -> None:
        """Make room for a new session where there is a save already."""
        ...

    def write(self, state: GameState) -> None:
        """Save the session."""
        ...


class ScenarioSave:
    """The one save of a format 1 scenario file, which holds its characters too."""

    asks_again = False

    def __init__(self, engine: GaldrEngine) -> None:
        self.engine = engine

    def load(self) -> GameState | None:
        scenario = self.engine.scenario
        state = saves.load_checkpoint(scenario.id, node_ids=scenario.nodes)
        return self.engine.resume(state) if state is not None else None

    def begin(self, rng_seed: int | None) -> GameState:
        return self.engine.create_session(rng_seed=rng_seed)

    def start_over(self) -> None:
        saves.delete_checkpoint(self.engine.scenario.id)

    def write(self, state: GameState) -> None:
        saves.save_checkpoint(state, self.engine.scenario.id)


class GroupSave:
    """A group's save in one package.

    The characters go with the group from package to package. A group that
    begins a package anew has them back as they first came to it, and what
    was saved until then is kept in a file of its own.
    """

    asks_again = True

    def __init__(self, engine: GaldrEngine, group: str) -> None:
        """The save of a group in the package the engine plays.

        Args:
            engine: The engine.
            group: The group's name, which names the file.
        """
        self.engine = engine
        self.group = group
        self.package = engine.scenario.id

    def load(self) -> GameState | None:
        state = saves.load_group(self.group, self.package)
        rules, over = self.engine.rules, self.engine.scenario.end_nodes
        if state is None or (state.current_node_id in over and rules.next_evening(state) is None):
            return None  # a story that has ended is not gone on with
        if state.current_node_id not in self.engine.scenario.nodes:
            raise CheckpointError(
                f"the save stands in {state.current_node_id}, which the game no longer has")
        part = saves.saved_part(self.group, self.package) or {}
        same_game = state.game_version == self.engine.scenario.version
        state = self.engine.resume(state)
        if same_game and (waits := part.get("waits")):
            self.engine.wait_again(state, waits)
        self.engine.begin_next_evening(state)
        return state

    def begin(self, rng_seed: int | None) -> GameState:
        if saves.saved_part(self.group, self.package) is not None:
            saves.keep_group_copy(self.group)
        return self.engine.create_session(
            rng_seed=rng_seed, group=saves.group_party(self.group, self.package))

    def start_over(self) -> None:
        saves.set_group_aside(self.group, self.package)

    def write(self, state: GameState) -> None:
        saves.save_group(state, self.group, self.package,
                         waits=self.engine.waiting_turn(state.session_id))


async def _answer(
    save: Save, ask: Callable[[str], Awaitable[str]], lang: Lang, key: str, unclear: bool,
) -> bool | None:
    """A yes or a no to a question about the save, or None when a group quits instead."""
    answer = await ask(key)
    if not save.asks_again:
        return lang.is_yes(answer)
    for tries_left in (1, 0):
        if lang.is_phrase(answer, "meta.quit"):
            return None
        if lang.is_yes(answer) or lang.is_no(answer):
            return lang.is_yes(answer)
        if tries_left:
            answer = await ask(key)
    return unclear


async def take_up(
    save: Save, ask: Callable[[str], Awaitable[str]], lang: Lang, rng_seed: int | None = None,
) -> tuple[GameState, bool] | None:
    """Go on with the saved session, or begin a new one, as the players answer.

    A group that says neither yes nor no is asked once more. After that the
    save is kept, and gone on with if it can be read. A scenario file takes
    anything but a yes as a no.

    Args:
        save: Where the evening is saved.
        ask: Asks the question under a key of ``engine_lines`` and returns the answer.
        lang: The game's language, which knows a yes, a no and a quit.
        rng_seed: The dice seed of a new session, or None to draw one.

    Returns:
        The session, and whether it is gone on with. None when a group
        quits, and when the save cannot be read and the players do not want
        a new game instead: a damaged or outdated save is never replaced
        without asking.
    """
    try:
        state = save.load()
    except CheckpointError as exc:
        logger.error("[RESUME] %s", exc)
        if not await _answer(save, ask, lang, "broken_save_question", unclear=False):
            return None
        save.start_over()
        state = None
    if state is not None:
        goes_on = await _answer(save, ask, lang, "resume_question", unclear=True)
        if goes_on is None:
            return None
        if goes_on:
            return state, True
        save.start_over()
    try:
        return save.begin(rng_seed), False
    except CheckpointError as exc:  # a character who comes from another game cannot be read
        logger.error("[RESUME] %s", exc)
        if not await _answer(save, ask, lang, "broken_save_question", unclear=False):
            return None
        save.start_over()
        return save.begin(rng_seed), False


class _SavedFirst:
    """A sink that has the turn saved before anything of it is told."""

    def __init__(self, sink: SegmentSink, write: Callable[[], None]) -> None:
        self._sink = sink
        self._write: Callable[[], None] | None = write

    def _save(self) -> None:
        if self._write is not None:
            self._write()
            self._write = None

    async def __call__(self, segment: Segment, stream: AsyncIterator[str] | None) -> None:
        self._save()
        await self._sink(segment, stream)

    def sound(self, cue: str) -> None:
        self._save()
        if isinstance(self._sink, PlaysSounds):
            self._sink.sound(cue)


class Evening:
    """One session's turns, in order.

    Attributes:
        engine: The engine.
        state: The session.
        result: The last turn's result.
        saved: False when the last save could not be written.
    """

    def __init__(self, engine: GaldrEngine, state: GameState, sink: SegmentSink,
                 save: Save | None = None) -> None:
        """An evening that has not begun; ``result`` says where the session stands.

        Args:
            engine: The engine.
            state: The session, new or resumed.
            sink: Tells each segment of a turn as the engine hands it over.
            save: Where the evening is saved, or None to save nothing.
        """
        self.engine = engine
        self.state = state
        self._sink = sink
        self._save = save
        self.saved = True
        self._later: list[InputEvent] = []
        self.result = engine.read_turn(state.session_id)

    @property
    def over(self) -> bool:
        """The evening or the whole game has ended, or a turn could not be played."""
        return self.result.ended or bool(self.result.error)

    def said_meanwhile(self) -> InputEvent | None:
        """The next input that needs no player: what a client plays before it asks for a line.

        It is the next line said while a roll waited, unless one still does,
        or what somebody does whom a resumed session waits for and whose
        player is away.
        """
        if self._later and self.result.window is None:
            return self._later.pop(0)
        return self.engine.stand_in(self.state)

    async def take(self, event: InputEvent, clock: TurnClock | None = None) -> TurnResult:
        """Play one turn, and save it.

        A group's evening is saved when a turn has been decided, before any
        of it is told, and again when it has been told. So nobody can take
        back what they hear by stopping the game while it is said. A scenario
        file is saved where the engine reports a save point.

        Args:
            event: The input; ``InputEvent.start()`` begins the evening.
            clock: The turn's clock, for a client that measures its latency.

        Returns:
            The turn's result, which is now ``result``.
        """
        grouped = self.engine.package is not None
        self.result = await self.engine.process_turn(
            self.state.session_id, event, clock=clock,
            sink=_SavedFirst(self._sink, self._write) if grouped else self._sink)
        self._later[:0] = self.result.next
        if not self.result.error and (self.result.checkpoint or grouped):
            self._write()
        return self.result

    def _write(self) -> None:
        """Save the session; an evening goes on even when the file cannot be written."""
        self.saved = True
        if self._save is None:
            return
        try:
            self._save.write(self.state)
        except (OSError, CheckpointError) as exc:
            self.saved = False
            logger.error("[SAVE] The evening could not be saved: %s", exc)

    def leave(self) -> Segment | None:
        """Stop for the night: save a package where it stands, and tell the group so.

        A roll that its player could still stop is not there the next
        evening; one that cannot be stopped waits then too. A scenario file
        is saved at its save points only, and an evening that never began is
        not saved.

        Returns:
            The line to say, or None when nothing was saved.
        """
        if self._save is None or self.engine.package is None or not self.state.started:
            return None
        self._write()
        return self.engine.line(self.state, "quit") if self.saved else None
