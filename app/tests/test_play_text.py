"""The text runner: play by keyboard on the mock, with seats and the full request."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest

import play_text
from galdr.runtime.journal import read_journal

CALLOUSED = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"


def _reader(lines: list[str]):
    pending = list(lines)

    async def read() -> str | None:
        return pending.pop(0) if pending else None

    return read


def _play(lines: list[str], **kwargs) -> tuple[str, object]:
    out = io.StringIO()
    result = asyncio.run(play_text.play(CALLOUSED, _reader(lines), out, seed=8, **kwargs))
    return out.getvalue(), result


def test_parse_line_takes_a_seat_from_a_name_and_colon():
    event = play_text.parse_line("Ines: I read the ground")
    assert (event.seat, event.text) == ("Ines", "I read the ground")
    assert play_text.parse_line("read the ground").seat == ""
    assert play_text.parse_line("a long name: words").seat == ""


def test_the_runner_plays_on_the_mock_and_reports_the_roll():
    text, result = _play(["read_the_ground", "quit"])
    assert text.startswith("CALLOUSED")
    assert "(seed 8)" in text
    assert "It's been three days since the Eternal Breath stopped." in text
    assert "action read_the_ground (offline); wisdom check:" in text
    assert "to the_fall > facility_scan > the_dark" in text
    assert result.node_id == "the_dark"


def test_show_direction_prints_the_full_request():
    text, _ = _play(["survey_the_crater"], show_direction=True)
    assert "--- request" in text
    assert "[system]\nLANGUAGE: English only." in text
    assert "[user]\nsurvey_the_crater" in text


def test_seats_and_the_journal(tmp_path):
    journal = tmp_path / "text.jsonl"
    _play(["Ines: survey_the_crater", "Kestrel: call_to_lo"], journal_path=journal)
    records = read_journal(journal)
    assert [(r.seat, r.text) for r in records[1:]] == [("Ines", "survey_the_crater"), ("Kestrel", "call_to_lo")]


def test_the_scenario_argument_is_required(capsys):
    with pytest.raises(SystemExit):
        play_text.main([])
    assert "--scenario" in capsys.readouterr().err


def test_a_mock_reply_is_what_the_narrator_says():
    text, _ = _play(["survey_the_crater"], mock_replies=["The crater is glass.", "Unused."])
    assert "\nNarrator: The crater is glass. \n[action survey_the_crater (offline)]" in text
    assert "Mock AI response" not in text and "Unused." not in text


def test_mock_reply_needs_the_mock(capsys):
    with pytest.raises(SystemExit):
        play_text.main(["--scenario", str(CALLOUSED), "--llm", "azure", "--mock-reply", "Hej."])
    assert "--mock-reply needs --llm mock" in capsys.readouterr().err
