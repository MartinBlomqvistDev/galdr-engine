"""ElevenLabs TTS service for GALDR voice loop."""

from __future__ import annotations

import asyncio
import logging
import time

from galdr.services.interfaces import VoiceParams

logger = logging.getLogger(__name__)

def _samplerate_from_format(fmt: str) -> int:
    """Parse samplerate from ElevenLabs output format string, e.g. 'pcm_16000' -> 16000."""
    for part in fmt.split("_"):
        if part.isdigit():
            return int(part)
    return 16000


class ElevenLabsTTSService:
    """TTS via ElevenLabs API using PCM output for low latency.

    synthesize()  returns raw PCM at ``sample_rate`` (Protocol contract).
    speak()       plays to speaker, blocks until done.
    """

    def __init__(
        self, api_key: str, *, voice_id: str, model: str, output_format: str, reverb: bool
    ) -> None:
        """Create the synthesizer. Every value but the key comes from the runtime profile.

        Args:
            api_key: The ElevenLabs key.
            voice_id: The voice of a line whose own voice names none here.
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

    def _voice(self, params: VoiceParams) -> str:
        """The voice the package binds, or the profile's."""
        return params.bind.get("elevenlabs") or self._voice_id_default

    def recipe(self, text: str, params: VoiceParams) -> str:
        """Everything that decides how a line sounds: the model, the format, the voice, the text."""
        return f"elevenlabs {self.model} {self.output_format} {self._voice(params)} {text}"

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        voice_id = self._voice(params)
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        pcm = await loop.run_in_executor(None, self._generate_pcm, text, voice_id)
        logger.info("[EL TTS] chars=%d bytes=%d latency_ms=%.0f", len(text), len(pcm), (time.perf_counter() - t0) * 1000)
        return pcm

    async def speak(self, text: str, params: VoiceParams) -> None:
        import numpy as np
        import sounddevice as sd
        voice_id = self._voice(params)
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
