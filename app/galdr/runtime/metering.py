"""Metering: when each part of a turn was done, what it cost, and the budget guard.

``TurnClock`` marks the parts of one turn (``TurnTiming``). The engine runs
every turn on a clock held in a context variable, so the engine and the
client's sink both mark it with ``mark`` without passing it around: the
engine marks steps 1 to 4 and the first token, the voice loop the first
speech chunk, its synthesis and the start of playback.

``turn_cost`` prices a turn's usage with a runtime profile's price table.
``Metering`` counts the evening's cost turn by turn and runs the budget
guard of decision 27: after each turn it forecasts what the evening will
cost in all and, once the forecast reaches the profile's threshold, switches
loudly to the named fallback profile and records the switch on the turn.
``cost_report`` prices a whole journal for ``galdr cost``.

Every turn is also logged as one ``[TURN]`` line of JSON (``TurnLine``) with
its timing and usage and without the player's words; ``parse_benchmark.py``
reads only those lines.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from galdr.core.turn import TurnTiming, TurnUsage
from galdr.runtime.profiles import Budget, RuntimeProfile, load_profile

if TYPE_CHECKING:
    from galdr.runtime.journal import TurnRecord

logger = logging.getLogger(__name__)

# The parts of a turn a clock marks, in the order they normally happen.
MARKS = ("steps", "first_token", "first_chunk", "first_synthesis", "playback")
# The prefix of the one log line per turn.
TURN_LINE_MARK = "[TURN]"


class TurnClock:
    """Marks when the parts of one turn were done, from the end of its input.

    Args:
        heard_seconds: Seconds the speech recognizer listened for the input.
        answers: The turn answers something a player said, so that a voice's
            ``min_delay_ms`` counts from the end of it.
        now: A monotonic clock in seconds; ``time.perf_counter`` by default.
    """

    def __init__(
        self, heard_seconds: float = 0.0, now: Callable[[], float] = time.perf_counter,
        answers: bool = False,
    ) -> None:
        self._now = now
        self._start = now()
        self.input_done = datetime.now()
        self.heard_seconds = heard_seconds
        self.answers = answers
        self.billed: int | None = None
        self._held = 0.0
        self._marks: dict[str, float] = {}

    def mark(self, name: str) -> None:
        """Mark a part as done now; only its first mark in the turn counts.

        Args:
            name: One of ``MARKS``.

        Raises:
            ValueError: The name is not one of ``MARKS``.
        """
        if name not in MARKS:
            raise ValueError(f"no turn mark '{name}'; the marks are {', '.join(MARKS)}")
        if name not in self._marks:
            self._marks[name] = round((self._now() - self._start) * 1000, 1)

    async def hold(self, floor_ms: int) -> None:
        """Wait until ``floor_ms`` after the input, in a turn that answers a player."""
        begun = self._now()
        left = floor_ms / 1000 - (begun - self._start)
        if not self.answers or left <= 0:
            return
        try:
            await asyncio.sleep(left)
        finally:
            self._held += self._now() - begun

    def timing(self) -> TurnTiming:
        """The marks so far."""
        return TurnTiming(
            input_done=self.input_done,
            held_ms=round(self._held * 1000, 1) if self._held else None,
            **{f"{name}_ms": self._marks.get(name) for name in MARKS},
        )


_CLOCK: ContextVar[TurnClock | None] = ContextVar("turn_clock", default=None)


@contextmanager
def running(clock: TurnClock) -> Iterator[TurnClock]:
    """Make ``clock`` the clock that ``mark`` marks inside the block.

    Tasks created inside the block copy the context, so they mark the same
    clock.
    """
    token = _CLOCK.set(clock)
    try:
        yield clock
    finally:
        _CLOCK.reset(token)


def mark(name: str) -> None:
    """Mark a part of the running turn as done; nothing happens outside a turn.

    Args:
        name: One of ``MARKS``.
    """
    clock = _CLOCK.get()
    if clock is not None:
        clock.mark(name)


async def hold(floor_ms: int) -> None:
    """Hold speech that is ready back until ``floor_ms`` after what the player said.

    Nothing is held back outside a turn, or in one that answers nobody.
    """
    clock = _CLOCK.get()
    if clock is not None and floor_ms:
        await clock.hold(floor_ms)


def bill(characters: int) -> None:
    """Note what a synthesizer was asked for in the running turn, in the characters it is paid for.

    A client that speaks notes 0 for a line it leaves out, or has on disk: a
    turn with nothing noted counts as if every word of it had been synthesised.
    """
    clock = _CLOCK.get()
    if clock is not None:
        clock.billed = (clock.billed or 0) + characters


class BudgetSwitch(BaseModel):
    """The budget guard's switch to the fallback profile.

    Attributes:
        at: When the guard switched.
        from_profile: The profile the evening ran on.
        to_profile: The fallback profile.
        spent_sek: What the evening had cost, VAT included.
        forecast_sek: The forecast for the whole evening, VAT included.
        threshold_sek: The forecast the guard switches at.
        error: Why the services could not be switched; empty when they were.
    """

    at: datetime
    from_profile: str
    to_profile: str
    spent_sek: float
    forecast_sek: float
    threshold_sek: float
    error: str = ""


class TurnLine(BaseModel):
    """The one log line per turn: timing and usage, never the player's words.

    Attributes:
        at: When the turn ended.
        session_id: The session.
        player_turns: The session's player turn count after the turn.
        kind: ``say``, ``choose`` or ``signal``.
        node_id: The node the turn ended in.
        method: How the action was found.
        profile: The runtime profile the turn ran on; empty without metering.
        timing: When the parts of the turn were done.
        usage: What the turn spent.
        budget_switch: The budget guard's switch after this turn, if any.
    """

    at: datetime
    session_id: str
    player_turns: int
    kind: str = ""
    node_id: str
    method: str = ""
    profile: str = ""
    timing: TurnTiming | None = None
    usage: TurnUsage = Field(default_factory=TurnUsage)
    budget_switch: BudgetSwitch | None = None


def turn_line(record: TurnRecord) -> str:
    """The ``[TURN]`` log line of a journal record.

    Args:
        record: The turn's journal record.

    Returns:
        ``[TURN] `` and the line's JSON.
    """
    line = TurnLine(
        at=record.at, session_id=record.session_id, player_turns=record.player_turns,
        kind=record.kind, node_id=record.to_node, method=record.method, profile=record.profile,
        timing=record.timing, usage=record.usage, budget_switch=record.budget_switch,
    )
    return f"{TURN_LINE_MARK} {line.model_dump_json()}"


class TurnCost(BaseModel):
    """A turn's cost in kronor before VAT, by what it was spent on.

    Attributes:
        narrate: The narrator's tokens.
        intent: The intent model's tokens.
        synthesis: Speech synthesis.
        recognition: Speech recognition.
    """

    narrate: float = 0.0
    intent: float = 0.0
    synthesis: float = 0.0
    recognition: float = 0.0

    @property
    def total(self) -> float:
        """The sum before VAT."""
        return self.narrate + self.intent + self.synthesis + self.recognition

    def __add__(self, other: TurnCost) -> TurnCost:
        return TurnCost(
            narrate=self.narrate + other.narrate,
            intent=self.intent + other.intent,
            synthesis=self.synthesis + other.synthesis,
            recognition=self.recognition + other.recognition,
        )


def _token_cost(
    profile: RuntimeProfile, model: str | None, prompt: int, completion: int, read: int, write: int
) -> float:
    """The cost of one role's tokens in the price table's currency; 0 for the mock."""
    if model is None or model not in profile.prices.models:
        return 0.0
    price = profile.prices.models[model]
    write_price = price.input if price.cache_write is None else price.cache_write
    fresh = max(prompt - read - write, 0)
    return (
        fresh * price.input + read * price.cached_input + write * write_price
        + completion * price.output
    ) / 1_000_000


def turn_cost(usage: TurnUsage, profile: RuntimeProfile) -> TurnCost:
    """Price a turn's usage with a profile's price table.

    Input tokens are priced at ``input`` except those read from or written to
    the prompt cache. A role on the mock, and speech the profile does not
    have, cost nothing.

    Args:
        usage: What the turn spent.
        profile: The runtime profile the turn ran on.

    Returns:
        The cost in kronor before VAT.
    """
    prices = profile.prices
    rate = prices.sek_per_unit
    narrate = profile.roles.narrate
    intent = profile.roles.intent
    cost = TurnCost(
        narrate=_token_cost(
            profile, narrate.model, usage.prompt_tokens, usage.completion_tokens,
            usage.cache_read_tokens, usage.cache_write_tokens,
        ) * rate,
        intent=_token_cost(
            profile, intent.model if intent else None, usage.intent_prompt_tokens,
            usage.intent_completion_tokens, usage.intent_cache_read_tokens,
            usage.intent_cache_write_tokens,
        ) * rate,
    )
    synthesis = profile.speech.synthesis
    if synthesis is not None and synthesis.provider in prices.speech:
        per_million = prices.speech[synthesis.provider].synthesis_per_million_chars or 0.0
        cost.synthesis = usage.tts_characters * per_million / 1_000_000 * rate
    recognition = profile.speech.recognition
    if recognition is not None and recognition.provider in prices.speech:
        per_hour = prices.speech[recognition.provider].recognition_per_hour or 0.0
        cost.recognition = usage.stt_seconds / 3600 * per_hour * rate
    return cost


def forecast_sek(spent_sek: float, started: datetime, now: datetime, budget: Budget) -> float:
    """Forecast what the evening will cost in all, from what it has cost so far.

    The cost so far is spread over the time gone, never counted as less than
    ``warmup_minutes``, and extended to ``evening_hours``. The forecast is
    never below what has been spent.

    Args:
        spent_sek: The cost so far.
        started: When the evening's first input was done.
        now: When the last turn ended.
        budget: The profile's budget.

    Returns:
        The forecast in the unit of ``spent_sek``.
    """
    gone = max((now - started).total_seconds() / 60, budget.warmup_minutes, 1e-9)
    return max(spent_sek, spent_sek * budget.evening_hours * 60 / gone)


def _started(record: TurnRecord) -> datetime:
    """When a turn's input was done, or when it ended for an old record without timing."""
    return record.timing.input_done if record.timing is not None else record.at


