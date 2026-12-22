"""Attacks, damage, death saves, conditions and devices, played through the engine.

The rules themselves have their own cases in ``srd521/tests/rules.yaml``; here
they are played from what a player says to what the narrator is told.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.expressions import MODE
from galdr.pkg.game import load_game
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.prove.playtest import run_tests
from galdr.prove.rule_cases import check_rule_case
from galdr.prove.table import open_table
from galdr.regi.guards import GuardKind
from galdr.rules.conditions import effective
from galdr.rules.context import Frame
from galdr.rules.effects import EffectError
from galdr.rules.rulesets import load_ruleset, rule_cases
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService
from galdr.story import runner

from tests.small_game import Table
from tests.test_encounters import _force, _game

PARTY = """\
schema: galdr/party@2
creation: standard_array
roles:
  faktare: {proficiencies: {weapons: [martial], skills: [athletics]}}
pcs:
  ada: {name: Ada, role: faktare, abilities: {dexterity: 14}, hp_max: 10, items: [varja, bage, flaska]}
  bo: {name: Bo, hp_max: 10}
"""
ITEMS = """\
schema: galdr/items@2
varja: {name: värjan, kind: weapon, category: martial, ability: dexterity, damage: 1d8, damage_type: piercing}
bage: {name: bågen, kind: weapon, category: simple, ability: dexterity, ranged: true, damage: 1d6, damage_type: piercing}
flaska:
  name: flaskan
  kind: device
  charges: {max: 2}
  actions:
    - id: drick
      label: "Ge {{ slot.vem }} en klunk"
      examples: ["jag ger {{ slot.vem }} en klunk ur flaskan"]
      narration: "Rollpersonen ger {{ slot.vem }} en klunk ur flaskan."
      slots: {vem: {from: party}}
      cost: {action: 1, charges: 1}
      do:
        - roll: {name: klunk, dice: 1d4, plus: 1}
        - call: {rule: restore_hp, with: {target: vem, amount: klunk.total}}
    - id: kasta
      label: "Kasta flaskan på {{ slot.vem }}"
      examples: ["jag kastar flaskan på {{ slot.vem }}"]
      narration: "Rollpersonen kastar flaskan på {{ slot.vem }}."
      slots: {vem: {from: combatants, where: vem != current}}
      cost: {action: 1}
      do:
        - call: {rule: apply_damage, with: {target: vem, amount: 12, type: "'fire'", crit: false, nonlethal: false}}
"""
BLOCKS = """\
schema: galdr/statblocks@2
vakt: {name: vakten, hp: {fixed: 7}, ac: 13, initiative: {fixed: 5}}
"""
CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
"""
STRID = """\
schema: galdr/encounter@2
id: strid
mode: combat
combatants:
  - {ref: vakt}
max_rounds: 4
exits:
  victory: {goto: kvall1/efter, do: [{set: {flag.slut: true}}]}
  defeat: {goto: kvall1/start}
  timeout: {goto: kvall1/start}
"""
STATE = "flags: {slut: {type: bool, default: false}}\n"
START = """\
title: Gården
exits: {dit: efter}
actions:
  - id: anfall
    label: Gå till anfall
    do: [{start: {encounter: strid}}]
  - id: lyft
    label: Lyfta stenen
    check: {use: ability_check, ability: strength, skill: athletics, dc: 12}
    outcomes: {pass: [], fail: []}
  - id: vila
    label: Vila
    do: [{heal: {amount: 5, target: bo}}]
  - id: slag
    label: Slå till Bo
    do: [{damage: {amount: 10, target: bo}}]
"""
EFTER = """\
title: Efteråt
location: dit
actions:
  - id: igen
    label: En gång till
    do: [{start: {encounter: strid}}]
"""
# Ada rolls 18 + 2 and Bo 10: both act before the guard at 5.
FACES = [18, 10]


def _path(tmp_path: Path, *, options: str = "", items: str = ITEMS, **files: str) -> Path:
    given = {"party": PARTY, "blocks": BLOCKS, "cast": CAST, "encounter": STRID, "state": STATE,
             "start": START, "efter": EFTER, **files}
    path = _game(tmp_path, **given)
    (path / "content" / "items.yaml").write_text(items, encoding="utf-8")
    if options:
        yaml = (path / "game.yaml").read_text(encoding="utf-8")
        (path / "game.yaml").write_text(yaml.replace(
            "use: srd521@1.0.0", f"use: srd521@1.0.0\n  options: {{{options}}}"), encoding="utf-8")
    return path


