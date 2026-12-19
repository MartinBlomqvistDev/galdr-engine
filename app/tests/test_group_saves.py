"""Group saves without dialogue history, and the marker for a player's words (decision 34, 39)."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.state import Character, GameState
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.regi.guards import GuardKind, GuardSpec, ReplyGuard
from galdr.services.mock_service import MockAIService

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

STATE = """\
schema: galdr/state@2
flags:
  repliken: {type: text, default: '', player_text: true, max_words: 6}
  talare: {type: actor, default: none}
"""

START = """\
schema: galdr/scene@2
id: start
title: Hallen
opening:
  - narrator: "Hallen är tyst."
actions:
  - id: tala
    label: Tala
    do:
      - {keep_line: {text: flag.repliken, speaker: flag.talare}}
      - line: {cast: narrator, text: "Du sa: {{ flag.repliken }}", fallback: Du sa något.}
"""


@pytest.fixture
def saves_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    return tmp_path / "saves"


def _session(tmp_path: Path):
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "state.yaml").write_text(STATE, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(START, encoding="utf-8")
    game = load_game(target)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    return engine, state


def _tala(engine, state, words: str):
    event = InputEvent(kind=InputKind.CHOOSE, action_id="tala", text=words)
    return asyncio.run(engine.process_turn(state.session_id, event))


def test_a_written_line_holds_the_marker_in_the_history_and_repeat_says_the_words(tmp_path):
    engine, state = _session(tmp_path)
    result = _tala(engine, state, "jag heter Ada")
    assert "Du sa: jag heter Ada" in [s.text for s in result.segments]
    before = len(state.dialog_history)
    history = [entry.text for entry in state.dialog_history if entry.speaker != "player"]
    assert "Du sa: [spelarens ord]" in history
    assert not any("jag heter Ada" in text for text in history)
    repeat = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("repetera")))
    assert "Du sa: jag heter Ada" in [s.text for s in repeat.segments]
    assert len(state.dialog_history) == before


def test_a_generated_sentence_that_repeats_the_marker_is_stopped():
    lang = load_lang("sv-SE")
    guard = ReplyGuard(lang, GuardSpec(max_words=40, marker="[spelarens ord]"))
    assert guard.check("Hon upprepar spelarens ord tyst.") == GuardKind.PLAYER_TEXT_MARKER
    assert guard.check("Hon nickar.") is None


def test_the_group_save_has_no_history_and_keeps_the_players_line(tmp_path, saves_dir):
    engine, state = _session(tmp_path)
    _tala(engine, state, "jag heter Ada")
    before = len(state.dialog_history)
    saves.save_group(state, "gruppen", "skeleton")
    assert len(state.dialog_history) == before  # saving mid-scene keeps the history
    text = (saves_dir / "groups" / "gruppen.json").read_text(encoding="utf-8")
    assert "dialog_history" not in text
    loaded = saves.load_group("gruppen", "skeleton")
    assert loaded is not None and loaded.dialog_history == []
    assert loaded.variables["flag.repliken"] == "jag heter Ada"


def test_two_groups_do_not_write_over_each_others_saves(saves_dir):
    first = GameState(party={"ada": Character(name="Ada")})
    second = GameState(party={"bo": Character(name="Bo")})
    saves.save_group(first, "ett", "skeleton")
    saves.save_group(second, "tva", "skeleton")
    assert list(saves.load_group("ett", "skeleton").party) == ["ada"]
    assert list(saves.load_group("tva", "skeleton").party) == ["bo"]


def test_the_party_is_shared_and_each_package_keeps_its_own_part(saves_dir):
    state = GameState(party={"ada": Character(name="Ada")}, current_node_id="hallen")
    saves.save_group(state, "gruppen", "forsta")
    state.party["ada"].hp = 7
    state.current_node_id = "kajen"
    saves.save_group(state, "gruppen", "andra")
    first = saves.load_group("gruppen", "forsta")
    assert (first.current_node_id, first.party["ada"].hp) == ("hallen", 7)
    assert saves.saved_part("gruppen", "andra")["current_node_id"] == "kajen"
    assert saves.load_group("gruppen", "tredje") is None


def test_an_older_part_with_history_loads_without_it(saves_dir):
    old = GameState(party={"ada": Character(name="Ada")})
    old.record_dialog("player", "en gammal replik", node_id="start")
    path = saves_dir / "groups" / "gruppen.json"
    path.parent.mkdir(parents=True)
    data = old.model_dump(mode="json")
    party = data.pop("party")
    path.write_text(json.dumps({"party": party, "packages": {"skeleton": data}}), encoding="utf-8")
    loaded = saves.load_group("gruppen", "skeleton")
    assert loaded is not None and loaded.dialog_history == []
