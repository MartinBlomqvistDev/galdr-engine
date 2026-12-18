"""Azure-backed implementations of LLMService, TTSService, and STTService.

LLM:   Azure OpenAI (AsyncAzureOpenAI)
TTS:   Azure AI Speech (HD narrator voice, SSML, 24 kHz PCM, streamed in pieces)
STT:   Azure AI Speech (recognize_once for normal input; PCM transcription for VAD barge-in)

Barge-in flow: sounddevice VAD detects speech onset (~20ms), stops TTS immediately,
captures utterance via galdr.utils.vad.record_until_silence, then transcribes
the captured PCM via _transcribe_pcm_sync. Much lower interrupt latency than
Azure continuous recognition (~300-500ms after utterance).

All three log per-call latency and token counts.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from openai import AsyncAzureOpenAI
from galdr.services.interfaces import LLMService, LLMStop, LLMUsage, TTSService, STTService, VoiceParams
from galdr.services.openai_service import chat_answer, chat_request, stream_chat

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


class AzureOpenAIService:
    """LLM narration via Azure OpenAI. Implements LLMService."""

    def __init__(
        self,
        api_key: str,
        endpoint: str,
        deployment: str,
        *,
        api_version: str,
        timeout: float,
        max_retries: int,
        temperature: float | None,
        max_tokens: int,
        reasoning_effort: str | None = None,
    ) -> None:
        """Create the client. Every value but the key and endpoint comes from the runtime profile.

        Args:
            api_key: The Azure OpenAI key.
            endpoint: The resource endpoint.
            deployment: The model deployment name.
            api_version: The API version; usage on streams needs 2024-09-01 or later.
            timeout: Seconds before a call is given up. The SDK's own default
                is 600 s, which would leave the table silent for minutes.
            max_retries: Retries after a failed call.
            temperature: The sampling temperature of a call that sets none;
                None sends none.
            max_tokens: The token limit of a call that sets none.
            reasoning_effort: A reasoning model's effort; see
                ``openai_service.chat_request``. It needs an API version
                that takes ``max_completion_tokens`` and ``reasoning_effort``.
        """
        self._client = AsyncAzureOpenAI(
            api_key=api_key,
            azure_endpoint=endpoint,
            api_version=api_version,
            timeout=timeout,
            max_retries=max_retries,
        )
        self.deployment = deployment
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort

    async def generate_text(self, messages: list[Any], **kwargs: Any) -> str:
        """Return the whole answer; see ``LLMService.generate_text``."""
        params = chat_request(
            self.deployment, messages, kwargs, self.temperature, self.max_tokens,
            self.reasoning_effort,
        )
        params["model"] = self.deployment
        t0 = time.perf_counter()
        try:
            response = await self._client.chat.completions.create(**params)
        except Exception as e:
            logger.error("Azure OpenAI error: %s", e)
            raise
        usage = response.usage
        logger.info(
            "[LLM CALL] tokens_in=%d tokens_out=%d latency_ms=%.0f",
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
            (time.perf_counter() - t0) * 1000,
        )
        return chat_answer(response)

    async def generate_text_stream(self, messages: list[Any], **kwargs: Any):
        """Stream LLM tokens as they arrive. Yields str chunks, then the usage, then the stop.

        First token typically arrives in 300-800ms. Callers should pipe through
        galdr.utils.sentence_splitter.split_sentences for TTS-ready output.
        The stream asks for usage, so the last event carries the token counts,
        which are yielded as one ``LLMUsage`` after the text. One ``LLMStop``
        says why the model stopped.
        """
        params = chat_request(
            self.deployment, messages, kwargs, self.temperature, self.max_tokens,
            self.reasoning_effort,
        )
        params["model"] = self.deployment
        t0 = time.perf_counter()
        first_token = True
        usage: LLMUsage | None = None
        try:
            stream = await self._client.chat.completions.create(
                **params, stream=True, stream_options={"include_usage": True}
            )
            async for item in stream_chat(stream):
                if isinstance(item, str) and first_token:
                    logger.info("[LLM STREAM] first_token_ms=%.0f", (time.perf_counter() - t0) * 1000)
                    first_token = False
                if isinstance(item, LLMUsage):
                    usage = item
                if isinstance(item, LLMStop):
                    logger.info(
                        "[LLM STREAM] total_ms=%.0f tokens_in=%d tokens_out=%d stop=%s",
                        (time.perf_counter() - t0) * 1000,
                        usage.prompt_tokens if usage else 0,
                        usage.completion_tokens if usage else 0,
                        item.raw or item.reason,
                    )
                yield item
        except Exception as e:
            logger.error("Azure OpenAI stream error: %s", e)
            raise


class AzureSpeechTTSService:
    """TTS via Azure AI Speech (neural voice, SSML).

    synthesize()           returns WAV bytes (Protocol contract).
    speak()                plays to speaker, blocks until done.
    speak_with_barge_in()  plays to speaker while STT listens; cancels on speech.
    """

    # Narrator voice candidates (swap _NARRATOR for A/B testing):
    # Azure HD, chosen in a listening test on 2026-12-18 against en-GB-RyanNeural,
    # two other HD voices and ElevenLabs voices
    #   en-GB-Ollie:DragonHDLatestNeural  <- current | British male
    #   en-US-Davis:DragonHDLatestNeural  | calm US male, also judged good enough
    # British English (male)
    #   en-GB-RyanNeural              <- until 2026-12-18 | warm baritone
    #                                    styles: whispering, narration-professional, chat, newscast
    # Australian English (male)
    #   en-AU-WilliamNeural           — warm, grounded; same style set as Ryan
    # US English (male)
    #   en-US-RyanMultilingualNeural  — warm, clear, multilingual
    #   en-US-DavisNeural             — expressive, darker register
    #   en-US-ChristopherNeural       — steady, reliable narration
    # British English (female)
    #   en-GB-SoniaNeural             — warm but measured; styles: whispering, narration-relaxed, newscast
    # Other English (female)
    #   en-IE-EmilyNeural             — Irish, quiet authority
    #   en-AU-NatashaNeural           — Australian, dry and grounded
    #   en-NZ-MollyNeural             — New Zealand, understated
    _NARRATOR = "en-GB-Ollie:DragonHDLatestNeural"

    _VOICE_MAP = {
        "narrator":    _NARRATOR,
        "mystic":      _NARRATOR,
        "nostalgic":   _NARRATOR,
        "warm":        _NARRATOR,
        "neutral":     _NARRATOR,
        "whisper":     _NARRATOR,
        "threatening": _NARRATOR,
        "aggressive":  _NARRATOR,
        "friendly":    "en-US-JennyNeural",
    }
    _DEFAULT_VOICE = _NARRATOR
    # The PCM rate synthesize() returns. The voices are made at 24 kHz and up;
    # 16 kHz audibly dulled them.
    sample_rate = 24000

    def __init__(self, key: str, region: str, *, reverb: bool) -> None:
        """Create the synthesizer.

        Args:
            key: The Azure Speech key.
            region: The Azure Speech region.
            reverb: Add the voice's reverb before playback (the profile's ``audio.reverb``).
        """
        self._key = key
        self._region = region
        self.reverb = reverb
        # Cached synthesizers — avoids WebSocket reconnect overhead (~3-5s) on each call.
        self._speaker_synth = None
        self._bytes_synth = None
        # synthesize() and synthesize_stream() share the bytes synthesizer, one call at a time.
        self._bytes_lock = asyncio.Lock()

    def _make_base_config(self):
        import azure.cognitiveservices.speech as speechsdk
        cfg = speechsdk.SpeechConfig(subscription=self._key, region=self._region)
        return cfg

    def _get_speaker_synth(self):
        import azure.cognitiveservices.speech as speechsdk
        if self._speaker_synth is None:
            cfg = self._make_base_config()
            audio_cfg = speechsdk.audio.AudioOutputConfig(use_default_speaker=True)
            self._speaker_synth = speechsdk.SpeechSynthesizer(speech_config=cfg, audio_config=audio_cfg)
        return self._speaker_synth

    def _get_bytes_synth(self):
        import azure.cognitiveservices.speech as speechsdk
        if self._bytes_synth is None:
            cfg = self._make_base_config()
            # Raw PCM — no WAV header, directly usable as np.int16 array
            cfg.set_speech_synthesis_output_format(
                speechsdk.SpeechSynthesisOutputFormat.Raw24Khz16BitMonoPcm
            )
            self._bytes_synth = speechsdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
        return self._bytes_synth

    def warmup(self) -> None:
        """Initialize both synthesizer WebSocket connections before the first real call.

        Azure Speech SDK lazy-connects on first synthesize — typically 3-5s.
        Calling this at startup hides that cost before player interaction begins.
        """
        t0 = time.perf_counter()
        self._get_speaker_synth()
        self._get_bytes_synth()
        logger.info("[TTS WARMUP] synthesizers ready in %.0fms", (time.perf_counter() - t0) * 1000)

    # Maps VoiceParams.emotion to Azure SSML mstts:express-as style.
    # Styles are voice-specific and were set for en-GB-RyanNeural.
    # Ryan supports: whispering, narration-professional, chat, newscast.
    # en-GB-Ollie:DragonHDLatestNeural accepts the tag and keeps the prosody rate.
    # Sonia supports: whispering, narration-relaxed, newscast.
    # Unmapped emotions fall through to plain prosody (no express-as tag).
    _EMOTION_STYLE: dict[str, str] = {
        # "whispering" SSML style is inaudible in practice; acoustic whisper
        # is near-silent through speakers. Whisper tension is carried by slow
        # tempo (0.82) + reverb, not by the SSML style tag.
        "nostalgic": "narration-professional",
        "warm":      "chat",
        "cold":      "newscast",
        "calm":      "narration-professional",
    }

    @staticmethod
    def _build_ssml(text: str, voice: str, emotion: str = "neutral", tempo: float = 0.9) -> str:
        escaped = (
            text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
        )
        rate = f"{tempo:.2f}"
        style = AzureSpeechTTSService._EMOTION_STYLE.get(emotion)
        inner = f'<prosody rate="{rate}">{escaped}</prosody>'
        if style:
            inner = f'<mstts:express-as style="{style}">{inner}</mstts:express-as>'
        return (
            '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            'xmlns:mstts="http://www.w3.org/2001/mstts" xml:lang="en-GB">'
            f'<voice name="{voice}">{inner}</voice>'
            '</speak>'
        )

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        voice = self._VOICE_MAP.get(params.style, self._DEFAULT_VOICE)
        ssml = self._build_ssml(text, voice, params.emotion, params.tempo)
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        async with self._bytes_lock:
            audio = await loop.run_in_executor(None, self._synth_to_bytes, ssml)
        logger.info("[TTS] voice=%s emotion=%s tempo=%.2f chars=%d latency_ms=%.0f",
                    voice, params.emotion, params.tempo, len(text), (time.perf_counter() - t0) * 1000)
        return audio

    async def synthesize_stream(self, text: str, params: VoiceParams) -> AsyncIterator[bytes]:
        """Yield the PCM of one synthesis in pieces, as Azure sends them.

        Azure sends the audio in pieces of about 90 ms while it synthesises,
        faster than it plays, so playback can start on the first piece. An
        HD voice took 6.5 to 7.5 s to synthesise a 461-character opening and
        sent its first piece after 160 to 210 ms (measured 2026-12-18). The
        pieces add up to the whole result; if the result holds more than
        the pieces did, the rest comes last.

        Args:
            text: The text to speak.
            params: The voice.

        Yields:
            Raw PCM at ``sample_rate``, in order. A failed synthesis is
            logged and ends the stream early.
        """
        import azure.cognitiveservices.speech as speechsdk

        voice = self._VOICE_MAP.get(params.style, self._DEFAULT_VOICE)
        ssml = self._build_ssml(text, voice, params.emotion, params.tempo)
        loop = asyncio.get_running_loop()
        pieces: asyncio.Queue[bytes | None] = asyncio.Queue()

        def on_piece(evt: Any) -> None:
            loop.call_soon_threadsafe(pieces.put_nowait, evt.result.audio_data)

        async with self._bytes_lock:
            synth = self._get_bytes_synth()
            synth.synthesizing.connect(on_piece)
            t0 = time.perf_counter()
            first_ms = None
            sent = 0
            done = loop.run_in_executor(None, lambda: synth.speak_ssml_async(ssml).get())
            done.add_done_callback(lambda _: pieces.put_nowait(None))
            try:
                while (piece := await pieces.get()) is not None:
                    if not piece:
                        continue
                    if first_ms is None:
                        first_ms = (time.perf_counter() - t0) * 1000
                    sent += len(piece)
                    yield piece
                result = await done
                completed = speechsdk.ResultReason.SynthesizingAudioCompleted
                if result is None or result.reason != completed:
                    logger.error("TTS (stream) failed: %s", getattr(result, "reason", "no result"))
                    return
                if len(result.audio_data) > sent:
                    yield result.audio_data[sent:]
                logger.info(
                    "[TTS] voice=%s emotion=%s tempo=%.2f chars=%d latency_ms=%.0f"
                    " first_piece_ms=%.0f",
                    voice, params.emotion, params.tempo, len(text),
                    (time.perf_counter() - t0) * 1000, first_ms or 0.0,
                )
            finally:
                synth.synthesizing.disconnect_all()
                if not done.done():
                    # The caller stopped listening: stop the synthesis, so its
                    # pieces never reach the next call on this synthesizer.
                    synth.stop_speaking_async()

    def _synth_to_bytes(self, ssml: str) -> bytes:
        import azure.cognitiveservices.speech as speechsdk
        result = self._get_bytes_synth().speak_ssml_async(ssml).get()
        if result is None:
            logger.error("TTS (bytes) failed: no result")
            return b""
        if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
            return result.audio_data
        logger.error("TTS (bytes) failed: %s", result.reason)
        return b""

    async def speak(self, text: str, params: VoiceParams) -> None:
        voice = self._VOICE_MAP.get(params.style, self._DEFAULT_VOICE)
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        if self.reverb and params.reverb > 0.0:
            import numpy as np
            import sounddevice as sd
            from galdr.utils.audio import apply_reverb
            raw = await self.synthesize(text, params)  # raw PCM at sample_rate, no header
            arr = np.frombuffer(raw, dtype=np.int16)
            audio_array = apply_reverb(arr, params.reverb, self.sample_rate)
            await loop.run_in_executor(
                None, lambda: (sd.play(audio_array, samplerate=self.sample_rate), sd.wait())
            )
        else:
            ssml = self._build_ssml(text, voice, params.emotion, params.tempo)
            await loop.run_in_executor(None, self._synth_to_speaker, ssml)
        logger.info("[TTS->speaker] voice=%s emotion=%s tempo=%.2f chars=%d latency_ms=%.0f",
                    voice, params.emotion, params.tempo, len(text), (time.perf_counter() - t0) * 1000)

    def _synth_to_speaker(self, ssml: str) -> None:
        import azure.cognitiveservices.speech as speechsdk
        result = self._get_speaker_synth().speak_ssml_async(ssml).get()
        if result is None:
            logger.error("TTS (speaker) failed: no result")
            return
        if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
            logger.error("TTS (speaker) failed: %s", result.reason)

    async def speak_with_barge_in(
        self,
        text: str,
        params: VoiceParams,
        stt: "AzureSpeechSTTService",
    ) -> str:
        voice = self._VOICE_MAP.get(params.style, self._DEFAULT_VOICE)
        ssml = self._build_ssml(text, voice, params.emotion, params.tempo)
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, self._speak_barge_in_sync, ssml, stt, params.reverb)
        latency_ms = (time.perf_counter() - t0) * 1000
        if result:
            logger.info("[TTS->barge-in] chars=%d latency_ms=%.0f text=%r", len(text), latency_ms, result[:40])
        else:
            logger.info("[TTS->speaker] voice=%s chars=%d latency_ms=%.0f", voice, len(text), latency_ms)
        return result

    def _speak_barge_in_sync(self, ssml: str, stt: "AzureSpeechSTTService", reverb: float = 0.0) -> str:
        """Play TTS while monitoring mic via sounddevice VAD.

        Stops TTS within ~20ms of speech onset (energy threshold) rather than
        waiting for Azure recognition to complete (~300-500ms).

        When reverb is enabled, synthesizes to PCM first so sounddevice can be
        interrupted via sd.stop() — same mechanism as ElevenLabs barge-in.
        """
        import azure.cognitiveservices.speech as speechsdk
        from galdr.utils.vad import record_until_silence

        speak_done = threading.Event()

        if self.reverb and reverb > 0.0:
            import sounddevice as sd
            from galdr.utils.audio import apply_reverb, wav_bytes_to_pcm_int16
            wav = self._synth_to_bytes(ssml)
            audio_array = apply_reverb(wav_bytes_to_pcm_int16(wav), reverb, self.sample_rate)

            def do_speak():
                sd.play(audio_array, samplerate=self.sample_rate)
                sd.wait()
                speak_done.set()

            threading.Thread(target=do_speak, daemon=True).start()
            pcm = record_until_silence(on_speech_start=sd.stop)
        else:
            synthesizer = self._get_speaker_synth()

            def do_speak():
                synthesizer.speak_ssml_async(ssml).get()
                speak_done.set()

            threading.Thread(target=do_speak, daemon=True).start()
            def _stop_synth() -> None:
                synthesizer.stop_speaking_async()
            pcm = record_until_silence(on_speech_start=_stop_synth)

        if not pcm:
            speak_done.wait(timeout=2.0)
            return ""

        t0 = time.perf_counter()
        text = stt._transcribe_pcm_sync(pcm)
        logger.info("[BARGE-IN] interrupt->transcribe=%.0fms text=%r", (time.perf_counter() - t0) * 1000, text[:40])
        return text



class AzureSpeechSTTService:
    """STT via Azure AI Speech.

    transcribe()      transcribes WAV bytes (Protocol contract).
    listen_from_mic() VAD-based mic capture (voice loop).
    """

    def __init__(self, key: str, region: str, language: str = "en-US") -> None:
        self._key = key
        self._region = region
        self._language = language

    def _make_speech_config(self):
        import azure.cognitiveservices.speech as speechsdk
        cfg = speechsdk.SpeechConfig(subscription=self._key, region=self._region)
        cfg.speech_recognition_language = self._language
        return cfg

    async def transcribe(self, audio_data: bytes) -> str:
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        text = await loop.run_in_executor(None, self._from_bytes_sync, audio_data)
        logger.info("[STT] bytes=%d chars=%d latency_ms=%.0f", len(audio_data), len(text), (time.perf_counter() - t0) * 1000)
        return text

    async def listen_from_mic(self) -> str:
        t0 = time.perf_counter()
        loop = asyncio.get_event_loop()
        text = await loop.run_in_executor(None, self._from_mic_sync)
        logger.info("[STT<-mic] chars=%d latency_ms=%.0f", len(text), (time.perf_counter() - t0) * 1000)
        return text

    def _from_bytes_sync(self, audio_data: bytes) -> str:
        import azure.cognitiveservices.speech as speechsdk
        stream = speechsdk.audio.PushAudioInputStream()
        stream.write(audio_data)
        stream.close()
        audio_config = speechsdk.audio.AudioConfig(stream=stream)
        recognizer = speechsdk.SpeechRecognizer(
            speech_config=self._make_speech_config(), audio_config=audio_config
        )
        return self._get_result(recognizer)

    def _from_mic_sync(self) -> str:
        import azure.cognitiveservices.speech as speechsdk
        audio_config = speechsdk.audio.AudioConfig(use_default_microphone=True)
        recognizer = speechsdk.SpeechRecognizer(
            speech_config=self._make_speech_config(), audio_config=audio_config
        )
        return self._get_result(recognizer)

    def _transcribe_pcm_sync(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        """Transcribe raw PCM int16 bytes via Azure STT. Used after VAD barge-in capture."""
        import azure.cognitiveservices.speech as speechsdk
        t0 = time.perf_counter()
        fmt = speechsdk.audio.AudioStreamFormat(
            samples_per_second=sample_rate,
            bits_per_sample=16,
            channels=1,
        )
        stream = speechsdk.audio.PushAudioInputStream(stream_format=fmt)
        stream.write(pcm_bytes)
        stream.close()
        audio_cfg = speechsdk.audio.AudioConfig(stream=stream)
        recognizer = speechsdk.SpeechRecognizer(
            speech_config=self._make_speech_config(), audio_config=audio_cfg
        )
        text = self._get_result(recognizer)
        logger.info("[STT<-vad] bytes=%d chars=%d latency_ms=%.0f", len(pcm_bytes), len(text), (time.perf_counter() - t0) * 1000)
        return text

    @staticmethod
    def _get_result(recognizer) -> str:
        import azure.cognitiveservices.speech as speechsdk
        result = recognizer.recognize_once()
        if result.reason == speechsdk.ResultReason.RecognizedSpeech:
            return result.text
        if result.reason == speechsdk.ResultReason.NoMatch:
            logger.warning("STT: no speech detected")
        else:
            logger.error("STT failed: %s", result.reason)
        return ""
