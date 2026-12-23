"""The sessions a server holds, each at a table of its own.

A table is one session with the engine that plays it. Nothing of a session is
left when its table is closed, and two groups never share a budget or, when
they bring keys of their own, a model client. REST and the WebSocket both
reach a turn through ``Table.hear``, which takes a line as ``galdr play``
does: a quit phrase saves and closes the table, an empty line lets a waiting
roll go, and what was said while a roll waited is played after it.

Speech is made when a client asks for a line of what was said, and only then.
"""

from __future__ import annotations

import asyncio
import io
import itertools
import logging
import time
import wave
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from typing import Any

from pydantic import BaseModel, Field

from galdr.api.access import GroupKeys, unlogged
from galdr.config import Settings
from galdr.core.engine import GaldrEngine
from galdr.core.saves import names_a_group
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind, Segment, SegmentSource, TurnResult
from galdr.pkg.game import Game
from galdr.pkg.lang import Lang, load_lang
from galdr.regi.composer import package_lang
from galdr.rules.checks import CheckResult
from galdr.runtime.evening import Evening, GroupSave, Save, take_up
from galdr.runtime.metering import Metering, bill
from galdr.runtime.profiles import RuntimeProfile
from galdr.runtime.providers import (
    MissingKeyError,
    Services,
    build_services,
    keys_of,
    turn_options,
)
from galdr.runtime.text_runner import parse_line
from galdr.runtime.voices import speech_languages
from galdr.services.interfaces import STTService, billed_characters
from galdr.services.mock_service import MockAIService

logger = logging.getLogger(__name__)

# How many of the last lines said a client can still ask to hear.
LINES_KEPT = 32
# How long a client that listens has to take a reply before it is left behind.
LISTENER_WAIT_S = 5


