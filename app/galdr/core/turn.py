"""Contracts of one turn: what comes in, what the engine decided, what is said.

Every client (the voice loop, REST, WebSocket, the text runner, the golden
walker) sends an ``InputEvent`` to ``GaldrEngine.process_turn`` and gets a
``TurnResult`` back. The result holds the deterministic resolution, the
ordered speech segments and the events a client reacts to (checkpoint, end).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from enum import Enum
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, model_validator

from galdr.core.nodes import NodeAction, VoiceParams
from galdr.rules.checks import CheckResult


class InputKind(str, Enum):
    """How the player's input arrived."""
    SAY = "say"        # free text or speech, matched to an action
    CHOOSE = "choose"  # an action picked by id, no matching
    SIGNAL = "signal"  # a control signal, see ``Signal``


class Signal(str, Enum):
    """Control signals a client can send."""
    START = "start"  # enter the session's current node; a read once started
    WINDOW_CLOSED = "window_closed"  # nobody said anything while a roll waited


class Meant(str, Enum):
    """What an input meant while a roll waited (``galdr.core.window``)."""
    GO = "go"            # the die is drawn
    STOP = "stop"        # the roll is stopped, and the action is not taken
    AGAIN = "again"      # the action is read back again, and the roll waits on
    COMMAND = "command"  # a question the engine answers itself, and the roll waits on
    NEXT = "next"        # the die is drawn, and the line is played after it
    LATER = "later"      # another player's line, played after the roll, which waits on
    NOTHING = "nothing"  # it changes nothing, and the roll waits on
    SPEND = "spend"      # what gives the roll advantage is spent and the die drawn, if it can be
    ASK = "ask"          # it only names that, so the player is asked, and the roll waits on
    WRONG_SEAT = "wrong_seat"  # another player says it, and is answered after the roll
    # While the announcer waits for a die that a player rolls:
    FACE = "face"        # what it showed, and the turn goes on
    ENGINE_ROLLS = "engine_rolls"  # the player has the engine roll it, and the turn goes on
    NO_FACE = "no_face"  # a number that is not on the die, which is asked for again
    UNHEARD = "unheard"  # no one number, and the player is asked for one
    TOO_LATE = "too_late"  # it would have given the roll advantage before the die was asked for


class InputEvent(BaseModel):
    """One input to the engine.

    Attributes:
        kind: How the input arrived.
        text: The player's line for ``say``; optional words for ``choose``.
        action_id: The chosen action for ``choose``.
        signal: The signal for ``signal``.
        seat: Who spoke, for a table with several players; empty for one.
        match_input: False resolves a ``say`` input to no action without
            matching it. A journal replay sends a line that matched nothing
            this way, so the replay does not depend on the intent model the
            line was first matched with.
        confirmed: True for the action a seat confirmed with a yes after
            the engine read it back; ``text`` is then the line that asked
            for it.
        answer: The line that answered the engine's question, a yes or a
            cast member's name; ``text`` is then the line that asked for the
            action, and the answer is what goes into the dialog history.
        addressee: The cast member, by id, the line talks to, when the
            engine already knows; empty lets the line decide (decision 32).
        refused: True for a line that a journal recorded as a no to the
            engine's question.
        talk: True for a line that a journal recorded as one for the others at
            the table.
        walk_to: The node a line walked the group to, by a journal's record.
        meant: What a line said while a roll waited was read as, by a journal's record.
        face: What the player's own die showed, by a journal's record.
        asked: What the engine answered in place of playing the line, by a journal's record.
        rest: The words of what else a line declared in an encounter, for the
            choice that answers which of several it meant.
        lat: Player latitude when on location, else None.
        lon: Player longitude when on location, else None.
    """
    kind: InputKind = InputKind.SAY
    text: str = ""
    action_id: str = ""
    signal: Signal | None = None
    seat: str = ""
    match_input: bool = True
    confirmed: bool = False
    answer: str = ""
    addressee: str = ""
    refused: bool = False
    talk: bool = False
    walk_to: str = ""
    meant: Meant | None = None
    face: int = 0
    asked: str = ""
    rest: str = ""
    lat: float | None = None
    lon: float | None = None

    @model_validator(mode="after")
    def _fields_match_kind(self) -> InputEvent:
        if self.kind == InputKind.CHOOSE and not self.action_id:
            raise ValueError("a 'choose' input needs an action_id")
        if self.kind == InputKind.SIGNAL and self.signal is None:
            raise ValueError("a 'signal' input needs a signal")
        return self

    @classmethod
    def say(cls, text: str, lat: float | None = None, lon: float | None = None) -> InputEvent:
        """A free line of player input."""
        return cls(kind=InputKind.SAY, text=text, lat=lat, lon=lon)

    @classmethod
    def choose(cls, action_id: str, text: str = "") -> InputEvent:
        """An action picked by id, with the words to record for it, if any."""
        return cls(kind=InputKind.CHOOSE, action_id=action_id, text=text)

    @classmethod
    def start(cls) -> InputEvent:
        """Enter the session's current node."""
        return cls(kind=InputKind.SIGNAL, signal=Signal.START)

    @classmethod
    def close_window(cls) -> InputEvent:
        """Nobody said anything while a roll waited."""
        return cls(kind=InputKind.SIGNAL, signal=Signal.WINDOW_CLOSED)

    @classmethod
    def let_go(cls) -> InputEvent:
        """The roll that waits is let go, whatever the game asks for, as with a key press."""
        return cls(kind=InputKind.SIGNAL, signal=Signal.WINDOW_CLOSED, meant=Meant.GO)


