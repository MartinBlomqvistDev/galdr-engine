"""The voice loop's timing: the first sentence first, playback as soon as it is synthesised."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.runtime import metering
from galdr.runtime.journal import read_journal
from galdr.runtime.metering import Metering, TurnClock, running
from galdr.runtime.profiles import PROFILE_ROOT, load_profile
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService

VOICE = VoiceParams(character_name="Narrator")
FIRST = "Dust settles."
LATER = [
    "The crater wall rises above you, black glass streaked with rust.",
    "Somewhere below, a pump coughs twice and goes quiet again.",
    "Wind drags grit across the visor and the light fades to amber.",
    "Your suit ticks as it cools.",
]


async def _sentences(items: list[str], gate: asyncio.Event | None = None) -> AsyncIterator[str]:
    """The engine's sentences; with a gate, the second waits until it is set."""
    for index, sentence in enumerate(items):
        if index == 1 and gate is not None:
            await asyncio.wait_for(gate.wait(), timeout=2)
        yield sentence


async def _chunks(items: list[str], min_chars: int) -> list[str]:
    return [chunk async for chunk in voice_play._chunked_stream(_sentences(items), min_chars)]


class _RecordingTTS:
    """A synthesizer that records when each synthesis starts and ends."""

    def __init__(self, events: list[str], delay: float = 0.0) -> None:
        self.events = events
        self.delay = delay

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        self.events.append(f"synth start {text[:12]}")
        await asyncio.sleep(self.delay)
        self.events.append(f"synth done {text[:12]}")
        return text.encode()


def test_the_first_chunk_is_the_first_sentence_and_later_chunks_reach_the_minimum():
    chunks = asyncio.run(_chunks([FIRST, *LATER], 100))
    assert chunks[0] == FIRST
    assert " ".join(chunks) == " ".join([FIRST, *LATER])
    assert all(len(chunk) >= 100 for chunk in chunks[1:-1])
    assert len(chunks) == 3


def test_a_short_reply_is_one_chunk_and_a_long_first_sentence_stays_whole():
    assert asyncio.run(_chunks([FIRST], 200)) == [FIRST]
    assert asyncio.run(_chunks([LATER[0], LATER[1]], 10)) == [LATER[0], LATER[1]]


def test_playback_of_the_first_chunk_starts_when_its_synthesis_is_done():
    """The second sentence arrives only after the first chunk has started playing."""
    events: list[str] = []
    gate = asyncio.Event()

    def play(pieces: Iterable[bytes]) -> None:
        events.append(f"play {b''.join(pieces).decode()[:12]}")

    async def run() -> None:
        loop = asyncio.get_running_loop()

        def play_and_open(pieces: Iterable[bytes]) -> None:
            play(pieces)
            loop.call_soon_threadsafe(gate.set)

        await voice_play.narrate_stream(
            _RecordingTTS(events), _sentences([FIRST, *LATER], gate), VOICE,
            min_chars=100, play=play_and_open,
        )

    asyncio.run(run())
    assert events[:3] == [f"synth start {FIRST[:12]}", f"synth done {FIRST[:12]}", f"play {FIRST[:12]}"]
    assert [e for e in events if e.startswith("play")] == [
        f"play {FIRST[:12]}", f"play {LATER[0][:12]}", f"play {LATER[2][:12]}",
    ]


def test_a_later_chunk_is_synthesised_while_the_one_before_plays():
    events: list[str] = []
    playing = []

    def play(pieces: Iterable[bytes]) -> None:
        audio = b"".join(pieces)
        playing.append(audio)
        events.append(f"play {audio.decode()[:12]}")
        import time

        time.sleep(0.05)
        events.append(f"played {audio.decode()[:12]}")

    async def run() -> None:
        await voice_play.narrate_stream(
            _RecordingTTS(events), _sentences([FIRST, *LATER]), VOICE, min_chars=100, play=play,
        )

    asyncio.run(run())
    second = f"synth start {LATER[0][:12]}"
    assert events.index(second) < events.index(f"played {FIRST[:12]}")
    assert len(playing) == 3


