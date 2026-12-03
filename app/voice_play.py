"""GALDR – Voice-Only Loop (Azure PoC)

Designed for visually impaired players. No screen required.

Run (the scenario path is resolved against the working directory):
    python app/voice_play.py --scenario app/scenarios/calloused_prologue.json

TTS priority:
    1. ElevenLabs (if ELEVENLABS_API_KEY is set) — best quality
    2. Azure AI Speech en-US — fallback
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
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
_BROKEN_SAVE_QUESTION = (
    "The saved session could not be loaded. It is damaged or from an older version. "
    "Do you want to start a new game instead? Say yes or no."
)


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

    Pipes LLM token stream through the sentence splitter. First sentence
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



async def _chunked_stream(token_stream, min_chars: int = _MIN_TTS_CHARS):
    """Wrap split_sentences and buffer short chunks before yielding.

    Same merging logic as _merge_chunks applied to a live token stream.
    Delays TTFA by at most one sentence boundary rather than playing
    each tiny fragment as a separate TTS call.
    """
    from galdr.utils.sentence_splitter import split_sentences
    buf = ""
    async for sentence in split_sentences(token_stream):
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


async def _checkpoint(tts: TTSService, state: GameState, scenario_id: str) -> None:
    """Save the session and tell the player it was saved.

    Args:
        tts: The speech synthesizer used for playback.
        state: The session to save.
        scenario_id: The scenario the save belongs to; it names the save file.
    """
    save_checkpoint(state, scenario_id)
    await speak(tts, "Biometrics stabilizing. Neural backup synchronized.", _NARRATOR_VOICE)


async def build_services() -> tuple[LLMService, MicrophoneSTT, TTSService]:
    """Build the cloud services the voice loop runs on, from the settings.

    Returns:
        The narrator model, the speech recognizer and the speech synthesizer.
    """
    llm = AzureOpenAIService(
        api_key=settings.azure_openai_api_key,
        endpoint=settings.azure_openai_endpoint,
        deployment=settings.azure_openai_deployment,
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
) -> None:
    """Play a scenario by voice until an end node, a quit word or Ctrl+C.

    Args:
        scenario_path: The scenario JSON.
        llm: The narrator model.
        stt: The speech recognizer; ``listen_from_mic()`` returns the player's line.
        tts: The speech synthesizer used for playback.
        intent_llm: The intent model, or None for the offline word matcher.
    """
    # Initialize Engine: NullTTS prevents double-billing on synthesize()
    scenario = Scenario.load_from_file(scenario_path)
    engine = GaldrEngine(
        scenario=scenario,
        llm=llm,
        tts=_NullTTS(),
        intent_llm=intent_llm,
    )

    print("\n" + "=" * 50)
    print("              CALLOUSED")
    print("=" * 50)

    # 3. Resume from checkpoint or start fresh
    resuming = False
    saved_state = None
    if checkpoint_exists(scenario.id):
        try:
            saved_state = load_checkpoint(scenario.id, node_ids=scenario.nodes)
        except CheckpointError as exc:
            # A damaged or outdated save is never replaced by a new game silently.
            logger.error("[RESUME] %s", exc)
            await speak(tts, _BROKEN_SAVE_QUESTION, _NARRATOR_VOICE)
            print("\n[Listening for new-game choice...]")
            answer = await stt.listen_from_mic()
            if not answer.lower().strip().startswith("y"):
                logger.info("Session ended; the save file was kept.")
                return
            delete_checkpoint(scenario.id)

    if saved_state is not None:
        await speak(tts, "A previous session was found. Do you want to continue from your last checkpoint? Say yes or no.", _NARRATOR_VOICE)
        print("\n[Listening for resume choice...]")
        resume_answer = await stt.listen_from_mic()
        if resume_answer.lower().strip().startswith("y"):
            engine.sessions[saved_state.session_id] = saved_state
            state = saved_state
            resuming = True
            logger.info(
                "[RESUME] Continuing as %s at node %s, seed %s",
                state.character.name, state.current_node_id, state.rng_seed,
            )
            await speak(tts, f"Welcome back, {state.character.name}. Biometrics confirmed.", _NARRATOR_VOICE)
        else:
            delete_checkpoint(scenario.id)
            state = engine.create_session()
    else:
        state = engine.create_session()

    # 4. Opening Narration — sentence-level playback; barge-in per sentence
    pending_input = ""
    if not resuming:
        initial_response = await engine.enter_node(state.session_id)
        opening_node = scenario.get_node(state.current_node_id)
        opening_voice = _node_voice(opening_node) if opening_node else _NARRATOR_VOICE
        pending_input = await narrate_sentences(tts, initial_response.text, opening_voice)
        if pending_input:
            logger.info("[BARGE-IN during opening] captured: %s", pending_input)

    # 5. Main Loop
    while True:
        state = engine.get_session(state.session_id)
        current_node = scenario.get_node(state.current_node_id)
        if not current_node:
            break

        # End node — opening already spoken, just exit
        if state.current_node_id in scenario.end_nodes:
            break

        # Determine player input
        if pending_input:
            # Player already spoke during narration — use it directly
            user_input = pending_input
            pending_input = ""
            logger.info("[INPUT from barge-in]: %s", user_input)
        elif not current_node.actions and current_node.auto_next:
            # Auto-transition node — no player input required
            logger.info("[AUTO_NEXT] %s -> %s (delay=%.1fs)", current_node.id, current_node.auto_next, current_node.auto_delay_seconds)
            print(f"\n[AUTO] {current_node.id} -> {current_node.auto_next} in {current_node.auto_delay_seconds:.0f}s")
            state.current_node_id = current_node.auto_next
            enter_task = asyncio.create_task(engine.enter_node(state.session_id))
            await asyncio.sleep(current_node.auto_delay_seconds)
            response = await enter_task
            next_node = scenario.get_node(state.current_node_id)
            if next_node:
                voice = _node_voice(next_node)
                pending_input = await narrate_sentences(tts, response.text, voice)
                if next_node.is_checkpoint:
                    await _checkpoint(tts, state, scenario.id)
            continue
        elif current_node.actions:
            print(f"\n[Listening — node: {current_node.id}]")
            await speak(tts, "What do you do?", _node_voice(current_node))
            user_input = await stt.listen_from_mic()
        else:
            print("\n[Listening...]")
            user_input = await stt.listen_from_mic()

        if not user_input:
            logger.info("[LISTEN] no input detected — re-prompting")
            await speak(tts, "What do you do?", _node_voice(current_node))
            user_input = await stt.listen_from_mic()
            if not user_input:
                continue

        if user_input.lower().strip() in ["quit", "exit", "stop"]:
            break

        logger.info("[USER INPUT]: %s", user_input)

        # 6. Process Input — streaming: steps 1-4 execute now, LLM is lazy
        prev_node_id = state.current_node_id
        partial, token_stream = await engine.process_input_stream(state.session_id, user_input)

        state = engine.get_session(state.session_id)
        current_node = scenario.get_node(state.current_node_id)
        if not current_node:
            break

        voice = _node_voice(current_node)

        if state.current_node_id != prev_node_id and current_node.opening_text:
            # Node has scripted opening — discard token_stream (no LLM call made)
            state.record_dialog(
                current_node.voice.character_name,
                current_node.opening_text,
                node_id=current_node.id,
                emotion=current_node.voice.emotion,
            )
            pending_input = await narrate_sentences(tts, current_node.opening_text, voice)
            # Neural Sync: save on checkpoint nodes, end nodes included
            if current_node.is_checkpoint:
                await _checkpoint(tts, state, scenario.id)
            # End node reached — break before loop restarts and speaks again
            if state.current_node_id in scenario.end_nodes:
                break
        elif state.current_node_id == prev_node_id and current_node.opening_text:
            # Node didn't change and has scripted text — player gave unrecognized input.
            # Re-prompt rather than letting the LLM generate off-piste narration.
            await speak(tts, "What do you do?", _node_voice(current_node))
        else:
            # No scripted text — stream LLM response sentence by sentence
            pending_input = await narrate_stream(tts, token_stream, voice)
            # Neural Sync: save on entering a checkpoint node without scripted text
            if state.current_node_id != prev_node_id and current_node.is_checkpoint:
                await _checkpoint(tts, state, scenario.id)

    logger.info("Session ended.")


async def _run(scenario_path: Path) -> None:
    """Build the cloud services from the settings and play the scenario.

    The narrator model doubles as the intent model when Azure is configured;
    otherwise the engine matches intent offline.

    Args:
        scenario_path: The scenario JSON.
    """
    llm, stt, tts = await build_services()
    await voice_loop(scenario_path, llm, stt, tts, intent_llm=llm if settings.use_azure else None)


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point.

    Args:
        argv: The arguments, or None to read them from the command line.
    """
    parser = argparse.ArgumentParser(description="GALDR — voice-only game loop")
    parser.add_argument(
        "--scenario",
        required=True,
        type=Path,
        help="Path to the scenario JSON, relative to the working directory",
    )
    args = parser.parse_args(argv)
    scenario_path = args.scenario.expanduser().resolve()
    if not scenario_path.is_file():
        parser.error(f"scenario file not found: {scenario_path}")

    try:
        asyncio.run(_run(scenario_path))
    except KeyboardInterrupt:
        print("\n[interrupted]")


if __name__ == "__main__":
    main()
