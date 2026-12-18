"""galdr migrate: format 1 scenarios become packages the engine plays the same way."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from galdr.cli import main
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import format1_counter
from galdr.core.turn import InputEvent
from galdr.pkg.game import load_game
from galdr.pkg.loader import PackageError
from galdr.pkg.migrate_v1 import migrate, write_package
from galdr.services.mock_service import MockAIService

HINT = "The vent was a heat exchanger."

V1: dict[str, Any] = {
    "id": "small_game",
    "title": "Small Game",
    "description": "Two rooms.",
    "author": "Someone",
    "version": "1.2",
    "start_node": "hall",
    "end_nodes": ["vault"],
    "global_system_prompt": "You narrate a small game.",
    "narrator_input": "outcome",
    "listen_line": "Speak.",
    "checkpoint_line": "Saved.",
    "default_voice": {"character_name": "Narrator", "tempo": 0.95},
    "nodes": {
        "hall": {
            "id": "hall",
            "title": "The Hall",
            "description": "Where it starts.",
            "system_prompt": "A cold hall.",
            "context_hint": "Quiet.",
            "opening_text": "You stand in a hall.",
            "max_response_length": 40,
            "forbidden_topics": ["the key"],
            "unmatched_input": "listen",
            "voice": {"character_name": "Narrator", "tempo": 0.95},
            "on_enter": [
                {"type": "set_time", "value": "dawn"},
                {"type": "visit_location", "location": "hall", "location_name": "Great Hall"},
            ],
            "actions": [
                {
                    "id": "force",
                    "label": "Force the door",
                    "description": "The player forces the door.",
                    "conditions": [
                        {"type": "flag", "key": "door", "value": "locked"},
                        {"type": "lo_trust", "min": 1, "max": 4},
                    ],
                    "skill_check": "strength",
                    "dc": 13,
                    "target_node": "corridor",
                    "consequences": [{"type": "set_flag", "key": "door", "value": "open"}],
                    "failure_consequences": [{"type": "modify_hp", "amount": -2}],
                    "stat_weights": {"strength": 2.5, "wisdom": 0.3},
                },
                {
                    "id": "wait",
                    "label": "Wait",
                    "target_node": "hall",
                    "consequences": [
                        {"type": "modify_pressure", "amount": 1},
                        {"type": "modify_lo_trust", "amount": -1},
                        {"type": "add_item", "item_name": "Dust", "item_description": "Grey."},
                    ],
                    "stat_weights": {"wisdom": 0.5},
                },
            ],
        },
        "corridor": {
            "id": "corridor",
            "title": "The Corridor",
            "description": "In between.",
            "voice": {"character_name": "Ruth 73", "emotion": "cold", "style": "character"},
            "auto_next": "vault",
            "auto_delay_seconds": 2.0,
            "on_enter": [{"type": "modify_hp", "amount": 3}],
        },
        "vault": {
            "id": "vault",
            "title": "The Vault",
            "description": "The end.",
            "is_checkpoint": True,
            "narrate_outcome_on_entry": False,
            "voice": {"character_name": "Narrator", "emotion": "whisper"},
            "on_enter": [{"type": "crystallize_stats"}],
        },
    },
}


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "v1.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _issues(tmp_path: Path, data: dict[str, Any], **kwargs: Any) -> list[str]:
    with pytest.raises(PackageError) as excinfo:
        migrate(_write(tmp_path, data), **kwargs)
    return [issue.message for issue in excinfo.value.issues]


def _with_biome(narrator_input: str, **biome: Any) -> dict[str, Any]:
    data = copy.deepcopy(V1)
    data["narrator_input"] = narrator_input
    data["nodes"]["hall"]["biome"] = {"name": "Basin", "description": "Glass.", **biome}
    return data


def test_every_mapped_field_lands_in_the_package(tmp_path):
    files = migrate(_write(tmp_path, V1), evening="night1")
    assert set(files) == {
        "game.yaml", "state.yaml", "cast.yaml", "voices.yaml", "lang/en-GB.yaml",
        "scenes/night1/hall.yaml", "scenes/night1/corridor.yaml", "scenes/night1/vault.yaml",
    }
    package = tmp_path / "pkg"
    write_package(files, package)
    game = load_game(package)
    compiled = game.package.compiled
    assert (compiled.game.id, compiled.game.version, compiled.game.dice) == (
        "small_game", "1.2.0", "stream",
    )
    assert compiled.game.direction.identity == "You narrate a small game."
    assert compiled.lang["en-GB"].override == {"engine_lines.listen": "Speak."}
    assert set(compiled.cast.members) == {"narrator", "ruth_73"}
    hall = compiled.scenes["night1/hall"]
    assert hall.direction == "A cold hall.\nQuiet." and hall.max_words == 40
    assert hall.opening == [{"narrator": "You stand in a hall."}]
    force, wait = hall.actions
    assert (force.label, force.narration, force.examples) == (
        "Force the door", "The player forces the door.", [],
    )
    assert force.available_when == (
        "flag.door == 'locked' and counter.lo_trust >= 1 and counter.lo_trust <= 4"
    )
    assert force.check.ability == "strength" and force.check.dc == 13
    success = [e.model_dump(by_alias=True, exclude_none=True) for e in force.outcomes["success"]]
    assert success == [
        {"set": {"flag.door": "open"}},
        {"add": {"counter.vikt_strength": 25}},
        {"add": {"counter.vikt_wisdom": 3}},
        {"goto": "night1/corridor"},
    ]
    assert [e.goto for e in wait.do] == [None, None, None, None]
    corridor = compiled.scenes["night1/corridor"]
    assert corridor.route.goto == "night1/vault" and corridor.route.pause == 2.0
    vault = compiled.scenes["night1/vault"]
    assert vault.end and vault.outcome_on_scripted_entry == "opening_only"
    assert vault.voices == {"narrator": vault.voices["narrator"]}
    assert compiled.voices.voices[vault.voices["narrator"]].emotion == "whisper"
    assert vault.on_enter[-1].save.line == "Saved."
    flags = compiled.state.flags
    assert flags["door"].values == ["unset", "locked", "open"]
    assert flags["time_of_day"].values == ["morning", "dawn"]
    assert set(compiled.state.counters) == {
        "pressure", "lo_trust", "vikt_strength", "vikt_wisdom", "besok_hall",
    }
    assert compiled.state.counters["besok_hall"].label == "Great Hall"
    assert files["scenes/night1/hall.yaml"].startswith("# Format 1 description")


def test_the_migrated_package_is_the_same_scenario_for_the_engine(tmp_path):
    from galdr.core.nodes import Scenario

    v1 = Scenario.model_validate(V1)
    write_package(migrate(_write(tmp_path, V1)), tmp_path / "pkg")
    game = load_game(tmp_path / "pkg")
    viewed = game.scenario
    for node_id, node in v1.nodes.items():
        other = viewed.nodes[node_id]
        assert [a.id for a in other.actions] == [a.id for a in node.actions]
        assert other.voice == node.voice and other.auto_next == node.auto_next
    assert viewed.checkpoint_line == "Saved." and viewed.listen_line is None
    ai = MockAIService()
    assert GaldrEngine(viewed, ai, ai).listen_line == "Speak."

    async def play(engine: GaldrEngine) -> tuple[list[Any], dict[str, Any]]:
        state = engine.create_session(rng_seed=7)
        turns = [await engine.process_turn(state.session_id, InputEvent.start())]
        for _ in range(3):
            turns.append(await engine.process_turn(state.session_id, InputEvent.choose("wait")))
        trace = [(t.path, t.effects, t.available_actions, t.checkpoint) for t in turns]
        char = state.character
        end = {
            "counters": (
                format1_counter(state, "pressure"), format1_counter(state, "lo_trust"), char.hp
            ),
            "weights": char.stat_accumulator,
            "items": [i.name for i in char.inventory],
            "flags": state.narrative_flags.flags,
            "time": state.world.time_of_day,
            "visits": {k: (v.name, v.visit_count) for k, v in state.world.locations.items()},
        }
        return trace, end

    v1_engine = GaldrEngine(v1, ai, ai)
    package_engine = GaldrEngine(viewed, ai, ai, package=game.package)
    assert asyncio.run(play(package_engine)) == asyncio.run(play(v1_engine))


def test_a_v1_type_outside_the_list_is_rejected_with_its_name(tmp_path):
    data = copy.deepcopy(V1)
    hall = data["nodes"]["hall"]
    hall["actions"][1]["conditions"] = [{"type": "stat", "ability": "wisdom", "min": 12}]
    hall["actions"][1]["consequences"] = [
        {"type": "remove_item", "item_name": "Dust"},
        {"type": "set_weather", "value": "rain"},
    ]
    messages = _issues(tmp_path, data)
    assert len(messages) == 3
    assert "node 'hall', action 'wait': the condition type stat is not migrated" in messages[0]
    assert "the consequence type remove_item is not migrated" in messages[1]
    assert "the consequence type set_weather is not migrated" in messages[2]


def test_lore_hints_reach_the_prompt_of_an_outcome_game(tmp_path):
    data = _with_biome("outcome", lore_hints=[HINT], loot_hints=["Scrap."])
    write_package(migrate(_write(tmp_path, data)), tmp_path / "pkg")
    game = load_game(tmp_path / "pkg")
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    prompt = engine.system_prompt(game.scenario.nodes["hall"], engine.create_session())
    assert HINT in prompt and "Scrap." in prompt and "Basin\nGlass." in prompt


def test_lore_hints_stop_a_legacy_migration_unless_kept_as_comments(tmp_path):
    data = _with_biome("legacy", lore_hints=[HINT], pressure_base=2)
    messages = _issues(tmp_path, data)
    assert len(messages) == 1
    assert "lore_hints and loot_hints never reached the legacy" in messages[0]
    files = migrate(_write(tmp_path, data), keep_hints_as_comments=True)
    hall = files["scenes/evening1/hall.yaml"]
    assert f"# lore_hints, kept as a comment and never read:\n#   {HINT}\n" in hall
    write_package(files, tmp_path / "pkg")
    game = load_game(tmp_path / "pkg")
    node = game.scenario.nodes["hall"]
    assert node.biome.pressure_base == 2 and node.context_hint == "Quiet."
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    prompt = engine.system_prompt(node, engine.create_session())
    assert HINT not in prompt and "Environmental pressure: +2" in prompt


def test_pressure_base_stops_an_outcome_migration(tmp_path):
    messages = _issues(tmp_path, _with_biome("outcome", pressure_base=1))
    expected = (
        "node 'hall': the biome's pressure_base 1 was printed as baked into the state and never "
        "was; remove it, or add the pressure in on_enter with modify_pressure"
    )
    assert messages == [expected]


def test_fields_without_a_place_in_a_package_stop_the_migration(tmp_path):
    data = copy.deepcopy(V1)
    data["wait_line"] = "One moment."
    data["fallback_line"] = ""
    data["nodes"]["hall"]["geo_lat"] = 55.6
    messages = _issues(tmp_path, data)
    assert any(m.startswith("wait_line: is not migrated") for m in messages)
    assert any(m.startswith("fallback_line: is empty, which is silence") for m in messages)
    assert any("geo_lat, geo_lon and geo_radius_meters are not migrated" in m for m in messages)


def test_a_location_with_two_names_stops_the_migration(tmp_path):
    data = copy.deepcopy(V1)
    data["nodes"]["hall"]["actions"][1]["consequences"].append(
        {"type": "visit_location", "location": "hall", "location_name": "Small Hall"}
    )
    messages = _issues(tmp_path, data)
    assert messages == [(
        "node 'hall', on_enter: the location hall is named both 'Small Hall' and "
        "'Great Hall'; a package gives a place one label"
    )]


def test_galdr_migrate_writes_a_package_that_plays(tmp_path, capsys):
    package = tmp_path / "game"
    assert main(["migrate", str(_write(tmp_path, V1)), str(package), "--evening", "night1"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("OK: small_game 1.2.0 sha256:")
    assert "Wrote 8 files" in captured.out
    actions = [a["id"] for a in V1["nodes"]["hall"]["actions"]]
    assert captured.err.splitlines() == [
        f"warning: scene night1/hall, action {action}: no examples; "
        "add a few lines a player might say for it"
        for action in actions
    ]
    assert main(["migrate", str(tmp_path / "v1.json"), str(package)]) == 2
    assert "use --force" in capsys.readouterr().err
    data = copy.deepcopy(V1)
    data["nodes"]["hall"]["actions"][1]["conditions"] = [{"type": "item", "item_name": "Key"}]
    assert main(["migrate", str(_write(tmp_path, data)), str(tmp_path / "other")]) == 1
    err = capsys.readouterr().err
    assert "the condition type item is not migrated" in err and "nothing was written." in err
    assert not (tmp_path / "other").exists()


def test_an_actions_examples_survive_the_migration_and_reach_the_node(tmp_path):
    data = copy.deepcopy(V1)
    data["nodes"]["hall"]["actions"][1]["examples"] = ["I wait", "let us wait"]
    write_package(migrate(_write(tmp_path, data)), tmp_path / "pkg")
    game = load_game(tmp_path / "pkg")
    force, wait = game.package.compiled.scenes["evening1/hall"].actions
    assert (force.examples, wait.examples) == ([], ["I wait", "let us wait"])
    force, wait = game.scenario.nodes["hall"].actions
    assert (force.examples, wait.examples) == ([], ["I wait", "let us wait"])