class SegmentSource(str, Enum):
    """Where the words of a segment come from."""
    AUTHORED = "authored"    # written in the scenario or by the engine
    GENERATED = "generated"  # written by the narrator model


class SegmentKind(str, Enum):
    """What a segment is for."""
    NARRATION = "narration"  # an opening, a generated reply, a fallback line
    LISTEN = "listen"        # the scenario's line that asks for the next input
    WAIT = "wait"            # the scenario's line while the narrator is slow to start
    ANNOUNCER = "announcer"  # what the rules decided, in the announcer's words


class Segment(BaseModel):
    """One stretch of speech in a turn, by one speaker in one node.

    Attributes:
        source: Authored or generated.
        kind: Narration, the listen line, the wait line or the announcer's.
        node_id: The node the segment is spoken in.
        speaker: Who speaks it: the node voice's character name, or for a
            segment of a package's written opening the cast member who
            speaks that segment.
        voice: The voice it is spoken in. It is left out of what is dumped.
        text: The words. A generated segment is filled in as it is spoken.
        delay_seconds: Pause before the segment, from an ``auto_delay_seconds``.
        player_text: A written line that inserts a player's words; masking a
            journal empties it.
    """
    source: SegmentSource
    kind: SegmentKind = SegmentKind.NARRATION
    node_id: str
    speaker: str = ""
    voice: VoiceParams | None = Field(default=None, exclude=True)
    text: str = ""
    delay_seconds: float = 0.0
    player_text: bool = False


class TurnUsage(BaseModel):
    """What a turn spent on the models and on speech, the units they are billed in.

    Input token counts include cached tokens, as the providers report them.

    Attributes:
        llm_calls: Narrator calls made.
        llm_errors: Narrator calls that failed; the fallback line, or the
            sentences already said, stood in for the answer.
        prompt_tokens: Input tokens the narrator reported.
        completion_tokens: Output tokens the narrator reported.
        cache_read_tokens: The narrator's input tokens read from the prompt cache.
        cache_write_tokens: The narrator's input tokens written to the prompt cache.
        intent_calls: Intent model calls made.
        intent_errors: Intent model calls that failed; the offline word
            matcher decided instead.
        intent_prompt_tokens: Input tokens the intent model reported.
        intent_completion_tokens: Output tokens the intent model reported.
        intent_cache_read_tokens: The intent model's input tokens read from
            the prompt cache.
        intent_cache_write_tokens: The intent model's input tokens written to
            the prompt cache.
        tts_characters: The characters speech synthesis is billed for: those
            a client that speaks has sent to its synthesizer, else those of
            every segment.
        stt_seconds: Seconds the speech recognizer listened for the turn's
            input, the unit recognition is billed in; 0 for typed input.
    """
    llm_calls: int = 0
    llm_errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    intent_calls: int = 0
    intent_errors: int = 0
    intent_prompt_tokens: int = 0
    intent_completion_tokens: int = 0
    intent_cache_read_tokens: int = 0
    intent_cache_write_tokens: int = 0
    tts_characters: int = 0
    stt_seconds: float = 0.0


