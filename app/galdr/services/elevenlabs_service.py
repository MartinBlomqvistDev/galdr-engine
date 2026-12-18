"""ElevenLabs TTS service for GALDR voice loop."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import TYPE_CHECKING

from galdr.services.interfaces import VoiceParams

if TYPE_CHECKING:
    from galdr.services.azure_service import AzureSpeechSTTService

logger = logging.getLogger(__name__)

def _samplerate_from_format(fmt: str) -> int:
    """Parse samplerate from ElevenLabs output format string, e.g. 'pcm_16000' -> 16000."""
    for part in fmt.split("_"):
        if part.isdigit():
            return int(part)
    return 16000


class ElevenLabsTTSService:
    """TTS via ElevenLabs API using PCM output for low latency.

    synthesize()           returns PCM bytes (Protocol contract).
    speak()                plays to speaker, blocks until done.
    speak_with_barge_in()  plays while sounddevice VAD monitors; stops on speech onset, transcribes via Azure STT.
    """

    def __init__(
        self, api_key: str, *, voice_id: str, model: str, output_format: str, reverb: bool
    ) -> None:
        """Create the synthesizer. Every value but the key comes from the runtime profile.

        Args:
            api_key: The ElevenLabs key.
            voice_id: The voice.
            model: The model, such as ``eleven_multilingual_v2``.
            output_format: The PCM format, such as ``pcm_16000``.
            reverb: Add the voice's reverb before playback.
        """
        from elevenlabs.client import ElevenLabs
        self._client = ElevenLabs(api_key=api_key)
        self._voice_id_default = voice_id
        self.model = model
        self.output_format = output_format
        self.reverb = reverb

    @property
    def sample_rate(self) -> int:
        """The PCM rate synthesize() returns, read from the output format."""
        return _samplerate_from_format(self.output_format)

    def _generate_pcm(self, text: str, voice_id: str) -> bytes:
        audio_gen = self._client.text_to_speech.convert(
            voice_id=voice_id,
            text=text,
            model_id=self.model,
            output_format=self.output_format,
        )
        return b"".join(chunk for chunk in audio_gen)

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        voice_id = self._voice_id_default
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        pcm = await loop.run_in_executor(None, self._generate_pcm, text, voice_id)
        logger.info("[EL TTS] chars=%d bytes=%d latency_ms=%.0f", len(text), len(pcm), (time.perf_counter() - t0) * 1000)
        return pcm

    async def speak(self, text: str, params: VoiceParams) -> None:
        import numpy as np
        import sounddevice as sd
        voice_id = self._voice_id_default
        sr = _samplerate_from_format(self.output_format)
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        pcm = await loop.run_in_executor(None, self._generate_pcm, text, voice_id)
        audio_array = np.frombuffer(pcm, dtype=np.int16)
        if self.reverb and params.reverb > 0.0:
            from galdr.utils.audio import apply_reverb
            audio_array = apply_reverb(audio_array, params.reverb, sr)
        await loop.run_in_executor(None, lambda: (sd.play(audio_array, samplerate=sr), sd.wait()))
        logger.info("[EL TTS->speaker] chars=%d latency_ms=%.0f", len(text), (time.perf_counter() - t0) * 1000)

    async def speak_with_barge_in(
        self,
        text: str,
        params: VoiceParams,
        stt: "AzureSpeechSTTService",
    ) -> str:
        voice_id = self._voice_id_default
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        pcm = await loop.run_in_executor(None, self._generate_pcm, text, voice_id)
        result = await loop.run_in_executor(None, self._play_barge_in_sync, pcm, stt, params.reverb)
        latency_ms = (time.perf_counter() - t0) * 1000
        if result:
            logger.info("[EL TTS->barge-in] chars=%d latency_ms=%.0f text=%r", len(text), latency_ms, result[:40])
        else:
            logger.info("[EL TTS->speaker] chars=%d latency_ms=%.0f", len(text), latency_ms)
        return result

    def _play_barge_in_sync(self, pcm: bytes, stt: "AzureSpeechSTTService", reverb: float = 0.0) -> str:
        """Play PCM audio while monitoring mic via sounddevice VAD.

        Stops playback within ~20ms of speech onset (energy threshold) rather
        than waiting for Azure recognition to complete (~300-500ms).

        Guard period: VAD starts 350ms after playback begins. Prevents speaker
        bleed from immediately triggering barge-in when using speakers (not
        headphones). Raised threshold (0.04 vs 0.015) for the same reason.
        """
        import numpy as np
        import sounddevice as sd
        from galdr.utils.vad import record_until_silence

        sr = _samplerate_from_format(self.output_format)
        audio_array = np.frombuffer(pcm, dtype=np.int16)
        if self.reverb and reverb > 0.0:
            from galdr.utils.audio import apply_reverb
            audio_array = apply_reverb(audio_array, reverb, sr)

        speak_done = threading.Event()
        vad_stop = threading.Event()

        def do_speak():
            sd.play(audio_array, samplerate=sr)
            sd.wait()
            speak_done.set()
            vad_stop.set()  # signal VAD to exit immediately when audio finishes

        speak_thread = threading.Thread(target=do_speak, daemon=True)
        speak_thread.start()

        # Guard period: let audio start before VAD opens. Prevents the initial
        # speaker transient from triggering an immediate false barge-in.
        time.sleep(0.35)

        captured = record_until_silence(
            on_speech_start=sd.stop,
            energy_threshold=0.04,   # raised from 0.015 — speaker bleed protection
            stop_event=vad_stop,     # exits as soon as audio finishes, no 10s wait
        )

        if not captured:
            speak_done.wait(timeout=120.0)  # wait for audio to fully finish
            return ""

        t0 = time.perf_counter()
        text = stt._transcribe_pcm_sync(captured)
        logger.info("[BARGE-IN] interrupt->transcribe=%.0fms text=%r", (time.perf_counter() - t0) * 1000, text[:40])
        return text