def test_one_synthesis_runs_at_a_time_and_the_chunks_are_synthesised_in_order():
    events: list[str] = []

    async def run() -> None:
        await voice_play.narrate_stream(
            _RecordingTTS(events, delay=0.02), _sentences([FIRST, *LATER]), VOICE,
            min_chars=100, play=lambda pieces: None,
        )

    asyncio.run(run())
    synth = [e for e in events if e.startswith("synth")]
    assert synth == [
        f"synth {step} {text[:12]}"
        for text in (FIRST, LATER[0], LATER[2]) for step in ("start", "done")
    ]


def test_the_turn_clock_gets_first_chunk_synthesis_and_playback_in_order():
    clock = TurnClock()

    async def run() -> None:
        with running(clock):
            await voice_play.narrate_stream(
                _RecordingTTS([], delay=0.05), _sentences([FIRST, *LATER]), VOICE,
                min_chars=100, play=lambda pieces: None,
            )

    asyncio.run(run())
    timing = clock.timing()
    assert timing.first_chunk_ms is not None
    assert timing.first_chunk_ms <= timing.first_synthesis_ms <= timing.playback_ms
    assert timing.first_synthesis_ms - timing.first_chunk_ms >= 20


def test_every_chunk_is_tried_when_the_synthesis_fails_and_none_is_played(caplog):
    tried: list[str] = []
    played: list[bytes] = []

    class Broken:
        async def synthesize(self, text: str, params: VoiceParams) -> bytes:
            tried.append(text)
            raise RuntimeError("speech service down")

    async def run() -> None:
        await voice_play.narrate_stream(
            Broken(), _sentences([FIRST, *LATER]), VOICE, min_chars=100, play=played.extend,
        )

    asyncio.run(run())
    assert " ".join(tried) == " ".join([FIRST, *LATER]) and len(tried) == 3
    assert not played
    assert caplog.text.count("speech service down") == 3


class _StreamingTTS:
    """A synthesizer that hands over its audio in pieces, as Azure does."""

    def __init__(self, events: list[str], pieces: int = 5, size: int = 2000) -> None:
        self.events = events
        self.pieces = pieces
        self.size = size
        self.playback_before_done: list[bool] = []

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        raise AssertionError("a streaming synthesizer is read in pieces")

    async def synthesize_stream(self, text: str, params: VoiceParams) -> AsyncIterator[bytes]:
        clock = metering._CLOCK.get()
        for index in range(self.pieces):
            await asyncio.sleep(0.02)
            yield bytes([index]) * self.size
        if clock is not None:
            self.playback_before_done.append(clock.timing().playback_ms is not None)
        self.events.append("synth done")


@pytest.mark.parametrize("scripted", [False, True])
def test_a_streaming_synthesis_starts_playing_before_it_is_done(scripted):
    events: list[str] = []
    played: list[bytes] = []
    tts = _StreamingTTS(events)
    clock = TurnClock()

    def play(pieces: Iterable[bytes]) -> None:
        for index, piece in enumerate(pieces):
            if index == 0:
                events.append("play starts")
            played.append(piece)

    async def run() -> None:
        with running(clock):
            if scripted:
                await voice_play.narrate_sentences(tts, FIRST, VOICE, play=play)
            else:
                await voice_play.narrate_stream(tts, _sentences([FIRST]), VOICE, play=play)

    asyncio.run(run())
    assert events.index("play starts") < events.index("synth done")
    assert tts.playback_before_done == [True]
    assert b"".join(played) == b"".join(bytes([i]) * 2000 for i in range(5))
    # Playback waits for PREBUFFER_MS of audio: 3200 bytes at 16 kHz, so two pieces. They are
    # handed over in blocks of BLOCK_MS, which a press on a button can stop between.
    assert [len(block) for block in played[:3]] == [1600, 1600, 800]
    timing = clock.timing()
    assert timing.first_chunk_ms <= timing.first_synthesis_ms <= timing.playback_ms