class TurnTiming(BaseModel):
    """When the parts of a turn were done, in ms after the input was done.

    A mark that the turn never reached is None: a turn without a model call
    has no first token, and a client without speech has no synthesis.

    Attributes:
        input_done: When the input was complete: the speech recognizer
            returned the line, or the engine received the typed one.
        steps_ms: Steps 1 to 4 done: the action matched, the dice rolled,
            the state changed and the transition taken.
        first_token_ms: The narrator's first text chunk arrived.
        first_chunk_ms: The first speech chunk went to synthesis.
        first_synthesis_ms: The first chunk's first audio arrived: its first
            piece from a synthesizer that streams, otherwise its whole synthesis.
        playback_ms: The first audio was ready and started playing, unless
            its voice was held back.
        held_ms: How long audio that was ready was held back, for a voice
            with a ``min_delay_ms``. It is not part of ``playback_ms``.
    """
    input_done: datetime
    steps_ms: float | None = None
    first_token_ms: float | None = None
    first_chunk_ms: float | None = None
    first_synthesis_ms: float | None = None
    playback_ms: float | None = None
    held_ms: float | None = None


class GuardEvent(BaseModel):
    """A generated sentence the output guard replaced before it was spoken.

    The kind ``intent_miss`` is the intent model's answer that named no
    available action or broke the answer's schema; it was never spoken.
    A written line whose inserted player text broke the safety floor or a
    forbidden topic is journalled the same way, with the rendered line as
    the sentence; its fallback was said instead. ``trigger_chain`` is a turn
    whose triggers went past the game's limit, with their keys as the sentence.

    Attributes:
        kind: The guard that fired, e.g. ``safety_floor`` or ``forbidden_topic``.
        node_id: The node being narrated.
        sentence: The sentence that was replaced, or the intent answer.
        player_text: The sentence is a written line with a player's words in
            it; masking a journal empties it.
    """
    kind: str
    node_id: str
    sentence: str
    player_text: bool = False


class Cue(BaseModel):
    """A sound for the client to play among what is said.

    Attributes:
        id: The sound, by its name in the game's ``voices.yaml: system.cues``.
        before: How many of the turn's segments are said before it.
    """
    id: str
    before: int


class WrittenLine(BaseModel):
    """A written line of a game package, said verbatim: a ``line`` effect's or the announcer's.

    Attributes:
        node_id: The node it is said in.
        voice: The cast member's voice in that node, in the member's name,
            or the announcer's.
        text: The words.
        history: The words as the dialog history holds them, with the marker
            ``prompt.player_text`` in place of a player's words. The history
            holds none of the announcer's, nor a line for which this is empty.
        player_text: The line inserts a player's words.
        announced: The key of a line the announcer says; empty for others.
        last: Said when the turn has been told.
        cue: A sound in the line's place, which then has no words; empty for a line.
    """
    node_id: str
    voice: VoiceParams
    text: str
    history: str
    player_text: bool = False
    announced: str = ""
    last: bool = False
    cue: str = ""


