"""Game packages played by voice: a scripted microphone and a synthesizer that keeps what it says."""

from __future__ import annotations

import asyncio
import io
import shutil
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.core import saves
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.runtime.journal import TurnRecord, read_journal
from galdr.runtime.text_runner import play
from galdr.runtime.voices import speech_languages
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService

ROOT = Path(__file__).resolve().parents[2]
SHIP = ROOT / "packages" / "games" / "fixture_ship"
SWEDISH = load_lang("sv-SE")

# From the quay to Visby, with one roll on the way.
TO_VISBY = ["Jag bänder upp luckan", "", "Vi går till däcket", "Vi går till däcket",
            "Vi kastar loss", "Ja"]


class Microphone:
    """Hears scripted lines, the empty one being silence, and then a quit word."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = list(lines)
        self.waited: list[int] = []

    async def listen_from_mic(self, within_ms: int = 0) -> str:
        self.waited.append(within_ms)
        return self.lines.pop(0) if self.lines else "Avsluta."


class Speaker:
    """Keeps each text with the voice it was spoken in."""

    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []

    async def synthesize(self, text: str, params: VoiceParams) -> bytes:
        self.said.append((params.bind.get("mock", params.character_name), text))
        return b""

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.said]


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


def _ship(tmp_path: Path, *crew: str) -> Path:
    """The ship with more player characters than Hanna."""
    target = tmp_path / "fixture_ship"
    shutil.copytree(SHIP, target)
    with (target / "party.yaml").open("a", encoding="utf-8") as party:
        for name in crew:
            party.write(f"  {name.lower()}: {{name: {name}, role: dackshand, hp_max: 12}}\n")
    return target


def _evening(path: Path, lines: list[str], journal: Path | None = None,
             **options: Any) -> tuple[Speaker, Microphone]:
    """Play the lines by voice, with a set seed."""
    speaker, microphone = Speaker(), Microphone(lines)
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(
        path, ai, microphone, speaker, journal_path=journal, rng_seed=7, **options))
    return speaker, microphone


def _drawn(records: list[TurnRecord]) -> list[Any]:
    """What a journal says happened, whoever told it."""
    return [(r.text, r.action_id, r.to_node, r.draws, r.tier) for r in records]


def test_a_package_is_played_by_voice_from_the_first_line_to_the_last(tmp_path, saves_dir):
    speaker, _ = _evening(SHIP, TO_VISBY, tmp_path / "evening.jsonl")
    assert speaker.said[0] == ("announcer", SWEDISH.text("engine_lines.roll_call_wait"))
    assert {voice for voice, _ in speaker.said} == {"announcer", "narrator", "marta"}
    assert read_journal(tmp_path / "evening.jsonl")[-1].to_node == "pa_drift"
    assert not saves_dir.exists()


def test_the_voice_loop_and_the_text_runner_play_the_same_evening(tmp_path):
    _evening(SHIP, TO_VISBY, tmp_path / "voice.jsonl")
    typed = iter(TO_VISBY)

    async def read_line() -> str | None:
        return next(typed, None)

    asyncio.run(play(SHIP, read_line, io.StringIO(), seed=7, journal_path=tmp_path / "text.jsonl"))
    by_voice, by_text = (read_journal(tmp_path / f"{name}.jsonl") for name in ("voice", "text"))
    assert _drawn(by_voice) == _drawn(by_text)
    assert any(record.draws for record in by_voice)


def test_silence_lets_the_roll_go_after_the_games_own_time(tmp_path):
    _, microphone = _evening(SHIP, ["Jag bänder upp luckan", ""], tmp_path / "evening.jsonl")
    assert microphone.waited == [0, 1200, 0]
    records = read_journal(tmp_path / "evening.jsonl")
    assert [r.signal for r in records if r.draws] == ["window_closed"]


def test_a_wait_in_the_window_stops_the_roll(tmp_path):
    _evening(SHIP, ["Jag bänder upp luckan", "Nej, vänta!"], tmp_path / "evening.jsonl")
    assert not any(r.draws for r in read_journal(tmp_path / "evening.jsonl"))


@pytest.mark.parametrize("crew", [("Bo", "Cia"), ("Bo", "Cia", "Dan")])
def test_a_group_is_asked_who_spoke_and_the_line_is_that_players(tmp_path, crew):
    lines = ["Vi går till däcket", "Det var Bo", "Vi går till däcket", "Hanna",
             "Jag skriver i skeppsloggen att vi ligger still", "öh", "Cia.",
             "Vi kastar loss", "Bo", "Ja", "Bo"]
    speaker, _ = _evening(_ship(tmp_path, *crew), lines, tmp_path / "evening.jsonl")
    names = SWEDISH.words.join(["Hanna", *crew], SWEDISH.words.or_)
    asked = SWEDISH.text("engine_lines.which_speaker", names=names)
    assert speaker.texts.count(asked) == 6  # once more after "öh"
    records = [r for r in read_journal(tmp_path / "evening.jsonl") if r.kind != "signal"]
    assert [r.seat for r in records] == ["bo", "hanna", "cia", "bo", "bo"]
    assert records[-1].to_node == "pa_drift"


def test_a_line_nobody_owns_up_to_is_not_played(tmp_path):
    lines = ["Vi går till däcket", "jag vet inte", ""]
    _evening(_ship(tmp_path, "Bo"), lines, tmp_path / "evening.jsonl")
    assert [r.kind for r in read_journal(tmp_path / "evening.jsonl")] == ["signal"]


def test_a_package_is_asked_what_it_does_only_when_its_turn_policy_says_so(tmp_path):
    listen = SWEDISH.text("engine_lines.listen")
    speaker, _ = _evening(SHIP, ["Vad blåser det för vind i kväll?", "", ""])
    assert listen not in speaker.texts
    path = _ship(tmp_path)
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8")
                    + "\nturn_policy: {unmatched_input: listen}\n", encoding="utf-8")
    speaker, _ = _evening(path, ["Vad blåser det för vind i kväll?", "", ""])
    assert speaker.texts.count(listen) == 1


def test_a_journal_of_several_players_is_refused(tmp_path):
    _evening(_ship(tmp_path, "Bo"), ["Vi går till däcket", "Bo"], tmp_path / "evening.jsonl")
    with pytest.raises(ValueError, match="lines of several players"):
        voice_play.journal_lines(tmp_path / "evening.jsonl")


@pytest.mark.parametrize(("game", "languages"), [
    ("app/scenarios/calloused_prologue.json", ("en-US", "en-GB")),
    ("packages/games/calloused", ("en-US", "en-GB")),
    ("packages/games/fixture_ship", ("sv-SE", "sv-SE")),
])
def test_a_game_is_heard_and_spoken_in_its_language_packages_languages(game, languages):
    assert speech_languages(load_game(ROOT / game)) == languages


def test_the_voice_loop_builds_the_speech_services_in_the_games_languages(monkeypatch):
    built: list[dict[str, str]] = []
    build = voice_play.build_services

    def recorded(profile: Any, **languages: str) -> Any:
        built.append(languages)
        return build(profile, **languages)

    async def fake_loop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(voice_play, "build_services", recorded)
    monkeypatch.setattr(voice_play, "voice_loop", fake_loop)
    voice_play.main(["--game", str(SHIP), "--profile", "mock_voice"])
    assert built == [{"stt_language": "sv-SE", "tts_language": "sv-SE"}]


def test_a_game_with_an_unbound_voice_is_stopped_before_anybody_hears_it(capsys):
    with pytest.raises(SystemExit) as stopped:
        voice_play.main(["--game", str(SHIP), "--profile", "eu"])
    assert stopped.value.code == 2
    assert "voices.marta has no voice at azure" in capsys.readouterr().err
