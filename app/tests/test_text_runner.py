"""galdr play: a game by keyboard on the mock, with seats, the full request and its own language."""

from __future__ import annotations

import asyncio
import io
import re
from pathlib import Path

import pytest
from galdr.cli import main
from galdr.core import saves
from galdr.pkg.lang import load_lang
from galdr.runtime import text_runner
from galdr.runtime.journal import read_journal

from tests.small_game import package

ROOT = Path(__file__).resolve().parents[2]
CALLOUSED = ROOT / "app" / "scenarios" / "calloused_prologue.json"
CALLOUSED_PACKAGE = ROOT / "packages" / "games" / "calloused"
FIXTURE_SHIP = ROOT / "packages" / "games" / "fixture_ship"


def _reader(lines: list[str]):
    pending = list(lines)

    async def read() -> str | None:
        return pending.pop(0) if pending else None

    return read


def _play(lines: list[str], path: Path = CALLOUSED, seed: int = 8, **kwargs) -> tuple[str, object]:
    out = io.StringIO()
    result = asyncio.run(text_runner.play(path, _reader(lines), out, seed=seed, **kwargs))
    return out.getvalue(), result


def test_parse_line_takes_a_seat_from_a_name_and_colon():
    event = text_runner.parse_line("Ines: I read the ground")
    assert (event.seat, event.text) == ("Ines", "I read the ground")
    assert text_runner.parse_line("read the ground").seat == ""
    assert text_runner.parse_line("a long name: words").seat == ""


def test_the_runner_plays_on_the_mock_and_reports_the_roll():
    text, result = _play(["read_the_ground", "quit"])
    assert text.startswith("CALLOUSED")
    assert "(seed 8)" in text
    assert "It's been three days since the Eternal Breath stopped." in text
    assert "[action: Crouch. Press your hand to the obsidian.; wisdom check:" in text
    assert "to the_fall > facility_scan > the_dark" in text
    assert result.node_id == "the_dark"


def test_the_runner_plays_calloused_from_its_package():
    text, result = _play(["read_the_ground", "stamp_on_the_glass", "quit"], CALLOUSED_PACKAGE)
    assert text.startswith("CALLOUSED")
    assert "[action: Put a hand on the glass and feel it; wisdom check:" in text
    assert "to the_fall > the_dark" in text and result.node_id == "the_dark"


def test_show_direction_prints_the_full_request():
    text, _ = _play(["survey_the_crater"], show_direction=True)
    assert "--- request" in text
    assert "[system]\nAlways answer in English." in text
    assert "[user]\nTraveler: survey_the_crater" in text


def test_seats_and_the_journal(tmp_path):
    journal = tmp_path / "text.jsonl"
    _play(["Ines: survey_the_crater", "Kestrel: call_to_lo"], journal_path=journal)
    records = read_journal(journal)
    assert [(r.seat, r.text) for r in records[1:]] == [
        ("Ines", "survey_the_crater"), ("Kestrel", "call_to_lo"),
    ]


KAJEN = """\
title: Kajen
actions:
  - {id: lyft, label: Lyft, examples: [jag lyfter], outcomes: {success: [{goto: slut}],
     failure: [{goto: slut}]}, check: {use: skill_check, ability: strength, dc: 10}}
"""


def test_a_line_without_a_name_in_a_party_of_several_asks_who_speaks(tmp_path):
    game = package(tmp_path, {"start": KAJEN, "slut": "title: Slut\nend: true\n"},
                   players=("Ada", "Bo"))
    journal = tmp_path / "text.jsonl"
    text, result = _play(["jag lyfter", "Cia: jag lyfter", "Bo: jag lyfter"], game,
                         journal_path=journal)
    asked = "[vem säger det? Börja raden med namn och kolon: Ada eller Bo]\n"
    assert text.count(asked) == 2
    assert [(r.seat, r.text) for r in read_journal(journal)] == [("", ""), ("Bo", "jag lyfter")]
    assert result.ended


def test_a_question_about_the_menu_needs_no_name(tmp_path):
    game = package(tmp_path, {"start": KAJEN, "slut": "title: Slut\nend: true\n"},
                   players=("Ada", "Bo"))
    text, _ = _play(["vad kan vi göra", "avsluta"], game)
    assert "Ni kan: Lyft." in text and "vem säger det" not in text


@pytest.mark.parametrize("line", ["avsluta", "Ada: avsluta", "Bo: Vi avslutar."])
def test_the_evening_ends_whoever_says_the_quit_word(tmp_path, line):
    game = package(tmp_path, {"start": KAJEN, "slut": "title: Slut\nend: true\n"},
                   players=("Ada", "Bo"))
    text, result = _play([line, "Bo: jag lyfter"], game)
    assert "vem säger det" not in text and not result.ended


