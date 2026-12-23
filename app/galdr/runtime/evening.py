"""An evening of turns, for a client that plays a whole game.

The text runner and the voice loop differ in how a line reaches the engine
and how what comes back is told. The order of the turns is the same and is
kept here: the start signal, one turn per line, what was said while a roll
waited played once the roll is made, and the end.
"""

from __future__ import annotations

from galdr.core.engine import GaldrEngine
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, SegmentSink, TurnResult
from galdr.runtime.metering import TurnClock


class Evening:
    """One session's turns, in order.

    Attributes:
        engine: The engine.
        state: The session.
        result: The last turn's result.
    """

    def __init__(self, engine: GaldrEngine, state: GameState, sink: SegmentSink) -> None:
        """An evening that has not begun; ``result`` says where the session stands.

        Args:
            engine: The engine.
            state: The session, new or resumed.
            sink: Tells each segment of a turn as the engine hands it over.
        """
        self.engine = engine
        self.state = state
        self._sink = sink
        self._later: list[InputEvent] = []
        self.result = engine.read_turn(state.session_id)

    @property
    def over(self) -> bool:
        """The game has ended, or a turn could not be played."""
        return self.result.ended or bool(self.result.error)

    def said_meanwhile(self) -> InputEvent | None:
        """The next line said while a roll waited, or None while one still does."""
        return self._later.pop(0) if self._later and self.result.window is None else None

    async def take(self, event: InputEvent, clock: TurnClock | None = None) -> TurnResult:
        """Play one turn.

        Args:
            event: The input; ``InputEvent.start()`` begins the evening.
            clock: The turn's clock, for a client that measures its latency.

        Returns:
            The turn's result, which is now ``result``.
        """
        self.result = await self.engine.process_turn(
            self.state.session_id, event, sink=self._sink, clock=clock)
        self._later[:0] = self.result.next
        return self.result