SwitchServices = Callable[[str, RuntimeProfile], None]


class Metering:
    """Counts the evening's cost turn by turn and runs the budget guard.

    The guard needs the profile's ``budget``. It switches once: after the
    turn whose forecast reaches ``switch_at`` of the ceiling, it loads no
    further guard from the fallback. The switch is logged as a warning,
    handed to ``on_switch`` to rebuild the services, and stands in the
    turn's journal record. When ``on_switch`` fails, the evening goes on
    with the services it has and the switch records the error.

    Args:
        profile_name: The profile as the runner named it, a name in
            ``config/runtime`` or a path.
        profile: The loaded profile.
        ceiling_sek: The game's ``budget.max_sek_per_evening``; None uses
            the profile's.
        on_switch: Called with the fallback's name and profile to switch
            the services; None only records the switch.

    Raises:
        PackageError: The fallback profile cannot be loaded.
    """

    def __init__(
        self,
        profile_name: str,
        profile: RuntimeProfile,
        ceiling_sek: float | None = None,
        on_switch: SwitchServices | None = None,
    ) -> None:
        self.profile_name = profile_name
        self.profile = profile
        self.budget = profile.budget
        self.ceiling_sek = ceiling_sek
        if self.ceiling_sek is None and self.budget is not None:
            self.ceiling_sek = self.budget.max_sek_per_evening
        self.fallback = load_profile(self.budget.fallback) if self.budget else None
        self.on_switch = on_switch
        self.spent_sek = 0.0
        self.started: datetime | None = None
        self.switch: BudgetSwitch | None = None

    @property
    def threshold_sek(self) -> float | None:
        """The forecast the guard switches at, or None without a guard."""
        if self.budget is None or self.ceiling_sek is None:
            return None
        return self.budget.switch_at * self.ceiling_sek

    def observe(self, record: TurnRecord) -> None:
        """Count a finished turn and ask the guard; the record gets the profile and any switch.

        Args:
            record: The turn's journal record, before it is written.
        """
        record.profile = self.profile_name
        if self.started is None:
            self.started = _started(record)
        vat = 1 + self.profile.prices.vat_rate
        self.spent_sek += turn_cost(record.usage, self.profile).total * vat
        threshold = self.threshold_sek
        if self.switch is not None or threshold is None or self.fallback is None:
            return
        assert self.budget is not None
        forecast = forecast_sek(self.spent_sek, self.started, record.at, self.budget)
        if forecast < threshold:
            return
        switch = BudgetSwitch(
            at=record.at, from_profile=self.profile_name, to_profile=self.budget.fallback,
            spent_sek=round(self.spent_sek, 2), forecast_sek=round(forecast, 2),
            threshold_sek=round(threshold, 2),
        )
        logger.warning(
            "[BUDGET] forecast %.2f kr for the evening reaches %.2f kr after %.2f kr spent; "
            "switching from %s to %s",
            forecast, threshold, self.spent_sek, self.profile_name, self.budget.fallback,
        )
        try:
            if self.on_switch is not None:
                self.on_switch(self.budget.fallback, self.fallback)
        except Exception as exc:
            switch.error = str(exc) or type(exc).__name__
            logger.error("[BUDGET] the switch to %s failed: %s", self.budget.fallback, exc)
        else:
            self.profile_name, self.profile = self.budget.fallback, self.fallback
        self.switch = switch
        record.budget_switch = switch