class TurnResolution(BaseModel):
    """What the deterministic part of a player turn decided, before narration.

    Attributes:
        action: The matched action, or None when the input matched nothing.
        method: How the action was found: ``choose``, ``exact`` (a digit,
            an id or a written example, without a model), ``intent``,
            ``offline``, ``grammar`` (a line in an encounter, read by
            ``galdr.story.combat_grammar``), ``any`` (``match: any``), ``move`` (a walk to a
            room among the scene's exits, with no action), ``no`` (a no to
            the engine's question, which is not counted as a turn), ``talk``
            (a line for the others in another player's turn in an encounter,
            which nobody answers), ``patience`` (the turn of a player who got
            nowhere with it went on), ``wait``
            (the player stopped the roll), or ``none`` when nothing matched.
        confidence: The intent model's confidence from 0 to 1, when the
            model decided and gave one.
        declined: The action the intent model named at a confidence below
            the engine's ``intent_min_confidence``, which the turn did not
            take; empty otherwise.
        dice: The skill check, when the action rolled one.
        facts: What the rules decided in an encounter by the action, in words
            and without numbers, for the narrator; in order.
        trigger_facts: What they decided as a trigger began an encounter
            after the action, in the same words.
        directions: What ``direct`` effects told the narrator of the turn in
            the scene it began in, in order.
        from_node: The node the turn started in.
        node_id: The node the action, a walk or a trigger led to (before any
            ``auto_next``).
        effects: Descriptions of the state changes, in the order applied.
        blocked: The node the action would have led to when its entry
            conditions refused the player; empty otherwise.
        lines: The written lines the action's effects said and what the
            announcer said of it, in order.
        closing: The written lines of the exit an encounter ended by.
        kept: The flags a game package's ``keep_line`` wrote the player's
            line into.
        addressee: The name of the cast member the player's line talked
            to, when a game package's rules found one (decision 32).
        addressee_id: That cast member's id.
        walk_to: The node a walk led to, or was refused by.
        stopped: The action a no stopped before it ran, or whose roll was stopped.
        asked: What the engine said in place of running the action: the
            read-back of a ``confirm`` or of a roll that waits, whom a line
            is for, which of several a line in an encounter means, or that or why what the
            player chose there is not possible now. The action
            did not run and the turn did not count.
        ordered: What the player heard of the standing order they gave,
            which is ``action``. It is kept, and the turn did not count.
        ruled_out: What the turn's outcome rules out, in a game with an
            announcer: ``hit`` or ``death`` (``guards.contradiction``).
    """
    action: NodeAction | None = None
    method: str = "none"
    confidence: float | None = None
    declined: str = ""
    dice: CheckResult | None = None
    facts: list[str] = Field(default_factory=list)
    trigger_facts: list[str] = Field(default_factory=list)
    directions: list[str] = Field(default_factory=list)
    from_node: str
    node_id: str
    effects: list[str] = Field(default_factory=list)
    blocked: str = ""
    lines: list[WrittenLine] = Field(default_factory=list)
    closing: list[WrittenLine] = Field(default_factory=list)
    kept: list[str] = Field(default_factory=list)
    addressee: str = ""
    addressee_id: str = ""
    walk_to: str = ""
    stopped: str = ""
    asked: str = ""
    ordered: str = ""
    ruled_out: list[str] = Field(default_factory=list)


class RollWindow(BaseModel):
    """A roll that has been read back and waits for the player who makes it.

    Attributes:
        by: The player character who rolls.
        action: The action it is the roll of; empty for a roll that was forced.
        use: The check kind.
        ability: The ability it adds, if any.
        name: The roll's name in the ruleset's rules, such as ``hit``; empty
            for a scene's check.
        target: Whom an attack roll is made against.
        band: The odds the player heard; empty when none were said.
        stoppable: The player can stop it. Otherwise it was forced by
            something that has already happened.
        mode: ``implicit`` lets the roll go when nobody says anything,
            ``explicit`` only on a yes.
        window_ms: How long a client that listens waits.
        inspiration: What the ruleset lets a player spend for advantage, on
            this roll: ``held``, ``none`` for one who has none, ``no_change``
            when the roll has advantage already; empty in a ruleset without.
        phase: ``confirm`` after the read-back; ``dice`` when the player has
            been asked to roll the die and say what it shows.
        sides: How many sides that die has.
        keep: Which of two dice the player is asked for; empty for one die.
    """
    by: str
    action: str = ""
    use: str
    ability: str = ""
    name: str = ""
    target: str = ""
    band: str = ""
    stoppable: bool = True
    mode: str = "implicit"
    window_ms: int = 0
    inspiration: Literal["", "held", "none", "no_change"] = ""
    phase: Literal["confirm", "dice"] = "confirm"
    sides: int = 0
    keep: Literal["", "highest", "lowest"] = ""


class WindowLine(BaseModel):
    """What was said while a roll waited, and what it meant.

    Attributes:
        meant: What it was read as.
        text: The line; empty for the signal that nobody said anything.
        seat: Who said it.
        face: The number it gave, when a die was asked for.
        roll: The roll; None once it has been made, for a player who is
            then answered.
    """
    meant: Meant
    text: str = ""
    seat: str = ""
    face: int = 0
    roll: RollWindow | None = None


class NamedRoll(BaseModel):
    """Dice a turn rolled for anything but an action's own check.

    Attributes:
        name: What they were for, such as ``turn_order`` or the name of an
            attack roll in the ruleset's rules.
        sides: How many sides each die has.
        faces: The faces, in order.
        source: ``declared`` for a die a player rolled and read out, ``rng``
            for one the engine rolled.
    """
    name: str
    sides: int
    faces: list[int]
    source: Literal["rng", "declared"] = "rng"