def _fight(tmp_path: Path, faces: list[int], **files: str) -> Table:
    """A session where the encounter has begun, with the faces of its turns to come."""
    table = Table(_path(tmp_path, **files))
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall", seat="Ada")
    return table


def _ids(result: TurnResult) -> list[str]:
    return [action["id"] for action in result.available_actions]


def _menu(table: Table) -> list[str]:
    """What the player who is waited for can choose."""
    state = table.state
    node = table.engine.scenario.get_node(state.current_node_id)
    return [action.id for action in table.engine.available_actions(state, node, state.mode.seat)]


def _has(table: Table, ident: str) -> set[str]:
    return {one.id for one in effective(load_ruleset("srd521@1.0.0"), table.state, ident)}


def _field(table: Table, ident: str, name: str) -> object:
    ctx = table.engine.rules.context(table.state, table.state.current_node_id, speaker="ada")
    return ctx.field("actor", ident, name)


def _told(table: Table) -> str:
    """What the narrator was last told, without the system message."""
    return "\n".join(message["content"] for message in table.ai.requests[-1]
                     if message["role"] != "system")


def test_the_menu_offers_an_attack_for_each_weapon_and_opponent(tmp_path):
    table = Table(_path(tmp_path, encounter=STRID.replace(
        "  - {ref: vakt}\n", "  - {ref: vakt}\n  - {ref: vakt, id: vakt_2, name: hans bror}\n")))
    _force(table.engine, list(FACES))
    result = table.choose("anfall", seat="Ada")
    assert _ids(result) == [
        "attack/varja/vakt", "attack/varja/vakt_2", "attack/bage/vakt", "attack/bage/vakt_2",
        "subdue/varja/vakt", "subdue/varja/vakt_2",
        "flaska/drick/ada", "flaska/drick/bo",
        "flaska/kasta/bo", "flaska/kasta/vakt", "flaska/kasta/vakt_2", "dodge", "pass_turn"]
    labels = {action["id"]: action["label"] for action in result.available_actions}
    assert labels["attack/varja/vakt_2"] == "Slå hans bror med värjan"
    assert labels["flaska/drick/bo"] == "Ge Bo en klunk"
    # Bo carries nothing, and has only his hands to defend himself with.
    table.choose("pass_turn", seat="Ada")
    assert table.state.mode.seat == "bo" and _menu(table) == ["dodge", "pass_turn"]


def test_a_hit_takes_hit_points_and_a_miss_takes_none(tmp_path):
    table = _fight(tmp_path, [9, 4, 8])
    # 9 + 2 for Dexterity and 2 for the proficiency is 13, the guard's armour class.
    hit = table.choose("attack/varja/vakt", seat="Ada")
    assert _field(table, "vakt", "hp") == 7 - (4 + 2)
    assert [(roll.name, roll.faces) for roll in hit.rolls] == [("hit", [9]), ("harm", [4])]
    assert hit.effects == ["Ada träffade vakten med värjan", "vakten förlorade 6 HP (nu: 1)"]
    # The action is spent, so the turn is over.
    assert table.state.mode.seat == "bo"
    table.choose("pass_turn", seat="Bo")
    miss = table.choose("attack/varja/vakt", seat="Ada")
    assert _field(table, "vakt", "hp") == 1
    assert miss.effects == ["Ada missade vakten med värjan"]


def test_the_narrator_is_told_what_happened_without_a_number(tmp_path):
    table = _fight(tmp_path, [9, 4])
    table.choose("attack/varja/vakt", text="jag hugger", seat="Ada")
    told = _told(table)
    assert "Rollpersonen anfaller vakten med värjan." in told
    assert "Ada träffar vakten med värjan.\nVakten är nu svårt skadad." in told
    assert "ingen tärning" not in told.lower()
    assert not any(char.isdigit() for char in told)


def test_a_critical_hit_doubles_the_dice_and_not_the_modifier(tmp_path):
    blocks = BLOCKS.replace("fixed: 7", "fixed: 30").replace("ac: 13", "ac: 40")
    table = _fight(tmp_path, [20, 3, 4], blocks=blocks)
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert _field(table, "vakt", "hp") == 30 - (3 + 4 + 2)
    assert result.effects[0] == "Ada fick in en fullträff på vakten med värjan"