def test_a_streamed_reply_plays_every_chunk_in_order():
    played: list[bytes] = []
    tts = _StreamingTTS([], pieces=2, size=10)

    def play(pieces: Iterable[bytes]) -> None:
        played.append(b"".join(pieces))

    asyncio.run(voice_play.narrate_stream(
        tts, _sentences([FIRST, *LATER]), VOICE, min_chars=100, play=play,
    ))
    # Three chunks; each is shorter than the prebuffer and plays when its synthesis ends.
    assert played == [b"\x00" * 10 + b"\x01" * 10] * 3


# ----- the loop: seconds listened and the budget guard -----

def _write_scenario(tmp_path: Path) -> Path:
    data = {
        "id": "timing_test", "title": "Timing test", "description": "d",
        "start_node": "start", "end_nodes": ["end"],
        "nodes": {
            "start": {
                "id": "start", "title": "Start", "description": "d",
                "opening_text": "You stand at the start.",
                "actions": [{"id": "go", "label": "Go on", "target_node": "end"}],
            },
            "end": {"id": "end", "title": "End", "description": "d", "opening_text": "The end."},
        },
    }
    path = tmp_path / "timing_test.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class _SlowSTT:
    """A recognizer that takes a while to hear each scripted line."""

    def __init__(self, lines: list[str], seconds: float) -> None:
        self.lines = list(lines)
        self.seconds = seconds

    async def listen_from_mic(self) -> str:
        await asyncio.sleep(self.seconds)
        return self.lines.pop(0) if self.lines else "quit"


class _SpeakingTTS:
    """A synthesizer that says which instance spoke."""

    def __init__(self, name: str, said: list[str]) -> None:
        self.name = name
        self.said = said

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        self.said.append(self.name)
        return b""


def test_the_voice_loop_journals_the_seconds_listened_and_the_timing(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_play, "speak", _quiet_speak)
    journal = tmp_path / "evening.jsonl"
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(
        _write_scenario(tmp_path), ai, _SlowSTT(["go"], 0.05), _SpeakingTTS("a", []),
        journal_path=journal,
    ))
    records = read_journal(journal)
    turn = next(r for r in records if r.kind == "say")
    assert turn.usage.stt_seconds >= 0.04
    assert turn.timing is not None and turn.timing.first_chunk_ms is not None
    assert turn.timing.first_synthesis_ms is not None


def test_silent_listens_are_billed_on_the_next_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_play, "speak", _quiet_speak)
    journal = tmp_path / "evening.jsonl"
    asyncio.run(voice_play.voice_loop(
        _write_scenario(tmp_path), MockAIService(), _SlowSTT(["", "", "go"], 0.05),
        _SpeakingTTS("a", []), journal_path=journal,
    ))
    turn = next(r for r in read_journal(journal) if r.kind == "say")
    # Two silent listens and the one that heard the line.
    assert turn.usage.stt_seconds >= 0.14


async def _quiet_speak(tts: Any, text: str, voice: Any) -> None:
    return None


def test_the_budget_switch_gives_the_voice_loop_the_fallbacks_speech(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_play, "speak", _quiet_speak)
    said: list[str] = []
    fallback_tts = _SpeakingTTS("fallback", said)

    class FallbackServices:
        narrate = MockAIService()
        intent = None
        tts = fallback_tts
        stt = _SlowSTT(["go"], 0)
        written = None

    monkeypatch.setattr(
        voice_play, "build_services", lambda profile, **languages: FallbackServices)
    text = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8").replace(
        "synthesis_per_million_chars: 22.0", "synthesis_per_million_chars: 100000.0"
    )
    path = tmp_path / "priced.yaml"
    path.write_text(text, encoding="utf-8")
    metering = Metering(str(path), load_profile(path))
    journal = tmp_path / "evening.jsonl"
    asyncio.run(voice_play.voice_loop(
        _write_scenario(tmp_path), MockAIService(), _SlowSTT([], 0), _SpeakingTTS("first", said),
        journal_path=journal, metering=metering,
    ))
    records = read_journal(journal)
    assert records[0].budget_switch is not None and records[0].budget_switch.error == ""
    assert said[0] == "first" and said[-1] == "fallback"
    assert records[-1].profile == "azure_lean"
