"""Seats: a player character per seat and who a line talks to (decision 32)."""

import asyncio
import io
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent
from galdr.pkg.game import load_game
from galdr.runtime import text_runner
from galdr.services.mock_service import MockAIService
from galdr.story.seats import Seats

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_SHIP = ROOT / "packages" / "games" / "fixture_ship"
SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

NAMES = ["Hanna", "Ivar", "Jon", "Kim"]

CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
torga: {name: Torga, voice: narrator}
ileja: {name: Ileja, spoken_aliases: [Ilja], voice: narrator}
"""

STATE = """\
schema: galdr/state@2
flags:
  till_torga: {type: bool, default: false}
  till_ileja: {type: bool, default: false}
"""

START = """\
schema: galdr/scene@2
id: start
title: Kajen
present: [narrator, torga, ileja]
opening:
  - ileja: "Ni kom till slut."
actions:
  - id: tala
    label: Tala
    match: any
    do:
      - {set: {flag.till_torga: false, flag.till_ileja: false}}
      - if: "addressee == 'torga'"
        then: [{set: {flag.till_torga: true}}]
      - if: "addressee == 'ileja'"
        then: [{set: {flag.till_ileja: true}}]
"""


def test_the_addressee_is_a_name_in_the_line_then_the_seats_last_then_the_tables():
    seats = Seats()
    present = {"torga": ["Torga"], "ileja": ["Ileja", "Ilja"]}
    assert seats.addressee("ada", "hej", present) is None
    seats.spoke_to_the_table("ileja")
    assert seats.addressee("ada", "hej", present) == "ileja"
    assert seats.addressee("ada", "Hör du, Torga?", present) == "torga"
    seats.talked_to("ada", "torga")
    assert seats.addressee("ada", "och sen?", present) == "torga"
    assert seats.addressee("bo", "och sen?", present) == "ileja"
    assert seats.addressee("ada", "ilja, kom", present) == "ileja"
    assert seats.addressee("ada", "hej", {"ileja": ["Ileja"]}) == "ileja"


def _party(target: Path, count: int) -> None:
    pcs = "\n".join(f"  {name.lower()}: {{name: {name}}}" for name in NAMES[:count])
    (target / "party.yaml").write_text(
        f"schema: galdr/party@2\ncreation: standard_array\npcs:\n{pcs}\n", encoding="utf-8",
    )


def _talking_package(tmp_path: Path) -> Path:
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    _party(target, 2)
    (target / "cast.yaml").write_text(CAST, encoding="utf-8")
    (target / "state.yaml").write_text(STATE, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(START, encoding="utf-8")
    return target


def test_a_line_without_a_name_goes_to_whom_the_seat_last_talked_to(tmp_path):
    game = load_game(_talking_package(tmp_path))
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    flags = state.narrative_flags.flags

    def say(seat: str, text: str) -> tuple[bool, bool]:
        event = InputEvent.say(text).model_copy(update={"seat": seat})
        asyncio.run(engine.process_turn(state.session_id, event))
        return flags["till_torga"], flags["till_ileja"]

    assert say("Hanna", "vad vill du?") == (False, True)  # Ileja spoke to the table
    assert say("Hanna", "Torga, vad säger du?") == (True, False)
    assert say("Hanna", "och sen?") == (True, False)  # Hanna last talked to Torga
    assert say("Ivar", "och sen?") == (False, True)  # Ivar has talked to no one


@pytest.mark.parametrize("count", [3, 4])
def test_fixture_ship_is_played_from_start_to_end_with_several_seats(tmp_path, count):
    target = tmp_path / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, target, ignore=shutil.ignore_patterns("build"))
    _party(target, count)
    lines = [f"{NAMES[i % count]}: oppna_luckan" for i in range(40)]
    pending = list(lines)

    async def read() -> str | None:
        return pending.pop(0) if pending else None

    out = io.StringIO()
    result = asyncio.run(text_runner.play(target, read, out, seed=3))
    assert result.ended and not result.error
    assert len(lines) - len(pending) > 1
