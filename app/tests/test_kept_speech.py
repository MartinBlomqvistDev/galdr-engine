"""Written lines kept on disk, voices that are held back, and what a turn's speech then costs."""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.pkg.game import load_game
from galdr.runtime import metering
from galdr.runtime.journal import read_journal
from galdr.runtime.metering import TurnClock, running
from galdr.runtime.profiles import load_profile
from galdr.runtime.speech_cache import KeptSpeech
from galdr.services.azure_service import AzureSpeechTTSService
from galdr.services.elevenlabs_service import ElevenLabsTTSService
from galdr.services.interfaces import SynthesisError, VoiceParams
from galdr.services.mock_service import MockAIService

from tests.test_voice_packages import SHIP, Microphone, saves_dir  # noqa: F401

NARRATOR = VoiceParams(character_name="Narrator")


class Maker:
    """Makes audio in two pieces and remembers which texts it was asked for."""

    reverb = False
    sample_rate = 22050

    def __init__(self, fails_on: str = "") -> None:
        self.made: list[str] = []
        self.fails_on = fails_on

    def recipe(self, text: str, params: VoiceParams) -> str:
        return f"{params.bind} {params.tempo} {text}"

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        raise AssertionError("a streaming synthesizer is read in pieces")

    async def synthesize_stream(self, text: str, params: VoiceParams) -> AsyncIterator[bytes]:
        self.made.append(text)
        yield b"\x01\x00" * 100
        await asyncio.sleep(0)
        if text == self.fails_on:
            raise SynthesisError("the speech service hung up")
        yield b"\x02\x00" * 100


def _heard(tts: Any, text: str, voice: VoiceParams = NARRATOR) -> bytes:
    played: list[bytes] = []

    def play(blocks: Iterable[bytes]) -> None:
        played.extend(blocks)

    asyncio.run(voice_play.narrate_sentences(tts, text, voice, play=play))
    return b"".join(played)


def test_a_line_is_made_once_and_sounds_the_same_the_next_time(tmp_path):
    maker = Maker()
    first = _heard(KeptSpeech(maker, tmp_path), "Dimman ligger tät.")
    again = _heard(KeptSpeech(maker, tmp_path), "Dimman ligger tät.")
    assert first == again == b"\x01\x00" * 100 + b"\x02\x00" * 100
    assert maker.made == ["Dimman ligger tät."]


def test_another_word_or_another_voice_is_another_line(tmp_path):
    maker = Maker()
    kept = KeptSpeech(maker, tmp_path)
    for text, voice in [("Ja.", NARRATOR), ("Nej.", NARRATOR),
                        ("Ja.", NARRATOR.model_copy(update={"tempo": 0.9})),
                        ("Ja.", NARRATOR.model_copy(update={"bind": {"mock": "marta"}}))]:
        _heard(kept, text, voice)
    assert maker.made == ["Ja.", "Nej.", "Ja.", "Ja."]
    assert len(list(tmp_path.iterdir())) == 4


def test_a_line_that_failed_is_heard_as_far_as_it_came_and_made_again(tmp_path, caplog):
    maker = Maker(fails_on="Ja.")
    assert _heard(KeptSpeech(maker, tmp_path), "Ja.") == b"\x01\x00" * 100
    assert "the speech service hung up" in caplog.text
    maker.fails_on = ""
    assert len(_heard(KeptSpeech(maker, tmp_path), "Ja.")) == 400
    assert maker.made == ["Ja.", "Ja."]


def test_a_line_that_was_cut_short_is_not_kept(tmp_path):
    async def run() -> None:
        stream = KeptSpeech(Maker(), tmp_path).synthesize_stream("Ja.", NARRATOR)
        await anext(stream)
        await stream.aclose()

    asyncio.run(run())
    assert not list(tmp_path.iterdir())


def test_a_folder_that_cannot_be_written_does_not_stop_the_evening(tmp_path, caplog):
    (tmp_path / "speech").write_text("a file where the folder should be")
    assert len(_heard(KeptSpeech(Maker(), tmp_path / "speech"), "Ja.")) == 400
    assert "could not keep a line" in caplog.text


def _evening(tmp_path: Path, maker: Maker, name: str, lines: list[str]) -> list[Any]:
    journal = tmp_path / f"{name}.jsonl"
    asyncio.run(voice_play.voice_loop(
        SHIP, MockAIService(), Microphone(lines), maker, journal_path=journal, rng_seed=7,
        written=KeptSpeech(maker, tmp_path / "speech")))
    return read_journal(journal)


