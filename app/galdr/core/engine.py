"""GALDR Engine: the turn loop.

Every turn, from every client, runs through ``GaldrEngine.process_turn``. The
deterministic part comes first and is written to the session once: intent,
dice, consequences, the transition with its entry conditions, ``on_enter``
effects and every ``auto_next`` hop. A format 1 scenario file decides them
with its own conditions and consequences; a game package with
``galdr.rules.play.PackageRules``, through the state store, GEL and the
effect interpreter. The narration follows: scripted
openings are read, the narrator model is streamed sentence by sentence
through the output guard, and the engine decides which. A failure in the
narrator or in speech after the resolution is not fatal; the turn still
returns its result, so a client never sends the same input twice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import cached_property
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from galdr.ambient.context import DEFAULT_CACHE_SECONDS, DEFAULT_TIMEOUT_SECONDS, AmbientSources
from galdr.core.intent import (
    FightAnswer,
    IntentOutcome,
    IntentResult,
    fight_schema,
    intent_schema,
    longest_answer,
    match_exact,
    match_sentence,
    parse_fight_answer,
    parse_intent_answer,
)
from galdr.core.nodes import Consequence, EffectEvent, NarrativeNode, NodeAction, Scenario
from galdr.core.saves import CheckpointError
from galdr.core.state import PARTY_OF_ONE, Character, DialogEntry, GameState
from galdr.core.turn import (
    Cue,
    Expected,
    GuardEvent,
    InputEvent,
    InputKind,
    Interrupted,
    Meant,
    NamedRoll,
    PlaysSounds,
    Segment,
    SegmentKind,
    SegmentSink,
    SegmentSource,
    Signal,
    TurnResolution,
    TurnResult,
    TurnUsage,
    WindowLine,
    WrittenLine,
)
from galdr.core.window import Read, Waiting, hear, hear_die
from galdr.geo.geofence import GeoPoint, calculate_reverb, check_proximity
from galdr.pkg.lang import SAID_ALONE, Lang, load_lang, normalize_phrase
from galdr.pkg.schemas import Matcher
from galdr.regi.composer import (
    GameDirection,
    SceneDirection,
    compose,
    free_line,
    node_direction,
    outcome_turn_slots,
    package_direction,
    package_lang,
    package_scene,
    scenario_direction,
)
from galdr.regi.guards import (
    GuardKind,
    GuardSpec,
    ReplyGuard,
    guard_sentences,
    number_tokens,
    package_guard_spec,
)
from galdr.regi.tagstream import Piece, TagStream, from_first_tag
from galdr.rules.actors import hp_band
from galdr.rules.announcer import Desk, Waits
from galdr.rules.checks import CheckResult, Roller, resolve_check
from galdr.rules.context import SpokenLine, TurnOutput
from galdr.rules.play import PackageRules
from galdr.rules.rng import StreamRng
from galdr.rules.rulesets import CLASSIC, load_ruleset
from galdr.runtime.journal import TurnJournal, record_turn
from galdr.runtime.metering import Metering, TurnClock, mark, running, turn_line
from galdr.services.interfaces import (
    LLMService,
    LLMStop,
    LLMUsage,
    StopReason,
    TTSService,
    VoiceParams,
    collect_usage,
)
from galdr.story import combat_grammar
from galdr.story.combat_grammar import Fight, Known, Memory, Outcome, Reading, Words
from galdr.story.runner import lost
from galdr.story.seats import Seats, called_on, named_members
from galdr.utils.sentence_splitter import quotes_closed, split_sentences

if TYPE_CHECKING:
    from galdr.pkg.game import PackageGame
    from galdr.runtime.profiles import FightConfidence

logger = logging.getLogger(__name__)

_WAITING = TypeAdapter(Waiting)

# Error codes in ``TurnResult.error``. A code is never spoken; a client maps it
# to its own answer, such as HTTP 404 for an unknown session.
SESSION_NOT_FOUND = "session_not_found"
NODE_NOT_FOUND = "node_not_found"


class SeatingError(ValueError):
    """The game cannot be played by those who are here this evening."""


class TooFewError(SeatingError):
    """Fewer players are here than the game takes."""


# The fewest tokens a narrator call may write, whatever the word limit, when
# no runtime profile gives it (``narration.token_floor`` in the profile).
MIN_NARRATOR_TOKENS = 80

# The guard event a model stop is journalled as, when the model did not end
# its answer itself.
_STOP_GUARD_KINDS = {
    StopReason.MAX_TOKENS: GuardKind.TOKEN_CAP,
    StopReason.REFUSAL: GuardKind.REFUSAL,
}

# Turns of dialog history the narrator gets in a format 1 scenario; a game
# package sets its own in turn_policy.history_turns.
HISTORY_TURNS = 8

# The words a reply gets when written lines have already told what happened, in a game with
# ``direction.version: 2``.
WORDS_AFTER_LINES = 25

# The actions ``meta.menu`` names at a time; ``meta.menu_more`` names the next.
MENU_SIZE = 3
# What the id of a walk to a room begins with where the scene's exits stand among its actions.
# No package's id holds a full stop.
WALK_ID = "walk."
# What a player can ask of the encounter they are in.
FIGHT_META = ("meta.status_self", "meta.status_all", "meta.whose_turn")
# Meta commands the engine answers itself (decision 36). Those after ``meta.menu_more``
# are there in some games only, or in an encounter only (``GaldrEngine._meta_command``).
ANSWERED_META = ("meta.repeat", "meta.again", "meta.menu", "meta.menu_more", "meta.numbers",
                 "meta.spend_inspiration", *FIGHT_META)
# Meta commands that get the scene's rule for unmatched input.
UNMATCHED_META = ("meta.retract", "meta.quit")

class _Beat(BaseModel):
    """One planned piece of a turn's narration, before it is spoken.

    Attributes:
        node: The node whose voice speaks.
        kind: ``opening`` (the node's scripted text), ``listen`` (the
            scenario's listen line), ``reply`` (generated from the player's
            line), ``outcome`` (generated from the player's line before the
            opening of the node a roll led to), ``arrival`` (generated on
            entering a node without text), ``fight`` (generated from what
            the rules decided as a trigger began an encounter, or of what the
            others did after a player in one) or ``lines`` (only the written
            lines).
        opening: For an ``opening``: its segments, each with its speaker's
            voice and the words the session gives it.
        facts: What the rules decided, for a ``fight`` and for the player's
            part of a turn told in two.
        directions: What the node's effects told the narrator, for a beat
            generated in it.
        delay_seconds: Pause before the beat.
        lines: Written lines a game package's effects said, spoken verbatim
            after the beat's own words.
        arrived: For a reply: a trigger moved the session here after the
            action, so the narrator is told of the arrival too.
        seen: For the player's part of a turn told in two: the session as it
            was before the others acted, which the narrator reads.
        ruled_out: What the narrator would contradict the announcer with in
            this reply; None for what holds for the whole turn.
        after: It does not answer the player's line, which then stands in the
            history it is given.
    """
    node: NarrativeNode
    kind: str
    delay_seconds: float = 0.0
    lines: list[WrittenLine] = []
    opening: list[tuple[VoiceParams, str]] = []
    facts: list[str] = []
    directions: list[str] = []
    arrived: bool = False
    seen: GameState | None = None
    ruled_out: list[str] | None = None
    after: bool = False


@dataclass(frozen=True)
class _Parted:
    """A turn in an encounter that is told in two parts: the player's, then what the others did.

    Attributes:
        facts: How many of the turn's facts belong to the player's part.
        directions: How many of what its effects told the narrator do.
        lines: How many of its written lines do.
        told: What the narrator is given of what the others did; the rest of
            it is said in written lines.
        seen: The session as the player's part left it.
        ruled_out: What the narrator would contradict the announcer with, in
            each part.
    """

    facts: int
    directions: int
    lines: int
    told: list[str]
    seen: GameState
    ruled_out: tuple[list[str], list[str]]


class _LegCause(StrEnum):
    """What brought the session to a node."""

    START = "start"      # it stood there when the turn began
    ACTION = "action"    # an action's transition
    WALK = "walk"        # a walk to a room among the exits
    ROUTE = "route"      # auto_next, a scene's route
    TRIGGER = "trigger"  # a trigger's goto


@dataclass
class _Leg:
    """One node of the way a turn took.

    Attributes:
        node: The node.
        cause: What brought the session there.
        lines: The written lines said there: by its ``on_enter``, the
            ``after_turn`` hook and its triggers, in order.
        delay: The pause before it.
        passed: A trigger moved the session on from it, so only its written
            lines are said, and what was decided there.
        facts: What the rules decided there as a trigger began an encounter.
        closing: The written lines of that encounter's exit, when it ended
            at once.
        opening: What its written opening says, when it is read: filled in
            as the session came there, before anything else happened.
        directions: What the effects run there told the narrator.
        parted: For the node a turn started in: where the turn is told in
            two parts; None when it is told in one.
        written: What the rules decided there has been said in written lines,
            so the narrator is not asked to tell it.
    """
    node: NarrativeNode
    cause: _LegCause
    lines: list[WrittenLine] = field(default_factory=list)
    delay: float = 0.0
    passed: bool = False
    facts: list[str] = field(default_factory=list)
    closing: list[WrittenLine] = field(default_factory=list)
    opening: list[tuple[VoiceParams, str]] = field(default_factory=list)
    directions: list[str] = field(default_factory=list)
    parted: _Parted | None = None
    written: bool = False


@dataclass(frozen=True)
class _Pending:
    """An action that waits for an answer from the seat that took it.

    The question is a read-back that waits for a yes, or whom the line is
    for. An action id is unique only in its scene, so the wait ends when the
    session enters any node.

    Attributes:
        seat: The seat that took it, as ``GaldrEngine._seat_key`` gives it.
        action_id: The action.
        text: The line that took it.
        addressee: The cast member the line talks to, if any.
        candidates: The cast members the engine asked about, each with its
            spoken names; empty for a read-back.
        which: What a line in an encounter was read as when it could mean
            several of the choices there; ``action_id`` is then empty.
        rest: What else the line says, to be read once this has been played.
    """
    seat: str
    action_id: str
    text: str
    addressee: str = ""
    candidates: dict[str, list[str]] = field(default_factory=dict)
    which: Reading | None = None
    rest: str = ""


@dataclass
class Telling:
    """What a resolved turn has left to say (``GaldrEngine.resolve_input``).

    Attributes:
        beats: The narration in order; None when the turn is not narrated: a
            read, an engine line or an error.
        said: The engine's own lines, said in place of beats: a question
            before an action, the answer to a no, or to a meta command.
        player_line: The player's line, for the replies; empty on a signal.
        player_index: Where the player's line sits in the dialog history, or
            None on a signal.
        remember: Keep what was said for ``meta.repeat``; False for the
            answer to a meta command.
    """
    beats: list[_Beat] | None = None
    said: list[Segment] = field(default_factory=list)
    player_line: str = ""
    player_index: int | None = None
    remember: bool = True


# The announcer's verdicts that say nothing landed, and those that say something did or that
# somebody was harmed: ``guards.contradiction.hit`` is tried when only the first were said.
_FAILED = frozenset({"attack_missed", "check_failed", "failed"})
_SUCCEEDED = frozenset({"attack_hit", "attack_crit", "check_made", "made", "hurt",
                        "condition_gained", "save_failed"})


# An answer's part of at most this many words says nothing by itself: "Well, ", "Oh, right, ".
_FILLER = 2

# How many of an action's lines the intent model is given in an encounter.
_FIGHT_EXAMPLES = 4


def _last_said(beats: list[_Beat]) -> list[_Beat]:
    """The beats with the lines that wait for the turn to be told said after them all."""
    last = [line for beat in beats for line in beat.lines if line.last]
    if not last:
        return beats
    told = [beat.model_copy(update={"lines": [line for line in beat.lines if not line.last]})
            for beat in beats]
    return [*(beat for beat in told if beat.kind != "lines" or beat.lines),
            _Beat(node=beats[-1].node, kind="lines", lines=last)]


def _as_data(text: str) -> str:
    """A line as a JSON string, for a prompt that marks it as data.

    Quotes, backslashes and line breaks are escaped, so the line cannot end
    the string early or add lines of its own to the prompt.
    """
    return json.dumps(text, ensure_ascii=False)


def _content_words(text: str, matcher: Matcher) -> set[str]:
    """Lower-case words of a text with punctuation and stopwords removed.

    Letters, digits and underscores make up words; everything else separates
    them, so "slip?" and "slip" are the same word and an action id stays one
    word. Without the stopwords a free question such as "what was that" hits
    any action whose text holds "whatever" or "that".

    Args:
        text: Any text.
        matcher: The language package's matcher words: ``stopwords`` and
            ``min_prefix``, the shortest word that counts.

    Returns:
        The words of at least ``min_prefix`` characters that are not
        stopwords.
    """
    stopwords = set(matcher.stopwords)
    cleaned = "".join(ch if ch.isalnum() or ch == "_" else " " for ch in text.lower())
    return {
        word for word in cleaned.split()
        if len(word) >= matcher.min_prefix and word not in stopwords
    }


# ---------------------------------------------------------------------------
# GALDR Engine
# ---------------------------------------------------------------------------

class GaldrEngine:
    """Core narrative engine: orchestrates state, mechanics, and AI generation.

    Implements Dependency Injection for AI services to support modular
    backending and deterministic test mocking. The engine never reads the
    settings: every service it uses is passed in here.
    """

    def __init__(
        self,
        scenario: Scenario,
        llm: LLMService,
        tts: TTSService,
        intent_llm: LLMService | None = None,
        journal: TurnJournal | None = None,
        wait_after_seconds: float | None = None,
        lang: Lang | None = None,
        ambient: AmbientSources | None = None,
        package: PackageGame | None = None,
        token_floor: int = MIN_NARRATOR_TOKENS,
        tokenizer_percent: int = 100,
        intent_min_confidence: float | None = None,
        intent_fight_confidence: FightConfidence | None = None,
        written_fights: bool = False,
        ambient_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        ambient_cache_seconds: float = DEFAULT_CACHE_SECONDS,
        metering: Metering | None = None,
    ):
        """Create an engine for one scenario.

        Args:
            scenario: The loaded scenario.
            llm: The narrator model.
            tts: The speech synthesis service, used by the one-block wrappers.
            intent_llm: The model that matches free speech to an action. None
                means the offline word matcher alone resolves player input.
            journal: Where every turn is written as a JSON line, or None.
            wait_after_seconds: Seconds without a first narrated sentence
                before the scenario's ``wait_line`` is said to a live sink,
                once per turn. None never says it.
            lang: The engine language package. None loads the package for
                the scenario's ``language`` with its ``lang_override``, or
                for a game package with the game's overrides and floor stems.
            ambient: The daylight and weather sources. None builds them
                from the scenario's ``sources``, with the outside services.
            package: The game package the scenario's nodes were made from
                (``galdr.pkg.game``), or None for a format 1 scenario. Its
                rules decide the turn's mechanics, the narrator's prompt is
                composed from it, with each cast member's direction and
                ``cover`` line, and the guards read it, with every member's
                ``never_reveal``.
            token_floor: The narrator's token limit is never below this
                (the runtime profile's ``narration.token_floor``).
            tokenizer_percent: The narrate model's tokens per word against the
                language package's figure, in percent (the runtime profile's
                ``narration.tokenizer_percent``).
            intent_min_confidence: An intent model match whose confidence is
                below this is no action, and the word matcher does not run
                (the runtime profile's ``roles.intent.min_confidence``). None
                takes every match.
            intent_fight_confidence: The limits for a line in an encounter:
                from which confidence a match is taken, and from which it is
                asked about (the runtime profile's
                ``roles.intent.fight_confidence``). None uses
                ``intent_min_confidence`` there too, and asks about nothing.
            written_fights: What the rules decide in an encounter is said in
                written lines and the narrator is not asked, in a game whose
                ``game.yaml`` has ``narration`` and an announcer (the runtime
                profile's ``narration.combat``). It holds from the next turn
                that begins.
            ambient_timeout_seconds: Seconds before a daylight or weather
                request is given up (``ambient.timeout_seconds``); used when
                ``ambient`` is None.
            ambient_cache_seconds: How long a daylight or weather answer is
                kept (``ambient.cache_seconds``); used when ``ambient`` is None.
            metering: Counts each turn's cost against the runtime profile's
                prices and runs the budget guard, which may switch the
                services to the profile's fallback; None counts nothing.

        Raises:
            PackageError: The scenario's language has no package, or an
                override names a key the engine does not read.
        """
        self.scenario = scenario
        self.package = package
        if lang is None and package is not None:
            lang = package_lang(package.compiled)
        elif lang is None:
            lang = load_lang(scenario.language, scenario.lang_override)
        self.lang = lang
        self.rules = (
            PackageRules(package.compiled, lang, package.scene_refs) if package is not None
            else None
        )
        # The ruleset checks resolve under: the package's, or galdr-classic for format 1.
        self.ruleset = self.rules.book.ruleset if self.rules is not None else load_ruleset(CLASSIC)
        self.ambient = ambient or AmbientSources(
            scenario.sources, lang,
            cache_seconds=ambient_cache_seconds, timeout_seconds=ambient_timeout_seconds,
        )
        self.set_turn_options(
            wait_after_seconds=wait_after_seconds, token_floor=token_floor,
            tokenizer_percent=tokenizer_percent, intent_min_confidence=intent_min_confidence,
            intent_fight_confidence=intent_fight_confidence,
            written_fights=written_fights,
        )
        self.sessions: dict[str, GameState] = {}
        # Per session, in memory only: the last turn's spoken segments, for
        # meta.repeat, the last roll somebody at the table made, for meta.numbers,
        # whether the last turn had a roll a player could have spent something on,
        # for meta.again, and how far
        # meta.menu has named the actions of which node.
        self._last_spoken: dict[str, list[Segment]] = {}
        self._shown: dict[str, tuple[str, CheckResult]] = {}
        self._spendable: dict[str, bool] = {}
        self._menu_shown: dict[str, tuple[str, int]] = {}
        # The action each session waits for an answer about.
        self._pending: dict[str, _Pending] = {}
        # The one that this turn's line did not answer, which it may still say again.
        self._unanswered: dict[str, _Pending] = {}
        # What the visible state said after each session's last turn: the table knows it.
        self._told: dict[str, frozenset[str]] = {}
        # The turn each session is in the middle of, while a roll in it waits for its player,
        # and whether rolls wait at all: nobody can answer in a measurement or a walk.
        self._windows: dict[str, Waiting] = {}
        self.waits = True
        # Per session, in memory only: who each seat last talked to and who
        # last talked to the table (decision 32); a loaded session starts empty.
        self._seats: dict[str, Seats] = {}
        # Whom each player last aimed at in the encounter a session is in, and with what.
        self._aimed: dict[str, dict[str, Memory]] = {}
        # The turn in an encounter whose player has got nowhere, and by how many lines.
        self._nowhere: dict[str, tuple[tuple[int, int] | None, int]] = {}
        self.llm = llm
        self.tts = tts
        self.intent_llm = intent_llm
        self.journal = journal
        self.metering = metering
        # One lock per session: turns of a session run one after the other.
        self._locks: dict[str, asyncio.Lock] = {}

    def set_turn_options(
        self,
        *,
        wait_after_seconds: float | None,
        token_floor: int,
        tokenizer_percent: int,
        intent_min_confidence: float | None,
        intent_fight_confidence: FightConfidence | None,
        written_fights: bool,
    ) -> None:
        """Take the runtime profile's values that every turn reads.

        The constructor sets them, and the budget guard's switch sets them
        again from the fallback profile (``galdr.runtime.providers.turn_options``),
        so they change together with the models. Each is described under
        ``__init__``.
        """
        self.wait_after_seconds = wait_after_seconds
        self.token_floor = token_floor
        self.tokenizer_percent = tokenizer_percent
        self.intent_min_confidence = intent_min_confidence
        self.intent_fight_confidence = intent_fight_confidence
        if self.rules is not None:
            self.rules.book.written_fights = written_fights

    # ----- Session management -----

    def create_session(
        self, character_name: str = "Traveler", rng_seed: int | None = None,
        group: Mapping[str, Character] | None = None,
    ) -> GameState:
        """Start a session at the scenario's start node.

        Every session gets a dice seed, drawn at random when none is given,
        and the seed is logged so the session's dice can be replayed.

        Args:
            character_name: The player character's name.
            rng_seed: The dice seed, or None to draw one.
            group: The characters of a group that has played another package
                (``galdr.core.saves.group_party``); the ones that play in
                this package start as they were saved.

        Returns:
            The new session state.
        """
        seed = rng_seed if rng_seed is not None else secrets.randbits(32)
        state = GameState(rng_seed=seed)
        state.pc().name = character_name
        state.pc().stats = self.ruleset.default_scores()
        state.current_node_id = self.scenario.start_node
        if self.package is not None:
            state.game_version = self.scenario.version
        if self.rules is not None:
            self.rules.start(state, group)
        self.sessions[state.session_id] = state
        logger.info("New session: %s (%s), seed %d", state.session_id, character_name, seed)
        return state

    def resume(self, state: GameState) -> GameState:
        """Take in a saved session, so its turns can go on.

        What the engine keeps in memory only starts empty, also when the
        session was played on this engine before: the question that waits
        for an answer, whom each seat talks to, what ``meta.repeat`` says
        and how far the menu has come. A save from before the game had a
        ``party.yaml`` with one player character gives its character that id.
        A player character the game no longer has leaves the party, since
        nobody can play it. Which evening it is on, and whether the next one
        waits, is read from the game as it is now.

        Args:
            state: The loaded session.

        Returns:
            The session.

        Raises:
            CheckpointError: The save is from another major version of the
                game, lacks a player character of the game, or stands in an
                encounter the game has changed.
        """
        was, now = state.game_version, self.scenario.version
        if self.package is not None and was.partition(".")[0] != now.partition(".")[0]:
            raise CheckpointError(
                f"the save is from {f'version {was}' if was else 'an older version'} of "
                f"{self.scenario.id}, and this is version {now}; the story has changed too much "
                "to go on from it")
        actors = self.rules.book.store.actors if self.rules is not None else ()
        if len(actors) == 1 and list(state.party) == [PARTY_OF_ONE]:
            state.party = {actors[0]: state.pc()}
        if missing := [actor for actor in actors if actor not in state.party]:
            raise CheckpointError(
                f"the save has no player character {', '.join(missing)}, which the game now has")
        if actors:
            state.party = {actor: pc for actor, pc in state.party.items() if actor in actors}
        if self.rules is not None and (reason := lost(self.rules.book, state)):
            raise CheckpointError(f"the save stands in {reason}")
        if self.rules is not None:
            self.rules.book.store.fill(state)
            state.evening = self.rules.evening(state)
            following = self.rules.next_evening(state)
            state.next_evening = following.id if following is not None else ""
        self._empty_memory(state.session_id)
        self.sessions[state.session_id] = state
        return state

    def _empty_memory(self, session_id: str) -> None:
        """Empty what is kept in memory of a session from turn to turn."""
        for memory in (self._pending, self._unanswered, self._windows, self._seats, self._aimed,
                       self._nowhere, self._last_spoken, self._told, self._shown,
                       self._spendable, self._menu_shown):
            memory.pop(session_id, None)

    def begin_next_evening(self, state: GameState) -> bool:
        """Put a session whose evening is over at the start of the next one.

        The start signal then enters the evening's first scene, as it enters
        the game's own. The characters, the flags, the counters, the triggers
        that have fired and the places visited go along. What belonged to the
        table that night does not: the turns in the scene, the room the group
        came from, and what the narrator was told of the conversation.

        Args:
            state: The session, standing in a scene with ``end: evening``.

        Returns:
            Whether an evening waited; the session is left as it is when none did.
        """
        following = self.rules.next_evening(state) if self.rules is not None else None
        if following is None:
            return False
        state.evening, state.next_evening = following.id, ""
        state.current_node_id = self.rules.node_ids[following.start]
        state.started = False
        state.turns_in_node = 0
        state.room = state.previous_room = None
        state.dialog_history = []
        self._empty_memory(state.session_id)
        logger.info("Session %s begins the evening %s", state.session_id, following.id)
        return True

    def absent(self, names: Iterable[str]) -> list[str]:
        """The player characters whose players are away for the evening, by id.

        Args:
            names: What the players call them.

        Raises:
            TooFewError: Fewer players are left than the game takes.
            SeatingError: A name is no player character's, or nothing says how
                the character fights on its own.
        """
        if self.package is None:
            if names := list(names):
                raise SeatingError(f"no player character is called {names[0]}")
            return []
        party = self.package.compiled.party
        away: list[str] = []
        for name in names:
            actor = self.rules.named(name)
            if party is None or actor not in party.pcs:
                raise SeatingError(f"no player character is called {name}")
            if self.package.compiled.encounters and party.pcs[actor].tactics is None:
                raise SeatingError(f"{party.pcs[actor].name} has no tactics in party.yaml, so "
                                   "nobody can play the character in an encounter")
            if actor not in away:
                away.append(actor)
        if party is not None and away:
            least, left = self.package.compiled.game.players.min, len(party.pcs) - len(away)
            if left < least:
                raise TooFewError(f"the game takes at least {least} players, and {left} are left")
        return away

    def sit_down(self, state: GameState, away: Iterable[str] = ()) -> Segment | None:
        """Begin or go on with a session with the players who are here this evening.

        A player character whose player is away comes along (decision 29). In
        an encounter it plays by its own table in ``party.yaml``, its rolls
        never wait, and nobody can speak for it. What such a player said the
        last evening while a roll waited is not played. Who was away then
        has no bearing on this evening.

        Args:
            state: The session, new or resumed.
            away: Who is away, as ``absent`` gives them.

        Returns:
            What the announcer tells the group about it; None when everybody is here.
        """
        state.away = list(away)
        if not state.away:
            return None
        if (waiting := self._windows.get(state.session_id)) is not None:
            waiting.later = [event for event in waiting.later
                             if self.rules.named(event.seat) not in state.away]
        words = self.lang.words
        return self._to_the_table(state, "away_tonight", names=words.join(
            [state.party[actor].name for actor in state.away], words.and_))

    def stand_in(self, state: GameState) -> InputEvent | None:
        """The input for a player character the session waits for whose player is away.

        A session can have been saved while it waited for somebody who is
        not here this evening. While it is played nobody away is waited for.

        Returns:
            What the character's table chooses in an encounter, or what lets
            its roll go; None when the session waits for no such character.
        """
        waiting = self._windows.get(state.session_id)
        if waiting is not None:
            if waiting.roll is None or waiting.roll.by not in state.away:
                return None
            meant = Meant.ENGINE_ROLLS if waiting.roll.phase == "dice" else Meant.GO
            return InputEvent.say("").model_copy(update={
                "seat": waiting.roll.by, "meant": meant})
        if self.rules is None or state.mode is None or state.mode.seat not in state.away:
            return None
        return InputEvent.choose(self.rules.stand_in(state, state.current_node_id)).model_copy(
            update={"seat": state.mode.seat, "confirmed": True})

    def _from_the_table(self, state: GameState, event: InputEvent) -> InputEvent:
        """An input with the seat it has at this evening's table.

        Nobody speaks for a player character whose player is away, and with
        one player left every line is theirs.
        """
        if not state.away or event.kind == InputKind.SIGNAL or self.rules is None \
                or event == self.stand_in(state):
            return event
        named, seated = self.rules.named(event.seat), state.seated
        if named in state.away or (named is None and len(seated) == 1):
            return event.model_copy(update={"seat": seated[0] if len(seated) == 1 else ""})
        return event

    def waiting_turn(self, session_id: str) -> dict[str, Any] | None:
        """A turn whose roll waits and can no longer be stopped, as a save keeps it.

        What led to such a roll has been told and stands, although the
        session is as it was before the turn. A roll that its player can
        still stop has decided nothing, and gives None.
        """
        waiting = self._windows.get(session_id)
        if waiting is None or waiting.roll is None or waiting.roll.stoppable:
            return None
        return _WAITING.dump_python(waiting, mode="json")

    def wait_again(self, state: GameState, kept: dict[str, Any]) -> None:
        """Let a resumed session wait for the roll that ``waiting_turn`` kept.

        Raises:
            CheckpointError: The turn cannot be read.
        """
        try:
            waiting = _WAITING.validate_python(kept)
        except ValidationError as exc:
            raise CheckpointError(f"the turn that waits for a roll cannot be read: {exc}") from exc
        waiting.player_index = len(state.dialog_history)
        state.record_dialog("player", waiting.player_line, node_id=state.current_node_id,
                            seat=waiting.event.seat)
        self._windows[state.session_id] = waiting

    def waits_for_roll(self, session_id: str) -> bool:
        """Whether a roll waits for its player in a session."""
        return session_id in self._windows

    def get_session(self, session_id: str) -> GameState | None:
        return self.sessions.get(session_id)

    def available_actions(
        self, state: GameState, node: NarrativeNode, seat: str = ""
    ) -> list[NodeAction]:
        """The node's actions on offer: by the package's rules, or the node's conditions.

        Args:
            state: The session state.
            node: The node.
            seat: Who would act, for a package's ``speaker``; the cast member
                the seat now talks to is the package's ``addressee``.

        Returns:
            The actions, in the node's order.
        """
        if self.rules is None:
            return node.get_available_actions(state)
        seats = self._seats.get(state.session_id, Seats())
        addressee = seats.addressee(
            self._seat_key(state, seat), "", self.rules.addressees(node.id))
        return self.rules.available(state, node, seat, addressee)

    def ways(self, state: GameState, node: NarrativeNode, seat: str = "") -> list[NodeAction]:
        """The rooms the group can walk to now, as choices beside the scene's actions."""
        if self.rules is None:
            return []
        return [NodeAction(
            id=f"{WALK_ID}{node_id}", label=self.lang.text("engine_lines.go_to", room=room.name),
            description=", ".join(room.spoken_aliases),
        ) for node_id, room in self.rules.rooms_near(state, node.id, seat).items()]

    def who_speaks(self, state: GameState, event: InputEvent) -> list[str]:
        """The player characters to choose between when a line says for none of several.

        The seat says who speaks: a button at the table, ``Name:`` in the text
        runner. An action's check and its effects need to know, and the engine
        never guesses. A meta command that the engine answers needs no name, unless it asks
        how the speaker is, nor does what is said while a roll waits: it is then its player's.
        One whose player is away says nothing, so a line for it is for none.

        Args:
            state: The session.
            event: A player's line or choice.

        Returns:
            Their names, or an empty list when the input can be played as it is.
        """
        seated = state.seated
        if self.rules is None or len(seated) < 2 or state.session_id in self._windows \
                or self.rules.named(event.seat) in seated or event == self.stand_in(state) \
                or (meta := self._meta_command(state, event)) in ANSWERED_META \
                and meta != "meta.status_self":
            return []
        return [state.party[actor].name for actor in seated]

    def expects(self, state: GameState, seat: str = "") -> Expected:
        """What the group may well say next, for a speech recognizer to listen for.

        Args:
            state: The session.
            seat: Who is about to speak, when a button says so.

        Returns:
            The names and phrases, each once; nothing for a scenario file.
        """
        if self.rules is None:
            return Expected()
        node = self.scenario.nodes[state.current_node_id]
        pack = self.lang.pack
        said = [*self.rules.spoken_names(state, node.id), *pack.yes_words, *pack.no_words,
                *(phrase for key in (*SAID_ALONE, "meta.inspiration_words")
                  for phrase in self.lang.phrases(key))]
        waits = state.session_id in self._windows or state.session_id in self._pending
        event = InputEvent.say("-").model_copy(update={"seat": seat})
        return Expected(
            phrases=list({normalize_phrase(phrase): phrase for phrase in reversed(said)}.values())[::-1],
            free_line=not waits and self._takes_any_line(state, node, event) is not None)

    def speaker_in(self, line: str) -> str:
        """The one player character an answer to "who says that?" names, by id.

        Args:
            line: The answer, such as ``Hanna`` or ``It was Hanna``.

        Returns:
            The id; empty when the line names nobody, or several.
        """
        party = self.package.compiled.party if self.package is not None else None
        if party is None:
            return ""
        named = named_members(
            line, {actor: [pc.name, *pc.spoken_aliases] for actor, pc in party.pcs.items()})
        return named[0] if len(named) == 1 else ""

    def line(self, state: GameState, key: str, **slots: Any) -> Segment:
        """A line of the engine's own that a client says between turns.

        Args:
            state: The session.
            key: The line's key under ``engine_lines`` in the language package.
            slots: What the line's slots hold.

        Returns:
            The line, in the voice of the scene the session stands in.
        """
        return self._engine_segment(self.scenario.nodes[state.current_node_id],
                                    self.lang.text(f"engine_lines.{key}", **slots))

    def where(self, state: GameState) -> list[Segment]:
        """Where a resumed session stands, for the group to hear before it goes on.

        Returns:
            The written opening of the scene, as the session makes it now. In
            an encounter whose turn it is and how each player character is
            come after it, and then a roll that waits, unless what is waited
            for is somebody whose player is away. A package only; a scenario
            file has nothing here.
        """
        node = self.scenario.nodes[state.current_node_id]
        if self.rules is None:
            return []
        said = [
            Segment(source=SegmentSource.AUTHORED, node_id=node.id, speaker=voice.character_name,
                    voice=voice, text=text)
            for voice, written in self._opening_lines(node)
            if (text := self.rules.opening(state, node.id, written).strip())
        ]
        if state.mode is not None and state.mode.seat in state.party:
            said += [self._engine_segment(node, self._how_it_stands(state, node, meta, ""))
                     for meta in ("meta.status_all", "meta.whose_turn")
                     if meta != "meta.whose_turn" or state.mode.seat not in state.away]
        waiting = self._windows.get(state.session_id)
        if waiting is not None and (waiting.roll is None or waiting.roll.by not in state.away):
            said += [Segment(source=SegmentSource.AUTHORED, node_id=line.node_id,
                             kind=SegmentKind.ANNOUNCER, speaker=line.voice.character_name,
                             voice=line.voice, text=line.text)
                     for line in waiting.lines if not line.cue]
        self._last_spoken[state.session_id] = said
        return said

    def roll_call(self, state: GameState) -> Segment | None:
        """What the announcer tells the group before it begins: how a misheard roll is stopped.

        Returns:
            The line, or None in a game where no roll waits to be stopped.
        """
        announcer = self.package.compiled.game.announcer if self.package is not None else None
        if announcer is None or announcer.confirm.mode == "none":
            return None
        key = "roll_call_dice" if announcer.physical_dice else "roll_call_wait"
        return self._to_the_table(state, key)

    def _to_the_table(self, state: GameState, key: str, **slots: Any) -> Segment:
        """A line of the engine's own in the announcer's voice."""
        assert self.package is not None
        voice = self.package.announcer(state.current_node_id, self.lang.text("announcer.name"))
        return self.line(state, key, **slots).model_copy(update={
            "kind": SegmentKind.ANNOUNCER, "speaker": voice.character_name, "voice": voice})

    def _seat_key(self, state: GameState, seat: str) -> str:
        """What a seat is known by between turns: its player character, however it was written.

        Without a name it is the party's only character. A name that is no
        player character's counts as it is written, case and punctuation aside.
        """
        if self.rules is None:
            return seat
        named = self.rules.named(seat)
        if named is None and not seat.strip() and len(state.party) == 1:
            named = next(iter(state.party))
        return named if named is not None else normalize_phrase(seat)

    def _addressee(self, state: GameState, node: NarrativeNode, event: InputEvent) -> str | None:
        """Who a line talks to, which the seat then remembers (decision 32)."""
        if self.rules is None:
            return None
        seats = self._seats.setdefault(state.session_id, Seats())
        seat, present = self._seat_key(state, event.seat), self.rules.addressees(node.id)
        if self._briefed and event.addressee not in present \
                and not named_members(event.text, present) \
                and called_on(event.text, self.rules.others(node.id, seat)):
            return None  # it is for another player, or for somebody who is not here
        addressee = event.addressee if event.addressee in present \
            else seats.addressee(seat, event.text, present)
        if addressee is not None:
            seats.talked_to(seat, addressee)
        return addressee

    def _hear_openings(self, state: GameState, beats: list[_Beat]) -> None:
        """Remember the cast members who talk to the table in the openings about to be read.

        This is part of step 4, so they count as having spoken before the
        opening is told. One whose segment came out empty counts too, so
        that no wording decides whom the table talks to.
        """
        if self.rules is None:
            return
        for beat in beats:
            if beat.kind != "opening":
                continue
            present = self.rules.addressees(beat.node.id)
            for voice, _ in self._opening_lines(beat.node):
                for member, names in present.items():
                    if names[0] == voice.character_name:
                        self._seats.setdefault(
                            state.session_id, Seats()).spoke_to_the_table(member)

    def _walk(self, state: GameState, node: NarrativeNode, event: InputEvent) -> str | None:
        """Where a line walks the group, if it is a walk (decision 38).

        The probe runs after the meta probe and before ``match: any`` and the
        matcher, and asks no model. A line that names an available action
        exactly (``match_exact``) is left to the matcher, whatever room it
        names. Any seat can walk the group, and the whole group goes. A
        replayed walk (``InputEvent.walk_to``) is not read again.

        Returns:
            The node the walk reaches, an empty string for a walk to a room
            that is not among the scene's exits (the scene's rule for
            unmatched input answers it), or None when the line is no walk.
        """
        if self.rules is None:
            return None
        if event.walk_to:
            return event.walk_to if event.walk_to in self.rules.ways_out(node.id) else ""
        if event.kind == InputKind.CHOOSE and (event.action_id or "").startswith(WALK_ID):
            chosen = event.action_id.removeprefix(WALK_ID)
            return chosen if chosen in self.rules.ways_out(node.id) else ""
        if event.kind != InputKind.SAY or not event.match_input or not event.text.strip():
            return None
        available = self.available_actions(state, node, event.seat)
        if match_exact(event.text, available) is not None:
            return None
        walk, target = self.rules.walk(state, node.id, event.text, [a.id for a in available])
        if not walk:
            return None
        return target or ""

    def _revisit(self, state: GameState, node: NarrativeNode) -> bool:
        """Whether a package's scene has been told before: its opening is said only once."""
        if self.package is None:
            return False
        place = state.world.locations.get(node.id)
        return place is not None and place.entries > 1

    def _takes_any_line(
        self, state: GameState, node: NarrativeNode, event: InputEvent
    ) -> NodeAction | None:
        """The action that takes a line without matching, if any (decision 36).

        An action with ``match: any`` takes a line that is not empty when it
        is the speaker's only available action. The meta probe has already
        run, so a meta command never reaches it.
        """
        if self.rules is None or not event.text.strip():
            return None
        available = self.available_actions(state, node, event.seat)
        if len(available) == 1 and self.rules.matches_any(state, node.id, available[0].id):
            return available[0]
        return None

    def _can_enter(self, state: GameState, node: NarrativeNode, seat: str = "") -> bool:
        """Whether the node lets the session in: by the package's rules, or its conditions."""
        if self.rules is None:
            return node.can_enter(state)
        return self.rules.can_enter(state, node.id, seat)

    def _speaker_name(self, state: GameState, seat: str) -> str:
        """The name a player's line goes under in a prompt.

        The player character the seat names, else the seat as given; without
        a seat the party's only character, else the language package's word
        for a player.
        """
        if self.rules is not None and (actor := self.rules.named(seat)) is not None:
            return state.party[actor].name
        if seat:
            return seat
        if len(state.party) == 1:
            return state.pc().name
        return self.lang.text("prompt.headings.player")

    def _arriving(self, state: GameState, seat: str) -> str:
        """Who arrives in a scene: the only player character, or the whole party by name."""
        if len(state.party) == 1:
            return self._speaker_name(state, seat)
        words = self.lang.words
        return words.join([pc.name for pc in state.party.values()], words.and_)

    def _take_output(
        self, output: TurnOutput, node_id: str, result: TurnResult
    ) -> tuple[list[str], list[WrittenLine], list[WrittenLine]]:
        """What a package's effects left: the changes in words and the lines to say.

        A guard event is added to the result for each written line whose
        player text broke a guard, and a save makes the turn a checkpoint. The
        dice rolled for anything but a check, and the encounter that ended,
        are added too.

        Args:
            output: What the effects left.
            node_id: The node they ran in.
            result: The turn result.

        Returns:
            The changes in words, in order, the written lines, and those of
            the exit an encounter ended by.
        """
        for kind, sentence in output.guards:
            result.guard_events.append(
                GuardEvent(kind=kind, node_id=node_id, sentence=sentence, player_text=True)
            )
        if output.saved:
            result.checkpoint = True
        result.rolls += [NamedRoll(name=roll.name, sides=roll.sides, faces=list(roll.faces),
                                   source=roll.source)
                         for roll in output.rolls]
        if output.left is not None:
            result.left.append(output.left)
        if output.shown is not None:
            self._shown[result.session_id] = output.shown
        return ([self._describe(event) for event in output.events],
                self._written(output.lines, node_id), self._written(output.closing, node_id))

    def _written(self, lines: list[SpokenLine], node_id: str) -> list[WrittenLine]:
        """The lines the effects said, each in the voice of who says it in a node."""
        assert self.package is not None
        name = self.lang.text("announcer.name")
        return [
            WrittenLine(node_id=node_id, voice=self.package.announcer(node_id, name)
                        if not line.cast else self.package.voice(node_id, line.cast),
                        text=line.text, history=line.history, player_text=line.player_text,
                        announced=line.announced, last=line.last, cue=line.cue)
            for line in lines
        ]

    @property
    def listen_line(self) -> str:
        """The line that asks for the next input: the scenario's, else the language's."""
        if self.scenario.listen_line is not None:
            return self.scenario.listen_line
        return self.lang.text("engine_lines.listen")

    @property
    def fallback_line(self) -> str:
        """The line said in place of a stopped sentence or a failed narrator.

        The scenario's ``fallback_line`` when it writes one, else the
        language package's ``engine_lines.fallback``. An empty line from the
        scenario means silence.
        """
        if self.scenario.fallback_line is not None:
            return self.scenario.fallback_line
        return self.lang.text("engine_lines.fallback")

    # ----- The turn -----

    async def process_turn(
        self,
        session_id: str,
        event: InputEvent,
        sink: SegmentSink | None = None,
        clock: TurnClock | None = None,
    ) -> TurnResult:
        """Run one turn: resolve it, write it to the session, then narrate it.

        A ``say`` or ``choose`` input is a player turn. The ``start`` signal
        enters the session's current node once; on a session that has started
        it only reads the current scene, like ``read_turn``. Once the session
        stands on an end node it takes no more player input: a ``say`` or
        ``choose`` is answered like a read, with ``ended`` set. Turns of one
        session never overlap: a second input waits until the first turn,
        narration included, has finished. With a journal, every turn that ran
        is written to it as one line; a read is not.

        In a game with an announcer the roll a player chose to make waits
        when it has been read back (``TurnResult.window``). The next input is
        then an answer to it (``galdr.core.window``), and the signal
        ``window_closed`` says that nobody spoke.

        With a sink, each segment is handed to it as it comes: an authored
        segment with its text, a generated one with an iterator of guarded
        sentences that drives the narrator model as the sink reads it.
        Without a sink the engine reads the narration itself. An exception in
        the sink, such as a speech synthesis failure, is logged and the turn
        still returns its result.

        The turn runs on a clock that marks when its parts were done
        (``TurnTiming``); the sink marks the speech parts with
        ``galdr.runtime.metering.mark``. Every turn that ran is logged as one
        ``[TURN]`` line of JSON with its timing and usage and without the
        player's words, and with metering its cost is counted and the budget
        guard asked.

        Args:
            session_id: The session.
            event: The input.
            sink: The consumer of speech while the turn runs, or None.
            clock: The turn's clock, started when the input was done; None
                starts one now. The voice loop starts it when the speech
                recognizer returns, with the seconds it listened.

        Returns:
            The turn's resolution, segments and events. ``error`` is set and
            nothing changed when the session or its node does not exist.
        """
        state = self.get_session(session_id)
        if state is None:
            return TurnResult(session_id=session_id, event=event, error=SESSION_NOT_FOUND)
        clock = clock or TurnClock()
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            from_node = state.current_node_id
            with running(clock):
                result = await self._run_turn(state, self._from_the_table(state, event), sink)
            result.usage.stt_seconds = clock.heard_seconds
            if clock.billed is not None:
                result.usage.tts_characters = clock.billed
            result.timing = clock.timing()
            if result.ran:
                await self._record(result, state, from_node)
            return result

    async def match_input(
        self, session_id: str, text: str, seat: str = ""
    ) -> tuple[TurnResolution, TurnUsage]:
        """Match a line to an action in the session's node without playing the turn.

        The same matching a turn runs (exact match, the intent model, the
        word matcher), and nothing else: no roll, no move, no narration, and
        the session is left as it was. ``galdr eval`` uses it to measure the
        intent model on labelled lines.

        Args:
            session_id: The session, standing on the node to match in.
            text: The player's line.
            seat: Who spoke, or empty for the player character.

        Returns:
            A resolution with the matched action or None, the method that
            decided and the confidence, whose ``node_id`` is the node; and
            the usage, which holds the intent call when there was one.

        Raises:
            KeyError: The session or its node does not exist.
        """
        state = self.sessions[session_id]
        node = self.scenario.get_node(state.current_node_id)
        if node is None:
            raise KeyError(state.current_node_id)
        event = InputEvent.say(text).model_copy(update={"seat": seat})
        result = TurnResult(session_id=session_id, event=event)
        action, method, confidence, declined = await self._match_action(
            text, node, state, result
        )
        resolution = TurnResolution(
            action=action, method=method, confidence=confidence, declined=declined,
            from_node=node.id, node_id=node.id,
        )
        return resolution, result.usage

    async def _record(self, result: TurnResult, state: GameState, from_node: str) -> None:
        """Meter the turn, log its ``[TURN]`` line and append it to the journal.

        A failure here is logged, never raised: the turn is already applied
        to the session, so an exception would make a client send the same
        input again and apply it twice.

        Args:
            result: The finished turn.
            state: The session state after the turn.
            from_node: The node the turn started in.
        """
        record = record_turn(result, state, from_node)
        if self.metering is not None:
            try:
                self.metering.observe(record)
            except Exception as exc:
                logger.error("Metering failed for %s: %s", result.session_id, exc)
        logger.info("%s", turn_line(record))
        if self.journal is None:
            return
        try:
            await self.journal.append(record)
        except Exception as exc:
            logger.error("Journal write failed for %s: %s", result.session_id, exc)

    def read_turn(self, session_id: str) -> TurnResult:
        """Describe the session's current scene without changing anything.

        Args:
            session_id: The session.

        Returns:
            A result with no segments, the current node, its available
            actions and whether it is an end node.
        """
        event = InputEvent.start()
        state = self.get_session(session_id)
        if state is None:
            return TurnResult(session_id=session_id, event=event, error=SESSION_NOT_FOUND)
        result = TurnResult(session_id=session_id, event=event)
        return self._finish(state, result, time.perf_counter())

    async def _run_turn(
        self, state: GameState, event: InputEvent, sink: SegmentSink | None
    ) -> TurnResult:
        """The body of ``process_turn`` for a session that exists."""
        start_time = time.perf_counter()
        result = TurnResult(session_id=state.session_id, event=event)
        telling = await self.resolve_input(state, event, result)
        if result.error:
            return result
        await self._tell(state, telling, result, sink)
        return self._finish(state, result, start_time, telling.remember)

    async def resolve_input(
        self, state: GameState, event: InputEvent, result: TurnResult
    ) -> Telling:
        """Steps 1 to 4: read the input, resolve it and write it to the session.

        Everything that decides where the game stands is written here, whom
        each seat talks to included: what is told after it adds only to the
        dialog history and to what ``meta.repeat`` says again, and no rule
        reads those two. ``process_turn`` calls this and then tells the turn;
        the prover (``galdr.prove``) calls it without the telling, so both
        play the same game.

        Args:
            state: The session state; it is changed in place.
            event: The input.
            result: The turn result, filled in with what the turn decided.

        Returns:
            What the turn has left to say.
        """
        step_times = result.step_latencies

        if event.lat is not None:
            state.player_lat = event.lat
            state.player_lon = event.lon

        node = self.scenario.get_node(state.current_node_id)
        if node is None:
            logger.error("Session %s stands on node %r, which the scenario does not have",
                         state.session_id, state.current_node_id)
            result.error = NODE_NOT_FOUND
            return Telling()

        if event.kind != InputKind.SIGNAL and node.id in self.scenario.end_nodes:
            logger.info("Input after the end in %s ignored (session %s)", node.id, state.session_id)
            return Telling()
        waiting = self._windows.get(state.session_id)
        if waiting is not None and event.signal != Signal.START:
            return self._in_window(state, node, waiting, event, result)
        if event.kind == InputKind.SIGNAL:
            if event.signal != Signal.START or state.started:
                return Telling()
            state.started = True
            t0 = time.perf_counter()
            legs = [self._apply_entry(state, _Leg(node, _LegCause.START), result)]
            legs += self._follow_auto(state, node, result)
            if self.rules is not None and self.rules.begins_later(state):
                self._after_turn(state, legs, result, [], self.rules.after_a_line, [])
            written = self._says_written(state, legs)
            beats = _last_said([self._leg_beat(state, leg, written) for leg in legs])
            self._hear_openings(state, beats)
            step_times["mechanics"] = (time.perf_counter() - t0) * 1000
            mark("steps")
            return Telling(beats)
        pending = self._pending.get(state.session_id)
        self._unanswered.pop(state.session_id, None)
        taken = no = None
        may_answer = pending is not None and self._may_answer(state, node, pending, event.seat)
        if may_answer:
            taken = self._answered(pending, event) if pending.which is None \
                else self._told_which(state, node, pending.which, pending.text, event)
        refuses = event.kind == InputKind.SAY and self._says_no(event.text)
        if taken is None and pending is not None:
            self._unanswered[state.session_id] = pending
            if self._seat_key(state, event.seat) != pending.seat and not (may_answer and refuses):
                pending = None
        if taken is not None:
            if self._pending[state.session_id] is pending:  # and not a question more
                del self._pending[state.session_id]
            event = result.event = taken
        elif event.refused or (pending is not None and refuses
                               and not (pending.which is not None
                                        and self._says_more(state, node, event))):
            self._pending.pop(state.session_id, None)
            self._unanswered.pop(state.session_id, None)  # what follows a no is no yes to it
            no = TurnResolution(
                method="no", from_node=node.id, node_id=node.id,
                stopped=pending.action_id if pending is not None else "")
            more = "" if event.refused or state.mode is not None else self._after_no(event.text)
            if not more:
                state.record_dialog("player", event.text, node_id=node.id, seat=event.seat)
                return self._dropped(node, no, result)
            refusal, event = event, event.model_copy(update={"text": more, "answer": event.text})
            result.event = event
        elif pending is not None and self._meta_command(state, event) not in ANSWERED_META:
            del self._pending[state.session_id]
        if event.meant == Meant.WRONG_SEAT:
            result.heard = WindowLine(meant=event.meant, text=event.text, seat=event.seat)
            return self._answer(node, "inspiration_wrong_seat")
        meta = self._meta_command(state, event)
        if meta in ANSWERED_META:
            return Telling(said=self._meta_answer(state, node, meta, event.seat), remember=False)
        if meta in UNMATCHED_META:
            event = event.model_copy(update={"match_input": False})
            result.event = event
        player_line = event.answer or self._player_line(state, event, node)
        player_index = len(state.dialog_history)
        state.record_dialog("player", player_line, node_id=node.id, seat=event.seat)
        read = await self._read(state, node, event, result)
        if no is not None and no.stopped and self._same_again(state, read, no.stopped):
            read = Read(method="none")
        if read.action is None and not (read.asked or read.walk_to or read.stopped):
            if self._asks_menu(node, event):
                state.dialog_history.pop()
                return Telling(said=self._meta_answer(state, node, "meta.menu", event.seat),
                               remember=False)
            if no is not None:
                result.event = refusal
                return self._dropped(node, no, result)
        if read.method == "talk":
            result.resolution = TurnResolution(
                method=read.method, from_node=node.id, node_id=node.id)
            return Telling()
        late = self._gets_nowhere(state, node, event, read)
        if late == "pass":
            read = Read(action=self._gives_up(state, node, event.seat), method="patience")
        if read.said:  # the rest of the line is a turn of its own, once this one is played
            event = result.event = event.model_copy(update={"text": read.said})
            if not event.answer:
                player_line = state.dialog_history[-1].text = read.said
        let_go = self.lang.text("engine_lines.turn_let_go", name=self._speaker_name(
            state, event.seat)) if late == "pass" else ""
        telling = self._play_on(state, node, Waiting(
            event=event, read=read, player_line=player_line, player_index=player_index,
            desk=Desk(declared=read.action.label if read.action is not None else "",
                      confirm=self._confirm(), physical=self._physical(),
                      narration=self.rules.book.narration if self.rules is not None else None),
            away=list(state.away),
        ), result)
        if let_go and telling.beats is not None:
            telling.beats.insert(0, self._aside(node, let_go))
        elif late == "menu":
            for segment in self._meta_answer(state, node, "meta.menu", event.seat):
                if telling.beats is None:
                    telling.said.append(segment)
                else:
                    telling.beats.append(self._aside(node, segment.text))
        return telling

    def _same_again(self, state: GameState, read: Read, stopped: str) -> bool:
        """Whether what follows a no was read as the very action it stopped, which is let go."""
        asked = self._pending.get(state.session_id)
        if read.asked and asked is not None and asked.action_id == stopped:
            del self._pending[state.session_id]
            return True
        return read.action is not None and read.action.id == stopped

    def _dropped(self, node: NarrativeNode, no: TurnResolution, result: TurnResult) -> Telling:
        """Answer a no to the engine's question, which is no turn."""
        result.resolution = no
        return Telling(said=[self._engine_segment(node, self.lang.text("engine_lines.confirm_no"))])

    @staticmethod
    def _aside(node: NarrativeNode, text: str) -> _Beat:
        """A line of the engine's own among a turn's, which the dialog history does not keep."""
        return _Beat(node=node, kind="lines", lines=[WrittenLine(
            node_id=node.id, voice=node.voice, text=text, history="")])

    def _gets_nowhere(self, state: GameState, node: NarrativeNode, event: InputEvent,
                      read: Read) -> str:
        """What is done about a line that nothing comes of in a player's turn in an encounter.

        The encounter's ``patience`` says after how many of them. A question
        which of several was meant neither counts nor begins the count again.

        Returns:
            ``menu`` when the player is to hear what they can do, ``pass``
            when the turn goes on without them, and nothing otherwise.
        """
        patience = self.rules.patience(state) if self.rules is not None else None
        if patience is None or event.kind != InputKind.SAY or not event.match_input \
                or not self._still_acts(state, event.seat) or state.session_id in self._pending:
            return ""
        turn = self._acting(state)
        if read.action is not None and read.action.id not in self.rules.barred(
                state, node.id, event.seat):
            self._nowhere.pop(state.session_id, None)
            return ""
        counted, lines = self._nowhere.get(state.session_id, (None, 0))
        lines = lines + 1 if counted == turn else 1
        self._nowhere[state.session_id] = turn, lines
        if patience.pass_after is not None and lines >= patience.pass_after \
                and self._gives_up(state, node, event.seat) is not None:
            return "pass"
        return "menu" if lines == patience.menu_after else ""

    def _gives_up(self, state: GameState, node: NarrativeNode, seat: str) -> NodeAction | None:
        """What gives up the turn of the player an encounter waits for, when they can choose it."""
        assert self.rules is not None
        ident = self.rules.giving_up(state, node.id)
        return next((one for one in self.available_actions(state, node, seat) if one.id == ident),
                    None)

    def _confirm(self) -> str:
        """How a roll the player chose waits when it has been read back."""
        announcer = self.package.compiled.game.announcer if self.package is not None else None
        return announcer.confirm.mode if announcer is not None and self.waits else "none"

    def _physical(self) -> frozenset[str]:
        """The kinds of check whose die the players roll themselves."""
        announcer = self.package.compiled.game.announcer if self.package is not None else None
        if announcer is None or not self.waits:
            return frozenset()
        return frozenset(announcer.physical_dice or ())

    def _play_on(self, state: GameState, node: NarrativeNode, waiting: Waiting,
                 result: TurnResult) -> Telling:
        """Play a player's turn to its end, or to a roll that waits for its player."""
        acting, here = self._acting(state), state.away
        state.away = waiting.away
        try:
            resolution, legs = self._resolve_turn(state, node, waiting, result)
        except Waits as asked:
            return self._read_back(state, node, waiting, asked, result)
        finally:
            state.away = here
        mark("steps")
        result.resolution = resolution
        result.next = waiting.later
        if resolution.asked:
            self._spendable.pop(state.session_id, None)  # "again" is about the question now
            return Telling(said=[self._engine_segment(node, resolution.asked)])
        if resolution.ordered:
            if waiting.read.rest:
                self._go_on(state, waiting, node, result, acting)
            return Telling(said=[self._engine_segment(node, resolution.ordered)])
        self._spendable[state.session_id] = waiting.desk.spendable
        beats = _last_said(self._turn_beats(state, legs, resolution))
        if waiting.read.rest:
            undone = self._go_on(state, waiting, legs[-1].node, result, acting)
            # Before what the others did and before the next one is called, who would else
            # take it for theirs.
            calls = bool(beats) and beats[-1].kind == "lines" and all(
                line.last for line in beats[-1].lines)
            place = next((number for number, beat in enumerate(beats, 1) if beat.kind == "reply"),
                         len(beats) - calls)
            beats[place:place] = undone
        if self._briefed and legs[-1].node.id != node.id and state.session_id in self._seats:
            self._seats[state.session_id].forget()
        self._hear_openings(state, beats)
        return Telling(beats, player_line=waiting.player_line, player_index=waiting.player_index)

    def _go_on(self, state: GameState, waiting: Waiting, node: NarrativeNode,
               result: TurnResult, acting: tuple[int, int] | None) -> list[_Beat]:
        """Take up the rest of a line whose first declaration has been played.

        It is the next input while the turn it was said in goes on. When that
        turn is over the player hears that the rest was not done, also when
        everyone else has acted and it is theirs again; when the encounter is
        over it is forgotten.

        Args:
            state: The session.
            waiting: The line.
            node: The node the turn ended on.
            result: The turn's result.
            acting: Whose turn in the encounter it was when the line was said.
        """
        if acting is not None and acting == self._acting(state) and not result.left:
            self._aim(state, waiting.event.seat).rest = waiting.read.rest
            result.next = [InputEvent.say(waiting.read.rest).model_copy(update={
                "seat": waiting.event.seat}), *waiting.later]
        elif state.mode is not None and not result.left and waiting.read.rest_told:
            return [self._aside(node, self.lang.text(
                "engine_lines.rest_undone",
                name=self._speaker_name(state, waiting.event.seat)))]
        return []

    def _read_back(self, state: GameState, node: NarrativeNode, waiting: Waiting, asked: Waits,
                   result: TurnResult) -> Telling:
        """Say what is about to be rolled, and keep the turn until its player has answered.

        The session is as it was before the turn. While the player can still
        stop the roll nothing of the turn has happened, and what it has said
        before the read-back is said once it goes on. Before a roll that
        cannot be stopped it is said here, so that a blow lands before the
        roll it forced.
        """
        read, new, heard = waiting.read, asked.lines[asked.since:], waiting.desk.heard
        assert read.action is not None
        before = [] if asked.roll.stoppable else [
            line for line in asked.lines[:asked.since] if line.number not in heard]
        heard |= set(range(asked.since if asked.roll.stoppable else 0, len(asked.lines)))
        waiting.roll = asked.roll.model_copy(
            update={"action": read.action.id if asked.roll.stoppable else ""})
        waiting.lines = self._written(new, node.id)
        self._windows[state.session_id] = waiting
        if asked.shown is not None and not asked.roll.stoppable:
            self._shown[state.session_id] = asked.shown
        result.resolution = TurnResolution(
            action=read.action, method=read.method, confidence=read.confidence,
            from_node=node.id, node_id=node.id, addressee_id=read.addressee or "",
            asked=" ".join(line.text for line in new))
        return Telling([_Beat(node=node, kind="lines",
                              lines=[*self._written(before, node.id), *waiting.lines])])

    def _in_window(self, state: GameState, node: NarrativeNode, waiting: Waiting,
                   event: InputEvent, result: TurnResult) -> Telling:
        """Take what is said while a roll waits, by what it means (``galdr.core.window``).

        None of it is a turn, and none of it enters the dialog history. The
        turn that is played on, or stopped, is the one that asked for the roll.
        """
        assert waiting.roll is not None
        meta = self._meta_command(state, event)
        by = self._seat_key(state, event.seat) if event.seat.strip() else waiting.roll.by
        if waiting.roll.phase == "dice":
            return self._at_die(state, node, waiting, event, result, by, meta)
        meant = event.meant or hear(self.lang, waiting.roll, event, own=by == waiting.roll.by,
                                    command=meta in ANSWERED_META, asked=waiting.asked)
        if meant == Meant.NEXT and waiting.roll.use in waiting.desk.physical \
                and self.lang.face(event.text) is not None:
            meant = Meant.GO  # rolled before anybody asked: the announcer asks now
        result.heard = WindowLine(meant=meant, text=event.text, seat=event.seat, roll=waiting.roll)
        match meant:
            case Meant.LATER:
                waiting.later.append(event)
                return Telling()
            case Meant.WRONG_SEAT:
                waiting.later.append(event.model_copy(update={"meant": meant}))
                return Telling()
            case Meant.NOTHING:
                return Telling()
            case Meant.ASK:
                waiting.asked = True
                return self._answer(node, "inspiration_question")
            case Meant.SPEND if waiting.roll.inspiration != "held":
                waiting.asked = False
                return self._answer(node, f"inspiration_{waiting.roll.inspiration}")
            case Meant.AGAIN:
                waiting.asked = False
                return Telling([_Beat(node=node, kind="lines", lines=waiting.lines)])
            case Meant.COMMAND:
                return Telling(said=self._meta_answer(state, node, meta, event.seat.strip() or by)
                               if meta is not None else [], remember=False)
            case Meant.NEXT:
                # Nobody is asked again who said it.
                waiting.later.append(event if event.seat.strip() or len(state.party) < 2
                                     else event.model_copy(update={"seat": by}))
        del self._windows[state.session_id]
        waiting.asked = False
        result.event = waiting.event
        if meant == Meant.STOP:
            assert waiting.read.action is not None
            waiting.read = Read(method="wait", stopped=waiting.read.action.id)
            waiting.desk.spendable = False  # nothing was rolled
        else:
            waiting.desk.let_go += 1
            if meant == Meant.SPEND:
                waiting.desk.spends.add(waiting.desk.let_go)
        return self._play_on(state, node, waiting, result)

    def _at_die(self, state: GameState, node: NarrativeNode, waiting: Waiting, event: InputEvent,
                result: TurnResult, by: str, meta: str | None) -> Telling:
        """Take what is said while the announcer waits for a die that a player rolls.

        Only a face, or having the engine roll, takes the turn further. A
        signal never does, so nobody's silence rolls the die.
        """
        roll = waiting.roll
        assert roll is not None and self.lang.pack.dice is not None
        if event.meant is None or event.kind == InputKind.SIGNAL:
            meant, face = hear_die(self.lang, roll, event, own=by == roll.by,
                                   command=meta in ANSWERED_META, spendable=self._spends)
        else:
            meant, face = event.meant, event.face
        if meant == Meant.FACE and not 1 <= face <= roll.sides:  # a client can send any
            meant = Meant.NO_FACE
        result.heard = WindowLine(meant=meant, text=event.text, seat=event.seat, face=face, roll=roll)
        match meant:
            case Meant.FACE | Meant.ENGINE_ROLLS:
                del self._windows[state.session_id]
                result.event = waiting.event
                waiting.desk.faces.append(face if meant == Meant.FACE else None)
                return self._play_on(state, node, waiting, result)
            case Meant.NO_FACE:
                return self._answer(node, "die_refused", die=self.lang.pack.dice.names[roll.sides])
            case Meant.UNHEARD:
                return self._answer(node, "die_unheard")
            case Meant.TOO_LATE:
                return self._answer(node, "inspiration_too_late")
            case Meant.AGAIN:
                return Telling([_Beat(node=node, kind="lines", lines=waiting.lines)])
            case Meant.COMMAND:
                return Telling(said=self._meta_answer(state, node, meta, event.seat.strip() or by)
                               if meta is not None else [], remember=False)
            case Meant.LATER | Meant.WRONG_SEAT:
                waiting.later.append(event if meant == Meant.LATER
                                     else event.model_copy(update={"meant": meant}))
        return Telling()

    def _answer(self, node: NarrativeNode, key: str, **slots: Any) -> Telling:
        """A line of the announcer's that answers a player, and is no part of a turn."""
        return Telling(said=[self._announced(node, key, **slots)], remember=False)

    def _announced(self, node: NarrativeNode, key: str, **slots: Any) -> Segment:
        assert self.package is not None
        voice = self.package.announcer(node.id, self.lang.text("announcer.name"))
        return Segment(source=SegmentSource.AUTHORED, kind=SegmentKind.ANNOUNCER, node_id=node.id,
                       speaker=voice.character_name, voice=voice,
                       text=self.lang.text(f"announcer.{key}", **slots))

    async def _tell(self, state: GameState, telling: Telling, result: TurnResult,
                    sink: SegmentSink | None) -> None:
        """Say what a resolved turn has left to say: the engine's own lines, or its beats."""
        for segment in telling.said:
            await self._emit(segment, None, sink, result)
            result.segments.append(segment)
            if telling.remember and self._briefed:  # so that nobody takes the line for a deed
                state.record_dialog(segment.speaker, segment.text, node_id=segment.node_id)
        if telling.beats is None:
            return
        step_times = result.step_latencies
        ambient: str | None = None
        if telling.player_index is not None:
            t0 = time.perf_counter()
            ambient = self.ambient.line(state.player_lat, state.player_lon)
            step_times["gps_ambient"] = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        step_times.setdefault("content_filter", 0.0)
        for beat in telling.beats:
            context = ""
            if ambient is not None:
                context = await self._beat_context(state, beat.node, ambient, step_times)
            await self._narrate_beat(state, beat, telling.player_line, telling.player_index,
                                     context, result, sink)
        if self._briefed and self.rules is not None:
            self._told[state.session_id] = frozenset(
                self.rules.renderings(state, state.current_node_id, result.event.seat))
        step_times["llm_gen"] = (time.perf_counter() - t0) * 1000

    def _may_answer(self, state: GameState, node: NarrativeNode, pending: _Pending,
                    seat: str) -> bool:
        """Whether a seat may answer: the one that was asked, or any for what the party does."""
        if self._seat_key(state, seat) == pending.seat:
            return True
        if self.package is None or pending.candidates or pending.which is not None:
            return False
        scene = self.package.compiled.scenes[self.package.scene_refs[node.id]]
        return any(one.id == pending.action_id and one.by == "party" for one in scene.actions)

    def _answered(self, pending: _Pending, event: InputEvent) -> InputEvent | None:
        """The waiting action as an input, when a line is the answer that runs it.

        A read-back takes a yes: a line that begins with one (``_says_yes``)
        and does not refuse (``_says_no``). When the sentence with the yes ends
        as a question the line is a yes only when it is nothing but the yes
        word; what is asked after that sentence takes no yes back. The question
        whom a line is for
        takes the name of one of those asked about, alone or after one short
        word ("till Torga").
        """
        if event.kind != InputKind.SAY or self._says_no(event.text):
            return None
        said = normalize_phrase(event.text)
        addressee = pending.addressee
        if pending.candidates:
            short = self.lang.pack.matcher.min_prefix
            named = [
                member for member, names in pending.candidates.items()
                if any(said == name or (said.endswith(f" {name}")
                                        and " " not in (lead := said[:-len(name) - 1])
                                        and len(lead) <= short)
                       for name in map(normalize_phrase, names) if name)
            ]
            if len(named) != 1:
                return None
            addressee = named[0]
        elif not self._says_yes(event.text) or (
                self._asks_its_yes(event.text)
                and said not in map(normalize_phrase, self.lang.pack.yes_words)):
            return None
        return InputEvent(
            kind=InputKind.CHOOSE, action_id=pending.action_id, text=pending.text,
            seat=event.seat, addressee=addressee, answer=event.text,
            confirmed=not pending.candidates, rest=pending.rest,
        )

    @staticmethod
    def _acting(state: GameState) -> tuple[int, int] | None:
        """Which turn of an encounter it is, by its round and its place in the order."""
        return (state.mode.round, state.mode.turn) if state.mode is not None else None

    def _still_acts(self, state: GameState, seat: str) -> bool:
        """Whether an encounter waits for the player a seat plays."""
        return state.mode is not None and self.rules is not None \
            and self.rules.speaker(seat) == state.mode.seat

    def _told_which(self, state: GameState, node: NarrativeNode, which: Reading, text: str,
                    event: InputEvent) -> InputEvent | None:
        """The choice an answer picks among those a line in an encounter could mean.

        Args:
            state: The session.
            node: The node it stands on.
            which: What the line was read as.
            text: The line.
            event: The answer.

        Returns:
            The choice, or a line with the next question when more is open;
            None when the answer names none of them.
        """
        if event.kind != InputKind.SAY or not event.match_input or self.rules is None:
            return None
        fight = self.rules.spoken(state, node.id, event.seat)
        found = combat_grammar.answer(event.text, fight, self._words, self._aim(state, event.seat),
                                      which) if fight is not None else None
        if fight is None or found is None:
            return None
        if found.outcome != Outcome.TAKEN:
            return InputEvent.say(text).model_copy(update={
                "seat": event.seat, "answer": event.text,
                "asked": self._which(state, node, fight, found, text, event.seat)})
        self._keep_aim(state, fight, found, event.seat)
        return InputEvent.choose(found.option, found.said or text).model_copy(update={
            "seat": event.seat, "answer": event.text, "rest": found.rest})

    def _says_more(self, state: GameState, node: NarrativeNode, event: InputEvent) -> bool:
        """Whether a line with a no in it, said after a question in an encounter, declares something.

        "No, I dodge" does, and is read as a line of its own; "no" drops the question.
        """
        fight = self.rules.spoken(state, node.id, event.seat) if self.rules is not None else None
        return fight is not None and combat_grammar.read(
            event.text, fight, self._words, self._aim(state, event.seat)
        ).outcome != Outcome.NOTHING

    @cached_property
    def _words(self) -> Words:
        """The language's words that a line in an encounter is read with."""
        return Words(self.lang.pack.matcher)

    def _aim(self, state: GameState, seat: str) -> Memory:
        """Whom a player last aimed at in this encounter, and with what."""
        return self._aimed.setdefault(state.session_id, {}).setdefault(
            self._seat_key(state, seat), Memory())

    def _keep_aim(self, state: GameState, fight: Fight, found: Reading, seat: str) -> None:
        """Remember whom a player aims at, so that "him" and "again" mean something later."""
        option = fight.option(found.option)
        if option is not None and not option.reason:
            self._aim(state, seat).keep(fight, option, found.target)

    def _which(self, state: GameState, node: NarrativeNode, fight: Fight, found: Reading,
               text: str, seat: str) -> str:
        """The question which of several a line means, kept until it is answered.

        A line that names what cannot be chosen gets no question, but that it
        is not possible now. One that decides something in advance that no
        order can be given for is told what can.
        """
        if found.outcome == Outcome.NO_ORDER:
            return " ".join([self.lang.text("engine_lines.no_order"),
                             *(self.lang.order(one.id).hint for one in fight.moments)])
        if found.outcome != Outcome.ASK:
            return self.lang.text("engine_lines.not_now")
        fight = fight.about(found.among)
        among = [option for option in fight.options if option.id in found.among]
        action = next(one for one in fight.actions if one.id == among[0].action)
        kind = action.slots[found.slot] if found.slot else "action"
        if found.slot:
            held = dict.fromkeys(option.slots[found.slot] for option in among)
            names = [thing.names[0] for ident in held if (thing := fight.thing(kind, ident))]
        else:
            names = [one.label for one in (*self.available_actions(state, node, seat),
                                           *self.rules.orders(state, node.id, seat).values())
                     if one.id in found.among][:MENU_SIZE]
        self._pending[state.session_id] = _Pending(
            seat=self._seat_key(state, seat), action_id="", text=text, which=found)
        return self.lang.text(f"engine_lines.which_{kind}",
                              names=self.lang.words.join(names, self.lang.words.or_))

    def _says_no(self, answer: str) -> bool:
        """Whether an answer refuses: a no word, a negation or a word that takes it back.

        A no word counts where something begins with it, as in "hmm, no". A
        negation counts in the first part of the answer that says anything,
        since "tie a line round me, so I don't drift off" refuses nothing. A
        word that takes it back counts when little else is said: "wait" does,
        and "wait, how can she hear us?" asks something.
        """
        return self._no_in(answer) is not None

    def _says_yes(self, answer: str) -> bool:
        """Whether an answer begins with a yes, a word or two aside: "Erm, yes, do it"."""
        for said, _ in self._parts(answer):
            if self.lang.is_yes(said):
                return True
            if len(said.split()) > _FILLER:
                break
        return False

    def _asks_its_yes(self, answer: str) -> bool:
        """Whether the sentence an answer says its yes in ends as a question: "OK, what's that?"."""
        end = next((end for said, end in self._parts(answer) if self.lang.is_yes(said)), None)
        mark = re.search(r"[.!?…]", answer[end - 1:]) if end is not None else None
        return mark is not None and mark.group() == "?"

    @staticmethod
    def _parts(answer: str) -> list[tuple[str, int]]:
        """The parts of an answer between its punctuation, each with where it ends."""
        parts, at = [], 0
        for part in re.split(r"(?<=[.,;:!?…])", answer):
            at += len(part)
            if said := normalize_phrase(part):
                parts.append((said, at))
        return parts

    def _no_in(self, answer: str) -> int | None:
        """Where the part of an answer that refuses ends in it; None when none does."""
        parts = self._parts(answer)
        nos, backs = ([normalize_phrase(word) for word in words] for words in (
            self.lang.pack.no_words, self.lang.phrases("meta.retract")))

        def begins(said: str, words: list[str]) -> str:
            return max((word for word in words if f"{said} ".startswith(f"{word} ")),
                       key=len, default="")

        for said, end in parts:
            if begins(said, nos):
                return end
        taken = [begins(said, backs) for said, _ in parts]
        if any(taken) and all(len(said.split()) - len(back.split()) <= _FILLER
                              for (said, _), back in zip(parts, taken, strict=True)):
            return len(answer)
        for said, end in parts:
            if self.lang.is_no(said):
                return end
            if len(said.split()) > _FILLER:
                break
        return None

    def _after_no(self, answer: str) -> str:
        """What an answer goes on to say after its no; empty when that is no line of its own.

        A no may be said in more than one part, as in "no, no, not today. We go to the mast".
        """
        end = self._no_in(answer)
        more = answer[end:].strip() if end is not None else ""
        while (parts := self._parts(more)) and self._no_in(more) == parts[0][1]:
            more = more[parts[0][1]:].strip()
        return more if len(normalize_phrase(more).split()) > _FILLER \
            and self._no_in(more) is None else ""

    def _meta_command(self, state: GameState, event: InputEvent) -> str | None:
        """The meta command a whole line is, if any (decision 36).

        Only a game package has them; a format 1 scenario plays every line.

        Args:
            state: The session; some are heard in an encounter only.
            event: The input.

        Returns:
            The phrase key, such as ``meta.repeat``, or None.
        """
        if self.package is None:
            return None
        if event.kind != InputKind.SAY or not event.text.strip():
            return None
        heard = {"meta.numbers": self.package.compiled.game.announcer is not None,
                 "meta.spend_inspiration": self._spends,
                 **dict.fromkeys(FIGHT_META, state.mode is not None)}
        return next((key for key in (*ANSWERED_META, *UNMATCHED_META)
                     if heard.get(key, True) and self.lang.is_phrase(event.text, key)), None)

    def _asks_menu(self, node: NarrativeNode, event: InputEvent) -> bool:
        """Whether a line that takes no action asks the table's master what can be done.

        A line that names somebody who is present asks that one.
        """
        return (self.package is not None and self.rules is not None
                and event.kind == InputKind.SAY and self.lang.asks_menu(event.text)
                and not named_members(event.text, self.rules.addressees(node.id)))

    @property
    def _spends(self) -> bool:
        """Whether a player can spend something for advantage before a roll."""
        return (self.package is not None and self.package.compiled.game.announcer is not None
                and self.ruleset.info.actor.spent_for_advantage is not None)

    def _numbers(self, state: GameState, node: NarrativeNode, seat: str) -> Segment:
        """What the last roll somebody at the table made showed, for a player who asks.

        Whoever made it is named, unless it was the one who asks. The number
        the roll had to reach is never said, and none of it enters the dialog
        history.
        """
        assert self.package is not None and self.package.compiled.game.announcer is not None
        shown = self._shown.get(state.session_id)
        if self.package.compiled.game.announcer.numbers_aloud == "never":
            return self._announced(node, "numbers_never")
        if shown is None:
            return self._announced(node, "numbers_none")
        by, rolled = shown
        if by == (self.rules.speaker(seat) if self.rules is not None else ""):
            return self._announced(node, "numbers", face=rolled.face, total=rolled.total)
        return self._announced(node, "numbers_of", name=state.party[by].name, face=rolled.face,
                               total=rolled.total)

    def _meta_answer(
        self, state: GameState, node: NarrativeNode, meta: str, seat: str
    ) -> list[Segment]:
        """What answers a meta command, which is no turn.

        ``meta.repeat`` says the last turn's spoken segments again and never
        reads the history. So does ``meta.again``, except after a turn with a
        roll that a player could have spent something on: nothing is rolled
        twice, and the announcer says that it is spent before the roll, as it
        does to ``meta.spend_inspiration``. ``meta.numbers`` says what the last
        roll showed. In an encounter ``meta.status_self`` says how the speaker
        is, ``meta.status_all`` how each player character is and
        ``meta.whose_turn`` whom it waits for. ``meta.menu`` names the speaker's available actions,
        ``MENU_SIZE`` at a time, and ``meta.menu_more`` the next ones in the
        same node. Nothing is counted, run or written into the history.
        """
        if meta == "meta.numbers":
            return [self._numbers(state, node, seat)]
        if meta in FIGHT_META:
            return [self._engine_segment(node, self._how_it_stands(state, node, meta, seat))]
        if meta == "meta.spend_inspiration" or (
                meta == "meta.again" and self._spendable.get(state.session_id)):
            return [self._announced(node, "inspiration_too_late")]
        if meta in ("meta.repeat", "meta.again"):
            segments = self._last_spoken.get(state.session_id, [])
            if not segments:
                segments = [self._engine_segment(node, self.lang.text("engine_lines.repeat"))]
            return [segment.model_copy(update={"delay_seconds": 0.0}) for segment in segments]
        labels = [a.label for a in self._told_choices(state, node, seat)]
        if not labels and state.mode is not None:  # another player's turn
            return [self._engine_segment(node, self.listen_line)]
        menu_of, shown = self._menu_shown.get(state.session_id, (node.id, 0))
        if meta != "meta.menu_more" or menu_of != node.id or shown >= len(labels):
            shown = 0
        chunk = labels[shown:shown + MENU_SIZE]
        self._menu_shown[state.session_id] = (node.id, shown + len(chunk))
        text = self.lang.text("engine_lines.menu", actions=", ".join(chunk))
        if shown + len(chunk) < len(labels):
            text = f"{text} {self.lang.text('engine_lines.menu_more')}"
        return [self._engine_segment(node, text)]

    def _told_choices(self, state: GameState, node: NarrativeNode, seat: str) -> list[NodeAction]:
        """The choices in the order they are read out.

        In an encounter its own actions come first: a player can guess that
        there is a blow, and not that there is a switch. Rooms come last.
        """
        choices = [*self.available_actions(state, node, seat), *self.ways(state, node, seat)]
        if state.mode is None or self.rules is None:
            return choices
        own = {action.id for action in self.rules.book.extra_actions[state.mode.id]}
        return sorted(choices, key=lambda choice: choice.id.partition("/")[0] not in own)

    def _how_it_stands(self, state: GameState, node: NarrativeNode, meta: str, seat: str) -> str:
        """What answers a question about the encounter: whose turn it is, or how someone is."""
        assert self.rules is not None and state.mode is not None
        actor, lang = self.rules.speaker(seat), self.lang
        if meta == "meta.whose_turn":
            acting = state.mode.seat
            if acting not in state.party:
                return self.listen_line
            return lang.text("engine_lines.your_turn") if actor == acting \
                else lang.text("engine_lines.whose_turn", name=state.party[acting].name)
        shapes = self.rules.shapes(state, node.id)
        if actor in shapes and (meta == "meta.status_self" or len(shapes) == 1):
            return lang.text("engine_lines.status_self", shape=shapes[actor])
        return " ".join(lang.text("engine_lines.status", name=state.party[one].name, shape=shape)
                        for one, shape in shapes.items())

    def _ask_first(self, state: GameState, node: NarrativeNode, event: InputEvent,
                   action: NodeAction, addressee: str | None) -> tuple[str, str | None]:
        """The question to ask before an action runs, and whom the line is for.

        An action limited to certain cast members needs the line to talk to
        one of those present (``_for_someone_else`` has turned away a line
        that names another): when the rules of decision 32 name none of them
        and more than one is present, the engine asks whom, and the name
        runs it; one present is taken. An action with ``confirm`` is read
        back once, and the seat's yes runs it, or anyone's when the party
        acts (``_may_answer``). Taking the same action again is a yes too,
        when the line is no question and has no negation in it. Another
        player who takes it with a yes, "yes, let's raise the alarm", has
        heard the question and answered it, and does it themself.

        Returns:
            The question, or empty when the action runs now, and the addressee.
        """
        assert self.rules is not None
        confirm, wanted = self.rules.asks(state, node.id, action.id)
        if wanted:
            present = self.rules.addressees(node.id)
            candidates = [member for member in wanted if member in present]
            if addressee not in candidates:
                named = [m for m in named_members(event.text, present) if m in candidates]
                if named or len(candidates) == 1:
                    addressee = (named or candidates)[0]
                    self._seats.setdefault(state.session_id, Seats()).talked_to(
                        self._seat_key(state, event.seat), addressee)
                else:
                    self._pending[state.session_id] = _Pending(
                        seat=self._seat_key(state, event.seat), action_id=action.id,
                        text=event.text,
                        candidates={member: present[member] for member in candidates})
                    names = [present[member][0] for member in candidates]
                    join = self.lang.pack.list_join
                    said = f"{join.sep.join(names[:-1])} {join.or_} {names[-1]}"
                    return self.lang.text("engine_lines.which_addressee", names=said), None
        asked = self._unanswered.pop(state.session_id, None)
        if (asked is not None and asked.action_id == action.id and not asked.candidates
                and not event.text.rstrip().endswith("?")
                and not (event.kind == InputKind.SAY and self.lang.is_no(event.text))
                and (self._may_answer(state, node, asked, event.seat)
                     or (event.kind == InputKind.SAY and self._says_yes(event.text)))):
            self._pending.pop(state.session_id, None)
        elif confirm and not event.confirmed:
            self._pending[state.session_id] = _Pending(
                seat=self._seat_key(state, event.seat), action_id=action.id, text=event.text,
                addressee=addressee or "")
            return self.lang.text("engine_lines.confirm", action=action.label), addressee
        return "", addressee

    def _for_someone_else(self, state: GameState, node: NarrativeNode, event: InputEvent,
                          action: NodeAction) -> bool:
        """Whether a line that took an action limited to certain cast members is said to another.

        It is when none of them is present, or when the line names someone
        present and none of them. The line then takes no action, and the
        scene's rule for unmatched input answers it.
        """
        assert self.rules is not None
        _, wanted = self.rules.asks(state, node.id, action.id)
        if not wanted:
            return False
        present = self.rules.addressees(node.id)
        if not any(member in present for member in wanted):
            return True
        named = named_members(event.text, present)
        return bool(named) and not any(member in wanted for member in named)

    @staticmethod
    def _engine_segment(node: NarrativeNode, text: str) -> Segment:
        """A line the engine says in the node's voice."""
        return Segment(source=SegmentSource.AUTHORED, node_id=node.id,
                       speaker=node.voice.character_name, voice=node.voice, text=text)

    def _finish(self, state: GameState, result: TurnResult, start_time: float,
                remember: bool = True) -> TurnResult:
        """Fill in where the session stands after the turn.

        Args:
            state: The session state after the turn.
            result: The result to complete.
            start_time: ``time.perf_counter()`` at the start of the turn.
            remember: Keep the turn's segments for ``meta.repeat``; False
                for the answer to a meta command.

        Returns:
            The completed result.
        """
        node = self.scenario.get_node(state.current_node_id)
        result.node_id = state.current_node_id
        seat = result.event.seat
        if state.away and self.rules is not None and self.rules.named(seat) in state.away:
            # The character played on its own, and what comes next is for the players.
            seat = state.mode.seat if state.mode is not None else \
                state.seated[0] if len(state.seated) == 1 else ""
        if node is not None:
            result.available_actions = [
                {"id": a.id, "label": a.label}
                for a in (*self.available_actions(state, node, seat),
                          *self.ways(state, node, seat))
            ]
        result.effects = [e for e in result.effects if e]
        waiting = self._windows.get(state.session_id)
        result.window = waiting.roll if waiting is not None else None
        if remember and result.segments:
            self._last_spoken[state.session_id] = list(result.segments)
        result.usage.tts_characters = sum(len(s.text) for s in result.segments)
        result.checkpoint = result.checkpoint or any(
            self.scenario.nodes[n].is_checkpoint for n in result.path
        )
        result.ended = state.current_node_id in self.scenario.end_nodes
        result.latency_ms = int((time.perf_counter() - start_time) * 1000)
        return result

    def _turn_beats(
        self,
        state: GameState,
        legs: list[_Leg],
        resolution: TurnResolution,
    ) -> list[_Beat]:
        """Plan the narration of a player turn (decision 17).

        - What the action's written lines said comes first. The lines of the
          exit an encounter ended by come after what ended it is told.
        - A turn that enters no node gets a generated reply when an action
          matched, also in a node with opening text. Input that matched
          nothing follows the node's ``unmatched_input``: a generated reply,
          the scenario's listen line, or silence.
          A roll the player stopped in an encounter gives the listen line.
        - A turn in an encounter is told in one reply, or as the game's
          ``narration`` says: the player's part in one reply and what the
          others did in another, or in the creatures' written lines. What a
          ``direct`` effect told the narrator is always given to it.
        - A turn that enters nodes tells each of them but the ones a trigger
          moved the session on from, of which only the written lines are
          said. A node with opening text reads it on the first visit. When
          the action rolled dice and the node's ``narrate_outcome_on_entry``
          holds, a generated outcome comes before the first opening, told in
          that node or, with ``direction.version: 2``, in the one the turn
          started in. Without
          an opening to read, the first node told gets a generated reply to
          the action, or an arrival when no action matched, and the nodes
          after it an arrival. A turn that ends an encounter told in written
          lines gets an arrival there too, since those lines have said what
          the action did.
        - A node with ``written_arrival`` gets no arrival in a turn that says
          a written line or an opening. It counts as a node with an opening
          for what is generated before it.
        - What a hook or a trigger said in the node the turn started in comes
          before the nodes it entered after that.
        - When a trigger began an encounter, what the rules decided before a
          player was waited for is told after the rest of the node it began in.

        Args:
            state: The session state after the turn.
            legs: Where the turn went, the node it started in first.
            resolution: What the turn decided.

        Returns:
            The beats in spoken order.
        """
        here, entered = legs[0], legs[1:]
        beats = [_Beat(node=here.node, kind="lines", lines=resolution.lines)] \
            if resolution.lines else []
        closing = [_Beat(node=here.node, kind="lines", lines=resolution.closing)] \
            if resolution.closing else []
        said_here = [_Beat(node=here.node, kind="lines", lines=here.lines)] if here.lines else []
        said_here += self._fight_beats(here)
        if not entered and here.parted is not None:
            return self._parted_beats(here, here.parted, resolution) + closing + said_here
        if not entered and here.written:
            if resolution.directions:
                beats.append(_Beat(node=here.node, kind="fight", after=True,
                                   directions=resolution.directions))
            return beats + closing + said_here
        if not entered:
            answer = "" if resolution.action is not None else self._unmatched_input(here.node)
            # In an encounter a stopped roll leaves the turn and the action to the player.
            if resolution.stopped and state.mode is not None:
                answer = "listen"
            if answer != "silence":
                kind = "listen" if answer == "listen" else "reply"
                beats.append(_Beat(node=here.node, kind=kind))
            return beats + closing + said_here
        first = next(leg for leg in entered if not leg.passed)
        written = bool(resolution.lines) or self._says_written(state, legs)
        opens = self._opens(state, first.node) or (written and first.node.written_arrival)
        if ((resolution.dice is not None or resolution.facts) and opens
                and self._narrate_outcome_on_entry(first.node) and not here.written):
            beats.append(_Beat(node=here.node if self._briefed else first.node, kind="outcome"))
        if here.written and opens and resolution.directions:
            beats.append(_Beat(node=first.node, kind="fight", after=True,
                               directions=resolution.directions))
        if (self._briefed and opens and first.cause == _LegCause.TRIGGER and not beats
                and (resolution.action is not None
                     or self._unmatched_input(here.node) not in ("silence", "listen"))):
            beats.append(_Beat(node=here.node, kind="outcome"))  # else nobody answers the line
        if opens:
            beats += closing
        beats += said_here
        for leg in entered:
            beat = self._leg_beat(state, leg, written)
            if leg is first and resolution.action is not None and beat.kind == "arrival":
                answer: dict[str, Any] = {
                    "directions": [*resolution.directions, *beat.directions]} if here.written \
                    else {"kind": "reply", "arrived": leg.cause == _LegCause.TRIGGER}
                beat = beat.model_copy(update={
                    **answer, "lines": [*resolution.closing, *beat.lines]})
            beats += [beat, *self._fight_beats(leg)]
        return beats

    @staticmethod
    def _parted_beats(here: _Leg, parted: _Parted, resolution: TurnResolution) -> list[_Beat]:
        """The player's part of a turn in an encounter, then what the others did, each told once."""
        node, lines, directions = here.node, resolution.lines, resolution.directions
        beats = [
            _Beat(node=node, kind="lines", lines=lines[:parted.lines]),
            _Beat(node=node, kind="reply", facts=resolution.facts[:parted.facts],
                  directions=directions[:parted.directions], seen=parted.seen,
                  ruled_out=parted.ruled_out[0]),
            _Beat(node=node, kind="lines", lines=lines[parted.lines:]),
            _Beat(node=node, kind="fight", facts=parted.told,
                  directions=directions[parted.directions:], ruled_out=parted.ruled_out[1],
                  after=True),
        ]
        return [beat for beat in beats
                if beat.kind == "reply" or beat.lines or beat.facts or beat.directions]

    def _fight_beats(self, leg: _Leg) -> list[_Beat]:
        """What was decided in a node as a trigger began an encounter, and the exit's lines."""
        how = self.rules.book.narration if self.rules is not None else None
        facts = leg.facts if how is None or how.others != "written" else []
        if not facts and not leg.closing:
            return []
        kind = "fight" if facts else "lines"
        return [_Beat(node=leg.node, kind=kind, facts=facts, lines=leg.closing)]

    def _opens(self, state: GameState, node: NarrativeNode) -> bool:
        """Whether a node just entered reads its written opening."""
        return bool(node.opening_text) and not self._revisit(state, node)

    def _says_written(self, state: GameState, legs: list[_Leg]) -> bool:
        """Whether a written line or an opening is said on the way."""
        return any(leg.lines or (not leg.passed and self._opens(state, leg.node)) for leg in legs)

    def _leg_beat(self, state: GameState, leg: _Leg, written: bool) -> _Beat:
        """The beat of a node the turn entered: its opening, an arrival, or only its lines.

        Args:
            state: The session state after the turn.
            leg: The node, and what was said as it was entered.
            written: The turn says a written line or an opening somewhere.
        """
        if leg.passed:
            kind = "lines"
        elif self._opens(state, leg.node):
            kind = "opening"
        else:
            kind = "lines" if written and leg.node.written_arrival else "arrival"
        return _Beat(node=leg.node, kind=kind, delay_seconds=leg.delay, lines=leg.lines,
                     opening=leg.opening if kind == "opening" else [], directions=leg.directions)

    def _unmatched_input(self, node: NarrativeNode) -> str:
        """The node's policy for input that matched no action, or the scenario's."""
        return node.unmatched_input or self.scenario.unmatched_input

    def _narrate_outcome_on_entry(self, node: NarrativeNode) -> bool:
        """Whether a roll is narrated before the node's opening, from node or scenario."""
        if node.narrate_outcome_on_entry is not None:
            return node.narrate_outcome_on_entry
        return self.scenario.narrate_outcome_on_entry

    def _describe(self, event: EffectEvent) -> str:
        """A state change in words, from the language package's ``effects.<kind>``."""
        return self.lang.text(f"effects.{event.kind}", **event.slots)

    def _apply(self, consequences: Iterable[Consequence], state: GameState) -> list[str]:
        """Apply a format 1 node's consequences, and say those that have words."""
        return [self._describe(event) for event in
                (consequence.apply(state) for consequence in consequences) if event is not None]

    def _player_line(self, state: GameState, event: InputEvent, node: NarrativeNode) -> str:
        """The words recorded and narrated for a player input.

        Args:
            state: The session state.
            event: A ``say`` or ``choose`` input.
            node: The node the turn starts in.

        Returns:
            The player's text, or for a ``choose`` without text the chosen
            action's label, also when it is not possible now. An id that is
            no action stands as it is in a scene; in an encounter, where it
            was written by the engine and may name what is no longer on the
            menu, it gives no words.
        """
        if event.text or event.kind == InputKind.SAY:
            return event.text
        known: Iterable[NodeAction] = node.actions
        if state.mode is None and self.rules is not None:
            ctx = self.rules.context(state, node.id, speaker=self.rules.speaker(event.seat))
            known = (self.rules.worded(ctx, action) for action in node.actions
                     if action.id == event.action_id)
        elif self.rules is not None:
            known = [*self.available_actions(state, node, state.mode.seat), *(
                action for action, _ in self.rules.barred(
                    state, node.id, state.mode.seat).values()),
                *self.rules.orders(state, node.id, state.mode.seat).values()]
        for action in known:
            if action.id == event.action_id:
                return action.label
        return event.action_id if state.mode is None else ""

    def _apply_entry(self, state: GameState, leg: _Leg, result: TurnResult) -> _Leg:
        """Enter a node: run its ``on_enter`` effects and mark the visit.

        The session's node must already be ``node``. Called exactly once per
        entry, from the transition, an ``auto_next`` hop or the start signal.

        Args:
            state: The session state.
            leg: The node entered. What a package's ``on_enter`` said is
                added, to be said after the node's own beat, and so are what
                it told the narrator and the opening to read.
            result: The turn result; the node and the effects are added.

        Returns:
            The leg.
        """
        node = leg.node
        result.path.append(node.id)
        self._pending.pop(state.session_id, None)  # read back in the scene left behind
        if self.rules is None:
            result.effects.extend(self._apply(node.on_enter, state))
        else:
            output = self.rules.enter(state, node.id, result.event.seat)
            changes, leg.lines, _ = self._take_output(output, node.id, result)
            leg.directions = list(output.directions)
            result.effects.extend(changes)
        state.visit_location(node.id, node.title)
        state.world.locations[node.id].entries += 1
        if self._opens(state, node):
            leg.opening = self._opening_lines(node)
            if self.rules is not None:
                filled = [(voice, self.rules.opening(state, node.id, text))
                          for voice, text in leg.opening]
                leg.opening = [(voice, text) for voice, text in filled if text.strip()]
        return leg

    def _enter(self, state: GameState, node: NarrativeNode, cause: _LegCause,
               result: TurnResult, delay: float = 0.0) -> _Leg:
        """Move the session to a node whose entry conditions hold, and enter it."""
        state.current_node_id = node.id
        state.turns_in_node = 0
        return self._apply_entry(state, _Leg(node, cause, delay=delay), result)

    def _after_turn(self, state: GameState, legs: list[_Leg], result: TurnResult,
                    effects: list[str], begun_by: list[str] | None, dead: list[bool]) -> None:
        """Run the ``after_turn`` hook and the triggers of the scene the turn ended in.

        Neither runs while an encounter is played: to the scenes, the whole
        encounter is the one turn that began it.

        That is the scene the action's transition and its ``route`` led to. A
        trigger that moves the session on enters the next scene as an action's
        transition does, with its ``route``, and that scene's triggers are
        read in turn. When more triggers are due than the game's
        ``limits.trigger_chain`` lets fire in a turn, the rest do not fire;
        the chain is logged as an error and journalled as a guard event, since
        the scenes then most likely send the session round.

        An encounter is one turn with the turn that began it. When a trigger
        began it, the hook and the triggers up to that one have had the turn,
        and only the others are read when the encounter ends.

        As an evening after the first begins, the triggers are read as in any
        scene the session comes to, but for those that take a player's turn
        (``PackageRules.after_a_line``), and the hook does not run.

        Args:
            state: The session, standing where the turn's action left it.
            legs: Where the turn went so far; the nodes the triggers enter are
                added, and each line goes to the node it was said in, as does
                what the rules decided when a trigger began an encounter.
            result: The turn result; effects, entered nodes and blocked
                targets are added.
            effects: The turn's effect descriptions; the hook's and the
                triggers' are added.
            begun_by: The triggers that are not to be read: those that had
                fired when one of them began the encounter the turn started
                in, or those that wait for a player as an evening begins. None
                after any other turn.
            dead: Whether anybody is dead in an encounter a trigger began is
                added.
        """
        assert self.rules is not None and self.package is not None
        if state.mode is not None:
            return
        seat = result.event.seat

        def take(output: TurnOutput) -> None:
            changes, lines, closing = self._take_output(output, state.current_node_id, result)
            dead.extend([] if output.dead is None else [output.dead])
            legs[-1].lines += lines
            legs[-1].facts += output.facts
            legs[-1].directions += output.directions
            legs[-1].closing += closing
            effects.extend(c for c in changes if c)
            result.effects.extend(c for c in changes if c)

        if begun_by is None:
            take(self.rules.after_turn(state, state.current_node_id, seat))
        budget = self.package.compiled.game.limits.trigger_chain
        fired = list(begun_by or [])
        chain: list[str] = []
        while True:
            node_id = state.current_node_id
            turn = self.rules.triggers(state, node_id, fired, budget - len(chain), seat)
            chain += turn.ran
            for step in turn.steps:
                take(step.output)
                if step.blocked:
                    result.blocked.append(step.blocked)
                    logger.warning("Transition blocked: a trigger in %s cannot enter %s",
                                   node_id, step.blocked)
            if turn.left:
                logger.error("Trigger chain stopped after %d triggers, before %s: %s",
                             len(chain), turn.left, " -> ".join(chain))
                result.guard_events.append(GuardEvent(
                    kind=GuardKind.TRIGGER_CHAIN, node_id=node_id,
                    sentence=" -> ".join([*chain, turn.left])))
            if not turn.steps or turn.steps[-1].node_id == node_id:
                return
            node = self.scenario.get_node(turn.steps[-1].node_id)
            assert node is not None
            legs[-1].passed = True
            if legs[-1].cause != _LegCause.START or result.event.signal == Signal.START:
                # It is not told, so its opening is still to be read.
                state.world.locations[node_id].entries -= 1
            legs.append(self._enter(state, node, _LegCause.TRIGGER, result))
            legs += self._follow_auto(state, node, result)

    def _follow_auto(
        self, state: GameState, node: NarrativeNode, result: TurnResult
    ) -> list[_Leg]:
        """Follow ``auto_next`` from a node the session has just entered.

        Each hop goes through the same entry as an action's transition: the
        target's entry conditions are checked first, and a refused or missing
        target stops the chain where it is and is logged and reported. The
        chain stops on an end node and after as many hops as the scenario has
        nodes.

        Args:
            state: The session state, standing on ``node``.
            node: The node just entered.
            result: The turn result; entered nodes, effects and blocked
                targets are added.

        Returns:
            One leg per node entered, with the source node's
            ``auto_delay_seconds`` as its pause.
        """
        legs: list[_Leg] = []
        for _ in range(len(self.scenario.nodes)):
            if not node.auto_next or node.actions or node.id in self.scenario.end_nodes:
                return legs
            target = self.scenario.get_node(node.auto_next)
            if target is None or not self._can_enter(state, target, result.event.seat):
                result.blocked.append(node.auto_next)
                logger.warning(
                    "Transition blocked: auto_next from %s cannot enter %s", node.id, node.auto_next
                )
                return legs
            legs.append(self._enter(state, target, _LegCause.ROUTE, result, node.auto_delay_seconds))
            node = target
        logger.error("auto_next chain stopped after %d hops at %s", len(self.scenario.nodes), node.id)
        return legs

    async def _narrate_beat(
        self,
        state: GameState,
        beat: _Beat,
        player_line: str,
        player_index: int | None,
        context: str,
        result: TurnResult,
        sink: SegmentSink | None,
    ) -> None:
        """Speak one beat, then its written lines, and record what was spoken.

        Each written line is an authored segment in its speaker's voice. It
        goes into the dialog history with the marker ``prompt.player_text``
        in place of each player's words it inserts. What the announcer says
        stays out of it: the narrator has the same facts in words of its own,
        and never a number. A sound among the lines is noted with its place,
        and begun by a sink that plays sounds.

        Args are those of ``_narrate_own``.
        """
        if beat.kind != "lines":
            await self._narrate_own(state, beat, player_line, player_index, context, result, sink)
        for line in beat.lines:
            if line.cue:
                result.cues.append(Cue(id=line.cue, before=len(result.segments)))
                if isinstance(sink, PlaysSounds):
                    sink.sound(line.cue)
                continue
            segment = Segment(
                source=SegmentSource.AUTHORED, node_id=line.node_id,
                kind=SegmentKind.ANNOUNCER if line.announced else SegmentKind.NARRATION,
                speaker=line.voice.character_name, voice=line.voice, text=line.text,
                player_text=line.player_text,
            )
            if line.announced:
                result.announced.append(line.announced)
            elif line.history:
                # A player's words enter the history only as the marker (decision 34).
                state.record_dialog(
                    line.voice.character_name, line.history, node_id=line.node_id,
                    emotion=line.voice.emotion,
                )
            await self._emit(segment, None, sink, result)
            result.segments.append(segment)

    async def _narrate_own(
        self,
        state: GameState,
        beat: _Beat,
        player_line: str,
        player_index: int | None,
        context: str,
        result: TurnResult,
        sink: SegmentSink | None,
    ) -> None:
        """Speak one beat's own words and record what was spoken.

        A narrator request that cannot be composed is logged as an error, and
        the table hears the fallback line, as when the narrator model fails.

        Args:
            state: The session state.
            beat: What to say and in which node's voice.
            player_line: The player's line, for a reply.
            player_index: Where the player's line sits in the dialog history,
                or None on a signal.
            context: The geofence and ambient lines, for a reply.
            result: The turn result; each segment is added when it has text,
                an opening's segments one by one.
            sink: The consumer of speech, or None.
        """
        node = beat.node
        voice = node.voice
        if beat.kind == "opening":
            delay = beat.delay_seconds
            for line_voice, text in beat.opening:
                segment = Segment(
                    source=SegmentSource.AUTHORED, node_id=node.id,
                    speaker=line_voice.character_name, voice=line_voice, text=text,
                    delay_seconds=delay,
                )
                delay = 0.0
                state.record_dialog(
                    line_voice.character_name, text, node_id=node.id, emotion=line_voice.emotion
                )
                await self._emit(segment, None, sink, result)
                result.segments.append(segment)
            return
        if result.interrupted:
            return  # nobody is listening, so the narrator is asked for nothing
        if beat.kind == "listen":
            segment = Segment(
                source=SegmentSource.AUTHORED, kind=SegmentKind.LISTEN, node_id=node.id,
                speaker=voice.character_name, voice=voice, text=self.listen_line,
            )
            if segment.text:
                await self._emit(segment, None, sink, result)
        else:
            try:
                messages = self._compose(state, beat, player_line,
                                         None if beat.after else player_index, context, result)
            except Exception as exc:
                logger.error("Narrator request for %s could not be built: %s", node.id, exc)
                segment = Segment(
                    source=SegmentSource.AUTHORED, node_id=node.id,
                    speaker=voice.character_name, voice=voice,
                    text=self._generate_fallback(), delay_seconds=beat.delay_seconds,
                )
                if segment.text:
                    state.record_dialog(voice.character_name, segment.text, node_id=node.id,
                                        emotion=voice.emotion)
                    await self._emit(segment, None, sink, result)
                    result.segments.append(segment)
                return
            segment = Segment(
                source=SegmentSource.GENERATED, node_id=node.id,
                speaker=voice.character_name, voice=voice, delay_seconds=beat.delay_seconds,
            )
            spoken: list[str] = []
            resolution = result.resolution
            unresolved = (
                beat.kind == "reply" and resolution is not None and resolution.action is None
            )
            if self.package is not None:
                compiled = self.package.compiled
                present = compiled.scenes[self.package.scene_refs[node.id]].present
                # With one voice, every other tag is unknown and so the first member's.
                tags = TagStream(present=present[:1], cast=[]) \
                    if compiled.game.direction.one_voice \
                    else TagStream(present=list(present), cast=list(compiled.cast.members))
                labels = self._encounter_labels(state) if unresolved else []
                stream = self._sentences(node, messages, spoken, result, unresolved, tags, labels,
                                         beat.ruled_out, self._combat_words(state, beat))
                await self._narrate_tagged(
                    state, node, stream, tags, beat.delay_seconds, result, sink)
                return
            stream = self._sentences(node, messages, spoken, result, unresolved)
            if sink is not None and self._wait_line_due(result):
                stream = self._wait_line_first(stream, node, result, str)
            await self._emit(segment, stream, sink, result)
            segment.text = quotes_closed(" ".join(spoken))
            if segment.text:
                state.record_dialog(voice.character_name, segment.text, node_id=node.id, emotion=voice.emotion)
        if segment.text:
            result.segments.append(segment)

    async def _narrate_tagged(
        self, state: GameState, node: NarrativeNode, sentences: AsyncIterator[str],
        tags: TagStream, delay: float, result: TurnResult, sink: SegmentSink | None,
    ) -> None:
        """Say a generated answer as one segment per run of a speaker's tag (gap 8).

        Untagged text and an unknown tag are said by the first cast member in
        the scene's ``present`` (decision 35). Text under a tag for a member
        who is not present is not said, and the breach is journalled. The
        fallback line is the engine's own and is said by that first member
        whatever tag is in force, also when nothing else of the answer was
        said because of such a breach. When the sink fails or stops reading
        a segment, the answer ends with what was read of it.
        """
        assert self.package is not None
        first = tags.present[0]

        async def pieces() -> AsyncIterator[Piece]:
            heard = False
            async for sentence in sentences:
                read = ([Piece(first, sentence)] if sentence == self.fallback_line
                        else tags.feed(sentence + " "))
                for piece in read:
                    heard = heard or piece.member is not None
                    yield piece
            for piece in tags.flush():
                heard = heard or piece.member is not None
                yield piece
            if tags.breaches and not heard and self.fallback_line:
                yield Piece(first, self.fallback_line)

        stream = pieces()
        if sink is not None and self._wait_line_due(result):
            stream = self._wait_line_first(
                stream, node, result, lambda line: Piece(first, line, waiting=True))
        try:
            pending = await anext(stream, None)
            while pending is not None:
                member = pending.member
                if member is None:
                    result.guard_events.append(GuardEvent(
                        kind=GuardKind.OFF_STAGE, node_id=node.id, sentence=pending.text.strip(),
                    ))
                    pending = await anext(stream, None)
                    continue
                voice = self.package.voice(node.id, member)
                words: list[str] = []
                read_out = False

                async def run(member: str = member, words: list[str] = words) -> AsyncIterator[str]:
                    nonlocal pending, read_out
                    while pending is not None and pending.member == member:
                        text, waiting, pending = pending.text.strip(), pending.waiting, None
                        if not waiting:
                            words.append(text)
                        yield text
                        pending = await anext(stream, None)
                    read_out = True

                segment = Segment(source=SegmentSource.GENERATED, node_id=node.id,
                                  speaker=voice.character_name, voice=voice, delay_seconds=delay)
                delay = 0.0
                await self._emit(segment, run(), sink, result)
                segment.text = quotes_closed(" ".join(words))
                if segment.text:
                    state.record_dialog(voice.character_name, segment.text, node_id=node.id,
                                        emotion=voice.emotion)
                    result.segments.append(segment)
                if not read_out:
                    break
        finally:
            await stream.aclose()
            await sentences.aclose()

    def _opening_lines(self, node: NarrativeNode) -> list[tuple[VoiceParams, str]]:
        """A node's opening as it is written: each segment with its speaker's voice.

        A package's opening is read segment by segment, each in the name and
        voice of the cast member who speaks it; a format 1 opening is one
        segment in the node's voice.

        Args:
            node: The node entered.

        Returns:
            The segments in order, as the speaker's voice and the words, whose
            holes ``_apply_entry`` fills as the session comes there.
        """
        if self.package is not None and node.id in self.package.openings:
            return [(line.voice, line.text) for line in self.package.openings[node.id]]
        return [(node.voice, node.opening_text)]

    @staticmethod
    async def _emit(segment: Segment, stream: AsyncIterator[str] | None,
                    sink: SegmentSink | None, result: TurnResult) -> None:
        """Hand a segment to the sink, or read its stream when there is none.

        An exception in the sink is logged and swallowed: the turn is already
        resolved and written, so a speech failure must not lose it.

        Args:
            segment: The segment.
            stream: The guarded sentences of a generated segment, else None.
            sink: The consumer of speech, or None.
            result: The turn's result, which keeps that the players cut it short.
        """
        try:
            if sink is not None:
                await sink(segment, stream)
            elif stream is not None:
                async for _ in stream:
                    pass
        except Interrupted:
            result.interrupted = True
        except Exception as exc:
            logger.error("Speech failed in %s: %s", segment.node_id, exc)
        finally:
            if stream is not None:
                await stream.aclose()

    async def _sentences(
        self,
        node: NarrativeNode,
        messages: list[dict[str, str]],
        spoken: list[str],
        result: TurnResult,
        unresolved: bool = False,
        tags: TagStream | None = None,
        labels: list[str] | None = None,
        ruled_out: list[str] | None = None,
        words: int | None = None,
    ) -> AsyncIterator[str]:
        """Stream the narrator's answer sentence by sentence through the guards.

        Each sentence passes the output guards of ``galdr.regi.guards``
        before it is yielded: the language package's safety floor, the node's
        ``forbidden_topics``, overlap with the system message, numbers,
        the language check, an outcome told after input that resolved
        nothing, and the node's word cap at a sentence boundary. A stopped
        sentence is left out, and the event is logged and added to the
        result. The fallback line (``fallback_line``) is said when the guards
        stopped the whole answer. When the model fails before anything was
        yielded, the fallback line is yielded instead; when it fails later,
        nothing is added.

        When the adapter reports that the model did not end the answer
        itself (the token cap, a refusal or another stop), the sentence it
        cut mid-way is never said and the stop is a guard event of its own.
        The answer then ends at the previous sentence boundary, as with the
        word cap; when nothing was said, the fallback line is said instead.

        Args:
            node: The node being narrated.
            messages: The narrator's message list, system message first.
            spoken: Filled with every sentence yielded, in order.
            result: The turn result; guard events and guard time are added.
            unresolved: Whether the answer follows player input that
                resolved no action.
            tags: Reads the answer's speaker tags, if it has any; the tags
                of a stopped sentence still hold for the text after it.
            labels: The labels of what can be done in the encounter being
                played, beside the scene's.
            ruled_out: What the narrator would contradict the announcer with
                in this answer; None for what holds for the whole turn.
            words: The word cap of this answer; None for the scene's.

        Yields:
            Sentences ready for speech.
        """
        spec = self._guard_spec(node, messages, unresolved)
        spec.action_labels += labels or []
        spec.max_words = words or spec.max_words
        spec.said = [segment.text for segment in result.segments]
        if result.resolution is not None:
            spec.ruled_out = result.resolution.ruled_out if ruled_out is None else ruled_out
        guard = ReplyGuard(self.lang, spec)

        def stopped(kind: GuardKind, sentence: str) -> None:
            logger.warning("Guard %s stopped a sentence in %s", kind, node.id)
            result.guard_events.append(GuardEvent(kind=kind, node_id=node.id, sentence=sentence))
            if tags is not None:
                tags.pass_over(sentence)

        result.usage.llm_calls += 1
        stops: list[LLMStop] = []
        cut: list[str] = []

        def unfinished(sentence: str) -> bool:
            """Say an unfinished last sentence only when the model ended there itself."""
            if stops and not stops[-1].finished:
                cut.append(sentence)
                return False
            return True

        chunks = self._text_chunks(messages, self._max_tokens(node, words), result, stops)
        if tags is not None:
            chunks = from_first_tag(chunks, tags.present[0], lambda remark: result.guard_events.append(
                GuardEvent(kind=GuardKind.BEFORE_TAG, node_id=node.id, sentence=remark)))
        sentences = split_sentences(
            chunks,
            self.lang.pack.sentence_split.abbreviations,
            unfinished,
        )
        guarded = guard_sentences(sentences, guard, self.fallback_line, stopped)
        try:
            async for sentence in guarded:
                spoken.append(sentence)
                yield sentence
            if stops and not stops[-1].finished:
                stop = stops[-1]
                logger.warning(
                    "The narrator stopped in %s without ending its answer: %s",
                    node.id, stop.raw or stop.reason,
                )
                stopped(_STOP_GUARD_KINDS.get(stop.reason, GuardKind.MODEL_STOP), "".join(cut))
                if not spoken:
                    fallback = self._generate_fallback()
                    if fallback:
                        spoken.append(fallback)
                        yield fallback
        except Exception as exc:
            logger.error("LLM stream error: %s", exc)
            result.usage.llm_errors += 1
            if not spoken:
                fallback = self._generate_fallback()
                if fallback:
                    spoken.append(fallback)
                    yield fallback
        finally:
            await guarded.aclose()
            result.step_latencies["content_filter"] += guard.elapsed_ms

    def _encounter_labels(self, state: GameState) -> list[str]:
        """The labels of what the player waited for in an encounter can do; none outside one."""
        node = self.scenario.get_node(state.current_node_id)
        if state.mode is None or node is None:
            return []
        return [action.label for action in self.available_actions(state, node, state.mode.seat)]

    def _guard_spec(
        self, node: NarrativeNode, messages: list[dict[str, str]], unresolved: bool
    ) -> GuardSpec:
        """What the guards check in an answer in a node.

        A game package is checked against the package
        (``package_guard_spec``). In a format 1 scenario the node gives the
        word cap, the forbidden topics, the action labels and the numbers the
        author wrote.

        Args:
            node: The node being narrated.
            messages: The narrator's message list, system message first.
            unresolved: Whether the answer follows input that resolved no action.

        Returns:
            The guard spec.
        """
        direction = [messages[0]["content"]] if messages else []
        package = self.package
        if package is not None:
            spec = package_guard_spec(
                package.compiled, package.scene_refs[node.id], direction, unresolved
            )
            spec.marker = self.lang.text("prompt.player_text")
            spec.tags = True
            return spec
        return GuardSpec(
            max_words=node.max_response_length,
            forbidden_topics=node.forbidden_topics,
            direction=direction,
            allowed_numbers=number_tokens([
                self.scenario.global_system_prompt, node.title, node.system_prompt,
                node.context_hint, node.opening_text,
            ]),
            action_labels=[action.label for action in node.actions],
            unresolved=unresolved,
        )

    def _wait_line_due(self, result: TurnResult) -> bool:
        """Whether a late first sentence to a live sink gets the wait line now.

        A sink speaks as the narrator writes; without one the turn is read
        to its end before anything is said, and a wait line would only add
        words. The line is said at most once in a turn.
        """
        return (
            self.wait_after_seconds is not None
            and bool(self.scenario.wait_line)
            and not any(s.kind == SegmentKind.WAIT for s in result.segments)
        )

    async def _wait_line_first[T](
        self, sentences: AsyncIterator[T], node: NarrativeNode, result: TurnResult,
        spoken_as: Callable[[str], T],
    ) -> AsyncIterator[T]:
        """Pass sentences on, saying the wait line first when the first is late.

        The first sentence is awaited for ``wait_after_seconds``. When it has
        not come by then, the scenario's ``wait_line`` is yielded and recorded
        as an authored segment of its own, which is never added to the dialog
        history or to the generated segment; the first sentence follows when
        it comes.

        Args:
            sentences: The guarded narrator sentences from ``_sentences``,
                or the pieces they are read into; closed when this stream is
                closed.
            node: The node being narrated, whose voice says the line.
            result: The turn result; the wait segment is added.
            spoken_as: Makes the line what the stream holds.

        Yields:
            The wait line at most once, then the sentences.
        """
        async def next_sentence() -> T | None:
            try:
                return await sentences.__anext__()
            except StopAsyncIteration:
                return None

        first = asyncio.ensure_future(next_sentence())
        try:
            done, _ = await asyncio.wait({first}, timeout=self.wait_after_seconds)
            if not done:
                line = self.scenario.wait_line
                logger.info("Narrator slow in %s; saying the wait line", node.id)
                result.segments.append(Segment(
                    source=SegmentSource.AUTHORED, kind=SegmentKind.WAIT, node_id=node.id,
                    speaker=node.voice.character_name, voice=node.voice, text=line,
                ))
                yield spoken_as(line)
            sentence = await first
            if sentence is None:
                return
            yield sentence
            async for sentence in sentences:
                yield sentence
        finally:
            if not first.done():
                first.cancel()
                await asyncio.wait({first})
            if not first.cancelled():
                first.exception()  # retrieved here when the stream was closed early
            await sentences.aclose()

    async def _text_chunks(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
        result: TurnResult,
        stops: list[LLMStop] | None = None,
    ) -> AsyncIterator[str]:
        """The narrator's text chunks; reported token counts go to the result.

        The first chunk of the turn marks ``first_token`` on the turn's clock.

        Args:
            messages: The narrator's message list.
            max_tokens: The token limit.
            result: The turn result; ``usage`` is added to.
            stops: Filled with the stop the adapter reports, if it reports one.

        Yields:
            Text chunks.
        """
        async for item in self.llm.generate_text_stream(messages=messages, max_tokens=max_tokens):
            if isinstance(item, LLMUsage):
                result.usage.prompt_tokens += item.prompt_tokens
                result.usage.completion_tokens += item.completion_tokens
                result.usage.cache_read_tokens += item.cache_read_tokens
                result.usage.cache_write_tokens += item.cache_write_tokens
            elif isinstance(item, LLMStop):
                if stops is not None:
                    stops.append(item)
            else:
                mark("first_token")
                yield item

    def voice_from_afar(self, state: GameState, node_id: str, voice: VoiceParams) -> VoiceParams:
        """A voice with the reverb of how far off the players are from the scene it speaks in.

        Args:
            state: The session, which knows where the players are.
            node_id: The scene.
            voice: The voice as the game gives it.

        Returns:
            The same voice when the game takes no positions, none has been
            sent, or the scene has no place in the world or is too far off.
        """
        node = self.scenario.get_node(node_id)
        if not self.scenario.sources.geo or node is None \
                or state.player_lat is None or state.player_lon is None:
            return voice
        range_radii = self.scenario.sources.geofence.range_radii
        near = check_proximity(GeoPoint(state.player_lat, state.player_lon), node, range_radii)
        if near is None:
            return voice
        reverb = calculate_reverb(near.distance_meters, node.geo_radius_meters, range_radii)
        return voice.model_copy(update={"reverb": reverb})

    # ----- Internal helpers -----

    async def _beat_context(
        self, state: GameState, node: NarrativeNode, ambient: str, step_times: dict[str, float]
    ) -> str:
        """The geofence and ambient lines for a beat of a player turn.

        The geofence line is computed against the node the beat is narrated
        in, after the turn's transition, so a new scene never gets the
        proximity line of the scene the turn left.

        Args:
            state: The session state after the resolution.
            node: The node the beat is narrated in.
            ambient: The turn's ambient line, or an empty string.
            step_times: Step latencies in ms; the geofence's time is added
                to ``gps_ambient``.

        Returns:
            The context lines joined by newlines, or an empty string.
        """
        t0 = time.perf_counter()
        geo_context = await self._check_geofence(state, node)
        step_times["gps_ambient"] = (
            step_times.get("gps_ambient", 0.0) + (time.perf_counter() - t0) * 1000
        )
        return "\n".join(filter(None, [geo_context, ambient]))

    async def _read(self, state: GameState, node: NarrativeNode, event: InputEvent,
                    result: TurnResult) -> Read:
        """Step 2: what the input asks for.

        A ``choose`` input takes the available action with its id and skips
        matching; a ``say`` input goes through ``_match_action`` unless its
        ``match_input`` is False, which resolves it to no action. In an
        encounter either can name something that is not possible now.

        Args:
            state: The session state.
            node: The node the turn starts in.
            event: A ``say`` or ``choose`` input.
            result: The turn result; the step latency ``intent_match`` is added.

        Returns:
            What it was read as.
        """
        t0 = time.perf_counter()
        addressee = self._addressee(state, node, event)
        confidence: float | None = None
        declined = ""
        walk_to = ""
        if event.asked:  # the question a journal has, or the next one after an answer
            return Read(method="grammar", asked=event.asked)
        if event.talk:
            return Read(method="talk")
        if state.mode is not None and state.mode.seat in state.party and event.match_input \
                and not self._still_acts(state, event.seat):
            if self._only_talks(state, node, event):
                asks = event.text.rstrip().endswith("?") and not called_on(
                    event.text, self.rules.others(node.id, self._seat_key(state, event.seat)))
                return Read(method="none" if asks else "talk", addressee=addressee)
            return Read(method="none", asked=self.lang.text(
                "engine_lines.not_your_turn", name=state.party[state.mode.seat].name))
        if event.kind == InputKind.SAY and event.match_input \
                and self._still_acts(state, event.seat):
            read = await self._read_in_fight(state, node, event, result)
            result.step_latencies["intent_match"] = (time.perf_counter() - t0) * 1000
            return replace(read, addressee=addressee)
        if event.kind == InputKind.CHOOSE and (walk := self._walk(state, node, event)) is not None:
            matched_action, method, walk_to = None, "move" if walk else "none", walk
        elif event.kind == InputKind.CHOOSE:
            barred = self.rules.barred(state, node.id, event.seat) \
                if self.rules is not None else {}
            matched_action = next(
                (a for a in (*self.available_actions(state, node, event.seat),
                             *(action for action, _ in barred.values()),
                             *(self.rules.orders(state, node.id, event.seat).values()
                               if self.rules is not None else ()))
                 if a.id == event.action_id),
                None,
            )
            method = "choose" if matched_action else "none"
            if matched_action and self._still_acts(state, event.seat):
                self._keep_aim(state, self.rules.spoken(state, node.id, event.seat),
                               Reading(Outcome.TAKEN, matched_action.id), event.seat)
        elif (walk := self._walk(state, node, event)) or walk == "" and self.intent_llm is None:
            if not walk:
                return self._no_way(state, node, event)
            matched_action, method, walk_to = None, "move", walk
        elif not event.match_input:
            matched_action, method = None, "none"
        elif (only := self._takes_any_line(state, node, event)) is not None:
            matched_action, method = only, "any"
        else:
            matched_action, method, confidence, declined = await self._match_action(
                event.text, node, state, result
            )
            if matched_action is not None and matched_action.id.startswith(WALK_ID):
                walk_to, method = matched_action.id.removeprefix(WALK_ID), "move"
                matched_action = None
            elif matched_action is None and walk == "":
                return replace(self._no_way(state, node, event),
                               confidence=confidence, declined=declined)
        result.step_latencies["intent_match"] = (time.perf_counter() - t0) * 1000
        if (self.rules is not None and matched_action is not None
                and self._for_someone_else(state, node, event, matched_action)):
            matched_action, method, confidence = None, "none", None
        return Read(action=matched_action, method=method, confidence=confidence,
                    declined=declined, walk_to=walk_to, addressee=addressee,
                    rest=event.rest if matched_action is not None else "")

    def _only_talks(self, state: GameState, node: NarrativeNode, event: InputEvent) -> bool:
        """Whether a line said in another player's turn does nothing, by the words the engine knows."""
        assert self.rules is not None and state.mode is not None
        fight = self.rules.spoken(state, node.id, state.mode.seat)
        if event.kind != InputKind.SAY or fight is None:
            return False
        theirs = replace(fight, speaker=self.rules.speaker(event.seat))
        return combat_grammar.read(
            event.text, theirs, self._words, Memory()).outcome == Outcome.NOTHING

    async def _read_in_fight(self, state: GameState, node: NarrativeNode, event: InputEvent,
                             result: TurnResult) -> Read:
        """What the player whose turn it is in an encounter asks for.

        A line that names a choice exactly takes it. Any other is read by the
        place grammar (``galdr.story.combat_grammar``), which asks when several
        fit and never picks one. A line that declares nothing it can tell goes
        to the intent model, when there is one; the word matcher has no say in
        a fight. The model also says which of two forms an action has, when the
        line holds words the grammar cannot tell: "I hit him, but gently".

        What the grammar finds nothing possible in goes to the model too: a
        name in it may be only talk, as in "hold on, Bo, I hit him".

        A match the model is only half sure of (``intent_fight_confidence``)
        is asked about, and the player's yes runs it. The same match from the
        player's next line is a yes too.
        """
        assert self.rules is not None
        barred = {action.id: action for action, _ in self.rules.barred(
            state, node.id, event.seat).values()}
        available = {action.id: action
                     for action in self.available_actions(state, node, event.seat)}
        orders = self.rules.orders(state, node.id, event.seat)
        fight = self.rules.spoken(state, node.id, event.seat)
        assert fight is not None
        method, confidence, half_sure = "grammar", None, False
        memory = self._aim(state, event.seat)
        exact = match_exact(event.text, list(available.values()), list(barred.values()))
        if exact is not None:
            method, found = "exact", Reading(Outcome.TAKEN, exact.id)
        else:
            found = combat_grammar.read(event.text, fight, self._words, memory)
        ruled_out = found if found.outcome == Outcome.IMPOSSIBLE else None
        if found.outcome == Outcome.NOTHING and self.intent_llm is None:
            return Read(method="none")
        if self.intent_llm is not None and (found.outcome == Outcome.NOTHING or ruled_out):
            verdict, declined = await self._weighed(
                self._read_fight_llm(event.text, fight, state, event.seat), node, result)
            method, confidence = "intent", verdict.confidence
            half_sure = bool(declined) and self._worth_asking(verdict)
            if verdict.outcome == IntentOutcome.MATCH or half_sure:
                first = combat_grammar.settle(found.said or event.text, verdict.action.action,
                                              verdict.action.held, fight, self._words, memory)
                # What follows is played too, unless the model took that for the first thing said.
                if found.rest and first.outcome == Outcome.TAKEN:
                    then = replace(memory)
                    if (option := fight.about((first.option,)).option(first.option)) is not None:
                        then.keep(fight, option)
                    if first.option != combat_grammar.read(
                            found.rest, fight, self._words, then).option:
                        first = replace(first, said=found.said, rest=found.rest)
                found = first
            if found.outcome == Outcome.NOTHING or (
                    half_sure and found.outcome not in (Outcome.TAKEN, Outcome.ASK)):
                if ruled_out is None:
                    return Read(method="none", confidence=confidence, declined=declined)
                found = ruled_out
            if found is ruled_out:
                method = "grammar"
        elif found.other and self.intent_llm is not None:
            verdict, _ = await self._weighed(
                self._read_fight_llm(found.said or event.text, fight, state, event.seat),
                node, result)
            if verdict.outcome == IntentOutcome.MATCH and verdict.action.action \
                    == fight.about((found.other,)).option(found.other).action:
                method, confidence = "intent", verdict.confidence
                found = replace(found, option=found.other)
        if found.outcome != Outcome.TAKEN:
            return Read(method=method, confidence=confidence, asked=self._which(
                state, node, fight, found, event.text, event.seat))
        if half_sure and found.option not in barred:
            asked = self._unanswered.get(state.session_id)
            if asked is None or asked.action_id != found.option or event.text.rstrip().endswith("?"):
                self._pending[state.session_id] = _Pending(
                    seat=self._seat_key(state, event.seat), action_id=found.option,
                    text=found.said or event.text, rest=found.rest)
                action = (orders if found.option in orders else available)[found.option]
                return Read(method=method, confidence=confidence, declined=declined,
                            asked=self.lang.text("engine_lines.confirm", action=action.label))
        told = bool(found.rest) and self._left_to_do(state, node, fight, found, memory)
        self._keep_aim(state, fight.about((found.option,)), found, event.seat)
        if found.option in barred:  # the line is answered whole: nothing of it is played
            return Read(action=barred[found.option], method=method, confidence=confidence)
        return Read(action=(orders if found.option in orders else available)[found.option],
                    method=method, confidence=confidence, said=found.said, rest=found.rest,
                    rest_told=told)

    def _no_way(self, state: GameState, node: NarrativeNode, event: InputEvent) -> Read:
        """What a walk to a room that is not near is read as: the player hears where they can go."""
        near = [room.name for room in self.rules.rooms_near(state, node.id, event.seat).values()] \
            if self.rules is not None else []
        words = self.lang.words
        return Read(method="none", asked=self.lang.text(
            "engine_lines.ways_out", rooms=words.join(near, words.and_)) if near else "")

    def _worth_asking(self, verdict: IntentResult) -> bool:
        """Whether a match in an encounter that was not taken is sure enough to ask about."""
        limits = self.intent_fight_confidence
        return limits is not None and limits.ask is not None \
            and verdict.confidence is not None and verdict.confidence >= limits.ask

    def _left_to_do(self, state: GameState, node: NarrativeNode, fight: Fight, found: Reading,
                    memory: Memory) -> bool:
        """Whether the rest of a line does something else than its first part, and not nothing.

        "I hold on to Bo, and that's me done" leaves nothing, and neither does
        "I hit the guard, I hit him as hard as I can".
        """
        assert self.rules is not None
        later = combat_grammar.read(found.rest, fight, self._words, replace(memory))
        then, first = (fight.option(one) for one in (
            later.option or next(iter(later.among), ""), found.option))
        gives_up = self.rules.giving_up(state, node.id)
        if later.outcome == Outcome.NOTHING or gives_up in (found.option, later.option):
            return False
        return then is None or first is None or then.action != first.action \
            or (later.outcome == Outcome.TAKEN and then.slots != first.slots)

    def _resolve_turn(
        self,
        state: GameState,
        node: NarrativeNode,
        waiting: Waiting,
        result: TurnResult,
    ) -> tuple[TurnResolution, list[_Leg]]:
        """Steps 3 and 4: apply the mechanics of what was asked for, move between nodes.

        The turn counts once in ``player_turns`` and in ``turns_in_node``,
        which starts again from 0 when the turn enters another node. A turn
        that begins in an encounter is not counted in ``turns_in_node``.

        The target node's entry conditions are checked before the action's
        consequences are applied. When they refuse the player, the turn stays
        in the node, the branch's consequences are not applied, and the
        blocked transition is logged and reported. The roll and the stat
        weights still count: the player made the choice.

        In an encounter the input can name something that is not possible
        now, such as a blow at someone out of reach. The engine then says
        why, and the turn is not spent.

        Args:
            state: The session state; it is changed in place.
            node: The node the turn starts in.
            waiting: The turn: its input, what that was read as, and what
                the table has heard of it so far.
            result: The turn result. Step latencies ``mechanics`` and
                ``transition`` are added, and so are the
                consequences, the entered node with its ``on_enter`` effects
                and a blocked target.

        Returns:
            What the turn decided, and where it went, the node it started in
            first.

        Raises:
            Waits: A roll waits for its player; nothing has happened yet.
        """
        step_times = result.step_latencies
        event, read, heard = waiting.event, waiting.read, waiting.desk.heard
        matched_action, walk_to, addressee = read.action, read.walk_to, read.addressee
        in_encounter = state.mode is not None
        begun_by = state.mode.fired if state.mode is not None else None

        # Step 3: Mechanics
        t0 = time.perf_counter()
        dice_result = None
        state_changes: list[str] = []
        next_node_id = state.current_node_id

        blocked = ""
        action_lines: list[WrittenLine] = []
        closing: list[WrittenLine] = []
        kept: list[str] = []
        facts: list[str] = []
        directions: list[str] = []
        dead: list[bool] = []
        parted: _Parted | None = None
        written = False  # what was decided in an encounter has been said in written lines
        told: list[str] = []  # by the announcer, before a roll that waited

        if read.asked:
            return TurnResolution(method=read.method, confidence=read.confidence,
                                  declined=read.declined, from_node=node.id, node_id=node.id,
                                  asked=read.asked), []
        if matched_action and self.rules is not None:
            barred = self.rules.barred(state, node.id, event.seat)
            asked, addressee = self._ask_first(state, node, event, matched_action, addressee)
            if not asked and matched_action.id in barred:
                asked = barred[matched_action.id][1]
                if zone := self.rules.closer(state, node.id, matched_action.id):
                    asked = f"{asked} {self.lang.text('engine_lines.go_there_first', zone=zone)}"
            ordered = "" if asked else self.rules.give_order(
                state, node.id, matched_action.id, event.seat)
            if asked or ordered:
                return TurnResolution(
                    action=matched_action, method=read.method, confidence=read.confidence,
                    from_node=node.id, node_id=node.id, asked=asked, ordered=ordered,
                    addressee_id=addressee or "",
                ), []
            resolved = self.rules.resolve(
                state, node.id, matched_action.id, line=event.text, seat=event.seat,
                addressee=addressee, desk=waiting.desk,
            )
            output = resolved.output
            told = [line.announced for line in output.said if line.number in heard]
            output.lines = [line for line in output.lines if line.number not in heard]
            output.closing = [line for line in output.closing if line.number not in heard]
            dice_result = resolved.dice
            next_node_id = resolved.node_id
            blocked = resolved.blocked
            if blocked:
                logger.warning(
                    "Transition blocked: action %s in %s cannot enter %s",
                    matched_action.id, node.id, blocked,
                )
            changes, action_lines, closing = self._take_output(resolved.output, node.id, result)
            state_changes.extend(changes)
            kept, facts = resolved.output.kept, resolved.output.facts
            directions = resolved.output.directions
            parted = self._parted(waiting.desk, output, told, action_lines, closing, in_encounter,
                                  rolled=dice_result is not None)
            how = waiting.desk.narration
            written = how is not None and how.combat == "written" and in_encounter
            dead += [] if resolved.output.dead is None else [resolved.output.dead]
        elif matched_action:
            consequences = matched_action.consequences
            next_node_id = matched_action.target_node or state.current_node_id
            if matched_action.skill_check:
                ability = matched_action.skill_check
                roller = Roller(score=self.ruleset.score(state.pc().stats, ability))
                dice_result = resolve_check(
                    self.ruleset, "skill_check", ability, [roller], StreamRng(state),
                    dc=matched_action.dc,
                )
                if not dice_result.success:
                    consequences = matched_action.failure_consequences
                    next_node_id = matched_action.failure_node or state.current_node_id
            if next_node_id != state.current_node_id:
                target = self.scenario.get_node(next_node_id)
                if target is None or not self._can_enter(state, target):
                    blocked = next_node_id
                    logger.warning(
                        "Transition blocked: action %s in %s cannot enter %s; "
                        "its consequences were not applied",
                        matched_action.id, node.id, next_node_id,
                    )
                    next_node_id = state.current_node_id
                    consequences = []
            state_changes.extend(self._apply(consequences, state))
            if matched_action.stat_weights:
                for stat, weight in matched_action.stat_weights.items():
                    state.pc().stat_accumulator[stat] = (
                        state.pc().stat_accumulator.get(stat, 0.0) + weight
                    )
                logger.info("[STAT ACCUM] action=%s -> %s", matched_action.id, state.pc().stat_accumulator)
        elif walk_to:
            target = self.scenario.get_node(walk_to)
            if target is None or not self._can_enter(state, target, event.seat):
                blocked = walk_to
                logger.warning("Transition blocked: a walk from %s cannot enter %s",
                               node.id, walk_to)
            else:
                next_node_id = walk_to
        state.player_turns += 1
        if not in_encounter:
            state.turns_in_node += 1
        step_times["mechanics"] = (time.perf_counter() - t0) * 1000

        # Step 4: Node transition
        t0 = time.perf_counter()
        effects = [s for s in state_changes if s]
        result.effects.extend(effects)
        if blocked:
            result.blocked.append(blocked)
        legs = [_Leg(node, _LegCause.START, parted=parted, written=written)]
        if next_node_id != state.current_node_id:
            new_node = self.scenario.get_node(next_node_id)
            assert new_node is not None  # checked above, before the consequences
            cause = _LegCause.WALK if walk_to else _LegCause.ACTION
            legs.append(self._enter(state, new_node, cause, result))
            legs += self._follow_auto(state, new_node, result)
        if self.rules is not None:
            self._after_turn(state, legs, result, effects, begun_by, dead)
        if state.mode is not None or result.left:  # asked and offered in the scene, not here
            self._pending.pop(state.session_id, None)
            self._menu_shown.pop(state.session_id, None)
        if state.mode is None or result.left:  # one fight can lead into the next
            self._aimed.pop(state.session_id, None)
            self._nowhere.pop(state.session_id, None)
        step_times["transition"] = (time.perf_counter() - t0) * 1000

        return TurnResolution(
            action=matched_action,
            method=read.method,
            confidence=read.confidence,
            declined=read.declined,
            dice=dice_result,
            facts=facts,
            trigger_facts=[fact for leg in legs for fact in leg.facts],
            directions=[*directions, *legs[0].directions],
            from_node=node.id,
            node_id=[leg for leg in legs if leg.cause != _LegCause.ROUTE][-1].node.id,
            effects=effects,
            blocked=blocked,
            lines=action_lines,
            closing=closing,
            kept=kept,
            addressee=self.rules.addressees(node.id)[addressee][0]
            if self.rules is not None and addressee is not None else "",
            addressee_id=addressee or "",
            walk_to=walk_to,
            stopped=read.stopped,
            ruled_out=self._ruled_out(
                told, [*action_lines, *closing, *(line for leg in legs
                                            for line in (*leg.lines, *leg.closing))], dead),
        ), legs

    def _parted(self, desk: Desk, output: TurnOutput, told: list[str], lines: list[WrittenLine],
                closing: list[WrittenLine], in_encounter: bool, *,
                rolled: bool) -> _Parted | None:
        """Where a turn in an encounter is told in two parts; None for one that is told in one.

        It is told in one when nothing was decided in one of the parts, unless
        the others' part is said in written lines, and when the table has
        heard some of the others' part already, before a roll in it that waited.

        Args:
            desk: What the announcer knows of the action, with how the turn is told.
            output: What the turn's effects left, without the lines heard before.
            told: The keys of what the announcer said before a roll that waited.
            lines: The turn's written lines.
            closing: The lines that close it.
            in_encounter: Whether the encounter was played before the turn.
            rolled: The player's action had a check of its own, which leaves no fact.
        """
        how, own, facts = desk.narration, output.own, output.facts
        if how is None or own is None or len(facts) == own.facts \
                or any(number >= own.line for number in desk.heard):
            return None
        if how.combat == "written" and in_encounter:
            return None
        if how.others == "batched" and not own.facts and not rolled:
            return None
        split = sum(line.number < own.line for line in output.lines)
        ordered = [fact for first, end in output.ordered if first >= own.facts
                   for fact in facts[first:end]]
        return _Parted(
            facts=own.facts, directions=own.directions, lines=split, seen=own.state,
            told=facts[own.facts:] if how.others == "batched" else ordered,
            ruled_out=(self._ruled_out(told, lines[:split], [own.dead]),
                       self._ruled_out([], [*lines[split:], *closing],
                                       [] if output.dead is None else [output.dead])))

    def _ruled_out(self, told: list[str], lines: list[WrittenLine],
                   dead: list[bool]) -> list[str]:
        """What the narrator would contradict the announcer with (``guards.contradiction``).

        Args:
            told: The keys of what the announcer said before a roll that waited.
            lines: Everything the turn's rules said after that.
            dead: Whether anybody was dead, after each part of the turn that
                was played in an encounter.
        """
        if self.package is None or self.package.compiled.game.announcer is None:
            return []
        said = {*told, *(line.announced for line in lines)}
        missed = bool(said & _FAILED) and not said & _SUCCEEDED
        return [*(["hit"] if missed else []), *(["death"] if dead and not any(dead) else [])]

    def _compose(
        self,
        state: GameState,
        beat: _Beat,
        player_line: str,
        player_index: int | None,
        context: str,
        result: TurnResult,
    ) -> list[dict[str, str]]:
        """The narrator's messages for a generated beat: the direction and the decided outcome.

        The system message holds the stable and scene slots: the language
        rule, the engine's invariants, the identity (a package's
        ``direction.identity`` and ``rules``, or the scenario's
        ``global_system_prompt``), the tone of each result tier, the members
        present (a package's ``present`` cast with their direction and
        ``cover`` lines, or the node's voice), and the scene's title,
        direction and word cap. It is
        byte-identical between turns in a node. The history leaves out this
        turn's player line, which stands once in the user message with the
        actor's name. After it comes the outcome: the matched action's label
        and description and the result tier in words, or that no action was
        resolved, or the arrival in a new node, and what ``direct`` effects
        said. No dice totals, modifiers or DC are given. Every fixed word
        comes from the scenario's language package.

        Args:
            state: The session state.
            beat: A ``reply``, ``outcome``, ``arrival`` or ``fight`` beat.
            player_line: The player's line.
            player_index: Where the player's line sits in the dialog history.
            context: The geofence and ambient lines.
            result: The turn's result: its resolution, None on a signal, and
                who spoke, empty for the single player character.

        Returns:
            The messages, system first and user last.
        """
        resolution, seat = result.resolution, result.event.seat
        now, directions = beat.seen or state, beat.directions
        if beat.seen is not None and resolution is not None:  # the player's part of the turn
            resolution = resolution.model_copy(update={
                "facts": beat.facts, "directions": directions})
            directions = []
        actor = self._arriving(state, seat) if beat.kind == "arrival" \
            else self._speaker_name(state, seat)
        entries = [
            entry for index, entry in enumerate(state.dialog_history) if index != player_index
        ]
        said: list[str] = []
        if self._briefed and player_index is not None:
            said = [self._history_text(state, beat.node, e) for e in entries[player_index:]]
            entries = entries[:player_index]
        history = [
            {"role": "user" if e.speaker == "player" else "assistant",
             "content": self._history_text(state, beat.node, e)}
            for e in self._latest(entries)
        ]
        state_lines: list[str] = []
        party_lines: list[str] = []
        if self.rules is not None and self.package is not None:
            state_lines = self.rules.renderings(now, beat.node.id, seat)
            if self.package.compiled.party is not None and self.package.compiled.party.pcs:
                bands, words = self.lang.pack.enum_words.get("hp_band", {}), self.lang.pack.conditions
                party_lines = [
                    self.lang.text(
                        "prompt.party_line_away" if actor in now.away else "prompt.party_line",
                        pc=pc.name, hp_band=", ".join(
                            words.get(name, name) for name in pc.conditions
                        ) or bands.get(hp_band(pc.hp, pc.max_hp), ""))
                    for actor, pc in now.party.items()
                ]
        words = self._combat_words(state, beat)
        if said and beat.kind == "reply":  # the written lines have told it
            words = min(words or beat.node.max_response_length, WORDS_AFTER_LINES)
        known = self._told.get(state.session_id, frozenset())
        turn = outcome_turn_slots(
            self.lang, beat.kind, actor, player_line, resolution, context,
            [line for line in state_lines if line not in known], party_lines,
            known=[line for line in state_lines if line in known], only_this=self._briefed,
            arriving=self._arriving(state, seat) if beat.arrived else "", facts=beat.facts,
            directions=directions, said=said,
            leaving=self._briefed and beat.node.id != state.current_node_id,
            asked=self.lang.text("prompt.history_line", name=self._speaker_name(state, seat),
                                 text=player_line)
            if self._briefed and player_line and not said else "",
            words=words or beat.node.max_response_length if self._briefed else words,
            free=self._free_line(state, beat, seat),
        )
        return compose(
            self.lang, self._game_direction(), self._scene_direction(beat.node), turn, history
        ).messages

    def _free_line(self, state: GameState, beat: _Beat, seat: str) -> list[str]:
        """How a line that is no action is answered, in a game with ``direction.version: 2``."""
        if not self._briefed or beat.kind not in ("reply", "outcome"):
            return []
        assert self.package is not None
        turn_of = state.party[state.mode.seat].name \
            if state.mode is not None and state.mode.seat in state.party else ""
        return free_line(
            self.lang, table=self.package.compiled.game.players.max > 1, turn_of=turn_of,
            actions=[one.label for one in self.available_actions(state, beat.node, seat)]
            if beat.kind == "reply" else [],
            rooms=[room.name for room in self.rules.rooms_near(state, beat.node.id, seat).values()]
            if self.rules is not None else [])

    def _combat_words(self, state: GameState, beat: _Beat) -> int | None:
        """The word cap of a reply given while an encounter is played, or of what was decided in one.

        None where the scene's own cap holds: outside an encounter, and in a
        game whose ``combat_words`` is not below it.
        """
        words = self.package.compiled.game.limits.combat_words if self.package is not None else None
        if words is None or words >= beat.node.max_response_length:
            return None
        return words if state.mode is not None or beat.facts else None

    def _latest(self, entries: list[DialogEntry]) -> list[DialogEntry]:
        """The part of the dialog history that a model is given.

        It is the last ``history_turns`` entries. With ``direction.version: 2``
        it is as many turns: a player's line with all that was said after it.
        """
        turns = self._history_turns()
        if not turns:
            return []
        if self._briefed:
            lines = [at for at, entry in enumerate(entries) if entry.speaker == "player"]
            return entries[lines[-turns]:] if len(lines) >= turns else entries
        return entries[-turns:]

    def _history_text(self, state: GameState, node: NarrativeNode, entry: DialogEntry) -> str:
        """A history line as the narrator reads it (REGI-12).

        In a package's scene where more than one cast member is present, a
        line the cast said carries its speaker's name, so the model can tell
        the voices apart; with one voice, the line stands as it was said.
        With ``direction.version: 2`` it carries the speaker's tag in every
        scene, as the narrator is to write its own answer, and a player's line
        the name it goes under in the prompt.
        """
        speaker, text = entry.speaker, entry.text
        if speaker == "player" and self._briefed:
            return self.lang.text("prompt.history_line", text=text,
                                  name=self._speaker_name(state, entry.seat))
        if self.package is None or speaker == "player":
            return text
        if self._briefed:
            members = self.package.compiled.cast.members
            tag = next((one for one, member in members.items() if member.name == speaker), None)
            return f"[{tag}] {text}" if tag else text
        present = self.package.compiled.scenes[self.package.scene_refs[node.id]].present
        if len(present) < 2:
            return text
        return self.lang.text("prompt.history_line", name=speaker, text=text)

    @property
    def _briefed(self) -> bool:
        """Whether the game's narrator is briefed by version 2 (``direction.version``)."""
        return self.package is not None and self.package.compiled.game.direction.version == 2

    def _history_turns(self) -> int:
        """Dialog lines the narrator gets: the package's ``history_turns``, else 8."""
        if self.package is not None:
            return self.package.compiled.game.turn_policy.history_turns
        return HISTORY_TURNS

    def _game_direction(self) -> GameDirection:
        """The stable direction: the package's ``game.yaml``, or the scenario's global prompt."""
        if self.package is not None:
            return package_direction(self.package.compiled)
        return scenario_direction(self.scenario)

    def _scene_direction(self, node: NarrativeNode) -> SceneDirection:
        """The scene direction: the package's scene with its cast, or the format 1 node."""
        if self.package is not None:
            return package_scene(self.package.compiled, self.package.scene_refs[node.id])
        return node_direction(node)

    def system_prompt(self, node: NarrativeNode) -> str:
        """The narrator's system message in a node, the same in every session.

        Args:
            node: The node.

        Returns:
            The system message the narrator gets in that node.
        """
        return compose(
            self.lang, self._game_direction(), self._scene_direction(node), []
        ).prefix

    def _max_tokens(self, node: NarrativeNode, words: int | None = None) -> int:
        """The narrator's token limit for a node, from its word limit.

        The language package's ``tokens_per_word`` (in tenths), scaled by the
        model's ``tokenizer_percent``, converts words to tokens, never below
        ``token_floor``. ``words`` is the limit of one reply below the node's.
        """
        tokens = (
            (words or node.max_response_length) * self.lang.pack.tokens_per_word
            * self.tokenizer_percent // 1000
        )
        return max(self.token_floor, tokens)

    async def _match_action(
        self,
        player_input: str,
        node: NarrativeNode,
        state: GameState,
        result: TurnResult,
    ) -> tuple[NodeAction | None, str, float | None, str]:
        """Match the player's line to an available action, or to none.

        A line that names an action exactly (a digit, an action id or one of
        the action's written examples) takes it without a model. Otherwise,
        with an intent model, its answer decides: a named action is taken, and
        an explicit "none" leaves the turn in the node without a roll. A named
        action whose confidence is below ``intent_min_confidence`` counts as
        none. An answer that names no available action, or JSON that breaks
        the answer's schema, is a miss: it is logged as an error and
        journalled as the guard event ``intent_miss`` with the answer as it
        came. A line the model finds nothing sure in, or that no model has
        read, can still hold an example as a sentence of its own
        (``match_sentence``). A call that fails is counted in the usage's ``intent_errors``.
        The offline word matcher runs only when the model call fails or
        misses, and when no intent model was passed in. A line in an encounter
        never comes here (``_read_in_fight``).

        Args:
            player_input: The player's line.
            node: The node the turn starts in.
            state: The session state.
            result: The turn result; a miss is added to its guard events.

        Returns:
            The matched action or None, the method that decided (``exact``,
            ``intent``, ``sentence``, ``offline`` or ``none``), the intent model's
            confidence when it decided and gave one, and the action it named
            below the floor, or empty.
        """
        available = self.available_actions(state, node, result.event.seat)
        ways = self.ways(state, node, result.event.seat) if self.intent_llm is not None else []
        if not available and not ways:
            return None, "none", None, ""
        exact = match_exact(player_input, available)
        if exact is not None:
            return exact, "exact", None, ""
        if self._asks_menu(node, result.event):  # the choices answer it, not the likest of them
            return None, "none", None, ""

        pack = self.lang.pack
        named = match_sentence(player_input, available,
                               [*pack.no_words, *pack.matcher.negations])
        if self.intent_llm is not None:
            verdict, declined = await self._weighed(self._match_action_llm(
                player_input, [*available, *ways], state, result.event.seat), node, result)
            if verdict.outcome == IntentOutcome.MATCH:
                return verdict.action, "intent", verdict.confidence, ""
            if verdict.outcome == IntentOutcome.NONE:
                return named, "sentence" if named else "none", verdict.confidence, \
                    "" if named else declined
        if named is not None:
            return named, "sentence", None, ""
        action = self._match_action_offline(player_input, available, pack.matcher)
        return action, "offline" if action else "none", None, ""

    async def _weighed(self, asking: Awaitable[IntentResult], node: NarrativeNode,
                       result: TurnResult) -> tuple[IntentResult, str]:
        """The intent model's verdict, with its call counted and a match it is unsure of undone.

        Args:
            asking: The call.
            node: The node the turn starts in.
            result: The turn's result, for the usage and what the guards saw.

        Returns:
            The verdict, and the action it named below the limit
            (``intent_min_confidence``, or ``intent_fight_confidence`` in an
            encounter): the verdict is then a none that still holds it.
        """
        with collect_usage() as reported:
            verdict = await asking
        usage = result.usage
        usage.intent_calls += 1
        for item in reported:
            usage.intent_prompt_tokens += item.prompt_tokens
            usage.intent_completion_tokens += item.completion_tokens
            usage.intent_cache_read_tokens += item.cache_read_tokens
            usage.intent_cache_write_tokens += item.cache_write_tokens
        match verdict.outcome:
            case IntentOutcome.MATCH:
                in_fight = isinstance(verdict.action, FightAnswer)
                floor = self.intent_fight_confidence.take \
                    if in_fight and self.intent_fight_confidence is not None \
                    else self.intent_min_confidence
                # A match without a confidence is not a low one; the floor
                # acts on the confidence the model gave.
                if floor is not None and verdict.confidence is not None \
                        and verdict.confidence < floor:
                    declined = verdict.action.id if verdict.action else ""
                    logger.info(
                        "Intent model matched %s in %s at %.2f, below %.2f: no action",
                        declined or "?", node.id, verdict.confidence, floor,
                    )
                    return verdict.model_copy(
                        update={"outcome": IntentOutcome.NONE}), declined
            case IntentOutcome.ERROR:
                usage.intent_errors += 1
            case IntentOutcome.MISS:
                logger.error(
                    "Intent model answered %r in %s, which names no available action "
                    "or breaks the answer's schema; it is not used",
                    verdict.raw, node.id,
                )
                result.guard_events.append(GuardEvent(
                    kind=GuardKind.INTENT_MISS, node_id=node.id, sentence=verdict.raw,
                ))
        return verdict, ""

    @staticmethod
    def _match_action_offline(
        player_input: str,
        available: list[NodeAction],
        matcher: Matcher,
    ) -> NodeAction | None:
        """Offline matching, no LLM required. Priority order:

        1. An exact match (``match_exact``): a number as the 1-based index
           into the available actions, an action id, or a written example,
           ignoring case and surrounding punctuation.
        2. Content words: an input word of at least the language's
           ``min_prefix`` letters hits a word of an action when
           either of the two starts with the other, so "wait" hits
           "waiting" but "searched" does not hit "searching". Each action
           scores its hits on the label and id first and its hits on all of
           label, description and id second. The action with the highest score
           wins, but only when no other action has the same score. Label hits
           rank first because a description may name the other actions, as
           "not searching the wall" does in the_dark.

        Short words ("I", "no", "am") and the language's stopwords ("what",
        "that"; "egentligen" in Swedish) never match, so free questions such
        as "where am I" or "what was that" resolve to nothing instead of an
        action with a roll.

        Args:
            player_input: The player's line.
            available: The actions the player can take now.
            matcher: The language package's matcher words.

        Returns:
            The matched action, or None.
        """
        exact = match_exact(player_input, available)
        if exact is not None:
            return exact

        input_words = _content_words(player_input, matcher)
        if not input_words or not available:
            return None

        def hits(action_words: set[str]) -> int:
            return sum(
                1 for iw in input_words
                if any(iw.startswith(aw) or aw.startswith(iw) for aw in action_words)
            )

        scores: list[tuple[tuple[int, int], NodeAction]] = []
        for action in available:
            label_words = _content_words(f"{action.label} {action.id}", matcher)
            all_words = label_words | _content_words(action.description, matcher)
            scores.append(((hits(label_words), hits(all_words)), action))

        best = max(score for score, _ in scores)
        if best == (0, 0):
            return None
        winners = [action for score, action in scores if score == best]
        return winners[0] if len(winners) == 1 else None

    async def _match_action_llm(
        self,
        player_input: str,
        available: list[NodeAction],
        state: GameState,
        seat: str = "",
    ) -> IntentResult:
        """Ask the intent model which available action the player means.

        The prompt is the language package's ``matcher.intent_prompt`` with
        four slots: the speaker (``_speaker_name``), the
        latest dialog lines before this one (as many as the narrator gets,
        each a ``prompt.history_line``, or ``matcher.intent_no_history``),
        the player's line, and the menu, one ``matcher.intent_menu_line`` per
        available action with its written examples. Every line a player said
        goes in as a JSON string, so the prompt can mark it as data and no
        quote or line break in it can end that string early.

        Args:
            player_input: The player's line.
            available: The actions the player can take now.
            state: The session state, for the speaker's name and the
                dialog history.
            seat: Who spoke, or empty for the single player character.

        The answer must follow ``intent_schema``: an available action's id
        or ``none`` with a confidence. The schema goes to the adapter as
        ``response_schema``, which sends it as structured output.
        ``parse_intent_answer`` also reads an answer in text from a model or
        server that ignores it.

        Returns:
            A match with the action, an explicit none, an error when the call
            raised, or a miss when the answer names no available action.
        """
        lang = self.lang
        menu = "\n".join(
            lang.text(
                "matcher.intent_menu_line", id=a.id, label=a.label, description=a.description,
                examples=lang.text("matcher.intent_examples", examples=", ".join(
                    _as_data(example) for example in a.examples
                )) if a.examples else "",
            )
            for a in available
        )
        raw = await self._ask_intent(
            "matcher.intent_prompt", player_input, state, seat,
            intent_schema([a.id for a in available]), menu=menu)
        return IntentResult(outcome=IntentOutcome.ERROR) if raw is None \
            else parse_intent_answer(raw, available)

    async def _read_fight_llm(self, player_input: str, fight: Fight, state: GameState,
                              seat: str) -> IntentResult:
        """Ask the intent model what a line in an encounter means, a part at a time.

        It is given the actions there are choices of and the names of what
        each slot can hold, also what is not possible now, and answers with
        an action and an id for each slot. It is never asked for a choice:
        ``combat_grammar.settle`` says what the parts come to.

        Args:
            player_input: The player's line.
            fight: The encounter as it stands for them.
            state: The session state.
            seat: Who spoke.

        Returns:
            A match with a ``FightAnswer``, an explicit none, an error when the
            call raised, or a miss when the answer names what is not there.
        """
        known = {one.id: one for one in fight.actions}
        actions = {option.action: known[option.action] for option in fight.options}
        slots: dict[str, dict[str, str]] = {}
        me = fight.thing(combat_grammar.ACTOR, fight.speaker)
        here = me.zone if me is not None else ""
        for option in fight.options:
            for name, ident in option.slots.items():
                kind = known[option.action].slots[name]
                if kind == combat_grammar.ZONE and ident == here:
                    continue  # nobody goes to where they stand
                thing = fight.thing(kind, ident)
                slots.setdefault(name, {})[ident] = ", ".join(thing.names) if thing else ident
        schema = fight_schema(list(actions), {name: list(held) for name, held in slots.items()})
        raw = await self._ask_intent(
            "matcher.fight_prompt", player_input, state, seat, schema, longest_answer(schema),
            menu="\n".join(self._fight_row(action) for action in actions.values()),
            slots="\n".join([*(f"- {name}: " + "; ".join(
                f"{ident} ({said})" for ident, said in held.items())
                for name, held in slots.items()), *self._fight_places(fight)]))
        return IntentResult(outcome=IntentOutcome.ERROR) if raw is None else parse_fight_answer(
            raw, {name: action.slots for name, action in actions.items()}, slots)

    def _fight_row(self, action: Known) -> str:
        """An action in an encounter on the intent model's menu, with a few lines that mean it."""
        lines = [line for line in dict.fromkeys(action.lines) if line != action.label]
        examples = self.lang.text("matcher.intent_examples", examples=", ".join(
            _as_data(line) for line in lines[:_FIGHT_EXAMPLES])) if lines else ""
        return f"- {action.id}: {action.label}{examples}"

    def _fight_places(self, fight: Fight) -> list[str]:
        """Who stands where, for the intent model; empty in an encounter without zones."""
        stands: dict[str, list[str]] = {}
        for one in fight.things:
            if one.kind == combat_grammar.ACTOR and one.zone:
                stands.setdefault(one.zone, []).append(one.names[0])
        places = [f"{zone.names[0]} ({', '.join(stands[zone.id])})" for zone in fight.things
                  if zone.kind == combat_grammar.ZONE and zone.id in stands]
        return [self.lang.text("matcher.fight_places", places="; ".join(places))] if places else []

    async def _ask_intent(self, key: str, player_input: str, state: GameState, seat: str,
                          schema: dict[str, Any], room: int = 0, **slots: str) -> str | None:
        """The intent model's answer to a prompt, or None when the call failed.

        Args:
            key: The prompt's key in the language package.
            player_input: The player's line.
            state: The session state, for the speaker and the dialog history.
            seat: Who spoke.
            schema: What the answer must follow.
            room: The tokens the answer needs, when the role's own limit may be too low for it.
            **slots: What else the prompt holds.
        """
        assert self.intent_llm is not None
        lang = self.lang
        earlier = state.dialog_history
        if earlier and earlier[-1].speaker == "player":
            earlier = earlier[:-1]  # this turn's line, recorded before matching
        # An earlier player line goes under the seat that said it, never this speaker's.
        lines = [
            lang.text(
                "prompt.history_line",
                name=self._speaker_name(state, entry.seat) if entry.speaker == "player"
                else entry.speaker,
                text=_as_data(entry.text),
            )
            for entry in self._latest(earlier)
        ]
        prompt = lang.text(
            key,
            speaker=self._speaker_name(state, seat),
            history="\n".join(lines) or lang.text("matcher.intent_no_history"),
            text=_as_data(player_input),
            **slots,
        )
        limit = {"max_tokens": max(room, getattr(self.intent_llm, "max_tokens", 0))} \
            if room else {}
        try:
            return await self.intent_llm.generate_text(
                messages=[{"role": "user", "content": prompt}], response_schema=schema, **limit)
        except Exception as e:
            logger.error(f"Intent recognition failed: {e}")
            return None

    def _generate_fallback(self) -> str:
        """The line spoken when the narrator model fails.

        Never the node's direction and never dice numbers: only a written
        line, the scenario's ``fallback_line`` or the language package's
        ``engine_lines.fallback``. An empty ``fallback_line`` says nothing.

        Returns:
            The fallback line, or an empty string.
        """
        line = self.fallback_line
        if not line:
            logger.error("Narrator failed and the scenario's fallback_line is empty; saying nothing")
        return line

    async def _check_geofence(self, state: GameState, node: NarrativeNode) -> str:
        """The narrator's direction near the node's location, when the scenario uses GPS.

        Args:
            state: The session state, with the player's position if known.
            node: The node being narrated.

        Returns:
            The language package's ``prompt.geo.arrived`` inside the node's
            radius, ``prompt.geo.approaching`` while the signal is above the
            scenario's ``sources.geofence.approach_signal_permille``, and an
            empty string otherwise, without a position or when the
            scenario's ``sources.geo`` is off.
        """
        if not self.scenario.sources.geo:
            return ""
        if state.player_lat is None or state.player_lon is None:
            return ""

        thresholds = self.scenario.sources.geofence
        player = GeoPoint(state.player_lat, state.player_lon)
        result = check_proximity(player, node, thresholds.range_radii)
        if not result:
            return ""

        distance = f"{result.distance_meters:.0f}"
        if result.within_radius:
            return self.lang.text("prompt.geo.arrived", distance=distance)
        if result.signal_strength * 1000 > thresholds.approach_signal_permille:
            return self.lang.text("prompt.geo.approaching", distance=distance)
        return ""