@pytest.mark.parametrize(("options", "word"), [
    ("", "död"),
    ("npc_death_at_zero: yields", "besegrad och ger upp"),
    ("npc_death_at_zero: unconscious", "medvetslös"),
])
def test_the_last_opponent_down_is_a_victory(tmp_path, options, word):
    table = _fight(tmp_path, [15, 8], options=options)
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert f"vakten är nu {word}" in result.effects
    assert result.left == [("strid", "victory")]
    assert table.state.mode is None and table.state.current_node_id == "efter"


def test_someone_who_has_given_up_is_out_and_does_not_act(tmp_path):
    encounter = STRID.replace("  - {ref: vakt}\n",
                              "  - {ref: vakt}\n  - {ref: vakt, id: vakt_2, name: hans bror}\n")
    table = _fight(tmp_path, [15, 8], options="npc_death_at_zero: yields", encounter=encounter)
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert _has(table, "vakt") == {"surrendered"} and not result.left
    ctx = table.engine.rules.context(table.state, "start", speaker="ada")
    for says in ("e.out", "not e.can_act"):
        only_one = f"count(e in enemies: {says}) == 1"
        assert ctx.holds(only_one, Frame(MODE)), only_one
    table.choose("pass_turn", seat="Bo")
    # There is nobody but his brother left to attack.
    assert [ident for ident in _menu(table) if ident.startswith("attack")] == [
        "attack/varja/vakt_2", "attack/bage/vakt_2"]


def test_a_melee_attack_not_meant_to_kill_leaves_the_target_unconscious(tmp_path):
    encounter = STRID.replace("  - {ref: vakt}\n",
                              "  - {ref: vakt}\n  - {ref: vakt, id: vakt_2, name: hans bror}\n")
    table = _fight(tmp_path, [15, 8, 15, 6], encounter=encounter)
    table.choose("subdue/varja/vakt", seat="Ada")
    assert _field(table, "vakt", "hp") == 0
    assert _has(table, "vakt") == {"unconscious", "incapacitated", "prone"}
    table.choose("pass_turn", seat="Bo")
    # A bow is no way to knock someone out.
    assert [ident for ident in _menu(table) if ident.startswith("subdue")] == [
        "subdue/varja/vakt_2"]
    table.choose("attack/varja/vakt_2", seat="Ada")
    assert table.state.mode is None


def test_a_game_can_leave_out_knocking_someone_out(tmp_path):
    table = Table(_path(tmp_path, options="nonlethal_melee: false"))
    _force(table.engine, list(FACES))
    assert not [ident for ident in _ids(table.choose("anfall", seat="Ada"))
                if ident.startswith("subdue")]


def test_a_player_character_at_zero_makes_death_saves_on_its_turn(tmp_path):
    # Bo is hit for 12 of 10, then rolls 1 and 1: two failures, and then the third.
    table = _fight(tmp_path, [1, 1])
    hit = table.choose("flaska/kasta/bo", seat="Ada")
    assert _field(table, "bo", "hp") == 0 and _field(table, "bo", "death_f") == 2
    assert _has(table, "bo") == {"unconscious", "incapacitated", "prone"}
    assert [roll.name for roll in hit.rolls] == ["save"]
    # Nobody waits for Bo: his turn and the guard's have gone by.
    assert (table.state.mode.seat, table.state.mode.round) == ("ada", 2)
    assert "Bo kämpar för sitt liv och blir sämre." in _told(table)
    dead = table.choose("pass_turn", seat="Ada")
    assert _has(table, "bo") == {"dead"} and "Bo är nu död" in dead.effects
    # The dead roll no more.
    assert not table.choose("pass_turn", seat="Ada").rolls


def test_a_natural_20_wakes_the_character_to_its_own_turn(tmp_path):
    table = _fight(tmp_path, [20])
    table.choose("flaska/kasta/bo", seat="Ada")
    assert _field(table, "bo", "hp") == 1 and _has(table, "bo") == set()
    assert table.state.mode.seat == "bo" and _menu(table) == ["dodge", "pass_turn"]


def test_hit_points_given_back_wake_someone_and_the_charge_is_gone(tmp_path):
    table = _fight(tmp_path, [10, 3, 2])
    table.choose("flaska/kasta/bo", seat="Ada")
    assert _field(table, "bo", "death_s") == 1
    result = table.choose("flaska/drick/bo", seat="Ada")
    assert _field(table, "bo", "hp") == 4 and _field(table, "bo", "death_s") == 0
    assert table.state.mode.seat == "bo"
    assert result.effects[0] == "flaskan: en användning mindre (kvar: 1)"
    assert table.state.party["ada"].charges == {"flaska": 1}