@pytest.fixture
def silent(monkeypatch):
    """Playback that takes the audio and makes no sound."""
    monkeypatch.setattr(voice_play, "_player", lambda tts, voice: lambda blocks: [*blocks])


def test_an_evening_played_again_makes_only_what_the_narrator_writes(tmp_path, silent):
    lines = ["Jag bänder upp luckan", "", "Vi går till däcket"]
    maker = Maker()
    first = _evening(tmp_path, maker, "first", lines)
    maker.made.clear()
    again = _evening(tmp_path, maker, "again", lines)
    generated = [segment.text for record in again for segment in record.segments
                 if segment.source == "generated"]
    assert generated and " ".join(maker.made) == " ".join(generated)
    assert sum(r.usage.tts_characters for r in again) == sum(map(len, generated))
    assert sum(r.usage.tts_characters for r in first) > sum(map(len, generated))


def test_a_players_words_are_never_kept(tmp_path, silent):
    maker = Maker()
    lines = ["Vi går till däcket", "Jag skriver i skeppsloggen att vi ligger still"]
    records = [*_evening(tmp_path, maker, "first", lines), *_evening(tmp_path, maker, "again", lines)]
    said = [segment for record in records for segment in record.segments if segment.player_text]
    assert len(said) == 2
    assert maker.made.count(said[0].text) == 2


def test_a_voice_with_a_floor_is_held_back_and_the_waiting_is_noted_apart():
    voice = VoiceParams(character_name="Keeper", min_delay_ms=150)
    clock = TurnClock(answers=True)
    begun = time.perf_counter()
    started: list[float] = []

    async def run() -> None:
        with running(clock):
            for text in ("Ja.", "Vänta."):  # the second is past the floor already
                await voice_play.narrate_sentences(
                    Maker(), text, voice,
                    play=lambda blocks: started.append(time.perf_counter() - begun))

    asyncio.run(run())
    timing = clock.timing()
    assert started[0] >= 0.13  # Windows counts in steps of about 16 ms
    assert started[1] - started[0] < 0.1
    assert timing.playback_ms < 100
    assert 40 < timing.held_ms < 250


@pytest.mark.parametrize(("answers", "waited"), [(True, 0.2), (False, 0.0)])
def test_a_slow_answer_and_a_turn_nobody_asked_for_are_not_held(answers, waited):
    clock = TurnClock(answers=answers)

    async def run() -> float:
        await asyncio.sleep(waited)
        begun = time.perf_counter()
        with running(clock):
            await metering.hold(150)
        return time.perf_counter() - begun

    assert asyncio.run(run()) < 0.05
    assert clock.timing().held_ms is None


def test_a_package_gives_its_voices_their_floor(tmp_path):
    target = tmp_path / "ship"
    shutil.copytree(SHIP, target)
    voices = target / "voices.yaml"
    text = voices.read_text(encoding="utf-8")
    assert text.count("  marta:\n") == 1
    voices.write_text(text.replace("  marta:\n", "  marta:\n    min_delay_ms: 3000\n"),
                      encoding="utf-8")
    opening = load_game(target).package.openings["kajen"]
    assert {line.voice.bind["mock"]: line.voice.min_delay_ms for line in opening} == {
        "narrator": 0, "marta": 3000}


def test_the_synthesizers_say_what_decides_how_a_line_sounds():
    azure = AzureSpeechTTSService("key", "swedencentral", reverb=False, language="sv-SE")
    eleven = ElevenLabsTTSService("key", voice_id="v1", model="m1", output_format="pcm_24000",
                                  reverb=False)
    assert "key" not in azure.recipe("Ja.", NARRATOR).split()
    for tts in (azure, eleven):
        base = tts.recipe("Ja.", NARRATOR)
        bound = NARRATOR.model_copy(update={"bind": {"azure": "sv-SE-X", "elevenlabs": "v2"}})
        assert len({base, tts.recipe("Nej.", NARRATOR), tts.recipe("Ja.", bound)}) == 3
    eleven.model = "m2"
    assert eleven.recipe("Ja.", NARRATOR) != ElevenLabsTTSService(
        "key", voice_id="v1", model="m1", output_format="pcm_24000", reverb=False,
    ).recipe("Ja.", NARRATOR)


def test_every_profile_that_speaks_keeps_its_written_lines():
    folder = Path(__file__).resolve().parents[2] / "config" / "runtime"
    for path in folder.glob("*.yaml"):
        profile = load_profile(path.stem)
        synthesis = profile.speech.synthesis
        paid = synthesis is not None and synthesis.provider != "console"
        assert profile.audio.keep_written_lines is paid, path.stem