class CostReport(BaseModel):
    """What a journal cost, for ``galdr cost``.

    Attributes:
        turns: The journal's turns.
        started: When the first input was done.
        ended: When the last turn ended.
        cost: The cost before VAT, by what it was spent on.
        vat_sek: The VAT on it.
        total_sek: The cost with VAT.
        profiles: Each profile the turns ran on, with its price table's date.
        forecast_sek: The forecast for the whole evening, with VAT, or None
            when the last profile has no budget.
        ceiling_sek: The ceiling, with VAT, or None without a budget.
        threshold_sek: The forecast the guard switches at, or None.
        switches: The budget guard's switches.
    """

    turns: int
    started: datetime | None
    ended: datetime | None
    cost: TurnCost
    vat_sek: float
    total_sek: float
    profiles: dict[str, str]
    forecast_sek: float | None
    ceiling_sek: float | None
    threshold_sek: float | None
    switches: list[BudgetSwitch]


def cost_report(
    records: list[TurnRecord], default_profile: str, ceiling_sek: float | None = None
) -> CostReport:
    """Price every turn of a journal with the profile it ran on.

    Args:
        records: The journal's records, in order.
        default_profile: The profile for records that name none, such as
            those written without metering.
        ceiling_sek: The game's ceiling with VAT; None uses the profile's.

    Returns:
        The report.

    Raises:
        PackageError: A profile the journal names cannot be loaded.
    """
    loaded: dict[str, RuntimeProfile] = {}
    cost = TurnCost()
    vat = 0.0
    switches: list[BudgetSwitch] = []
    profile: RuntimeProfile | None = None
    for record in records:
        name = record.profile or default_profile
        if name not in loaded:
            loaded[name] = load_profile(name)
        profile = loaded[name]
        turn = turn_cost(record.usage, profile)
        cost = cost + turn
        vat += turn.total * profile.prices.vat_rate
        if record.budget_switch is not None:
            switches.append(record.budget_switch)
    if profile is None:
        profile = load_profile(default_profile)
    total = cost.total + vat
    started = _started(records[0]) if records else None
    ended = records[-1].at if records else None
    # The guard forecasts with the budget of the profile the evening began on.
    first = loaded.get(records[0].profile or default_profile) if records else profile
    budget = (first or profile).budget
    ceiling = ceiling_sek if ceiling_sek is not None else (budget.max_sek_per_evening if budget else None)
    forecast = None
    if budget is not None and started is not None and ended is not None:
        forecast = forecast_sek(total, started, ended, budget)
    return CostReport(
        turns=len(records), started=started, ended=ended, cost=cost, vat_sek=vat,
        total_sek=total,
        profiles={name: p.prices.as_of.isoformat() for name, p in loaded.items()},
        forecast_sek=forecast, ceiling_sek=ceiling,
        threshold_sek=budget.switch_at * ceiling if budget is not None and ceiling else None,
        switches=switches,
    )
