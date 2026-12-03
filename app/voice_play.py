"""GALDR voice loop: play a scenario by voice, with Azure models and speech.

Designed for visually impaired players. No screen required.

Run (the scenario path is resolved against the working directory):
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json --journal turns.jsonl

Needs the Azure keys in ``app/.env`` and a microphone. Azure OpenAI is the
narrator and the intent model. Azure AI Speech recognizes the player in
en-US. Speech is synthesized by ElevenLabs when ``ELEVENLABS_API_KEY`` is
set, otherwise by Azure AI Speech with the narrator voice en-GB-RyanNeural. Streamed
narration is merged into chunks of at least 200 characters before synthesis.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Protocol

sys.path.insert(0, str(Path(__file__).parent))

# Force UTF-8 on Windows so em dashes and other Unicode in authored content
# don't appear as ? in the console. Must run before logging.basicConfig.
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from galdr.config import settings
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.saves import (
    CheckpointError,
    checkpoint_exists,
    delete_checkpoint,
    load_checkpoint,
    save_checkpoint,
)
from galdr.services.azure_service import (
    AzureOpenAIService,
    AzureSpeechSTTService,
    AzureSpeechTTSService,
)
from galdr.services.elevenlabs_service import ElevenLabsTTSService
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, Segment, SegmentKind, TurnResult
from galdr.runtime.journal import TurnJournal
from galdr.services.interfaces import LLMService, TTSService, VoiceParams

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


class MicrophoneSTT(Protocol):
    """A speech recognizer that listens on the microphone for one line."""

    async def listen_from_mic(self) -> str:
        """Listen until the player stops speaking.

        Returns:
            The recognized line, or an empty string when nothing was heard.
        """
        ...

_NARRATOR_VOICE = VoiceParams(character_name="Narrator", style="narrator")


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
    if hasattr(tts, "speak"):
        await tts.speak(text, voice)
    else:
        audio = await tts.synthesize(text, voice)
        if audio:
            import numpy as np
            import sounddevice as sd
            audio_array = np.frombuffer(audio, dtype=np.int16)
            sd.play(audio_array, samplerate=16000)
            sd.wait()



async def narrate_stream(tts, token_stream, voice: VoiceParams) -> str:
    """Sentence-level streaming narration with synthesis pipelining.

    Merges the engine's short sentences into chunks. First sentence
    synthesizes immediately on arrival. Each subsequent sentence synthesizes
    concurrently with playback of the previous one — same pipeline as
    narrate_sentences, applied to a live token stream.

    Without pipelining: synthesis + playback sequential per sentence (~2-5s gap).
    With pipelining: synthesis of N+1 overlaps playback of N (~0ms gap after first).

    Returns '' always.
    """
    import time
    import numpy as np
    import sounddevice as sd

    if not hasattr(tts, "synthesize"):
        # Fallback for TTS services without synthesize()
        t0 = time.perf_counter()
        first = True
        _spoken: list[str] = []
        async for sentence in _chunked_stream(token_stream):
            _spoken.append(sentence)
            if first:
                logger.info("[STREAM TTFA] %.0fms to first chunk", (time.perf_counter() - t0) * 1000)
                first = False
            await speak(tts, sentence, voice)
        if _spoken:
            logger.info("[NARRATOR] %s", " ".join(_spoken))
        return ""

    loop = asyncio.get_event_loop()
    from galdr.utils.audio import apply_reverb
    from galdr.config import settings as _s

    def _play(audio: bytes) -> None:
        arr = np.frombuffer(audio, dtype=np.int16)
        if _s.reverb_processing_enabled and voice.reverb > 0.0:
            arr = apply_reverb(arr, voice.reverb, 16000)
        sd.play(arr, samplerate=16000)
        sd.wait()

    t0 = time.perf_counter()
    first = True
    pending: bytes | None = None
    synth_task = None
    _spoken: list[str] = []

    async for sentence in _chunked_stream(token_stream):
        _spoken.append(sentence)
        if first:
            logger.info("[STREAM TTFA] %.0fms to first chunk", (time.perf_counter() - t0) * 1000)
            first = False
            # Start synthesizing first chunk immediately
            synth_task = asyncio.create_task(tts.synthesize(sentence, voice))
        else:
            # Wait for previous synthesis, start next, play previous
            pending = await synth_task
            synth_task = asyncio.create_task(tts.synthesize(sentence, voice))
            if pending:
                await loop.run_in_executor(None, _play, pending)

    # Drain: play the last synthesized sentence
    if synth_task is not None:
        pending = await synth_task
        if pending:
            await loop.run_in_executor(None, _play, pending)

    if _spoken:
        logger.info("[NARRATOR] %s", " ".join(_spoken))
    return ""


_MD_NOISE = re.compile(r'\*{1,3}|_{1,2}|`|^#{1,6}\s*', re.MULTILINE)

# Minimum chars per TTS call for streamed LLM output. Merge short fragments before
# synthesis to avoid choppy playback from brief phrases.
_MIN_TTS_CHARS = 200


def _clean_text(text: str) -> str:
    return _MD_NOISE.sub('', text).strip()



async def _chunked_stream(sentences, min_chars: int = _MIN_TTS_CHARS):
    """Buffer short sentences from the engine before yielding them.

    The engine has already split the narrator's text into sentences with the
    language package's abbreviations, so they are merged here, never split
    again. Same merging logic as _merge_chunks applied to a live stream.
    Delays TTFA by at most one sentence boundary rather than playing
    each tiny fragment as a separate TTS call.
    """
    buf = ""
    async for sentence in sentences:
        if not buf:
            buf = sentence
        elif len(buf) < min_chars:
            buf = buf + " " + sentence
        else:
            yield buf
            buf = sentence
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

    import numpy as np
    import sounddevice as sd
    loop = asyncio.get_event_loop()

    from galdr.utils.audio import apply_reverb
    from galdr.config import settings as _s

    def _play(audio: bytes) -> None:
        arr = np.frombuffer(audio, dtype=np.int16)
        if _s.reverb_processing_enabled and voice.reverb > 0.0:
            arr = apply_reverb(arr, voice.reverb, 16000)
        sd.play(arr, samplerate=16000)
        sd.wait()

    if hasattr(tts, "synthesize"):
        audio = await tts.synthesize(text, voice)
        if audio:
            await loop.run_in_executor(None, _play, audio)
    else:
        await speak(tts, text, voice)
    return ""


def _build_tts() -> TTSService:
    if settings.elevenlabs_api_key:
        logger.info("Initializing ElevenLabs TTS (High Fidelity)")
        return ElevenLabsTTSService(
            api_key=settings.elevenlabs_api_key,
            voice_id=settings.elevenlabs_voice_id,
        )
    logger.info("Initializing Azure Speech TTS (Standard)")
    return AzureSpeechTTSService(
        key=settings.azure_speech_key,
        region=settings.azure_speech_region,
    )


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


async def build_services() -> tuple[LLMService, MicrophoneSTT, TTSService]:
    """Build the cloud services the voice loop runs on, from the settings.

    Returns:
        The narrator model, the speech recognizer and the speech synthesizer.
    """
    llm = AzureOpenAIService(
        api_key=settings.azure_openai_api_key,
        endpoint=settings.azure_openai_endpoint,
        deployment=settings.azure_openai_deployment,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
    stt = AzureSpeechSTTService(
        key=settings.azure_speech_key,
        region=settings.azure_speech_region,
        language="en-US",
    )
    tts = _build_tts()
    if hasattr(tts, "warmup"):
        logger.info("[TTS] Pre-warming synthesizer connections...")
        await asyncio.get_event_loop().run_in_executor(None, tts.warmup)
    return llm, stt, tts


async def voice_loop(
    scenario_path: Path,
    llm: LLMService,
    stt: MicrophoneSTT,
    tts: TTSService,
    intent_llm: LLMService | None = None,
    journal_path: Path | None = None,
    wait_after_seconds: float | None = None,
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
        wait_after_seconds: Seconds without a first narrated sentence before
            the scenario's ``wait_line`` is said, or None to never say it.
    """
    # Initialize Engine: NullTTS prevents double-billing on synthesize()
    scenario = Scenario.load_from_file(scenario_path)
    engine = GaldrEngine(
        scenario=scenario,
        llm=llm,
        tts=_NullTTS(),
        intent_llm=intent_llm,
        journal=TurnJournal(journal_path) if journal_path else None,
        wait_after_seconds=wait_after_seconds,
    )

    async def sink(segment: Segment, stream: AsyncIterator[str] | None) -> None:
        """Speak one segment: a scripted block at once, generated text as it streams."""
        node = scenario.get_node(segment.node_id)
        voice = _node_voice(node) if node else _NARRATOR_VOICE
        if segment.delay_seconds:
            await asyncio.sleep(segment.delay_seconds)
        if stream is not None:
            await narrate_stream(tts, stream, voice)
        elif segment.kind == SegmentKind.LISTEN:
            await speak(tts, segment.text, voice)
        else:
            await narrate_sentences(tts, segment.text, voice)

    lang = engine.lang
    print("\n" + "=" * 50)
    print(scenario.title.center(50).rstrip())
    print("=" * 50)

    # 3. Resume from checkpoint or start fresh
    saved_state = None
    if checkpoint_exists(scenario.id):
        try:
            saved_state = load_checkpoint(scenario.id, node_ids=scenario.nodes)
        except CheckpointError as exc:
            # A damaged or outdated save is never replaced by a new game silently.
            logger.error("[RESUME] %s", exc)
            await speak(tts, lang.text("engine_lines.broken_save_question"), _NARRATOR_VOICE)
            print("\n[Listening for new-game choice...]")
            answer = await stt.listen_from_mic()
            if not lang.is_yes(answer):
                logger.info("Session ended; the save file was kept.")
                return
            delete_checkpoint(scenario.id)

    result: TurnResult | None = None
    if saved_state is not None:
        await speak(tts, lang.text("engine_lines.resume_question"), _NARRATOR_VOICE)
        print("\n[Listening for resume choice...]")
        resume_answer = await stt.listen_from_mic()
        if lang.is_yes(resume_answer):
            engine.sessions[saved_state.session_id] = saved_state
            state = saved_state
            logger.info(
                "[RESUME] Continuing as %s at node %s, seed %s",
                state.character.name, state.current_node_id, state.rng_seed,
            )
            welcome = lang.text("engine_lines.resume", name=state.character.name)
            await speak(tts, welcome, _NARRATOR_VOICE)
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
            logger.error("[TURN] %s", result.error)
            break
        if result.checkpoint:
            # Neural Sync: the engine reports entering a checkpoint node
            await _checkpoint(tts, engine.get_session(state.session_id), scenario)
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
                await speak(tts, engine.listen_line, listen_voice)
        else:
            print("\n[Listening...]")
        user_input = await stt.listen_from_mic()

        if not user_input:
            logger.info("[LISTEN] no input detected; re-prompting")
            if engine.listen_line:
                await speak(tts, engine.listen_line, listen_voice)
            user_input = await stt.listen_from_mic()
            if not user_input:
                result = engine.read_turn(state.session_id)
                continue

        if lang.is_phrase(user_input, "meta.quit"):
            break

        logger.info("[USER INPUT]: %s", user_input)

        # 6. One turn: the engine resolves it, then streams its speech to the sink
        result = await engine.process_turn(state.session_id, InputEvent.say(user_input), sink=sink)

    logger.info("Session ended.")


async def _run(scenario_path: Path, journal_path: Path | None = None) -> None:
    """Build the cloud services from the settings and play the scenario.

    The narrator model doubles as the intent model when Azure is configured;
    otherwise the engine matches intent offline.

    Args:
        scenario_path: The scenario JSON.
        journal_path: A JSONL file for the turn journal, or None.
    """
    llm, stt, tts = await build_services()
    await voice_loop(
        scenario_path, llm, stt, tts,
        intent_llm=llm if settings.use_azure else None,
        journal_path=journal_path,
        wait_after_seconds=settings.wait_line_after_seconds,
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
    args = parser.parse_args(argv)
    scenario_path = args.scenario.expanduser().resolve()
    if not scenario_path.is_file():
        parser.error(f"scenario file not found: {scenario_path}")

    try:
        journal_path = args.journal.expanduser().resolve() if args.journal else None
        asyncio.run(_run(scenario_path, journal_path))
    except KeyboardInterrupt:
        print("\n[interrupted]")


if __name__ == "__main__":
    main()