def test_an_empty_device_is_not_offered_and_stays_empty_after_the_encounter(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    table = _fight(tmp_path, [1, 1, 15, 8, *FACES])
    for _ in range(2):
        table.choose("flaska/drick/ada", seat="Ada")
        table.choose("pass_turn", seat="Bo")
    assert "flaska/kasta/bo" in _menu(table)
    assert not [ident for ident in _menu(table) if ident.startswith("flaska/drick")]
    assert table.choose("flaska/drick/ada", seat="Ada").resolution.action is None
    table.choose("attack/varja/vakt", seat="Ada")
    saves.save_group(table.state, "gruppen", "skeleton")
    loaded = saves.load_group("gruppen", "skeleton")
    assert loaded is not None and loaded.party["ada"].charges == {"flaska": 0}
    table.engine.resume(loaded)
    table.state = loaded
    assert not [ident for ident in _ids(table.choose("igen", seat="Ada"))
                if ident.startswith("flaska/drick")]


def test_the_dead_stay_dead_after_the_encounter_and_a_scene_cannot_heal_them(tmp_path):
    table = _fight(tmp_path, [1, 15, 8], party=PARTY.replace("Bo, hp_max: 10", "Bo, hp_max: 6"),
                   efter=EFTER + "  - {id: vila, label: Vila, do: [{heal: {amount: 5, target: bo}}]}\n")
    # 12 of 6 leaves 6 over, as much as Bo has at the most.
    table.choose("flaska/kasta/bo", seat="Ada")
    assert _has(table, "bo") == {"dead"}
    _force(table.engine, [15, 8, *FACES])
    table.choose("attack/varja/vakt", seat="Ada")
    assert table.state.mode is None and table.state.party["bo"].conditions == ["dead"]
    healed = table.choose("vila", seat="Ada")
    assert table.state.party["bo"].hp == 0 and not healed.effects
    # He is in the next one too, and does not act in it.
    table.choose("igen", seat="Ada")
    table.choose("pass_turn", seat="Ada")
    assert table.state.mode.seat == "ada"


def test_a_character_who_comes_in_without_hit_points_lies_there(tmp_path):
    table = Table(_path(tmp_path))
    _force(table.engine, list(FACES))
    table.choose("slag", seat="Ada")
    table.choose("anfall", seat="Ada")
    assert _has(table, "bo") == {"unconscious", "incapacitated", "prone", "stable"}
    assert not table.choose("pass_turn", seat="Ada").rolls
    assert table.state.mode.seat == "ada"


def test_whoever_dodges_does_so_until_its_next_turn_begins(tmp_path):
    table = _fight(tmp_path, [])
    table.choose("dodge", seat="Ada")
    assert _has(table, "ada") == {"dodging"}
    result = table.choose("pass_turn", seat="Bo")
    assert _has(table, "ada") == set() and "Ada är inte längre på sin vakt" in result.effects


def test_an_attack_is_understood_when_it_is_said(tmp_path):
    table = _fight(tmp_path, [9, 4])
    result = table.say("jag anfaller vakten med värjan", seat="Ada")
    assert result.resolution.action.id == "attack/varja/vakt"


def test_a_roles_proficiency_counts_in_a_scenes_check(tmp_path):
    table = Table(_path(tmp_path))
    _force(table.engine, [10])
    made = table.choose("lyft", seat="Ada").resolution.dice
    assert (made.total, made.tier) == (12, "pass")
    _force(table.engine, [10])
    made = table.choose("lyft", seat="Bo").resolution.dice
    assert (made.total, made.tier) == (10, "fail")


def test_a_party_member_who_is_dead_is_so_in_the_narrators_direction(tmp_path):
    table = Table(_path(tmp_path))
    table.state.party["bo"].hp = 0
    table.state.party["bo"].conditions.append("dead")
    table.say("vad händer", seat="Ada")
    told = "\n".join(message["content"] for message in table.ai.requests[-1])
    assert "Ada: oskadd" in told and "Bo: död" in told


def test_an_encounter_with_attacks_is_replayed_from_its_journal(tmp_path):
    path = _path(tmp_path, blocks=BLOCKS.replace("fixed: 7", "fixed: 12"))

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        game, ai = load_game(path), MockAIService()
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(tmp_path / "kvall.jsonl"))
    state = first.create_session(rng_seed=7)

    async def play() -> None:
        await first.process_turn(state.session_id, InputEvent.start())
        chosen = InputEvent(kind=InputKind.CHOOSE, action_id="anfall", seat="Ada")
        for _ in range(12):
            await first.process_turn(state.session_id, chosen)
            if state.mode is None:
                return
            action = "attack/varja/vakt" if state.mode.seat == "ada" else "dodge"
            chosen = InputEvent(kind=InputKind.CHOOSE, action_id=action, seat=state.mode.seat)

    asyncio.run(play())
    records = read_journal(tmp_path / "kvall.jsonl")
    assert any(roll.name == "hit" for record in records for roll in record.rolls or [])
    again = asyncio.run(replay_journal(engine(), records))
    assert again.current_node_id == state.current_node_id
    assert again.cast_hp == state.cast_hp and [
        pc.model_dump(exclude={"id"}) for pc in again.party.values()] == [
        pc.model_dump(exclude={"id"}) for pc in state.party.values()]


