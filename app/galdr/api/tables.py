"""The sessions a server holds, each at a table of its own.

A table is one session with the engine that plays it. Nothing of a session is
left when its table is closed, and two groups never share a budget or, when
they bring keys of their own, a model client. REST and the WebSocket both
reach a turn through ``Table.hear``, which takes a line as ``galdr play``
does: a quit phrase saves and closes the table, an empty line lets a waiting
roll go, and what was said while a roll waited is played after it. A group
that is playing has one table, and whoever opens its name comes to that one.

Speech is made when a client asks for a line of what was said, and only then.
"""

from __future__ import annotations

import asyncio
import io
import itertools
import logging
import time
import wave
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from galdr.api.access import GroupKeys, unlogged
from galdr.config import Settings
from galdr.core.engine import GaldrEngine, SeatingError, TooFewError
from galdr.core.saves import group_name, names_a_group
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind, Segment, SegmentSource, TurnResult
from galdr.pkg.game import Game
from galdr.pkg.lang import Lang, load_lang
from galdr.regi.composer import package_lang
from galdr.rules.checks import CheckResult
from galdr.runtime.evening import Evening, GroupSave, Save, take_up
from galdr.runtime.metering import Metering, TurnClock
from galdr.runtime.profiles import RuntimeProfile
from galdr.runtime.providers import (
    MissingKeyError,
    Services,
    build_services,
    keys_of,
    turn_options,
)
from galdr.runtime.text_runner import parse_line
from galdr.runtime.voices import speech_languages, unbound_voices
from galdr.services.interfaces import STTService, audio_pieces, billed_characters
from galdr.services.mock_service import MockAIService

logger = logging.getLogger(__name__)

