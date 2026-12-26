"""GALDR voice loop: play a game by voice, on the services a runtime profile names.

Designed for visually impaired players. No screen required.

Run (the path is resolved against the working directory):
    python app/voice_play.py --game packages/games/fyrstationen --profile eu
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --journal turns.jsonl
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --profile eu
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --profile mock_voice
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --profile claude \
        --lines-from evening.jsonl --journal again.jsonl

``--game`` takes a game package folder, its ``build/compiled.json`` or a
format 1 scenario file; ``--scenario`` is the same option. Each line is
spoken in the voice of whoever says it, and the game's language package says
which language is spoken and listened for. While a roll waits for its player
the loop listens for as long as the game sets, and silence then lets the
roll go. In a game with several player characters the loop asks who spoke
when it needs to know, unless ``--buttons`` gives each player a button.

A package is saved after every turn, under the name ``--group`` gives. The
next evening the loop asks whether to go on, and says again where the group is.

``--profile`` names a runtime profile in ``config/runtime/`` or the path to
one; the default is ``azure``. ``build_services`` builds every service from
it, and the profile must have speech recognition and synthesis. With
``azure``, Azure OpenAI is the narrator and the intent model, and Azure AI Speech recognises
the player and speaks; a scenario file is read by the voice
en-GB-Ollie:DragonHDLatestNeural and heard in en-US. The keys are read from ``app/.env``, and a microphone is needed. With
``mock_voice``, the mock model narrates and the console stands in for speech:
the loop prints what it would say and reads typed lines, with no keys, no
network and no sound.

``--lines-from`` plays an evening again without a player: the loop hears the
player's lines from a turn journal in order, starts a new session with that
journal's dice seed and ends after the last line. Everything else runs as on
the evening, the intent model and the narrator included, so its turns
measure the same span as a played evening. The save file is neither read
nor written.

Generated narration is spoken as it streams: the first sentence goes to
synthesis alone, and later sentences are merged into chunks of at least the
profile's ``audio.chunk_min_chars``, each synthesised while the one before
it plays. Azure sends each chunk's audio in pieces while it synthesises, and
a chunk starts playing once its first ``PREBUFFER_MS`` of audio is in, long
before its synthesis is done. Scripted text plays the same way, as one
chunk. Every turn runs on a clock
that starts when the speech recognizer returns; the loop marks the first
chunk, its synthesis and the start of playback, and the engine logs the
turn's ``[TURN]`` line and journals it. The profile's budget guard may
switch every service to its fallback profile during the evening.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import queue
import re
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).parent))

# Force UTF-8 on Windows so em dashes and other Unicode in authored content
# don't appear as ? in the console. Must run before logging.basicConfig.
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from galdr.config import SettingsError
from galdr.core.engine import GaldrEngine, SeatingError
from galdr.core.saves import names_a_group
from galdr.core.state import GameState
from galdr.core.turn import (
    Expected,
    InputEvent,
    Interrupted,
    Segment,
    SegmentKind,
    SegmentSink,
    SegmentSource,
)
from galdr.pkg.game import Game, load_game, package_folder
from galdr.pkg.loader import PackageError
from galdr.pkg.sounds import sound_files
from galdr.runtime.buttons import Buttons, keyboard
from galdr.runtime.evening import Evening, GroupSave, Save, ScenarioSave, take_up
from galdr.runtime.journal import TurnJournal, read_journal
from galdr.runtime.metering import Metering, TurnClock, bill, hold, mark
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.providers import MicrophoneSTT, MissingKeyError, build_services, turn_options
from galdr.runtime.sounds import Sounds
from galdr.runtime.speech_cache import KeptSpeech
from galdr.runtime.voices import speech_languages, unbound_voices
from galdr.services.interfaces import (
    LLMService,
    TTSService,
    VoiceParams,
    audio_pieces,
    billed_characters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


_NARRATOR_VOICE = VoiceParams(character_name="Narrator", style="narrator")

# The least characters per chunk after the first when no profile gives
# ``audio.chunk_min_chars``; the shipped profiles use the same value.
DEFAULT_CHUNK_MIN_CHARS = 200


class _NullTTS:
    """Engine-internal stub. Engine calls synthesize() for state; voice loop handles playback directly."""

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        return b""


async def speak(tts, text: str, voice: VoiceParams) -> None:
    """Plain playback: no barge-in. Use only for system prompts where interruption is meaningless."""
    text = _clean_text(text)
    if not text:
        return
    mark("first_chunk")
    if isinstance(tts, KeptSpeech):
        await narrate_sentences(tts, text, voice)
        return
    bill(billed_characters(tts, text, voice))
    if hasattr(tts, "speak"):
        await tts.speak(text, voice)
    else:
        audio = await tts.synthesize(text, voice)
        mark("first_synthesis")
        if audio:
            import numpy as np
            import sounddevice as sd
            audio_array = np.frombuffer(audio, dtype=np.int16)
            mark("playback")
            sd.play(audio_array, samplerate=_sample_rate(tts))
            sd.wait()



Player = Callable[[Iterable[bytes]], None]

# A chunk starts playing once this much of its audio is in. Azure HD sent its
# pieces about 4.5 times faster than they play, and a 32-second opening never
# needed more than 27 ms in hand to play without a gap (measured 2026-12-18).
PREBUFFER_MS = 100


# How much of the speech is handed to the speaker at a time: a press stops it within this.
BLOCK_MS = 50


def _blocks(pieces: Iterable[bytes], stop: threading.Event, size: int) -> Iterator[bytes]:
    """The audio in blocks of at most ``size`` bytes, until ``stop`` is set."""
    for piece in pieces:
        for start in range(0, len(piece), size):
            if stop.is_set():
                return
            yield piece[start:start + size]


def _player(tts: object, voice: VoiceParams) -> Player:
    """Blocking playback of one chunk's PCM pieces on the speaker, each as it arrives.

    The voice's reverb, when the profile adds it, runs on from piece to
    piece, so the chunk sounds as if it had been played whole. The audio
    libraries are imported at the first playback, so a synthesizer that
    returns no audio, such as the console, plays without them.
    """
    reverb = voice.reverb if _reverb_on(tts) else 0.0
    rate = _sample_rate(tts)

    def play(pieces: Iterable[bytes]) -> None:
        import numpy as np
        import sounddevice as sd
        from galdr.utils.audio import StreamingReverb

        room = StreamingReverb(reverb, rate)
        odd = b""
        # Closing the stream waits until everything written has played.
        with sd.OutputStream(samplerate=rate, channels=1, dtype="int16") as out:
            for piece in pieces:
                data = odd + piece
                end = len(data) - len(data) % 2
                odd = data[end:]
                if end:
                    out.write(room.process(np.frombuffer(data[:end], dtype=np.int16)))

    return play


async def narrate_stream(
    tts,
    token_stream: AsyncIterator[str],
    voice: VoiceParams,
    min_chars: int = DEFAULT_CHUNK_MIN_CHARS,
    play: Player | None = None,
    after: Callable[[], Awaitable[None]] | None = None,
) -> str:
    """Speak a generated reply as it streams, sentence by sentence.

    The first sentence is the first chunk: it goes to synthesis as soon as it
    arrives. Later sentences are merged into chunks of at least
    ``min_chars``; each chunk is synthesised as soon as it is complete and
    the synthesis before it is done, while earlier chunks play, and the
    chunks play in order. A synthesizer with ``synthesize_stream`` hands over
    a chunk's audio in pieces, and the chunk starts playing once
    ``PREBUFFER_MS`` of it is in, long before its synthesis is done. Any
    other synthesizer hands over the whole audio when the synthesis is done.
    One synthesis runs at a time, so the synthesizer and the provider never
    get parallel requests. The turn's clock gets ``first_chunk``,
    ``first_synthesis`` (the first chunk's first audio) and ``playback``.

    Args:
        tts: The speech synthesizer.
        token_stream: The engine's guarded sentences.
        voice: The voice to speak in.
        min_chars: The least characters of every chunk after the first
            (the profile's ``audio.chunk_min_chars``).
        play: Blocking playback of one chunk's audio pieces, which it gets
            as they arrive; None plays on the speaker. It runs off the
            event loop.
        after: Awaited before the first audio plays, while the synthesis is
            already under way: what the players are hearing now.

    Returns:
        '' always.
    """
    spoken: list[str] = []
    if not hasattr(tts, "synthesize"):
        # Fallback for TTS services without synthesize()
        async for chunk in _chunked_stream(token_stream, min_chars):
            spoken.append(chunk)
            if after is not None:
                await after()
            await speak(tts, chunk, voice)
        _log_spoken(spoken)
        return ""

    play = play or _player(tts, voice)
    prebuffer = _sample_rate(tts) * 2 * PREBUFFER_MS // 1000
    block = _sample_rate(tts) * BLOCK_MS // 1000 * 2
    loop = asyncio.get_running_loop()
    Audio = asyncio.Queue[bytes | None]
    chunks: asyncio.Queue[tuple[asyncio.Task[None], Audio] | None] = asyncio.Queue()
    pending: list[asyncio.Task[None]] = []
    # Waiters get the lock in the order they asked, so chunks are synthesised in order.
    one_at_a_time = asyncio.Lock()

    async def synthesize(text: str, first: bool, audio: Audio) -> None:
        try:
            async with one_at_a_time:
                bill(billed_characters(tts, text, voice))
                async for piece in audio_pieces(tts, text, voice):
                    if piece:
                        if first:
                            mark("first_synthesis")
                        audio.put_nowait(piece)
        except Exception as exc:  # noqa: BLE001  what came is played, and the evening goes on
            logger.error("[TTS] A line was not made to its end: %s", exc)
        else:
            if first:
                mark("first_synthesis")
        finally:
            audio.put_nowait(None)

    async def play_chunk(audio: Audio) -> None:
        held: list[bytes] = []
        size = 0
        piece: bytes | None = b""
        while size < prebuffer and (piece := await audio.get()) is not None:
            held.append(piece)
            size += len(piece)
        if not held:
            return
        mark("playback")
        if after is not None:  # the speech is ready, and a sound is what the players hear first
            await after()
        await hold(voice.min_delay_ms)
        feed: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        feed.put(b"".join(held))
        stop = threading.Event()
        playing = loop.run_in_executor(None, play, _blocks(iter(feed.get, None), stop, block))
        try:
            if piece is not None:
                while (piece := await audio.get()) is not None:
                    feed.put(piece)
            feed.put(None)
            await asyncio.shield(playing)
        except BaseException:
            # Cut short: the speaker is quiet before anybody is listened to.
            stop.set()
            feed.put(None)
            await asyncio.wait({playing})
            raise

    async def player() -> None:
        while (item := await chunks.get()) is not None:
            task, audio = item
            await play_chunk(audio)
            await task

    player_task = asyncio.create_task(player())
    try:
        async for chunk in _chunked_stream(token_stream, min_chars):
            if player_task.done():
                break
            mark("first_chunk")
            audio: Audio = asyncio.Queue()
            task = asyncio.create_task(synthesize(chunk, not spoken, audio))
            spoken.append(chunk)
            pending.append(task)
            chunks.put_nowait((task, audio))
        chunks.put_nowait(None)
        await player_task
    finally:
        unfinished = [task for task in (player_task, *pending) if not task.done()]
        for task in unfinished:
            task.cancel()
        if unfinished:
            await asyncio.wait(unfinished)

    _log_spoken(spoken)
    return ""


def _log_spoken(chunks: list[str]) -> None:
    """Log how much was said and never the words, which may be a player's own."""
    if chunks:
        logger.info("[NARRATOR] chunks=%d chars=%d", len(chunks), sum(map(len, chunks)))


async def _one(text: str) -> AsyncIterator[str]:
    yield text


def _reverb_on(tts: object) -> bool:
    """Whether playback adds reverb: the synthesizer carries the profile's ``audio.reverb``."""
    return bool(getattr(tts, "reverb", False))


def _sample_rate(tts: object) -> int:
    """The rate of the synthesizer's PCM; 16 kHz for one that does not say."""
    return int(getattr(tts, "sample_rate", 16000))


_MD_NOISE = re.compile(r'\*{1,3}|_{1,2}|`|^#{1,6}\s*', re.MULTILINE)


def _clean_text(text: str) -> str:
    return _MD_NOISE.sub('', text).strip()



async def _chunked_stream(
    sentences: AsyncIterator[str], min_chars: int = DEFAULT_CHUNK_MIN_CHARS
) -> AsyncIterator[str]:
    """Yield the first sentence at once, then later sentences merged into chunks.

    The engine has already split the narrator's text into sentences with the
    language package's abbreviations, so they are merged here, never split
    again. After the first sentence, a chunk is yielded as soon as it holds
    at least ``min_chars``, and the rest when the stream ends.

    Args:
        sentences: The engine's sentences.
        min_chars: The least characters of every chunk after the first.

    Yields:
        The chunks, in order.
    """
    first = True
    buf = ""
    async for sentence in sentences:
        if first:
            first = False
            yield sentence
            continue
        buf = f"{buf} {sentence}" if buf else sentence
        if len(buf) >= min_chars:
            yield buf
            buf = ""
    if buf:
        yield buf


async def narrate_sentences(tts, text: str, voice: VoiceParams, play: Player | None = None,
                            after: Callable[[], Awaitable[None]] | None = None) -> str:
    """Speak scripted text, known in full, as one chunk.

    One synthesis covers the whole block, since there is no model latency
    to overlap with. It plays like the first chunk of a generated reply:
    from its first audio pieces when the synthesizer streams, which an
    opening of a few hundred characters needs, since its whole synthesis
    can take several seconds.

    Args:
        tts: The speech synthesizer.
        text: The scripted text.
        voice: The voice to speak in.
        play: As for ``narrate_stream``.
        after: As for ``narrate_stream``.

    Returns:
        '' always.
    """
    text = _clean_text(text)
    if not text:
        return ""
    return await narrate_stream(tts, _one(text), voice, play=play, after=after)


@dataclass(frozen=True)
class _Table:
    """The voice loop as the engine's sink: what is said, and the sounds among it."""

    speak: SegmentSink
    sound: Callable[[str], None]

    async def __call__(self, segment: Segment, stream: AsyncIterator[str] | None) -> None:
        await self.speak(segment, stream)


@dataclass
class _Live:
    """The speech services and chunk size the loop plays with; the budget guard may replace them."""

    tts: TTSService
    written: TTSService
    stt: MicrophoneSTT
    chunk_min_chars: int


def journal_lines(path: Path) -> tuple[int, list[str]]:
    """The dice seed and the player's lines of a turn journal with one session.

    Args:
        path: The journal's JSONL file.

    Returns:
        The session's seed and its said lines, in order.

    Raises:
        ValueError: The journal holds no session, more than one, or lines
            of several players, which the loop could not tell apart.
    """
    records = read_journal(path)
    seeds = {record.session_id: record.seed for record in records}
    if len(seeds) != 1:
        raise ValueError(f"{path} holds {len(seeds)} sessions; give a journal of one session")
    if any(record.seat for record in records):
        raise ValueError(f"{path} holds lines of several players; galdr replay plays it again")
    lines = [record.text for record in records if record.kind == "say"]
    return next(iter(seeds.values())), lines


class JournalSTT:
    """Hears a journal's player lines in order instead of a microphone.

    Each line comes back at once, so a turn's clock starts as it would after
    the recognizer returned the line. After the last line the evening ends
    as when typed input ends.
    """

    def __init__(self, lines: list[str]) -> None:
        self._lines = iter(lines)

    async def listen_from_mic(self, within_ms: int = 0, phrases: Sequence[str] = (),
                              free_line: bool = False) -> str:
        """The journal's next line.

        Args:
            within_ms: Not used; the line is there at once.
            phrases: Not used.
            free_line: Not used.

        Raises:
            EOFError: Every line has been heard.
        """
        line = next(self._lines, None)
        if line is None:
            raise EOFError("the journal has no more lines")
        print(f"[heard from the journal] {line}")
        return line


# How long after a failure the recognizer is asked again.
LISTEN_AGAIN_S = 1.0


async def _listen(live: _Live, within_ms: int = 0,
                  expected: Expected | None = None) -> tuple[str, float]:
    """Listen for one line, for ``within_ms`` when a roll waits; returns it and the seconds.

    A recognizer that fails is asked again, for as long as it takes: silence
    lets a waiting roll go, and a failure is not silence.
    """
    how: dict[str, Any] = {"within_ms": within_ms} if within_ms else {}
    if expected is not None and expected.phrases:
        how |= {"phrases": expected.phrases, "free_line": expected.free_line}
    while True:
        started = time.perf_counter()
        try:
            return await live.stt.listen_from_mic(**how), time.perf_counter() - started
        except EOFError:  # typed or journal lines have come to their end
            raise
        except Exception as exc:  # noqa: BLE001  the evening goes on
            logger.error("[LISTEN] Nobody could be heard, trying again: %s", exc)
            await asyncio.sleep(LISTEN_AGAIN_S)


async def voice_loop(
    source: Path | Game,
    llm: LLMService,
    stt: MicrophoneSTT,
    tts: TTSService,
    intent_llm: LLMService | None = None,
    journal_path: Path | None = None,
    engine_options: dict[str, Any] | None = None,
    chunk_min_chars: int = DEFAULT_CHUNK_MIN_CHARS,
    metering: Metering | None = None,
    rng_seed: int | None = None,
    saves: bool = True,
    group: str | None = None,
    buttons: Buttons | None = None,
    written: TTSService | None = None,
    sounds: Sounds | None = None,
    away: Sequence[str] = (),
) -> None:
    """Play a game by voice until its end, a quit word or Ctrl+C.

    The loop holds no game rules: it sends what it hears to the engine
    (``galdr.runtime.evening``), speaks the segments as they come, saves when
    the result reports a checkpoint and stops when it reports the end.

    Args:
        source: The game, or the path to its package folder, its
            ``compiled.json`` or a scenario JSON.
        llm: The narrator model.
        stt: The speech recognizer; ``listen_from_mic()`` returns the player's line.
        tts: The speech synthesizer used for playback.
        intent_llm: The intent model, or None for the offline word matcher.
        journal_path: A JSONL file to write every turn to, or None. It holds
            the players' lines in full; keep it outside the repository.
        engine_options: Further keyword arguments for ``GaldrEngine``: the
            runtime profile's values from ``Services.engine_options``.
        chunk_min_chars: The least characters of every speech chunk after
            the first (the profile's ``audio.chunk_min_chars``).
        metering: Counts each turn's cost and runs the profile's budget
            guard. Its switch to the fallback profile rebuilds every service
            here; a fallback without speech recognition and synthesis is
            refused and the switch records why.
        rng_seed: The dice seed of a new session, or None to draw one.
        saves: False to start a new session without reading or writing the
            save file, as when the lines are heard from a journal.
        group: Whose evening it is in a package, which names the save its
            characters are kept in; None saves nothing. A scenario file has
            one save of its own.
        buttons: A button for each player: a press opens the microphone and
            cuts the narrator short. With one player every key is theirs.
            None listens all the time between the turns.
        written: The speech synthesizer for written lines without a player's
            words, which may keep them on disk; None uses ``tts``.
        sounds: The game's sounds, played among the lines; None plays none.
        away: The player characters whose players are not here this evening, by name.

    Raises:
        SeatingError: Those who are here cannot play the game.
    """
    game = source if isinstance(source, Game) else load_game(source)
    scenario = game.scenario
    # A package says itself, in its turn policy, when the group is asked what it does, and has
    # a narrator of its own.
    asks = game.package is None
    narrator = _NARRATOR_VOICE if asks else scenario.nodes[scenario.start_node].voice
    # Initialize Engine: NullTTS prevents double-billing on synthesize()
    engine = GaldrEngine(
        scenario=scenario,
        llm=llm,
        tts=_NullTTS(),
        intent_llm=intent_llm,
        journal=TurnJournal(journal_path) if journal_path else None,
        package=game.package,
        metering=metering,
        **(engine_options or {}),
    )
    absent = engine.absent(away)
    sounds = sounds or Sounds({}, {})
    live = _Live(tts=tts, written=written or tts, stt=stt, chunk_min_chars=chunk_min_chars)

    def switch(name: str, profile: RuntimeProfile) -> None:
        """The budget guard's switch: every service from the fallback profile."""
        if profile.speech.recognition is None or profile.speech.synthesis is None:
            raise ValueError(f"the fallback profile '{name}' has no speech recognition or synthesis")
        heard_in, spoken_in = speech_languages(game)
        services = build_services(profile, stt_language=heard_in, tts_language=spoken_in)
        assert services.stt is not None
        engine.llm = services.narrate
        engine.intent_llm = services.intent
        engine.set_turn_options(**turn_options(profile))
        live.tts = services.tts
        if not isinstance(live.stt, JournalSTT):  # a journal's lines are heard to their end
            live.stt = services.stt
        live.written = services.written or services.tts
        live.chunk_min_chars = profile.audio.chunk_min_chars
        print(f"\n[budget: switched to the profile {name}]")

    if metering is not None:
        metering.on_switch = switch

    state: GameState | None = None

    async def say(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        """Speak one segment: a scripted block at once, generated text as it streams.

        A speech service or a speaker that fails never stops the evening.
        """
        voice = segment.voice or _NARRATOR_VOICE
        if segment.delay_seconds:
            await asyncio.sleep(segment.delay_seconds)
        try:
            if stream is not None:
                await narrate_stream(live.tts, stream, voice, min_chars=live.chunk_min_chars,
                                     after=sounds.heard)
            elif segment.kind == SegmentKind.LISTEN and buttons is None:
                await sounds.heard()
                await speak(live.written, segment.text, voice)
            else:
                # The narrator's words come without a stream too, when they are repeated.
                keeps = segment.source == SegmentSource.AUTHORED and not segment.player_text
                await narrate_sentences(live.written if keeps else live.tts, segment.text, voice,
                                        after=sounds.heard)
        except Exception as exc:  # noqa: BLE001  the evening goes on
            logger.error("[TTS] A line in %s could not be said: %s", segment.node_id, exc)

    async def prompt(text: str, voice: VoiceParams) -> None:
        """Say one of the loop's own lines, which is not a segment."""
        try:
            await speak(live.written, text, voice)
        except Exception as exc:  # noqa: BLE001  the evening goes on
            logger.error("[TTS] A line could not be said: %s", exc)

    async def tell(segment: Segment, stream: AsyncIterator[str] | None = None) -> bool:
        """Speak one segment; False when a press on a button cut it short.

        What the rules decided is always said in full, and a press meanwhile
        cuts what the narrator would have said after it (decision 30).
        """
        if buttons is None or segment.kind == SegmentKind.ANNOUNCER:
            await say(segment, stream)
            return True
        if buttons.waiting:
            bill(0)
            return False
        speech = asyncio.ensure_future(say(segment, stream))
        press = asyncio.ensure_future(buttons.pressed())
        try:
            await asyncio.wait({speech, press}, return_when=asyncio.FIRST_COMPLETED)
            if speech.done():
                await speech
                return True
        finally:
            press.cancel()
            if not speech.done():
                sounds.cut()
                speech.cancel()
                await asyncio.wait({speech})
        logger.info("[CUT] A press stopped %s in %s", segment.speaker, segment.node_id)
        return False

    async def sink(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        """Speak a segment of a turn, and let the engine know when nobody waits for more."""
        await tell(segment, stream)
        if buttons is not None and buttons.waiting:
            raise Interrupted

    def sound(cue: str) -> None:
        """Begin one of the game's sounds, unless somebody has pressed a button."""
        if buttons is None or not buttons.waiting:
            sounds.begin(cue)

    async def quiet() -> None:
        """Wait until the game's sounds have been heard, or a press has stopped them."""
        heard = asyncio.ensure_future(sounds.heard())
        press = asyncio.ensure_future(buttons.pressed()) if buttons is not None else None
        try:
            await asyncio.wait({heard, press} - {None}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if press is not None:
                press.cancel()
        if not heard.done():
            sounds.cut()
        await heard

    def expected(seat: str = "") -> Expected | None:
        """What may well be said now; None before there is a session."""
        return engine.expects(state, seat) if state is not None else None

    async def answer_press(buttons: Buttons, key: str) -> tuple[str, float]:
        """Open the microphone for whoever pressed: their line and the seconds listened."""
        typed = getattr(live.stt, "reads_keyboard", False)
        with buttons.looking_away() if typed else nullcontext():
            heard = await _listen(live, expected=expected(buttons.seat(key)))
        buttons.forget(key)  # it was held down
        return heard

    async def hear(within_ms: int = 0) -> tuple[str, float, str]:
        """One line, the seconds the recognizer listened, and whose button opened the microphone.

        With buttons, ``within_ms`` is how long somebody has to press one.
        The microphone then listens until the player has said something, or
        until the recognizer has waited for that long enough.
        """
        if buttons is None:
            return *await _listen(live, within_ms, expected()), ""
        key = await buttons.next(within_ms)
        if key is None:
            return "", 0.0, ""
        return *await answer_press(buttons, key), buttons.seat(key)

    lang = engine.lang
    print("\n" + "=" * 50)
    print(scenario.title.center(50).rstrip())
    print("=" * 50)

    # Seconds the recognizer listened with no turn to bill them on, such as a
    # resume answer or two silent listens; the next player turn carries them.
    carried = 0.0

    async def ask(key: str) -> str:
        """Ask one of the engine's own questions and listen for the answer."""
        nonlocal carried
        await prompt(lang.text(f"engine_lines.{key}"), narrator)
        print("\n[Listening for an answer...]")
        answer, seconds, _ = await hear()
        carried += seconds
        if buttons is not None:
            buttons.forget()  # the question is answered, and what comes next is for everyone
        return answer

    # 3. Go on from the save, or start anew
    save: Save | None = None
    if saves and game.package is None:
        save = ScenarioSave(engine)
    elif saves and group is not None:
        save = GroupSave(engine, group)
    if save is None:
        state, resumed = engine.create_session(rng_seed=rng_seed), False
    else:
        taken = await take_up(save, ask, lang, rng_seed)
        if taken is None:
            logger.info("Session ended; the save file was kept.")
            return
        state, resumed = taken
    company = engine.sit_down(state, absent)
    if resumed:
        names = lang.words.join([state.party[actor].name for actor in state.seated],
                                lang.words.and_)
        logger.info("[RESUME] Continuing as %s at node %s, seed %s",
                    names, state.current_node_id, state.rng_seed)
        await prompt(lang.text("engine_lines.resume", name=names), narrator)
    resumed = resumed and state.started  # the next evening begins as the first one did
    if resumed:
        for segment in [company] * (company is not None) + engine.where(state):
            if not await tell(segment):
                break

    evening = Evening(engine, state, _Table(sink, sound), save)

    async def take(event: InputEvent, clock: TurnClock | None = None) -> None:
        """Play one turn, and say the checkpoint line where the evening was saved."""
        result = await evening.take(event, clock)
        await quiet()  # nobody is listened to, or asked for a line, over a sound
        if result.error:
            logger.error("[TURN ERROR] %s", result.error)
        elif result.checkpoint and evening.saved and scenario.checkpoint_line:
            await prompt(scenario.checkpoint_line, narrator)

    async def who(names: list[str]) -> str | None:
        """Ask who spoke, twice at most: the seat, "" when nobody is named, None to quit."""
        nonlocal carried
        asked = engine.line(state, "which_speaker", names=lang.words.join(names, lang.words.or_))
        for _ in range(2):
            await tell(asked)
            answer, seconds, _ = await hear()
            carried += seconds
            if lang.is_phrase(answer, "meta.quit"):
                return None
            if (seat := engine.speaker_in(answer)) in state.seated:
                return seat
        return ""

    async def leave() -> None:
        """Stop for the night, and say so where the evening was saved."""
        if buttons is not None:
            buttons.forget()  # whoever else pressed hears that the game is saved
        if (goodbye := evening.leave()) is not None:
            await tell(goodbye)

    async def call_roll(buttons: Buttons) -> bool:
        """Let each player press a button and say who they play; False when they quit instead."""
        nonlocal carried
        left = {actor: state.party[actor].name for actor in state.seated}
        while len(left) > 1:
            names = lang.words.join(list(left.values()), lang.words.or_)
            await tell(engine.line(state, "roll_call_button", names=names))
            key = await buttons.next()
            if buttons.seat(key):
                continue  # one who has a button already
            answer, seconds = await answer_press(buttons, key)
            carried += seconds
            if lang.is_phrase(answer, "meta.quit"):
                return False
            if (seat := engine.speaker_in(answer)) in left:
                buttons.bind(key, seat)
                await tell(engine.line(state, "roll_call_bound", name=left.pop(seat)))
        for seat, name in left.items():
            await tell(engine.line(state, "roll_call_last", name=name))
            while buttons.seat(key := await buttons.next()):
                pass
            buttons.bind(key, seat)
        buttons.settled = True
        return True

    # 4. The roll call, and the opening: the start signal enters the first node
    if buttons is not None and len(state.seated) > 1 and not await call_roll(buttons):
        await leave()
        return
    if not resumed:
        if buttons is not None:
            buttons.forget()  # pressed before there was anything to cut
        for told in (company, engine.roll_call(state)):
            if told is not None:
                await tell(told)
        await take(InputEvent.start())

    # 5. Main Loop
    while not evening.over:
        result = evening.result
        event = evening.said_meanwhile()
        heard_seconds = 0.0
        if event is None:
            window = result.window
            listen_node = scenario.get_node(result.node_id)
            listen_voice = listen_node.voice if listen_node is not None else _NARRATOR_VOICE
            # The scenario's listen line already asked; do not ask twice in a row.
            asked = bool(result.segments) and result.segments[-1].kind == SegmentKind.LISTEN
            print(f"\n[Listening, node: {result.node_id}]")
            cut = buttons is not None and buttons.waiting  # somebody has something to say
            if asks and not asked and not cut and result.available_actions and engine.listen_line:
                await prompt(engine.listen_line, listen_voice)
            # Only a roll that silence lets go is waited for a set time.
            closes = window is not None and window.phase == "confirm" and window.mode == "implicit"
            user_input, heard_seconds, seat = await hear(window.window_ms if closes else 0)

            if not user_input and asks:
                logger.info("[LISTEN] no input detected; re-prompting")
                if engine.listen_line:
                    await prompt(engine.listen_line, listen_voice)
                user_input, again, seat = await hear()
                heard_seconds += again
            if not user_input:
                carried += heard_seconds
                # Somebody else who has pressed is heard before the roll goes.
                if closes and not (buttons is not None and buttons.waiting):
                    await take(InputEvent.close_window())
                else:
                    evening.result = engine.read_turn(state.session_id)
                continue

            if lang.is_phrase(user_input, "meta.quit"):
                await leave()
                break
            logger.info("[USER INPUT] chars=%d", len(user_input))
            event = InputEvent.say(user_input).model_copy(update={"seat": seat})
        if buttons is not None and result.window is None:
            buttons.forget()  # one line, one turn; in a window each press gets its line

        if names := engine.who_speaks(state, event):
            carried += heard_seconds
            heard_seconds = 0.0
            seat = await who(names)
            if seat is None:
                await leave()
                break
            if not seat:
                continue
            event = event.model_copy(update={"seat": seat})

        # 6. One turn: the engine resolves it, then streams its speech to the sink.
        # Its clock starts now, when the recognizer has returned the line.
        clock = TurnClock(heard_seconds=heard_seconds + carried, answers=True)
        carried = 0.0
        await take(event, clock)

    logger.info("Session ended.")


async def _run(
    game_path: Path,
    journal_path: Path | None,
    profile: RuntimeProfile,
    profile_name: str = "azure",
    heard: tuple[int, list[str]] | None = None,
    group: str | None = None,
    with_buttons: bool = False,
    away: Sequence[str] = (),
) -> None:
    """Build the services a runtime profile names and play the game.

    Args:
        game_path: The game's package folder, its ``compiled.json`` or a scenario JSON.
        journal_path: A JSONL file for the turn journal, or None.
        profile: The runtime profile; it has speech recognition.
        profile_name: The profile as given on the command line; the journal
            names it on every turn so that ``galdr cost`` can price it.
        heard: A journal's dice seed and player lines to hear instead of the
            microphone (``journal_lines``), or None to listen.
        group: Whose evening it is in a package; None saves nothing.
        with_buttons: The keys of the keyboard are the players' buttons.
        away: The player characters whose players are not here this evening, by name.
    """
    game = load_game(game_path)
    if game.package is not None and (unbound := unbound_voices(
            game.package.compiled, profile, profile_name)):
        raise PackageError(unbound)
    budget = game.package.compiled.game.budget if game.package is not None else None
    metering = Metering(profile_name, profile,
                        ceiling_sek=budget.max_sek_per_evening if budget is not None else None)
    heard_in, spoken_in = speech_languages(game)
    services = build_services(profile, stt_language=heard_in, tts_language=spoken_in)
    assert services.stt is not None
    stt: MicrophoneSTT = services.stt if heard is None else JournalSTT(heard[1])
    if hasattr(services.tts, "warmup"):
        logger.info("[TTS] Pre-warming synthesizer connections...")
        await asyncio.get_event_loop().run_in_executor(None, services.tts.warmup)
    sounds = None
    if game.package is not None and (system := game.package.compiled.voices.system) is not None:
        sounds = Sounds(system.cues or {}, sound_files(package_folder(game_path)))
    buttons, give_back = None, None
    if with_buttons:
        read_key, give_back = keyboard()
        buttons = Buttons()
        buttons.watch(read_key)
    try:
        await voice_loop(
            game, services.narrate, stt, services.tts,
            intent_llm=services.intent,
            journal_path=journal_path,
            engine_options=services.engine_options(),
            chunk_min_chars=profile.audio.chunk_min_chars,
            metering=metering,
            rng_seed=heard[0] if heard is not None else None,
            saves=heard is None,
            group=group,
            buttons=buttons,
            written=services.written,
            sounds=sounds,
            away=away,
        )
    finally:
        if buttons is not None and give_back is not None:
            buttons.close()
            give_back()


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point.

    Args:
        argv: The arguments, or None to read them from the command line.
    """
    parser = argparse.ArgumentParser(description="GALDR voice-only game loop")
    parser.add_argument(
        "--game", "--scenario",
        required=True,
        type=Path,
        dest="game",
        help="the game: a package folder, its compiled.json or a scenario JSON, "
        "relative to the working directory",
    )
    parser.add_argument(
        "--journal",
        type=Path,
        default=None,
        help="Write every turn to this JSONL file (holds the players' lines in full)",
    )
    parser.add_argument(
        "--profile",
        default="azure",
        help="runtime profile: a name in config/runtime or a .yaml path (default: azure)",
    )
    parser.add_argument(
        "--lines-from",
        type=Path,
        default=None,
        help="Hear the player's lines from this turn journal instead of the microphone, "
        "with its dice seed; the save file is neither read nor written",
    )
    parser.add_argument(
        "--group",
        default="table",
        help="whose evening it is: a package is saved under this name, and the group's "
        "characters go with it from game to game (default: table)",
    )
    parser.add_argument(
        "--away",
        action="append",
        default=None,
        metavar="NAME",
        help="a player character whose player is not here this evening: the character comes "
        "along and plays by its own table in a fight; repeat for more",
    )
    parser.add_argument(
        "--buttons",
        action="store_true",
        help="give each player a button: a key, a pedal or a USB button that sends one. A press "
        "opens the microphone and cuts the narrator short",
    )
    args = parser.parse_args(argv)
    if args.buttons and args.lines_from:
        parser.error("--buttons and --lines-from do not go together")
    if args.buttons and not sys.stdin.isatty():
        parser.error("--buttons needs a terminal with a keyboard")
    if not names_a_group(args.group):
        parser.error("--group takes letters, digits, - and _ only")
    game_path = args.game.expanduser().resolve()
    if not game_path.exists():
        parser.error(f"game not found: {game_path}")
    try:
        profile = load_profile(args.profile)
    except PackageError as exc:
        parser.error(str(exc))
    if profile.speech.recognition is None:
        parser.error(f"the runtime profile '{args.profile}' has no speech recognition")
    if profile.speech.synthesis is None:
        parser.error(f"the runtime profile '{args.profile}' has no speech synthesis")
    if profile.budget is not None:
        try:
            fallback = load_profile(profile.budget.fallback)
        except PackageError as exc:
            parser.error(str(exc))
        if fallback.speech.recognition is None or fallback.speech.synthesis is None:
            parser.error(
                f"the budget fallback '{profile.budget.fallback}' has no speech recognition "
                "or synthesis"
            )

    journal_path = args.journal.expanduser().resolve() if args.journal else None
    heard = None
    if args.lines_from is not None:
        lines_path = args.lines_from.expanduser().resolve()
        if not lines_path.is_file():
            parser.error(f"journal file not found: {lines_path}")
        if lines_path == journal_path:
            parser.error("--journal must not be the journal the lines come from")
        try:
            heard = journal_lines(lines_path)
        except (ValueError, ValidationError) as exc:
            parser.error(f"cannot read the lines from {lines_path}: {exc}")

    try:
        asyncio.run(_run(game_path, journal_path, profile, args.profile, heard, args.group,
                         args.buttons, args.away or ()))
    except (MissingKeyError, SeatingError, SettingsError, PackageError) as exc:
        parser.exit(2, f"{parser.prog}: error: {exc}\n")
    except KeyboardInterrupt:
        print("\n[interrupted]")
    except EOFError:
        # The console's typed input ended; the last checkpoint is kept.
        print("\n[input ended]")


if __name__ == "__main__":
    main()