class Refused(Exception):
    """The server does not do what was asked of it.

    Attributes:
        code: Why, such as ``server_full``; a question's key under
            ``engine_lines`` when the players have to answer first.
        text: The question, in the game's language; empty for any other code.
    """

    def __init__(self, code: str, text: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.text = text


class Said(BaseModel):
    """A piece of what was said.

    Attributes:
        number: Which of the table's lines it is; speech is asked for by it.
        scene: The title of the scene it is said in.
        speaker: Who says it, by name.
        kind: What it is, as ``Segment.kind``.
        generated: The narrator model wrote it.
        text: The words.
        delay_seconds: The pause before it.
    """

    number: int
    scene: str
    speaker: str
    kind: str
    generated: bool
    text: str
    delay_seconds: float = 0.0


class Waits(BaseModel):
    """A roll that waits for its player.

    Attributes:
        by: Whose it is, by name.
        phase: ``confirm`` until it is let go, or ``dice`` for a die on the table.
        stoppable: Its player can still do something else.
    """

    by: str
    phase: str
    stoppable: bool


class Reply(BaseModel):
    """What came of one input: every turn it led to, in one answer.

    Attributes:
        session_id: The session.
        text: Everything that was said, in one string.
        segments: The same, piece by piece.
        node_id: The scene the session now stands in.
        scene: Its title.
        available_actions: What can be chosen there, by ``id`` and ``label``.
        dice_result: The last check a player's action made.
        state_changes: What changed.
        check: The same check in words, its ability and how it went; empty
            in a game whose announcer says so.
        window: The roll that now waits, or None.
        ask: The player characters to choose between when a line said for
            none of several; the input was not played.
        heard: The player's line, for the others at the table.
        seat: Who said it, by name, when that is known.
        checkpoint: The session has reached a save point.
        ended: The game is over.
        closed: The session is over: the players have quit.
        latency_ms: The time the turns took.
        error: The code of a turn that could not be played.
        told: It has been handed to everybody who listens at the table; one
            that has not is for the client that asked, such as a question.
    """

    session_id: str
    text: str = ""
    segments: list[Said] = Field(default_factory=list)
    node_id: str = ""
    scene: str = ""
    available_actions: list[dict[str, str]] = Field(default_factory=list)
    dice_result: dict[str, Any] | None = None
    state_changes: list[str] = Field(default_factory=list)
    check: str = ""
    window: Waits | None = None
    ask: list[str] = Field(default_factory=list)
    heard: str = ""
    seat: str = ""
    checkpoint: bool = False
    ended: bool = False
    closed: bool = False
    latency_ms: int = 0
    error: str = ""
    told: bool = Field(default=False, exclude=True)


# Takes a reply, or None when the session has gone on at another table.
Listener = Callable[[Reply | None], Awaitable[None]]


class Table:
    """One session, the engine that plays it and the clients that listen to it.

    Attributes:
        engine: The session's own engine.
        state: The session.
        services: What it is played on.
        group: Whose evening it is, or empty for one that is not saved.
        keys: The group's own keys, or None when it plays on the server's.
        turns: The turns the last input led to.
        latest: The last reply everybody got, for a client that comes to the table later.
        closed: The players have quit, or have gone on somewhere else.
        used: When it was last played, by ``time.monotonic``.
        listeners: Called with every reply, whichever client it answers, and
            with None when the group has moved to another table.
    """

    def __init__(self, engine: GaldrEngine, state: GameState, services: Services,
                 save: Save | None = None, group: str = "", keys: GroupKeys | None = None) -> None:
        self.engine = engine
        self.state = state
        self.services = services
        self.group = group
        self.keys = keys
        self.evening = Evening(engine, state, self._sink, save)
        self.turns: list[TurnResult] = []
        self.latest: Reply | None = None
        self.closed = False
        self.used = time.monotonic()
        self.listeners: set[Listener] = set()
        self._playing = asyncio.Lock()
        self._speaking = asyncio.Lock()
        self._numbers = itertools.count()
        self._said: dict[int, Segment] = {}
        self._speech: dict[int, bytes] = {}
        # Characters synthesised since the last turn, which the next one pays for.
        self._owed = 0

    @property
    def busy(self) -> bool:
        """A turn is being played."""
        return self._playing.locked()

    @property
    def seats(self) -> list[str]:
        """The player characters a client can choose to speak for; none when there is only one."""
        party = self.state.party
        return [pc.name for pc in party.values()] if len(party) > 1 else []

    @property
    def recognizer(self) -> STTService | None:
        """What takes recorded speech, or None when the runtime profile has nothing that does."""
        stt = self.services.stt
        return stt if isinstance(stt, STTService) else None

    async def enter(self) -> Reply:
        """Begin the evening, or say where it stands."""
        async with self._playing:
            self.turns = []
            if self.closed or self.evening.result.ended:
                return self._reply()
            if self.state.started and self.engine.package is not None:
                return await self._tell(self._reply(self.engine.where(self.state)))
            call = None if self.state.started else self.engine.roll_call(self.state)
            self.turns = [await self.evening.take(InputEvent.start())]
            return await self._tell(self._reply([call] if call is not None else []))

    async def hear(self, line: str = "", *, seat: str = "", action_id: str = "",
                   lat: float | None = None, lon: float | None = None) -> Reply:
        """Take one input and play every turn it leads to.

        Args:
            line: What a player said or typed; ``Name:`` before it says who.
            seat: Who it was, when the client knows.
            action_id: The action chosen, instead of a line.
            lat: The player's latitude when on location.
            lon: The player's longitude when on location.

        Returns:
            What came of it. An empty line with no roll waiting plays nothing.
        """
        async with self._playing:
            self.turns = []
            lang = self.engine.lang
            if self.closed or self.evening.result.ended:
                return self._reply()
            if not action_id and lang.is_phrase(line, "meta.quit"):
                goodbye = self.evening.leave()
                self.closed = True
                return await self._tell(self._reply([goodbye] if goodbye is not None else []))
            if action_id:  # a button says what it does, so the action is not read back first
                event = InputEvent(kind=InputKind.CHOOSE, action_id=action_id, text=line.strip(),
                                   confirmed=True)
            elif line.strip():
                event = parse_line(line) if not seat else InputEvent.say(line.strip())
            elif self.evening.result.window is not None:
                event = InputEvent.let_go()
            else:
                return self._reply()
            event = event.model_copy(update={"seat": seat or event.seat, "lat": lat, "lon": lon})
            if names := self.engine.who_speaks(self.state, event):
                asked = self.engine.line(self.state, "which_speaker",
                                         names=lang.words.join(names, lang.words.or_))
                return self._reply([asked]).model_copy(update={"ask": names, "heard": event.text})
            following: InputEvent | None = event
            while following is not None:
                self.turns.append(await self.evening.take(following))
                following = None if self.evening.over else self.evening.said_meanwhile()
            return await self._tell(self._reply().model_copy(
                update={"heard": event.text, "seat": event.seat}))

    async def move(self) -> None:
        """Close the table for another, once the turn that is being played is over."""
        async with self._playing:
            self.closed = True
            await self._to_listeners(None)

    async def speech(self, number: int) -> bytes:
        """The speech of a line that was said, as a WAV file.

        It is made the first time it is asked for, in the voice the line was
        given, and counted in the evening's cost with the turn after it.

        Args:
            number: The line, by ``Said.number``.

        Raises:
            Refused: The line is not one of the last said, the runtime
                profile has no speech, or its service failed.
        """
        async with self._speaking:
            if number in self._speech:
                return self._speech[number]
            segment = self._said.get(number)
            if segment is None or segment.voice is None:
                raise Refused("no_such_line")
            keeps = segment.source == SegmentSource.AUTHORED and not segment.player_text
            tts = self.services.written or self.services.tts if keeps else self.services.tts
            voice = self.engine.voice_from_afar(self.state, segment.node_id, segment.voice)
            self._owed += billed_characters(tts, segment.text, voice)
            try:
                pcm = await tts.synthesize(segment.text, voice)
            except Exception as exc:  # whatever the service raises, the evening goes on
                logger.error("[TTS] A line could not be spoken: %s", exc)
                raise Refused("speech_failed") from exc
            if not pcm:
                raise Refused("no_speech")
            self._speech[number] = wav(pcm, int(getattr(tts, "sample_rate", 16000)))
            return self._speech[number]

    async def _sink(self, segment: Segment, stream: AsyncIterator[str] | None) -> None:
        """Take a segment from the engine: nothing of it is spoken until a client asks."""
        bill(self._owed)
        self._owed = 0
        if stream is not None:
            async for _ in stream:
                pass

    def _reply(self, more: Iterable[Segment] = ()) -> Reply:
        """The last input's turns as a client gets them, after what else is said."""
        self.used = time.monotonic()
        segments = [*more, *(one for turn in self.turns for one in turn.segments)]
        said = [self._number(one) for one in segments if one.text]
        now = self.evening.result
        checks = [turn.resolution.dice for turn in self.turns
                  if turn.resolution is not None and turn.resolution.dice is not None]
        window = now.window
        return Reply(
            session_id=self.state.session_id, text="\n\n".join(one.text for one in said),
            segments=said, node_id=self.state.current_node_id,
            scene=self._title(self.state.current_node_id),
            available_actions=now.available_actions,
            dice_result=checks[-1].model_dump(exclude={"crit"}) if checks else None,
            state_changes=[one for turn in self.turns for one in turn.effects],
            check=self._in_words(checks[-1]) if checks else "",
            window=Waits(by=self.state.party[window.by].name, phase=window.phase, stoppable=window.stoppable)
            if window is not None else None,
            checkpoint=any(turn.checkpoint for turn in self.turns), ended=now.ended,
            closed=self.closed, latency_ms=sum(turn.latency_ms for turn in self.turns),
            error=now.error,
        )

    def _title(self, node_id: str) -> str:
        node = self.engine.scenario.get_node(node_id)
        return node.title if node is not None else ""

    def _in_words(self, check: CheckResult) -> str:
        package, lang = self.engine.package, self.engine.lang
        if package is not None and package.compiled.game.announcer is not None:
            return ""
        return lang.text("engine_lines.play_check",
                         ability=lang.ruleset_word(f"prompt.abilities.{check.ability}"),
                         tier=lang.ruleset_word(f"engine_lines.play_tier_{check.tier}"))

    def _number(self, segment: Segment) -> Said:
        number = next(self._numbers)
        self._said[number] = segment
        for old in [one for one in self._said if one <= number - LINES_KEPT]:
            del self._said[old]
            self._speech.pop(old, None)
        return Said(number=number, scene=self._title(segment.node_id), speaker=segment.speaker, kind=segment.kind.value,
                    generated=segment.source == SegmentSource.GENERATED, text=segment.text,
                    delay_seconds=segment.delay_seconds)

    async def _tell(self, reply: Reply) -> Reply:
        """Hand the reply to every client that listens at the table."""
        self.latest = reply
        await self._to_listeners(reply)
        return reply.model_copy(update={"told": True})

    async def _to_listeners(self, reply: Reply | None) -> None:
        for listener in list(self.listeners):
            try:
                await asyncio.wait_for(listener(reply), LISTENER_WAIT_S)
            except Exception:  # noqa: BLE001  a client that has gone never stops the table
                self.listeners.discard(listener)


def wav(pcm: bytes, rate: int) -> bytes:
    """16-bit mono PCM as a WAV file, which says its own rate."""
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(pcm)
    return out.getvalue()


class Tables:
    """Every table of a server, up to a number of them and as long as they are used."""

    def __init__(self, game: Game, profile: RuntimeProfile, *, profile_name: str = "",
                 settings: Settings | None = None, most: int = 50,
                 idle_minutes: float = 240) -> None:
        """No tables yet.

        Args:
            game: The game the server plays.
            profile: The runtime profile it plays on.
            profile_name: The profile as the server was given it.
            settings: The server's keys.
            most: How many sessions it holds at once.
            idle_minutes: How long a table nobody plays at is kept.

        Raises:
            MissingKeyError: The profile needs a key that is not in
                ``app/.env``, and no group can bring its own.
        """
        self.game = game
        self.profile = profile
        self.profile_name = profile_name
        self.settings = settings
        self.most = most
        self.idle_seconds = idle_minutes * 60
        self.heard_in, self.spoken_in = speech_languages(game)
        self.lang: Lang = package_lang(game.package.compiled) if game.package is not None \
            else load_lang(game.scenario.language, game.scenario.lang_override)
        self.services: Services | None = None
        try:
            self.services = self._build(profile, settings)
        except MissingKeyError as exc:
            if profile.residency != "eu":
                raise
            logger.warning("%s: a group has to bring its own keys", exc)
        self._tables: dict[str, Table] = {}
        self._opening = asyncio.Lock()

    def _build(self, profile: RuntimeProfile, settings: Settings | None) -> Services:
        services = build_services(profile, settings, stt_language=self.heard_in,
                                  tts_language=self.spoken_in)
        if isinstance(services.narrate, MockAIService):
            services.narrate.next_response = self.lang.text("engine_lines.play_mock_reply")
        return services

    @property
    def keys_needed(self) -> list[str]:
        """The keys a group has to bring, by name; none when the server has its own."""
        return keys_of(self.profile) if self.services is None else []

    @property
    def speaks(self) -> bool:
        """The runtime profile has speech."""
        return self.profile.speech.synthesis is not None

    @property
    def listens(self) -> bool:
        """The runtime profile has a recognizer that takes recorded speech."""
        recognition = self.profile.speech.recognition
        return recognition is not None and recognition.provider != "console"

    def __len__(self) -> int:
        return len(self._tables)

    def sweep(self) -> None:
        """Close every table that nobody has used for a while.

        Nothing is lost by it: a group's evening is saved after every turn.
        """
        now = time.monotonic()
        for ident, table in list(self._tables.items()):
            if table.closed or not table.busy and now - table.used > self.idle_seconds:
                table.closed = True
                del self._tables[ident]
                if table.keys is not None:
                    unlogged.forget(table.keys.secrets())
                logger.info("Session closed: %s", ident)

    def get(self, session_id: str) -> Table | None:
        """The table of a session, or None when there is none."""
        self.sweep()
        return self._tables.get(session_id)

    async def open(self, name: str = "", group: str = "",
                   answers: dict[str, str] | None = None, seed: int | None = None,
                   keys: GroupKeys | None = None) -> Table:
        """A new table, for a new session or for the one a group has saved.

        A group that sits at another table moves from it.

        Args:
            name: The character's name, in a scenario file.
            group: Whose evening it is, in a package: it is saved under this
                name. Empty saves nothing.
            answers: What the players have answered to the questions about
                their save, by the question's code.
            seed: The dice seed of a new session, or None to draw one.
            keys: The group's own keys, which it then plays on alone: none
                of the server's is used, and only a runtime profile with
                ``residency: eu`` is played (decision 42).

        Returns:
            The table; ``Table.enter`` begins.

        Raises:
            Refused: There is no room, the name cannot be a group's, a key is
                missing or not taken, or the players have a question to
                answer first.
        """
        if group and not names_a_group(group):
            raise Refused("group_name")
        secrets = keys.secrets() if keys is not None else []
        unlogged.hide(secrets)
        try:
            async with self._opening:  # two that open for one group never share its save
                return await self._open(name, group, answers or {}, seed, keys)
        except BaseException:
            unlogged.forget(secrets)
            raise

    async def _open(self, name: str, group: str, answers: dict[str, str], seed: int | None,
                    keys: GroupKeys | None) -> Table:
        for table in list(self._tables.values()):
            if group and table.group == group:
                await table.move()
        self.sweep()
        if len(self._tables) >= self.most:
            raise Refused("server_full")
        services, package = self._services_for(keys), self.game.package
        budget = package.compiled.game.budget if package is not None else None
        metering = Metering(self.profile_name, self.profile,
                            ceiling_sek=budget.max_sek_per_evening if budget else None)
        engine = self._engine(services, metering)
        save = GroupSave(engine, group) if group and package is not None else None
        if save is None:
            state = engine.create_session(name or "Traveler", rng_seed=seed)
        else:
            left = dict(answers)

            async def ask(key: str) -> str:
                if key not in left:
                    raise Refused(key, engine.lang.text(f"engine_lines.{key}"))
                return left.pop(key)

            taken = await take_up(save, ask, engine.lang, seed)
            if taken is None:
                raise Refused("save_kept")
            state, _ = taken
        table = Table(engine, state, services, save, group, keys)

        def switch(name: str, fallback: RuntimeProfile) -> None:
            """The budget guard's switch: everything from the fallback."""
            if keys is not None and fallback.residency != "eu":
                raise Refused("keys_need_eu")
            table.services = rebuilt = self._build(
                fallback, keys.settings() if keys is not None else self.settings)
            engine.llm, engine.intent_llm = rebuilt.narrate, rebuilt.intent
            engine.tts = rebuilt.tts
            engine.set_turn_options(**turn_options(fallback))

        metering.on_switch = switch
        self._tables[state.session_id] = table
        return table

    def _services_for(self, keys: GroupKeys | None) -> Services:
        """What a session is played on: the server's own services, or some built from a group's keys."""
        if keys is None:
            if self.services is None:
                raise Refused("missing_key")
            return self.services
        if self.profile.residency != "eu":
            raise Refused("keys_need_eu")
        try:
            return self._build(self.profile, keys.settings())
        except MissingKeyError as exc:
            raise Refused("missing_key") from exc

    def _engine(self, services: Services, metering: Metering) -> GaldrEngine:
        """An engine for one session, with a budget of its own."""
        return GaldrEngine(
            self.game.scenario, services.narrate, services.tts, intent_llm=services.intent,
            package=self.game.package, metering=metering, **services.engine_options(),
        )