# How many of the last lines said a client can still ask to hear, and how many are kept as
# audio for another screen; one of the rest is made again.
LINES_KEPT = 100
SPEECH_KEPT = 8
# How many of the last replies a client that has been away can still get.
REPLIES_KEPT = 100
# How long a client that listens has to take a reply before it is left behind.
LISTENER_WAIT_S = 5
# How long a table is kept when its evening is over, so that the last lines can be read aloud.
LAST_LINES_S = 300
# How often the server looks for tables to close.
SWEEP_S = 30
# A group that comes back within this time goes on with the evening's cost.
EVENING = timedelta(hours=12)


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
        number: Which of the table's replies it is, higher than the one
            before; 0 for one that not everybody got, such as a question.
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
            none of several. The line is not played: a client sends it again
            with the ``seat`` that is chosen.
        asked: The line they are to choose for.
        asked_action: Its action, by id, when it was one of ``available_actions``.
        heard: The player's line, for the others at the table.
        seat: Who said it, by name, when that is known.
        checkpoint: The session has reached a save point.
        ended: The evening is over, and with it the game unless another one waits.
        evening: The evening the group is on, by id; empty in a game without evenings.
        next_evening: The one that begins the next time the group plays, once this one is over.
        closed: The session is over: the players have quit.
        latency_ms: The time the turns took.
        error: The code of a turn that could not be played.
        told: It has been handed to everybody who listens at the table; one
            that has not is for the client that asked, such as a question.
    """

    session_id: str
    number: int = 0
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
    asked: str = ""
    asked_action: str = ""
    heard: str = ""
    seat: str = ""
    checkpoint: bool = False
    ended: bool = False
    evening: str = ""
    next_evening: str = ""
    closed: bool = False
    latency_ms: int = 0
    error: str = ""
    told: bool = Field(default=False, exclude=True)


# Takes a reply, or None when the table is no longer there.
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
        replies: The last replies everybody got, for a client that comes to
            the table later or has been away.
        closed: The players have quit, or nobody has played for a while.
        used: When it was last used, by ``time.monotonic``.
        voiced: Lines can be read aloud.
        listened: The seconds a recognizer has listened since the last turn
            that was counted; the next one pays for them.
        listeners: Called with every reply, whichever client it answers, and
            with None when the table is no longer there.
        company: What the announcer says as the evening begins of those whose
            players are away; None when everybody is here.
    """

    def __init__(self, engine: GaldrEngine, state: GameState, services: Services,
                 save: Save | None = None, group: str = "", keys: GroupKeys | None = None,
                 voiced: bool = True) -> None:
        self.engine = engine
        self.state = state
        self.services = services
        self.group = group
        self.keys = keys
        self.evening = Evening(engine, state, self._sink, save)
        self.turns: list[TurnResult] = []
        self.replies: deque[Reply] = deque(maxlen=REPLIES_KEPT)
        self.closed = False
        self.used = time.monotonic()
        self.voiced = voiced
        self.listened = 0.0
        self.listeners: set[Listener] = set()
        self.company: Segment | None = None
        self._playing = asyncio.Lock()
        self._speaking = asyncio.Lock()
        # Lines and replies are counted from the clock's milliseconds, so that a table opened
        # later for the same session has higher numbers, and a client can say what it got last.
        self._numbers = itertools.count(time.time_ns() // 1_000_000)
        self._said: dict[int, Segment] = {}
        self._speech: dict[int, bytes] = {}
        # Characters synthesised since the last turn that was counted.
        self._owed = 0

    @property
    def busy(self) -> bool:
        """A turn is being played."""
        return self._playing.locked()

    @property
    def over(self) -> bool:
        """The evening is over: nothing more is played, but its last lines can be read aloud."""
        return self.closed or self.evening.result.ended

    @property
    def seats(self) -> list[str]:
        """The player characters a client can choose to speak for; none when there is only one."""
        seated = self.state.seated
        return [self.state.party[actor].name for actor in seated] if len(seated) > 1 else []

    @property
    def recognizer(self) -> STTService | None:
        """What takes recorded speech, or None when the runtime profile has nothing that does."""
        stt = self.services.stt
        return stt if isinstance(stt, STTService) else None

    async def enter(self) -> Reply:
        """Begin the evening, or say where it stands: with the last reply, once there is one."""
        async with self._playing:
            self.turns = []
            if self.over:
                return self._reply()
            if self.replies:
                return self.replies[-1]
            first = [self.company] if self.company is not None else []
            if self.state.started and self.engine.package is not None:
                first += self.engine.where(self.state)
                while (event := self.evening.said_meanwhile()) is not None:
                    await self._take(event)
                return await self._tell(self._reply(first))
            if not self.state.started and (call := self.engine.roll_call(self.state)) is not None:
                first.append(call)
            await self._take(InputEvent.start())
            return await self._tell(self._reply(first))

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
            What came of it. An empty line with no roll waiting plays nothing,
            nor does a line that nobody can be said to have said: then the
            reply asks who did.
        """
        async with self._playing:
            self.turns = []
            lang = self.engine.lang
            if self.over:
                return self._reply()
            self.used = time.monotonic()
            words = line if seat else parse_line(line).text
            if not action_id and lang.is_phrase(words, "meta.quit"):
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
            played = {"heard": event.text, "seat": event.seat}
            following: InputEvent | None = event
            while following is not None:
                if names := self.engine.who_speaks(self.state, following):
                    asked = self._reply(then=[self.engine.line(
                        self.state, "which_speaker", names=lang.words.join(names, lang.words.or_))])
                    asked = asked.model_copy(update={
                        "ask": names, "asked": following.text, "asked_action": following.action_id})
                    if following is event:
                        return asked
                    return await self._tell(asked.model_copy(update=played))
                try:
                    await self._take(following)
                except Exception:
                    if self.turns:  # what was played before it is not lost with it
                        await self._tell(self._reply().model_copy(update=played))
                    raise
                following = None if self.evening.over else self.evening.said_meanwhile()
            return await self._tell(self._reply().model_copy(update=played))

    async def _take(self, event: InputEvent) -> None:
        """Play one turn. It pays for the speech since the last one that was counted."""
        clock = TurnClock(heard_seconds=self.listened)
        clock.billed = owed = self._owed
        turn = await self.evening.take(event, clock)
        if turn.ran:
            self._owed -= owed
            self.listened -= clock.heard_seconds
        self.turns.append(turn)

    async def release(self) -> None:
        """Take the table away, once the turn and the speech under way are done.

        Nothing is played or spoken at it from then on, and the clients that
        listen are told.
        """
        async with self._playing, self._speaking:
            self.closed = True
            self._said.clear()
            self._speech.clear()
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
            segment = self._said.get(number)
            if segment is None or segment.voice is None:
                raise Refused("no_such_line")
            if not self.voiced:
                raise Refused("no_speech")
            self.used = time.monotonic()
            if number in self._speech:
                return self._speech[number]
            keeps = segment.source == SegmentSource.AUTHORED and not segment.player_text
            tts = self.services.written or self.services.tts if keeps else self.services.tts
            voice = self.engine.voice_from_afar(self.state, segment.node_id, segment.voice)
            self._owed += billed_characters(tts, segment.text, voice)
            try:
                pcm = b"".join([piece async for piece in audio_pieces(tts, segment.text, voice)])
            except Exception as exc:  # whatever the service raises, the evening goes on
                logger.error("[TTS] A line could not be spoken: %s", exc)
                raise Refused("speech_failed") from exc
            if not pcm:
                raise Refused("no_speech")
            rate = int(getattr(tts, "sample_rate", 16000))
            if getattr(tts, "reverb", False) and voice.reverb > 0:
                pcm = await asyncio.to_thread(_in_a_room, pcm, voice.reverb, rate)
            spoken = self._speech[number] = wav(pcm, rate)
            for old in list(self._speech)[:-SPEECH_KEPT]:
                del self._speech[old]
            return spoken

    async def _sink(self, segment: Segment, stream: AsyncIterator[str] | None) -> None:
        """Take a segment from the engine: nothing of it is spoken until a client asks."""
        if stream is not None:
            async for _ in stream:
                pass

    def _reply(self, more: Iterable[Segment] = (), then: Iterable[Segment] = ()) -> Reply:
        """The last input's turns as a client gets them, with what else is said before and after."""
        segments = [*more, *(one for turn in self.turns for one in turn.segments), *then]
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
            evening=self.state.evening, next_evening=self.state.next_evening,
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
        for old in list(self._said)[:-LINES_KEPT]:
            del self._said[old]
            self._speech.pop(old, None)
        return Said(number=number, scene=self._title(segment.node_id), speaker=segment.speaker, kind=segment.kind.value,
                    generated=segment.source == SegmentSource.GENERATED, text=segment.text,
                    delay_seconds=segment.delay_seconds)

    async def _tell(self, reply: Reply) -> Reply:
        """Hand the reply to every client that listens at the table, unless the turn failed."""
        if reply.error:
            return reply
        reply = reply.model_copy(update={"number": next(self._numbers)})
        self.replies.append(reply)
        await self._to_listeners(reply)
        return reply.model_copy(update={"told": True})

    async def _to_listeners(self, reply: Reply | None) -> None:
        async def hand(listener: Listener) -> None:
            try:
                await asyncio.wait_for(listener(reply), LISTENER_WAIT_S)
            except Exception:  # noqa: BLE001  a client that has gone never stops the table
                self.listeners.discard(listener)

        await asyncio.gather(*(hand(listener) for listener in list(self.listeners)))


def _in_a_room(pcm: bytes, reverb: float, rate: int) -> bytes:
    """16-bit mono PCM with reverb, as the voice loop plays it."""
    import numpy as np

    from galdr.utils.audio import apply_reverb

    return apply_reverb(np.frombuffer(pcm, dtype=np.int16), reverb, rate).tobytes()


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
                ``app/.env``, and a group cannot bring all that it needs.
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
        # The keys a group has to bring, by name; none when the server has its own.
        self.keys_needed: list[str] = []
        try:
            self._build(profile, settings)
        except MissingKeyError as exc:
            if profile.residency != "eu" or set(keys_of(profile)) - set(GroupKeys.model_fields):
                raise
            logger.warning("%s: a group has to bring its own keys", exc)
            self.keys_needed = keys_of(profile)
        # The game can be read aloud: the profile has speech, and every voice a name there.
        synthesis = profile.speech.synthesis
        self.speaks = synthesis is not None and synthesis.provider != "console"
        if self.speaks and game.package is not None:
            for issue in unbound_voices(game.package.compiled, profile, profile_name):
                logger.warning("Nothing is read aloud: %s", issue.message)
                self.speaks = False
        self._costs: dict[tuple[str, bool], Metering] = {}  # by group, and whether it pays itself
        self._tables: dict[str, Table] = {}
        self._opening = asyncio.Lock()

    def _build(self, profile: RuntimeProfile, settings: Settings | None) -> Services:
        services = build_services(profile, settings, stt_language=self.heard_in,
                                  tts_language=self.spoken_in)
        if isinstance(services.narrate, MockAIService):
            services.narrate.next_response = self.lang.text("engine_lines.play_mock_reply")
        return services

    @property
    def listens(self) -> bool:
        """The runtime profile has a recognizer that takes recorded speech."""
        recognition = self.profile.speech.recognition
        return recognition is not None and recognition.provider != "console"

    def __len__(self) -> int:
        return len(self._tables)

    async def sweep(self) -> None:
        """Take away every table that nobody has used for a while, or whose evening is over.

        Nothing is lost by it: a group's evening is saved after every turn.
        """
        now = time.monotonic()
        due = [ident for ident, table in self._tables.items()
               if not table.busy
               and now - table.used > (LAST_LINES_S if table.over else self.idle_seconds)]
        await asyncio.gather(*(self._close(table) for table in map(self._tables.pop, due)))

    async def keep_swept(self) -> None:
        """Sweep every now and then, for as long as the server runs."""
        while True:
            await asyncio.sleep(SWEEP_S)
            await self.sweep()

    async def _close(self, table: Table) -> None:
        """Let go of a table that is no longer the server's, and of its group's keys."""
        await table.release()
        if table.keys is not None:
            unlogged.forget(table.keys.secrets())
            table.keys = None
        logger.info("Session closed: %s", table.state.session_id)

    def get(self, session_id: str) -> Table | None:
        """The table of a session, or None when there is none."""
        return self._tables.get(session_id)

    async def open(self, name: str = "", group: str = "",
                   answers: dict[str, str] | None = None, seed: int | None = None,
                   keys: GroupKeys | None = None, away: Iterable[str] = ()) -> Table:
        """A table: the one a group is playing at, or a new one for a new or saved session.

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
            away: The player characters whose players are not here this
                evening, by name. A table that is open already keeps its own.

        Returns:
            The table; ``Table.enter`` begins.

        Raises:
            Refused: There is no room, the name cannot be a group's, a key is
                missing or not taken, the group is playing on other keys, too
                few are here, somebody cannot be away, or the players have a
                question to answer first.
        """
        if group and not names_a_group(group):
            raise Refused("group_name")
        group = group_name(group) if self.game.package is not None else ""
        await self.sweep()
        async with self._opening:  # two that open for one group never share its save
            for table in self._tables.values():
                if group and table.group == group and not table.over:
                    if table.keys != keys:
                        raise Refused("group_playing")
                    table.used = time.monotonic()
                    return table
            secrets = keys.secrets() if keys is not None else []
            unlogged.hide(secrets)
            try:
                table = await self._open(name, group, answers or {}, seed, keys, away)
            except BaseException:
                unlogged.forget(secrets)
                raise
            ident = table.state.session_id
            before = self._tables.get(ident)  # the session's last evening, which is over
            self._tables[ident] = table
        if before is not None:
            await self._close(before)
        return table

    async def _open(self, name: str, group: str, answers: dict[str, str], seed: int | None,
                    keys: GroupKeys | None, away: Iterable[str]) -> Table:
        if sum(not table.over for table in self._tables.values()) >= self.most:
            raise Refused("server_full")
        metering = self._cost_of(group, keys)
        services = self._services_for(keys, metering.profile)
        engine = self._engine(services, metering)
        try:
            absent = engine.absent(away)
        except TooFewError as exc:
            raise Refused("too_few") from exc
        except SeatingError as exc:
            raise Refused("away") from exc
        save = GroupSave(engine, group) if group else None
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
        table = Table(engine, state, services, save, group, keys, voiced=self.speaks)
        table.company = engine.sit_down(state, absent)

        def switch(name: str, fallback: RuntimeProfile) -> None:
            """The budget guard's switch: everything from the fallback."""
            if keys is not None and fallback.residency != "eu":
                raise Refused("keys_need_eu")
            table.services = rebuilt = self._build(
                fallback, keys.settings() if keys is not None else self.settings)
            engine.llm, engine.intent_llm = rebuilt.narrate, rebuilt.intent
            engine.tts = rebuilt.tts
            engine.set_turn_options(**self._options(fallback))

        metering.on_switch = switch
        return table

    def _cost_of(self, group: str, keys: GroupKeys | None) -> Metering:
        """What an evening has cost, which goes on when a group stops and comes back the same night."""
        now = datetime.now()
        self._costs = {whose: cost for whose, cost in self._costs.items()
                       if cost.started is not None and now - cost.started < EVENING}
        whose = (group, keys is not None)
        if whose in self._costs:
            return self._costs[whose]
        budget = self.game.package.compiled.game.budget if self.game.package is not None else None
        metering = Metering(self.profile_name, self.profile,
                            ceiling_sek=budget.max_sek_per_evening if budget else None)
        if group:
            self._costs[whose] = metering
        return metering

    def _services_for(self, keys: GroupKeys | None, profile: RuntimeProfile) -> Services:
        """What a session is played on, built from the server's keys or from a group's.

        Every session has services of its own: a synthesizer makes one line
        at a time, and no group waits for another's.
        """
        if keys is None and self.keys_needed:
            raise Refused("missing_key")
        if keys is not None and profile.residency != "eu":
            raise Refused("keys_need_eu")
        try:
            return self._build(profile, self.settings if keys is None else keys.settings())
        except MissingKeyError as exc:
            raise Refused("missing_key") from exc

    def _engine(self, services: Services, metering: Metering) -> GaldrEngine:
        """An engine for one session."""
        options = {**services.engine_options(), **self._options(services.profile)}
        return GaldrEngine(
            self.game.scenario, services.narrate, services.tts, intent_llm=services.intent,
            package=self.game.package, metering=metering, **options,
        )

    @staticmethod
    def _options(profile: RuntimeProfile) -> dict[str, Any]:
        """The profile's turn options, without the line said while the narrator is late.

        A reply comes whole, so nobody would hear it in time.
        """
        return {**turn_options(profile), "wait_after_seconds": None}
