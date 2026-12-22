"""Group saves without dialogue history, and the marker for a player's words (decision 34, 39)."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.state import Character, GameState, InventoryItem
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.regi.guards import GuardKind, GuardSpec, ReplyGuard
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package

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


def test_the_marker_replaces_only_what_the_player_said(tmp_path):
    engine, state = _session(tmp_path)
    result = _tala(engine, state, "sa")
    assert "Du sa: sa" in [s.text for s in result.segments]
    assert "Du sa: [spelarens ord]" in [entry.text for entry in state.dialog_history]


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


WEIGHTED = "counters:\n  vikt_strength: {start: 0, min: 0, max: 20}\n"
HALL = "title: Hallen\nactions: [{id: slag, label: Slå, do: [{damage: {amount: 2}}]}]\n"


def _adventure(tmp_path, name: str, *players: str):
    return package(tmp_path, {"start": HALL}, state=WEIGHTED, players=players, game_id=name)


def _first_evening(tmp_path) -> GameState:
    """Ada and Bo have played the first package: Ada is hurt, has a lamp and her own scores."""
    first = Table(_adventure(tmp_path, "forsta", "Ada", "Bo")).state
    ada = first.party["ada"]
    ada.hp, ada.stats_crystallized = 6, True
    ada.stats = {**ada.stats, "strength": 15}
    ada.inventory.append(InventoryItem(id="lampa", name="Lampan"))
    first.party["bo"].stat_accumulator = {"strength": 0.4}
    saves.save_group(first, "gruppen", "forsta")
    return first


def test_the_groups_characters_follow_into_a_new_package(tmp_path, saves_dir):
    assert saves.group_party("gruppen") == {}
    first = _first_evening(tmp_path)
    game = load_game(_adventure(tmp_path, "andra", "Ada", "Bo", "Cia"))
    ai = MockAIService()
    second = GaldrEngine(game.scenario, ai, ai, package=game.package).create_session(
        group=saves.group_party("gruppen"))
    assert second.party["ada"] == first.party["ada"]
    assert second.party["bo"].stat_accumulator == {"strength": 0.4}
    assert (second.party["cia"].name, second.party["cia"].hp) == ("Cia", 10)
    second.party["ada"].hp = 3
    saves.save_group(second, "gruppen", "andra")
    again = saves.load_group("gruppen", "forsta")
    assert list(again.party) == ["ada", "bo"]
    assert (again.party["ada"].hp, [i.id for i in again.party["ada"].inventory]) == (3, ["lampa"])


def test_a_character_who_sits_out_a_package_is_kept_for_the_next(tmp_path, saves_dir):
    _first_evening(tmp_path)
    alone = Table(_adventure(tmp_path, "andra", "Ada"))
    saves.save_group(alone.state, "gruppen", "andra")
    assert list(saves.load_group("gruppen", "andra").party) == ["ada"]
    engine = Table(_adventure(tmp_path / "igen", "forsta", "Ada", "Bo")).engine
    back = saves.load_group("gruppen", "forsta")
    assert list(back.party) == ["ada", "bo"]
    engine.sessions[back.session_id] = back
    event = InputEvent(kind=InputKind.CHOOSE, action_id="slag", seat="Bo")
    asyncio.run(engine.process_turn(back.session_id, event))
    assert back.party["bo"].hp == 8


def test_a_part_that_names_a_character_the_group_lost_is_out_of_date(tmp_path, saves_dir):
    _first_evening(tmp_path)
    path = saves_dir / "groups" / "gruppen.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["party"]["bo"]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(saves.CheckpointError, match="bo"):
        saves.load_group("gruppen", "forsta")


PAY = """\
title: Porten
present: [narrator, torga, ileja]
actions:
  - {id: betala, label: Betala vakten, confirm: true, do: [{damage: {amount: 1}}]}
  - {id: fraga, label: Fråga om vägen, addressees: [torga, ileja], do: [{damage: {amount: 1}}]}
"""


def test_a_loaded_session_waits_for_no_answer_and_remembers_no_words(tmp_path, saves_dir):
    table = Table(package(tmp_path, {"start": PAY}, players=("Ada",)))
    table.choose("fraga", "Torga, vart går vägen")
    saves.save_group(table.state, "gruppen", "skeleton")
    table.choose("betala", "jag betalar")
    table.state = table.engine.resume(saves.load_group("gruppen", "skeleton"))
    repeat = table.say("repetera")
    assert "stämmer det" not in " ".join(s.text for s in repeat.segments)
    table.say("ja")
    assert table.state.party["ada"].hp == 9
    assert table.choose("fraga", "och sedan då").resolution.asked


def test_a_save_from_before_the_party_file_gives_its_character_the_partys_name(tmp_path):
    engine = Table(package(tmp_path, {"start": HALL}, players=("Ada",))).engine
    old = GameState.model_validate(
        {"character": {"name": "Ada", "hp": 7}, "current_node_id": engine.scenario.start_node,
         "game_version": engine.scenario.version})
    state = engine.resume(old)
    event = InputEvent(kind=InputKind.CHOOSE, action_id="slag")
    asyncio.run(engine.process_turn(state.session_id, event))
    assert {actor: pc.hp for actor, pc in state.party.items()} == {"ada": 5}


@pytest.mark.parametrize(("was", "message"), [
    ("", "the save is from an older version of skeleton, and this is version 2.1.0"),
    ("1.9.4", "the save is from version 1.9.4 of skeleton, and this is version 2.1.0"),
    ("2.0.3", ""),
])
def test_a_save_from_another_story_is_refused(tmp_path, saves_dir, was, message):
    """The scene it stands in is still there, so only the version tells that the story is another."""
    path = package(tmp_path, {"start": HALL}, players=("Ada",))
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace("version: 0.1.0", "version: 2.1.0"),
                    encoding="utf-8")
    table = Table(path)
    assert table.state.game_version == "2.1.0"
    table.state.game_version = was
    saves.save_checkpoint(table.state, "skeleton")
    loaded = saves.load_checkpoint("skeleton", table.engine.scenario.nodes)
    if not message:
        assert table.engine.resume(loaded) is loaded
        return
    with pytest.raises(saves.CheckpointError, match=message):
        table.engine.resume(loaded)


def test_a_save_without_one_of_the_games_characters_is_refused(tmp_path):
    engine = Table(package(tmp_path, {"start": HALL}, players=("Ada", "Bo"))).engine
    with pytest.raises(saves.CheckpointError, match="bo"):
        engine.resume(GameState(party={"ada": Character(name="Ada")},
                                game_version=engine.scenario.version))