class TurnResult(BaseModel):
    """Everything one turn decided and said.

    Attributes:
        session_id: The session.
        event: The input the turn answered.
        resolution: The player turn's resolution; None for a signal or an error.
        segments: The speech, in the order it is spoken.
        node_id: The node the session stands in after the turn.
        path: The nodes entered during the turn, in order, ``auto_next``
            hops included.
        effects: Every state change of the turn, in order: the action's
            consequences and the ``on_enter`` effects of each entered node.
        blocked: Nodes whose entry conditions refused the player this turn.
        guard_events: Generated sentences the output guard replaced, written
            lines whose player text broke a guard, and an intent answer
            that missed (``intent_miss``).
        available_actions: The actions the player can take next, as id and label.
        checkpoint: True when the turn entered a checkpoint node.
        rolls: The dice rolled for anything but an action's own check, such
            as an encounter's turn order and its attack rolls.
        left: The encounters that ended in the turn, in order, each with the
            exit it left by.
        announced: The announcer's lines the turn said, in order, each by its key.
        cues: The sounds of the turn, in order, each with its place among the segments.
        window: The roll that waits after the turn. Nothing of the action has
            happened yet, and the next input is read as an answer to it.
        heard: What was said while a roll waited, when this input was. When
            it let the roll go or stopped it, ``event`` is the input that
            asked for the action.
        next: What was said and is still to be played, in order, by the
            client that sent it and before anything else it has waiting: the
            rest of a line that said two things, and what was said while a
            roll waited.
        ended: True when the session stands on an end node.
        error: The code of why the turn could not run, such as
            ``session_not_found``; empty when it ran. Never spoken.
        usage: Model calls, tokens and speech characters of the turn.
        timing: When the parts of the turn were done; None until the turn
            has finished.
        step_latencies: Time per step in ms.
        latency_ms: Time for the whole turn in ms.
    """
    session_id: str
    event: InputEvent
    resolution: TurnResolution | None = None
    segments: list[Segment] = Field(default_factory=list)
    node_id: str = ""
    path: list[str] = Field(default_factory=list)
    effects: list[str] = Field(default_factory=list)
    blocked: list[str] = Field(default_factory=list)
    guard_events: list[GuardEvent] = Field(default_factory=list)
    available_actions: list[dict[str, str]] = Field(default_factory=list)
    rolls: list[NamedRoll] = Field(default_factory=list)
    left: list[tuple[str, str]] = Field(default_factory=list)
    announced: list[str] = Field(default_factory=list)
    cues: list[Cue] = Field(default_factory=list)
    window: RollWindow | None = None
    heard: WindowLine | None = None
    next: list[InputEvent] = Field(default_factory=list)
    checkpoint: bool = False
    ended: bool = False
    interrupted: bool = Field(default=False, exclude=True)
    error: str = ""
    usage: TurnUsage = Field(default_factory=TurnUsage)
    timing: TurnTiming | None = None
    step_latencies: dict[str, float] = Field(default_factory=dict)
    latency_ms: int = 0

    @property
    def ran(self) -> bool:
        """The turn did something, so it is counted and journalled; one that only read did not."""
        return not self.error and (
            self.resolution is not None or bool(self.path) or self.heard is not None)

    @property
    def text(self) -> str:
        """All spoken words of the turn, segments separated by blank lines."""
        return "\n\n".join(s.text for s in self.segments if s.text)

    @property
    def dice(self) -> CheckResult | None:
        """The turn's skill check, if any."""
        return self.resolution.dice if self.resolution else None


# A consumer of speech while the turn runs. It gets each segment in order: an
# authored segment with None and its full text, a generated segment with an
# async iterator of sentences that drives the narrator model as it is read.
class Expected(BaseModel):
    """What the group may well say next, for a speech recognizer to listen for.

    Attributes:
        phrases: The names a player can say where the session stands, and the
            phrases the engine answers by itself.
        free_line: The scene takes the next line as it is, whatever it says
            (``match: any``), so a pause in it is not its end.
    """
    phrases: list[str] = Field(default_factory=list)
    free_line: bool = False


class Interrupted(Exception):
    """Raised by a sink when the players have cut the telling short.

    The turn is already decided and stands. The narrator is asked for
    nothing more in it, and the sink still gets what is written, so that it
    can say what the rules decided.
    """


SegmentSink = Callable[[Segment, AsyncIterator[str] | None], Awaitable[None]]


@runtime_checkable
class PlaysSounds(Protocol):
    """A sink that can also play the game's sounds."""

    def sound(self, cue: str) -> None:
        """Begin the sound with this name, before the segment that follows."""
        ...
