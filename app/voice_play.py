"""GALDR voice loop: play a scenario by voice, on the services a runtime profile names.

Designed for visually impaired players. No screen required.

Run (the scenario path is resolved against the working directory):
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --journal turns.jsonl
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --profile eu
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --profile mock_voice

``--profile`` names a runtime profile in ``config/runtime/`` or the path to
one; the default is ``azure``. ``build_services`` builds every service from
it, and the profile must have speech recognition and synthesis. With
``azure``, Azure OpenAI is the narrator and the intent model, and Azure AI Speech recognises
the player in en-US and speaks with the narrator voice en-GB-RyanNeural. The
keys are read from ``app/.env``, and a microphone is needed. With
``mock_voice``, the mock model narrates and the console stands in for speech:
the loop prints what it would say and reads typed lines, with no keys, no
network and no sound.

Generated narration is spoken as it streams: the first sentence goes to
synthesis alone and plays as soon as it is synthesised, and later sentences
are merged into chunks of at least the profile's ``audio.chunk_min_chars``,
each synthesised while the one before it plays. Every turn runs on a clock
that starts when the speech recognizer returns; the loop marks the first
chunk, its synthesis and the start of playback, and the engine logs the
turn's ``[TURN]`` line and journals it. The profile's budget guard may
switch every service to its fallback profile during the evening.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

# Force UTF-8 on Windows so em dashes and other Unicode in authored content
# don't appear as ? in the console. Must run before logging.basicConfig.
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from galdr.config import SettingsError
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.saves import (
    CheckpointError,
    checkpoint_exists,
    delete_checkpoint,
    load_checkpoint,
    save_checkpoint,
)
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, Segment, SegmentKind, TurnResult
from galdr.pkg.loader import PackageError
from galdr.runtime.journal import TurnJournal
from galdr.runtime.metering import Metering, TurnClock, mark
from galdr.runtime.profiles import RuntimeProfile, load_profile
from galdr.runtime.providers import MicrophoneSTT, MissingKeyError, build_services
from galdr.services.interfaces import LLMService, TTSService, VoiceParams

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


_NARRATOR_VOICE = VoiceParams(character_name="Narrator", style="narrator")

# The least characters per chunk after the first when no profile gives
# ``audio.chunk_min_chars``; the shipped profiles use the same value.
DEFAULT_CHUNK_MIN_CHARS = 200


def _node_voice(node) -> VoiceParams:
    v = node.voice
    return VoiceParams(
        character_name=v.character_name,
        pitch_shift=v.pitch_shift,
        tempo=v.tempo,
        emotion=v.emotion,
        reverb=v.reverb,
        style=v.style,
    )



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
            sd.play(audio_array, samplerate=16000)
            sd.wait()



Player = Callable[[bytes], None]


def _player(tts: object, voice: VoiceParams) -> Player:
    """Blocking playback of 16 kHz PCM on the speaker, with the voice's reverb when the profile adds it.

    The audio libraries are imported at the first playback, so a synthesizer
    that returns no audio, such as the console, plays without them.
    """
    reverb = _reverb_on(tts)

    def play(audio: bytes) -> None:
        import numpy as np
        import sounddevice as sd
        from galdr.utils.audio import apply_reverb

        arr = np.frombuffer(audio, dtype=np.int16)
        if reverb and voice.reverb > 0.0:
            arr = apply_reverb(arr, voice.reverb, 16000)
        sd.play(arr, samplerate=16000)
        sd.wait()

    return play


async def narrate_stream(
    tts,
    token_stream: AsyncIterator[str],
    voice: VoiceParams,
    min_chars: int = DEFAULT_CHUNK_MIN_CHARS,
    play: Player | None = None,
) -> str:
    """Speak a generated reply as it streams, sentence by sentence.

    The first sentence is the first chunk: it goes to synthesis as soon as it
    arrives, and its playback starts as soon as its synthesis is done. Later
    sentences are merged into chunks of at least ``min_chars``; each chunk is
    synthesised as soon as it is complete and the synthesis before it is
    done, while earlier chunks play, and the chunks play in order. One
    synthesis runs at a time, so the synthesizer and the provider never get
    parallel requests. The turn's clock gets ``first_chunk``,
    ``first_synthesis`` and ``playback``.

    Args:
        tts: The speech synthesizer.
        token_stream: The engine's guarded sentences.
        voice: The voice to speak in.
        min_chars: The least characters of every chunk after the first
            (the profile's ``audio.chunk_min_chars``).
        play: Blocking playback of one chunk's audio; None plays on the
            speaker. It runs off the event loop.

    Returns:
        '' always.
    """
    spoken: list[str] = []
    if not hasattr(tts, "synthesize"):
        # Fallback for TTS services without synthesize()
        async for chunk in _chunked_stream(token_stream, min_chars):
            spoken.append(chunk)
            await speak(tts, chunk, voice)
        if spoken:
            logger.info("[NARRATOR] %s", " ".join(spoken))
        return ""

    play = play or _player(tts, voice)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[asyncio.Task[bytes] | None] = asyncio.Queue()
    pending: list[asyncio.Task[bytes]] = []
    # Waiters get the lock in the order they asked, so chunks are synthesised in order.
    one_at_a_time = asyncio.Lock()

    async def synthesize(text: str, first: bool) -> bytes:
        async with one_at_a_time:
            audio = await tts.synthesize(text, voice)
        if first:
            mark("first_synthesis")
        return audio

    async def player() -> None:
        while (task := await queue.get()) is not None:
            audio = await task
            if audio:
                mark("playback")
                await loop.run_in_executor(None, play, audio)

    player_task = asyncio.create_task(player())
    try:
        async for chunk in _chunked_stream(token_stream, min_chars):
            if player_task.done():
                break
            mark("first_chunk")
            task = asyncio.create_task(synthesize(chunk, not spoken))
            spoken.append(chunk)
            pending.append(task)
            queue.put_nowait(task)
        queue.put_nowait(None)
        await player_task
    finally:
        for task in [player_task, *pending]:
            if not task.done():
                task.cancel()

    if spoken:
        logger.info("[NARRATOR] %s", " ".join(spoken))
    return ""


def _reverb_on(tts: object) -> bool:
    """Whether playback adds reverb: the synthesizer carries the profile's ``audio.reverb``."""
    return bool(getattr(tts, "reverb", False))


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


async def narrate_sentences(tts, text: str, voice: VoiceParams) -> str:
    """Single-block synthesis for scripted text.

    Text is known upfront; one TTS call covers the full block. No pipelining
    needed since there is no LLM latency to overlap with.
    """
    text = _clean_text(text)
    if not text:
        return ""
    logger.info("[NARRATOR] %s", text)

    loop = asyncio.get_event_loop()
    reverb = _reverb_on(tts)

    def _play(audio: bytes) -> None:
        import numpy as np
        import sounddevice as sd
        from galdr.utils.audio import apply_reverb

        arr = np.frombuffer(audio, dtype=np.int16)
        if reverb and voice.reverb > 0.0:
            arr = apply_reverb(arr, voice.reverb, 16000)
        sd.play(arr, samplerate=16000)
        sd.wait()

    if hasattr(tts, "synthesize"):
        mark("first_chunk")
        audio = await tts.synthesize(text, voice)
        mark("first_synthesis")
        if audio:
            mark("playback")
            await loop.run_in_executor(None, _play, audio)
    else:
        await speak(tts, text, voice)
    return ""


async def _checkpoint(tts: TTSService, state: GameState, scenario: Scenario) -> None:
    """Save the session and say the scenario's ``checkpoint_line``, if it has one.

    Args:
        tts: The speech synthesizer used for playback.
        state: The session to save.
        scenario: The scenario; its id names the save file.
    """
    save_checkpoint(state, scenario.id)
    if scenario.checkpoint_line:
        await speak(tts, scenario.checkpoint_line, _NARRATOR_VOICE)


@dataclass
class _Live:
    """The speech services and chunk size the loop plays with; the budget guard may replace them."""

    tts: TTSService
    stt: MicrophoneSTT
    chunk_min_chars: int


async def _listen(live: _Live) -> tuple[str, float]:
    """Listen for one line; returns it and the seconds the recognizer listened."""
    started = time.perf_counter()
    line = await live.stt.listen_from_mic()
    return line, time.perf_counter() - started


async def voice_loop(
    scenario_path: Path,
    llm: LLMService,
    stt: MicrophoneSTT,
    tts: TTSService,
    intent_llm: LLMService | None = None,
    journal_path: Path | None = None,
    engine_options: dict[str, Any] | None = None,
    chunk_min_chars: int = DEFAULT_CHUNK_MIN_CHARS,
    metering: Metering | None = None,
) -> None:
    """Play a scenario by voice until an end node, a quit word or Ctrl+C.

    The loop holds no game rules: it sends what it hears to
    ``GaldrEngine.process_turn``, speaks the segments as they come, saves when
    the result reports a checkpoint and stops when it reports the end.

    Args:
        scenario_path: The scenario JSON.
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
    """
    # Initialize Engine: NullTTS prevents double-billing on synthesize()
    scenario = Scenario.load_from_file(scenario_path)
    engine = GaldrEngine(
        scenario=scenario,
        llm=llm,
        tts=_NullTTS(),
        intent_llm=intent_llm,
        journal=TurnJournal(journal_path) if journal_path else None,
        metering=metering,
        **(engine_options or {}),
    )
    live = _Live(tts=tts, stt=stt, chunk_min_chars=chunk_min_chars)

    def switch(name: str, profile: RuntimeProfile) -> None:
        """The budget guard's switch: every service from the fallback profile."""
        if profile.speech.recognition is None or profile.speech.synthesis is None:
            raise ValueError(f"the fallback profile '{name}' has no speech recognition or synthesis")
        services = build_services(profile)
        assert services.stt is not None
        engine.llm = services.narrate
        engine.intent_llm = services.intent
        engine.token_floor = profile.narration.token_floor
        engine.tokenizer_percent = profile.narration.tokenizer_percent
        engine.intent_min_confidence = (
            profile.roles.intent.min_confidence if profile.roles.intent else None
        )
        engine.wait_after_seconds = profile.narration.wait_line_after_seconds
        live.tts, live.stt = services.tts, services.stt
        live.chunk_min_chars = profile.audio.chunk_min_chars
        print(f"\n[budget: switched to the profile {name}]")

    if metering is not None:
        metering.on_switch = switch

    async def sink(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        """Speak one segment: a scripted block at once, generated text as it streams."""
        node = scenario.get_node(segment.node_id)
        voice = _node_voice(node) if node else _NARRATOR_VOICE
        if segment.delay_seconds:
            await asyncio.sleep(segment.delay_seconds)
        if stream is not None:
            await narrate_stream(live.tts, stream, voice, min_chars=live.chunk_min_chars)
        elif segment.kind == SegmentKind.LISTEN:
            await speak(live.tts, segment.text, voice)
        else:
            await narrate_sentences(live.tts, segment.text, voice)

    lang = engine.lang
    print("\n" + "=" * 50)
    print(scenario.title.center(50).rstrip())
    print("=" * 50)

    # 3. Resume from checkpoint or start fresh
    # Seconds the recognizer listened with no turn to bill them on, such as a
    # resume answer or two silent listens; the next player turn carries them.
    carried = 0.0
    saved_state = None
    if checkpoint_exists(scenario.id):
        try:
            saved_state = load_checkpoint(scenario.id, node_ids=scenario.nodes)
        except CheckpointError as exc:
            # A damaged or outdated save is never replaced by a new game silently.
            logger.error("[RESUME] %s", exc)
            await speak(live.tts, lang.text("engine_lines.broken_save_question"), _NARRATOR_VOICE)
            print("\n[Listening for new-game choice...]")
            answer, seconds = await _listen(live)
            carried += seconds
            if not lang.is_yes(answer):
                logger.info("Session ended; the save file was kept.")
                return
            delete_checkpoint(scenario.id)

    result: TurnResult | None = None
    if saved_state is not None:
        await speak(live.tts, lang.text("engine_lines.resume_question"), _NARRATOR_VOICE)
        print("\n[Listening for resume choice...]")
        resume_answer, seconds = await _listen(live)
        carried += seconds
        if lang.is_yes(resume_answer):
            engine.sessions[saved_state.session_id] = saved_state
            state = saved_state
            logger.info(
                "[RESUME] Continuing as %s at node %s, seed %s",
                state.character.name, state.current_node_id, state.rng_seed,
            )
            welcome = lang.text("engine_lines.resume", name=state.character.name)
            await speak(live.tts, welcome, _NARRATOR_VOICE)
            result = engine.read_turn(state.session_id)
        else:
            delete_checkpoint(scenario.id)
            state = engine.create_session()
    else:
        state = engine.create_session()

    # 4. Opening: the start signal enters the first node
    if result is None:
        result = await engine.process_turn(state.session_id, InputEvent.start(), sink=sink)

    # 5. Main Loop
    while True:
        if result.error:
            logger.error("[TURN ERROR] %s", result.error)
            break
        if result.checkpoint:
            # Neural Sync: the engine reports entering a checkpoint node
            await _checkpoint(live.tts, engine.get_session(state.session_id), scenario)
        if result.ended:
            break

        listen_voice = _node_voice(scenario.get_node(result.node_id))
        # The scenario's listen line already asked; do not ask twice in a row.
        asked = bool(result.segments) and result.segments[-1].kind == SegmentKind.LISTEN
        if asked:
            print(f"\n[Listening, node: {result.node_id}]")
        elif result.available_actions:
            print(f"\n[Listening, node: {result.node_id}]")
            if engine.listen_line:
                await speak(live.tts, engine.listen_line, listen_voice)
        else:
            print("\n[Listening...]")
        user_input, heard_seconds = await _listen(live)

        if not user_input:
            logger.info("[LISTEN] no input detected; re-prompting")
            if engine.listen_line:
                await speak(live.tts, engine.listen_line, listen_voice)
            user_input, again = await _listen(live)
            heard_seconds += again
            if not user_input:
                carried += heard_seconds
                result = engine.read_turn(state.session_id)
                continue

        if lang.is_phrase(user_input, "meta.quit"):
            break

        logger.info("[USER INPUT]: %s", user_input)

        # 6. One turn: the engine resolves it, then streams its speech to the sink.
        # Its clock starts now, when the recognizer has returned the line.
        clock = TurnClock(heard_seconds=heard_seconds + carried)
        carried = 0.0
        result = await engine.process_turn(
            state.session_id, InputEvent.say(user_input), sink=sink, clock=clock
        )

    logger.info("Session ended.")


async def _run(
    scenario_path: Path,
    journal_path: Path | None,
    profile: RuntimeProfile,
    profile_name: str = "azure",
) -> None:
    """Build the services a runtime profile names and play the scenario.

    Args:
        scenario_path: The scenario JSON.
        journal_path: A JSONL file for the turn journal, or None.
        profile: The runtime profile; it has speech recognition.
        profile_name: The profile as given on the command line; the journal
            names it on every turn so that ``galdr cost`` can price it.
    """
    metering = Metering(profile_name, profile)
    services = build_services(profile)
    assert services.stt is not None
    if hasattr(services.tts, "warmup"):
        logger.info("[TTS] Pre-warming synthesizer connections...")
        await asyncio.get_event_loop().run_in_executor(None, services.tts.warmup)
    await voice_loop(
        scenario_path, services.narrate, services.stt, services.tts,
        intent_llm=services.intent,
        journal_path=journal_path,
        engine_options=services.engine_options(),
        chunk_min_chars=profile.audio.chunk_min_chars,
        metering=metering,
    )


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point.

    Args:
        argv: The arguments, or None to read them from the command line.
    """
    parser = argparse.ArgumentParser(description="GALDR voice-only game loop")
    parser.add_argument(
        "--scenario",
        required=True,
        type=Path,
        help="Path to the scenario JSON, relative to the working directory",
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
    args = parser.parse_args(argv)
    scenario_path = args.scenario.expanduser().resolve()
    if not scenario_path.is_file():
        parser.error(f"scenario file not found: {scenario_path}")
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

    try:
        journal_path = args.journal.expanduser().resolve() if args.journal else None
        asyncio.run(_run(scenario_path, journal_path, profile, args.profile))
    except (MissingKeyError, SettingsError) as exc:
        parser.exit(2, f"{parser.prog}: error: {exc}\n")
    except KeyboardInterrupt:
        print("\n[interrupted]")
    except EOFError:
        # The console's typed input ended; the last checkpoint is kept.
        print("\n[input ended]")


if __name__ == "__main__":
    main()