@pytest.mark.parametrize(("files", "file", "message"), [
    ({"items": ITEMS.replace("category: martial", "category: exotic")}, "content/items.yaml",
     "the weapon category 'exotic' does not exist"),
    ({"items": ITEMS.replace("1d8", "1d")}, "content/items.yaml",
     "the number of sides is a whole number"),
    ({"items": ITEMS.replace("damage_type: piercing}\nbage", "damage_type: stick}\nbage")},
     "content/items.yaml", "the damage type 'stick' does not exist"),
    ({"items": ITEMS.replace("{{ slot.vem }} en klunk\"\n", "{{ slot.nagon }} en klunk\"\n")},
     "content/items.yaml", "has no slot 'nagon'; its slots are: vem"),
    ({"items": ITEMS.replace("rule: restore_hp", "rule: restore")}, "content/items.yaml",
     "the rule 'restore' does not exist"),
    ({"items": ITEMS.replace("{from: party}", "{from: current.hp}")}, "content/items.yaml", "list"),
    ({"items": ITEMS.replace("{action: 1, charges: 1}", "{aktion: 1}")}, "content/items.yaml",
     "aktion"),
    ({"items": ITEMS.replace("flaska:\n", "dodge:\n"),
      "party": PARTY.replace(", flaska]", "]")}, "content/items.yaml",
     "the item's id 'dodge' is also an action of srd521@1.0.0"),
    ({"party": PARTY.replace("bage, flaska", "bage, bage")}, "party.yaml", "listed twice"),
    ({"party": PARTY.replace("bage, flaska", "spjut")}, "party.yaml",
     "the item 'spjut' does not exist"),
    ({"party": PARTY.replace("[athletics]", "[akrobatik]")}, "party.yaml",
     "the skill 'akrobatik' does not exist"),
    ({"blocks": BLOCKS.replace("ac: 13", "ac: 13, items: [flaska]")}, "content/statblocks.yaml",
     "a stat block carries weapons, and 'flaska' is a device"),
    ({"blocks": BLOCKS.replace("ac: 13", "ac: 13, resist: [stick]")}, "content/statblocks.yaml",
     "the damage type 'stick' does not exist"),
    ({"start": START.replace("use: ability_check, ability: strength, skill: athletics, dc: 12",
                             "use: attack_roll, ability: strength, dc: 12")},
     "scenes/kvall1/start.yaml", "the ruleset's rules roll attack_roll in an encounter"),
    ({"options": "death_saves: 1"}, "game.yaml", "the option death_saves is one of true, false"),
    ({"options": "npc_death_at_zero: flyr"}, "game.yaml",
     "the option npc_death_at_zero is one of dies, unconscious, yields, not flyr."),
])
def test_what_a_ruleset_cannot_play_stops_the_package(tmp_path, files, file, message):
    with pytest.raises(PackageError) as stopped:
        load_package(_path(tmp_path, **files))
    found = [(issue.file, issue.message) for issue in stopped.value.issues]
    assert any(where == file and message in what for where, what in found), found
    assert all(issue.line for issue in stopped.value.issues)


def test_two_in_an_encounter_with_one_name_are_warned_of(tmp_path):
    encounter = STRID.replace("  - {ref: vakt}\n", "  - {ref: vakt}\n  - {ref: vakt, id: vakt_2}\n")
    package = load_package(_path(tmp_path, encounter=encounter)).package
    [warned] = [line for line in lint(package) if "vakt_2" in line]
    assert warned.startswith("encounter strid: vakt and vakt_2 are both called 'vakten'")