def test_a_quit_word_after_a_name_answers_the_question_about_a_saved_evening(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    game = package(tmp_path, {"start": KAJEN, "slut": "title: Slut\nend: true\n"},
                   players=("Ada", "Bo"))
    _play(["Ada: hej", "avsluta"], game, group="table")
    text, result = _play(["Bo: avsluta"], game, group="table")
    assert text.count(load_lang("sv-SE").text("engine_lines.resume_question")) == 1
    assert result is None


def test_a_swedish_player_can_tell_a_character_to_stop(tmp_path):
    """The word alone is a line to somebody in the story, not the end of the evening."""
    scene = """\
title: Kajen
actions:
  - {id: hejda, label: Säg åt Bosse att låta bli, examples: [sluta], do: [{goto: slut}]}
"""
    game = package(tmp_path, {"start": scene, "slut": "title: Slut\nend: true\n"},
                   players=("Ada",))
    _, result = _play(["Sluta!"], game)
    assert result.ended


@pytest.mark.parametrize("line", ["Vad ska vi göra?", "Vad gör vi nu?", "Vad har vi för val?"])
def test_a_swedish_group_can_ask_what_to_do_in_more_than_one_way(tmp_path, line):
    game = package(tmp_path, {"start": KAJEN, "slut": "title: Slut\nend: true\n"},
                   players=("Ada",))
    text, _ = _play([line, "avsluta"], game)
    assert "Ni kan: Lyft." in text


def _priced_mock(tmp_path: Path, fallback: str) -> Path:
    """The mock with a budget and a priced synthesizer: the first turn passes
    the threshold and the runner switches to ``fallback``."""
    from galdr.runtime.profiles import PROFILE_ROOT

    mock = (PROFILE_ROOT / "mock.yaml").read_text(encoding="utf-8")
    azure = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8")
    priced = mock.replace("  synthesis: null\n", "  synthesis: {provider: azure_speech, region: swedencentral}\n")
    priced = priced.replace("  speech: {}\n", "  speech:\n    azure_speech: {synthesis_per_million_chars: 100000.0}\n")
    priced += azure.split("budget:\n", 1)[1].join(["budget:\n", ""]).replace(
        "fallback: azure_lean", f"fallback: {fallback}"
    )
    path = tmp_path / "priced.yaml"
    path.write_text(priced, encoding="utf-8")
    return path


def test_each_journalled_turn_names_its_profile_and_a_budget_switch_is_written(
    tmp_path, monkeypatch
):
    from galdr.runtime.profiles import load_profile

    journal = tmp_path / "text.jsonl"
    _play(["survey_the_crater"], journal_path=journal)
    assert {r.profile for r in read_journal(journal)} == {"mock"}

    path = _priced_mock(tmp_path, "mock")
    # The services stay the mock's: no key, no network.
    build = text_runner.build_services
    monkeypatch.setattr(text_runner, "build_services", lambda profile: build(load_profile("mock")))
    switched = tmp_path / "switched.jsonl"
    text, _ = _play(["survey_the_crater"], journal_path=switched, profile=path)
    records = read_journal(switched)
    assert records[0].budget_switch is not None and records[0].budget_switch.to_profile == "mock"
    assert records[0].profile == str(path) and records[1].profile == "mock"
    assert "[budget: switched to the profile mock]" in text


def test_a_mock_reply_is_what_the_narrator_says():
    text, _ = _play(["survey_the_crater"], mock_replies=["The crater is glass.", "Unused."])
    label = "Look around — read what the crater tells you"
    assert f"\nNarrator: The crater is glass. \n[action: {label}]" in text
    assert "Mock AI response" not in text and "Unused." not in text


def test_fixture_ship_is_played_in_text_without_an_english_line_from_the_engine():
    """Every line the runner and the engine write in a Swedish game is Swedish.

    The narrator's words are the model's: written Swedish replies, and once
    they run out, or with none, the mock's reply from the language package.
    """
    english = set(load_lang("en-GB").pack.guards.language_check.marker_words)
    english |= {"action", "check", "options", "seed", "end", "blocked", "error", "mock"}
    replies = ["Dimman tätnar kring skutan."] * 10
    seen: set[str] = set()
    for seed in range(1, 40):
        lines = ["vad händer här egentligen?", "oppna_luckan", "oppna_luckan", "oppna_luckan"]
        given = replies if seed % 2 else None
        text, result = _play(lines, FIXTURE_SHIP, seed=seed, mock_replies=given)
        for line in text.splitlines():
            words = set(re.findall(r"[^\W\d_]+", line.lower()))
            assert not words & english, (seed, line)
        assert text.startswith(
            f"Skutan Kråkan (frö {seed})\n"
            "[Läser jag upp något ni inte sa, säg vänta innan tärningen slås.]\n"
            "Berättaren: Dimman ligger så tät att lanternorna "
            "bara syns som gula fläckar. Märta räknar lårar vid relingen.\n"
            "Märta Lind: Ni kommer sent. Hjälp mig med luckan innan tidvattnet vänder.\n"
        )
        assert "  val: Bänd upp lastluckan" in text
        assert "[ingen handling]" in text
        if given is None:
            assert "Berättaren: (berättarens svar) \n" in text
            seen.add("(berättarens svar)")
        seen |= {tier for tier in ("misslyckande", "framgång", "lysande") if tier in text}
        if result.ended:
            assert "till lastrummet]" in text and text.endswith("[slut]\n")
            seen.add("slut")
    assert {"misslyckande", "slut", "(berättarens svar)"} <= seen


def test_a_fight_in_text_says_what_the_rules_decided():
    attack = "Jag slår tullaren Holm med båtshaken"
    lines = ["Vi går till däcket", "Vi ställer oss vid relingen mot tullarna", *[attack] * 4]
    turns = [line for seed in range(1, 8)
             for line in _play(lines, FIXTURE_SHIP, seed=seed)[0].splitlines() if "Holm med" in line]
    assert any("; Hanna anfaller tullaren Holm med båtshaken och missar" in line for line in turns)
    assert any("; Hanna träffar tullaren Holm med båtshaken; "
               "Tullaren Holm är nu besegrad och ger upp" in line for line in turns)
    # What the opponents do before the player's next turn is in the same line.
    assert any("; Tullaren Ek anfaller " in line for line in turns)


def test_galdr_play_needs_a_game_and_the_mock_for_mock_replies(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["play"])
    assert "path" in capsys.readouterr().err
    assert main(["play", str(tmp_path / "nothing")]) == 2
    assert "no game at" in capsys.readouterr().err
    assert main(["play", str(CALLOUSED), "--profile", "azure", "--mock-reply", "Hej."]) == 2
    assert "--mock-reply needs a profile with the mock narrator" in capsys.readouterr().err
    assert main(["play", str(CALLOUSED), "--profile", "azrue"]) == 1
    assert "no runtime profile 'azrue'" in capsys.readouterr().err


def test_an_unknown_key_in_app_env_stops_galdr_play_without_a_traceback(
    tmp_path, monkeypatch, capsys
):
    from galdr import config

    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_KEY=x\n", encoding="utf-8")
    load = config.load_settings
    monkeypatch.setattr(config, "load_settings", lambda: load(env))
    game = Path(__file__).resolve().parents[2] / "packages" / "games" / "fixture_ship"
    assert main(["play", str(game), "--seed", "1", "--profile", "azure"]) == 2
    assert "unknown key AZURE_OPENAI_KEY. Did you mean AZURE_OPENAI_API_KEY?" in (
        capsys.readouterr().err
    )


def test_the_budget_switch_gives_the_engine_every_turn_option_of_the_fallback(
    tmp_path, monkeypatch
):
    from galdr.runtime.profiles import PROFILE_ROOT, load_profile

    values = (PROFILE_ROOT / "mock.yaml").read_text(encoding="utf-8")
    for old, new in [("token_floor: 80", "token_floor: 90"),
                     ("tokenizer_percent: 100", "tokenizer_percent: 170"),
                     ("wait_line_after_seconds: 4.0", "wait_line_after_seconds: 2.5")]:
        assert old in values
        values = values.replace(old, new)
    fallback = tmp_path / "fallback.yaml"
    fallback.write_text(values, encoding="utf-8")
    path = _priced_mock(tmp_path, fallback.as_posix())
    build = text_runner.build_services
    monkeypatch.setattr(text_runner, "build_services", lambda profile: build(load_profile("mock")))
    engines: list[object] = []

    class Recorded(text_runner.GaldrEngine):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            engines.append(self)

    monkeypatch.setattr(text_runner, "GaldrEngine", Recorded)
    text, _ = _play(["survey_the_crater"], profile=path)
    assert "[budget: switched to the profile" in text
    engine = engines[0]
    assert (engine.token_floor, engine.tokenizer_percent, engine.wait_after_seconds) == (90, 170, 2.5)
