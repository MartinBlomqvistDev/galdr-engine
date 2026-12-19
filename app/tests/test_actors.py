"""Actors: the party from party.yaml, target selectors and crystallization per character."""

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.state import PARTY_OF_ONE, Character, GameState
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import load_game
from galdr.pkg.loader import PackageError
from galdr.rules import context
from galdr.rules.actors import DEFAULT_HP, ActorError, target_actor
from galdr.rules.rng import ForcedRng
from galdr.services.mock_service import MockAIService

SKELETON = Path(__file__).parent / "fixtures" / "packages" / "skeleton"

PARTY = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada, abilities: {wisdom: 18}, hp_max: 12}
  bo: {name: Bo, abilities: {wisdom: 3}}
"""

STATE = """\
schema: galdr/state@2
counters:
  vikt_wisdom: {start: 0, min: 0, max: 100}
"""

START = """\
schema: galdr/scene@2
id: start
title: Hallen
actions:
  - id: lyssna
    label: Lyssna
    check: {use: skill_check, ability: wisdom, dc: 12}
    outcomes:
      success: []
      failure: []
  - id: slag
    label: Slag
    do: [{damage: {amount: 3}}, {heal: {amount: 2, target: ada}}]
  - id: vaxa
    label: Växa
    do: [{add: {counter.vikt_wisdom: 50}}, {crystallize: {}}]
"""


def _package(tmp_path: Path, start: str = START) -> Path:
    target = tmp_path / "pkg"
    shutil.copytree(SKELETON, target)
    (target / "party.yaml").write_text(PARTY, encoding="utf-8")
    (target / "state.yaml").write_text(STATE, encoding="utf-8")
    (target / "scenes" / "kvall1" / "start.yaml").write_text(start, encoding="utf-8")
    return target


def _session(tmp_path: Path) -> tuple[GaldrEngine, GameState]:
    game = load_game(_package(tmp_path))
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    return engine, engine.create_session(rng_seed=1)


def _take(engine: GaldrEngine, state: GameState, action: str, seat: str):
    event = InputEvent(kind=InputKind.CHOOSE, action_id=action, seat=seat)
    return asyncio.run(engine.process_turn(state.session_id, event))


def test_the_party_starts_from_party_yaml_with_the_rulesets_defaults(tmp_path):
    _, state = _session(tmp_path)
    assert list(state.party) == ["ada", "bo"]
    ada, bo = state.party["ada"], state.party["bo"]
    assert (ada.name, ada.stats["wisdom"], ada.stats["strength"]) == ("Ada", 18, 10)
    assert (ada.hp, ada.max_hp) == (12, 12)
    assert (bo.stats["wisdom"], bo.hp, bo.max_hp) == (3, DEFAULT_HP, DEFAULT_HP)


def test_the_speakers_abilities_roll(tmp_path, monkeypatch):
    # A 10 on the die: Ada's wisdom 18 gives 14, Bo's wisdom 3 gives 6, against DC 12.
    monkeypatch.setattr(context, "session_rng", lambda state, mode: ForcedRng([10]))
    engine, state = _session(tmp_path)
    ada = _take(engine, state, "lyssna", seat="ada").resolution.dice
    bo = _take(engine, state, "lyssna", seat="bo").resolution.dice
    assert (ada.success, bo.success) == (True, False)


def test_the_damage_lands_on_the_speaker_and_a_target_names_its_character(tmp_path):
    engine, state = _session(tmp_path)
    _take(engine, state, "slag", seat="bo")
    assert (state.party["bo"].hp, state.party["ada"].hp) == (DEFAULT_HP - 3, 12)
    _take(engine, state, "slag", seat="ada")
    assert state.party["ada"].hp == 11  # 12 - 3, then healed by 2 to at most 12


def test_each_character_crystallizes_from_its_own_weights(tmp_path):
    engine, state = _session(tmp_path)
    _take(engine, state, "vaxa", seat="ada")
    ada, bo = state.party["ada"], state.party["bo"]
    assert ada.stats_crystallized and ada.stats["wisdom"] == 15
    assert not bo.stats_crystallized and bo.stat_accumulator == {}


def test_a_target_that_names_no_character_stops_the_load(tmp_path):
    start = START.replace("target: ada", "target: cecilia")
    with pytest.raises(PackageError) as excinfo:
        load_game(_package(tmp_path, start))
    assert [i.message for i in excinfo.value.issues] == [
        "action 'slag': heal targets 'cecilia', which is neither speaker nor a player character",
    ]


def test_a_party_of_several_needs_a_speaker():
    state = GameState(party={"ada": Character(name="Ada"), "bo": Character(name="Bo")})
    assert target_actor(state, None, "bo") == "bo"
    assert target_actor(state, "ada", None) == "ada"
    with pytest.raises(ActorError):
        target_actor(state, "speaker", None)
    with pytest.raises(KeyError):
        state.pc()


def test_an_older_save_with_one_character_loads_as_a_party_of_one():
    old = GameState().model_dump(mode="json")
    old["character"] = old.pop("party")[PARTY_OF_ONE]
    old["character"]["name"] = "Sigurd"
    state = GameState.model_validate(old)
    assert list(state.party) == [PARTY_OF_ONE]
    assert state.pc().name == "Sigurd"
    assert "character" not in state.model_dump()


def test_party_yaml_is_checked_against_the_ruleset(tmp_path):
    target = _package(tmp_path)
    party = PARTY.replace("creation: standard_array", "creation: point_buy")
    party = party.replace("wisdom: 18", "wisdom: 25").replace("wisdom: 3", "wits: 3")
    (target / "party.yaml").write_text(party, encoding="utf-8")
    with pytest.raises(PackageError) as excinfo:
        load_game(target)
    assert sorted(i.message for i in excinfo.value.issues) == [
        "the ability 'wits' does not exist.",
        "the creation method 'point_buy' does not exist.",
        "the score 25 is outside 1 to 20.",
    ]