def test_a_playthrough_names_a_choice_with_what_it_is_aimed_at(tmp_path):
    path = _path(tmp_path)
    (path / "tests" / "playthroughs").mkdir(parents=True)
    play = path / "tests" / "playthroughs" / "strid.yaml"
    text = ("schema: galdr/playthrough@2\nseed: 1\nplayers: 2\nsteps:\n"
            "  - {say: Slå, expect: {action: attack/varja/vakt}}\n")
    play.write_text(text, encoding="utf-8")
    load_package(path)
    play.write_text(text.replace("varja/vakt", "varja/vakten"), encoding="utf-8")
    with pytest.raises(PackageError, match="the action 'attack/varja/vakten' does not exist"):
        load_package(path)


def test_a_condition_given_until_the_end_of_a_turn_outlasts_the_one_it_was_given_in(tmp_path):
    poison = ITEMS + """\
gift:
  name: giftet
  kind: device
  actions:
    - id: smaka
      label: Smaka på giftet
      examples: [jag smakar på giftet]
      narration: Rollpersonen smakar på giftet.
      cost: {action: 1}
      do: [{apply: {target: current, condition: poisoned, until: turn_end}}]
"""
    table = _fight(tmp_path, [15, 2], items=poison,
                   party=PARTY.replace("flaska]", "gift]"),
                   blocks=BLOCKS.replace("fixed: 7", "fixed: 30"))
    result = table.choose("gift/smaka", seat="Ada")
    assert "Ada är nu förgiftad" in result.effects
    assert table.state.mode.seat == "bo" and _has(table, "ada") == {"poisoned"}
    table.choose("pass_turn", seat="Bo")
    # Its next turn is the one it lasts to the end of: two dice, and the lower counts.
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert result.rolls[0].faces == [15, 2] and "Ada är inte längre förgiftad" in result.effects
    assert _has(table, "ada") == set()


def test_a_narrator_who_decides_an_attack_nobody_made_is_stopped(tmp_path):
    table = _fight(tmp_path, [])
    table.ai.mock_reply("Regnet faller. Med värjan lyckas du träffa. Någon hostar.")
    result = table.say("vad ska jag göra nu", seat="Ada")
    assert result.resolution.action is None
    assert [event.kind for event in result.guard_events] == [GuardKind.UNRESOLVED_OUTCOME]
    assert "lyckas" not in " ".join(segment.text for segment in result.segments)


def test_a_playthrough_forces_the_faces_of_an_attack_and_not_its_tier(tmp_path):
    path = _path(tmp_path)
    folder = path / "tests" / "playthroughs"
    folder.mkdir(parents=True)
    steps = """\
schema: galdr/playthrough@2
seed: 1
players: 2
steps:
  - {say: Gå till anfall, force: {faces: [18, 10]}}
  - {say: jag anfaller vakten med värjan, force: %s, expect: {action: attack/varja/vakt}}
"""
    (folder / "a.yaml").write_text(steps % "{faces: [12, 6]}", encoding="utf-8")
    (folder / "b.yaml").write_text(steps % "{tier: pass}", encoding="utf-8")
    report = run_tests(*open_table(path))
    problems = {play.name: play.problems for play in report.plays}
    assert problems["a"] == []
    [unused] = problems["b"]
    assert unused.endswith("no check was made, so pass was forced on nothing; an encounter's rolls "
                           "are forced with faces")


def test_a_ruleset_case_that_does_not_hold_says_what_was_so():
    ruleset = load_ruleset("srd521@1.0.0")
    tests = rule_cases(ruleset)
    case = next(one for one in tests.cases if one.rule == "attack")
    assert check_rule_case(ruleset, tests, case) == []
    more = case.model_copy(update={"faces": [*case.faces, 4]})
    assert check_rule_case(ruleset, tests, more) == ["the faces 4 were not rolled"]
    ref, value = next((ref, value) for ref, value in case.expect.items() if ref.endswith(".hp"))
    wrong = case.model_copy(update={"expect": {ref: value + 1}})
    assert check_rule_case(ruleset, tests, wrong) == [f"{ref} is {value}, not {value + 1}"]
    unknown = case.model_copy(update={"rule": "atack"})
    assert check_rule_case(ruleset, tests, unknown) == ["the ruleset has no rule atack"]


def test_only_what_the_menu_offers_can_be_done(tmp_path):
    table = _fight(tmp_path, [])
    ctx = table.engine.rules.context(table.state, "start", speaker="ada")
    with pytest.raises(EffectError, match="attack/varja/bo is not on offer"):
        runner.act(ctx, "attack/varja/bo")
