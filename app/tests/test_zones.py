"""Zones: who stands where, what reaches whom, and what leaving a melee costs.

The rules have their own cases in ``srd521/tests/rules.yaml``; here they are
played from what a player says to what the narrator is told.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.state import EncounterState, GameState, HeldCondition
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.game import load_game
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import Zone
from galdr.rules import spatial
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, spoken
from tests.test_combat import BLOCKS, FACES, ITEMS, PARTY, STRID, _menu, _path, _told
from tests.test_encounters import _force
from tests.test_intent_routing import ScriptedLLM

ZONES = """\
zones:
  kaj: {name: kajen, adjacent: [bro]}
  bro: {name: landgången, spoken_aliases: [gången], adjacent: [kaj, dack]}
  dack: {name: däcket, adjacent: [bro]}
start_positions: {party: kaj}
max_rounds: 4
"""
# The guard stands on the gangway, one step from Ada and Bo on the quay.
ZONED = STRID.replace("{ref: vakt}", "{ref: vakt, zone: bro}").replace("max_rounds: 4\n", ZONES)
TWO = ZONED.replace("  - {ref: vakt, zone: bro}\n",
                    "  - {ref: vakt, zone: kaj}\n"
                    "  - {ref: vakt, id: ek, name: Ek, zone: bro}\n")
# A guard with a sword of his own.
ARMED = BLOCKS.replace("ac: 13,", "ac: 13, items: [varja], abilities: {dexterity: 10},")
# A party of one, and a yard where nobody else is named.
ALONE = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada, abilities: {dexterity: 14}, hp_max: 10, items: [varja, bage]}
"""
YARD = """\
title: Gården
actions:
  - {id: anfall, label: Gå till anfall, do: [{start: {encounter: strid}}]}
"""
OUT_OF_REACH = "Det går inte just nu: det når inte dit härifrån."


def _fight(tmp_path: Path, faces: list[int], encounter: str = ZONED, **files: str) -> Table:
    """A session where the zoned encounter has begun and Ada's turn has come."""
    table = Table(_path(tmp_path, encounter=encounter, **files))
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall", seat="Ada")
    return table


def _mode(table: Table) -> EncounterState:
    assert table.state.mode is not None
    return table.state.mode


def _stands(table: Table) -> dict[str, str | None]:
    return {ident: one.zone for ident, one in _mode(table).combatants.items()}


def _asked(result: TurnResult) -> str:
    assert result.resolution is not None
    return result.resolution.asked


# -- where everyone stands -------------------------------------------------------


def test_everyone_begins_where_the_encounter_says(tmp_path):
    table = _fight(tmp_path, [])
    assert _stands(table) == {"ada": "kaj", "bo": "kaj", "vakt": "bro"}
    assert _mode(table).engaged == []


def test_where_someone_begins_can_depend_on_the_game(tmp_path):
    encounter = ZONED.replace("{ref: vakt, zone: bro}", "{ref: vakt, zone: \"if flag.slut then 'bro' else 'dack'\"}")
    encounter = encounter.replace("{party: kaj}", "{party: \"if flag.slut then kaj else bro\"}")
    assert _stands(_fight(tmp_path, [], encounter)) == {"ada": "bro", "bo": "bro", "vakt": "dack"}


def test_a_step_is_counted_over_the_zones_between():
    zones = {"a": Zone(name="a", adjacent=["b"]), "b": Zone(name="b", adjacent=["a", "c"]),
             "c": Zone(name="c", adjacent=["b"]), "d": Zone(name="d")}
    assert [spatial.steps(zones, "a", goal) for goal in "abcd"] == [0, 1, 2, None]
    assert list(spatial.reached(zones, "c")) == ["a", "b", "c"]


def test_two_are_in_melee_only_in_one_zone_and_until_one_of_them_moves(tmp_path):
    fight = _mode(_fight(tmp_path, []))
    spatial.engage(fight, "ada", "vakt")
    assert not spatial.engaged_with(fight, "vakt", "ada")
    assert spatial.place(fight, "vakt", "kaj") and not spatial.place(fight, "vakt", "kaj")
    spatial.engage(fight, "vakt", "ada")
    spatial.engage(fight, "ada", "vakt")
    spatial.engage(fight, "bo", "vakt")
    assert fight.engaged == [("ada", "vakt"), ("bo", "vakt")]
    assert spatial.engaged_with(fight, "ada", "vakt") and not spatial.engaged_with(fight, "ada", "bo")
    spatial.place(fight, "ada", "bro")
    assert fight.engaged == [("bo", "vakt")]


# -- what reaches whom -----------------------------------------------------------


def test_the_menu_holds_what_reaches_and_where_one_can_go(tmp_path):
    assert _menu(_fight(tmp_path, [])) == [
        "attack/bage/vakt", "flaska/drick/ada", "flaska/drick/bo",
        "flaska/kasta/bo", "flaska/kasta/vakt", "move/bro", "dodge", "pass_turn"]


@pytest.mark.parametrize("line", [
    "jag slår vakten med värjan", "jag anfaller vakten med värjan", "attack/varja/vakt",
    "jag hugger vakten med värjan så hårt jag kan"])
def test_a_blow_out_of_reach_gets_the_line_with_the_reason(tmp_path, line):
    table = _fight(tmp_path, [])
    talk = {"dialog_history", "updated_at"}
    before, told = table.state.model_dump_json(exclude=talk), len(table.ai.requests)
    result = table.say(line, seat="Ada")
    assert spoken(result) == [("Berättaren", OUT_OF_REACH)]
    assert _asked(result) == OUT_OF_REACH
    # Nothing is rolled, spent, counted or narrated, and it is still Ada's turn.
    assert table.state.model_dump_json(exclude=talk) == before
    assert len(table.ai.requests) == told and result.effects == []


def test_a_choice_out_of_reach_gets_the_same_line(tmp_path):
    table = _fight(tmp_path, [])
    assert spoken(table.choose("subdue/varja/vakt", seat="Ada")) == [("Berättaren", OUT_OF_REACH)]
    assert _mode(table).seat == "ada"


def test_a_line_about_someone_out_of_reach_is_not_taken_for_someone_within_it(tmp_path):
    table = _fight(tmp_path, [2], TWO)
    assert "attack/varja/vakt" in _menu(table) and "attack/varja/ek" not in _menu(table)
    assert _asked(table.say("jag slår Ek med värjan", seat="Ada")) == OUT_OF_REACH
    # Without a weapon in the line the bow is the one that can.
    assert table.say("jag slår Ek", seat="Ada").resolution.action.id == "attack/bage/ek"


def test_the_intent_model_reads_what_is_out_of_reach_too(tmp_path):
    table = _fight(tmp_path, [], TWO)
    table.engine.intent_llm = model = ScriptedLLM(["attack/varja/ek"])
    assert _asked(table.say("jag vill åt han där borta", seat="Ada")) == OUT_OF_REACH
    asked = "\n".join(message["content"] for message in model.calls[0])
    assert "attack/varja/ek" in asked and "attack/varja/vakt" in asked


def test_the_line_is_the_same_when_the_journal_is_played_again(tmp_path):
    path, journal = _path(tmp_path, encounter=ZONED), tmp_path / "kvall.jsonl"

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        game, ai = load_game(path), MockAIService()
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(journal))
    state = first.create_session(rng_seed=1)

    async def play() -> None:
        await first.process_turn(state.session_id, InputEvent.start())
        begin = InputEvent(kind=InputKind.CHOOSE, action_id="anfall", seat="Ada")
        await first.process_turn(state.session_id, begin)
        assert state.mode is not None and state.mode.seat is not None
        if state.mode.seat == "bo":
            waits = InputEvent(kind=InputKind.CHOOSE, action_id="pass_turn", seat="Bo")
            await first.process_turn(state.session_id, waits)
        for line in ("jag slår vakten med värjan", "jag går till landgången"):
            await first.process_turn(state.session_id, InputEvent(
                kind=InputKind.SAY, text=line, seat="Ada"))

    asyncio.run(play())
    records = read_journal(journal)
    assert [record.asked for record in records[-2:]] == [OUT_OF_REACH, ""]
    assert records[-2].matched == "attack/varja/vakt"
    again = asyncio.run(replay_journal(engine(), records))
    assert again.mode == state.mode and [
        one.text for one in again.dialog_history] == [one.text for one in state.dialog_history]


# -- moving ----------------------------------------------------------------------


def test_a_move_takes_one_to_the_next_zone_and_the_turn_goes_on(tmp_path):
    table = _fight(tmp_path, [15, 4])
    result = table.say("jag går till landgången", seat="Ada")
    assert result.resolution.action.id == "move/bro" and result.effects == ["Ada tog sig till landgången"]
    assert "Ada tar sig till landgången." in _told(table)
    assert _stands(table)["ada"] == "bro" and _mode(table).seat == "ada"
    assert [one for one in _menu(table) if one.startswith("move")] == []  # one move in a turn
    table.say("jag slår vakten med värjan", seat="Ada")
    assert _mode(table).combatants["vakt"].hp == 1 and _mode(table).engaged == [("ada", "vakt")]


def test_another_name_for_a_zone_is_heard(tmp_path):
    table = _fight(tmp_path, [])
    assert table.say("jag springer till gången", seat="Ada").resolution.action.id == "move/bro"


def test_the_narrator_is_told_who_stands_where(tmp_path):
    table = _fight(tmp_path, [])
    table.say("jag går till landgången", seat="Ada")
    told = _told(table)
    assert "Plats: kajen. Där är Bo." in told
    assert "Plats: landgången. Där är Ada, vakten." in told and "däcket" not in told


def test_leaving_melee_draws_a_blow_and_spends_the_reaction(tmp_path):
    # Ada goes up and misses; Bo passes; the guard misses her. Then she turns back.
    table = _fight(tmp_path, [2, 2, 19, 5], blocks=ARMED)
    table.choose("move/bro", seat="Ada")
    table.choose("attack/varja/vakt", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _mode(table).seat == "ada" and _mode(table).combatants["vakt"].budget["reaction"] == 1
    result = table.say("jag går till kajen", seat="Ada")
    assert result.effects == ["vakten träffade Ada med värjan", "Ada förlorade 5 HP (nu: 5)",
                              "Ada tog sig till kajen"]
    told = _told(table)
    assert told.index("Vakten träffar Ada med värjan.") < told.index("Ada tar sig till kajen.")
    assert _mode(table).combatants["vakt"].budget["reaction"] == 0
    assert _mode(table).engaged == [] and _stands(table)["ada"] == "kaj"


def test_withdrawing_costs_the_action_and_draws_no_blow(tmp_path):
    table = _fight(tmp_path, [2, 2], blocks=ARMED)
    assert not [one for one in _menu(table) if one.startswith("withdraw")]  # nobody to leave
    table.choose("move/bro", seat="Ada")
    table.choose("attack/varja/vakt", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    result = table.say("jag drar mig undan till kajen", seat="Ada")
    assert result.resolution.action.id == "withdraw/kaj"
    assert result.effects == ["Ada tog sig till kajen"]
    assert _mode(table).seat == "bo" and _mode(table).combatants["vakt"].budget["reaction"] == 1


@pytest.mark.parametrize("condition", ["grappled", "restrained"])
def test_whoever_is_held_goes_nowhere(tmp_path, condition):
    table = _fight(tmp_path, [])
    _mode(table).combatants["ada"].conditions.append(HeldCondition(id=condition, source="vakt"))
    assert not [one for one in _menu(table) if one.startswith("move")]


def test_two_meet_fight_and_part_over_two_zones(tmp_path):
    two = ZONED.replace("adjacent: [kaj, dack]", "adjacent: [kaj]").replace(
        "  dack: {name: däcket, adjacent: [bro]}\n", "")
    table = Table(_path(tmp_path, encounter=two, blocks=ARMED, party=ALONE, start=YARD, efter=YARD))
    # Ada's 15 hits for 4 + 2; the guard's 14 hits for 3 and, when he has come
    # after her, for 2. Then her 15 takes his last hit point.
    _force(table.engine, [18, 15, 4, 14, 3, 14, 2, 15, 1])
    table.choose("anfall")
    assert _stands(table) == {"ada": "kaj", "vakt": "bro"}
    table.say("jag går till landgången")
    table.say("jag slår vakten med värjan")
    assert _mode(table).combatants["vakt"].hp == 1 and table.state.party["ada"].hp == 7
    parted = table.say("jag drar mig undan till kajen")
    assert parted.effects == ["Ada tog sig till kajen", "vakten tog sig till kajen",
                              "vakten träffade Ada med värjan", "Ada förlorade 2 HP (nu: 5)"]
    assert _mode(table).engaged == [("ada", "vakt")]
    table.say("jag slår vakten med värjan")
    assert table.state.mode is None and table.state.current_node_id == "efter"


# -- what a creature does ---------------------------------------------------------


def test_a_creature_that_reaches_nobody_goes_a_step_closer(tmp_path):
    table = _fight(tmp_path, [], ZONED.replace("zone: bro}", "zone: dack}"), blocks=ARMED)
    table.choose("pass_turn", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    # Two zones away it takes a step and strikes nobody; there it attacks someone.
    assert _stands(table)["vakt"] == "bro" and table.state.party["ada"].hp == 10
    _force(table.engine, [1, 15, 3])
    table.choose("pass_turn", seat="Ada")
    result = table.choose("pass_turn", seat="Bo")
    assert _stands(table)["vakt"] == "kaj" and "vakten träffade Ada med värjan" in result.effects


def test_a_creature_that_reaches_someone_stays_where_it_is(tmp_path):
    bow = ARMED.replace("[varja]", "[bage]")
    table = _fight(tmp_path, [1, 2], blocks=bow)
    table.choose("pass_turn", seat="Ada")
    assert "vakten missade Ada med bågen" in table.choose("pass_turn", seat="Bo").effects
    assert _stands(table)["vakt"] == "bro"


def test_a_creature_without_a_weapon_goes_nowhere(tmp_path):
    table = _fight(tmp_path, [])
    table.choose("pass_turn", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _stands(table)["vakt"] == "bro"


def test_a_draw_picks_between_two_ways_as_short(tmp_path):
    ring = ZONED.replace("zone: bro}", "zone: dack}").replace(
        "kaj: {name: kajen, adjacent: [bro]}", "kaj: {name: kajen, adjacent: [bro, stege]}").replace(
        "dack: {name: däcket, adjacent: [bro]}",
        "dack: {name: däcket, adjacent: [bro, stege]}\n  stege: {name: stegen, adjacent: [kaj, dack]}")
    table = _fight(tmp_path, [2], ring, blocks=ARMED)
    table.choose("pass_turn", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _stands(table)["vakt"] == "stege"


# -- a device that moves someone ----------------------------------------------------


# A rope that hauls someone to where whoever throws it stands.
ROPE = ITEMS + """\
rep:
  name: repet
  kind: device
  actions:
    - id: dra
      label: "Dra {{ slot.vem }} till dig med repet"
      examples: ["jag drar {{ slot.vem }} till mig med repet"]
      narration: "Rollpersonen kastar repet mot {{ slot.vem }} och drar."
      slots: {vem: {from: combatants, where: vem != current}}
      cost: {action: 1}
      do:
        - place: {target: vem, zone: zone(current)}
        - engage: {a: current, b: vem}
"""
WITH_ROPE = PARTY.replace("bage, flaska", "bage, rep")


def test_a_device_can_move_someone_and_begin_a_melee(tmp_path):
    table = _fight(tmp_path, [], items=ROPE, party=WITH_ROPE)
    result = table.choose("rep/dra/vakt", seat="Ada")
    assert result.effects == ["vakten tog sig till kajen"]
    assert _stands(table)["vakt"] == "kaj" and _mode(table).engaged == [("ada", "vakt")]


def test_without_zones_it_moves_nobody(tmp_path):
    table = _fight(tmp_path, [], STRID, items=ROPE, party=WITH_ROPE)
    result = table.choose("rep/dra/vakt", seat="Ada")
    assert result.resolution.action.id == "rep/dra/vakt" and result.effects == []
    assert _stands(table) == {"ada": None, "bo": None, "vakt": None} and _mode(table).engaged == []


def test_a_device_names_no_zone_since_every_encounter_has_its_own(tmp_path):
    with pytest.raises(PackageError) as stopped:
        load_package(_path(tmp_path, encounter=ZONED, party=WITH_ROPE,
                           items=ROPE.replace("zone: zone(current)", "zone: \"'dack'\"")))
    assert [issue.file for issue in stopped.value.issues] == ["content/items.yaml"]


# -- saves -------------------------------------------------------------------------


def test_a_save_keeps_who_stands_where_and_who_is_in_melee(tmp_path):
    table = _fight(tmp_path, [2])
    table.choose("move/bro", seat="Ada")
    table.choose("attack/varja/vakt", seat="Ada")
    restored = type(table.state).model_validate_json(table.state.model_dump_json())
    assert restored.mode == table.state.mode and restored.mode.engaged == [("ada", "vakt")]


def _move(state: GameState, zone: str | None) -> None:
    assert state.mode is not None
    state.mode.combatants["ada"].zone = zone


@pytest.mark.parametrize(("encounter", "change"), [
    (ZONED, lambda state: _move(state, "mast")),
    (ZONED, lambda state: _move(state, None)),
    (STRID, lambda state: _move(state, "kaj")),
], ids=["a zone that is gone", "zones that have come", "zones that have gone"])
def test_a_save_from_other_zones_is_refused(
        tmp_path, encounter: str, change: Callable[[GameState], None]):
    state = _fight(tmp_path / "a", [], encounter).state
    change(state)
    after = Table(_path(tmp_path / "b", encounter=encounter))
    with pytest.raises(saves.CheckpointError, match="other zones"):
        after.engine.resume(state)


# -- what does not compile -----------------------------------------------------------


@pytest.mark.parametrize(("old", "new", "message"), [
    ("{ref: vakt, zone: bro}", "{ref: vakt}", "'vakt' needs a zone, for the encounter has zones."),
    ("start_positions: {party: kaj}\n", "", "the party needs start_positions"),
    ("{ref: vakt, zone: bro}", "{ref: vakt, zone: bryggan}", "bryggan"),
    ("{party: kaj}", "{party: \"counter.x\"}", "counter.x"),
    ("adjacent: [kaj, dack]", "adjacent: [kaj]", "a way between two zones goes both ways"),
    ("adjacent: [kaj, dack]", "adjacent: [kaj, dack, mast]", "the zone 'mast' does not exist."),
    ("adjacent: [kaj, dack]", "adjacent: [kaj, dack, kaj]", "'kaj' is listed twice."),
    ("adjacent: [kaj, dack]", "adjacent: [bro, kaj, dack]", "'bro' is the zone itself."),
    ("  dack: {name: däcket, adjacent: [bro]}\n", "  dack: {name: däcket, adjacent: [bro]}\n  mast: {name: masten}\n",
     "no way leads from the zone 'kaj' to mast."),
    ("  dack: {name: däcket", "  ada: {name: adas plats, adjacent: [bro]}\n  dack: {name: däcket",
     "the zone's id 'ada' is also a player character's"),
])
def test_zones_that_do_not_hang_together_do_not_compile(tmp_path, old, new, message):
    assert old in ZONED
    with pytest.raises(PackageError) as stopped:
        load_package(_path(tmp_path, encounter=ZONED.replace(old, new)))
    assert any(message in issue.message for issue in stopped.value.issues), [
        issue.message for issue in stopped.value.issues]


def test_a_place_to_begin_needs_zones(tmp_path):
    with pytest.raises(PackageError) as stopped:
        load_package(_path(tmp_path, encounter=STRID.replace("{ref: vakt}", "{ref: vakt, zone: bro}")))
    assert "the encounter has no zones to begin in." in [i.message for i in stopped.value.issues]


@pytest.mark.parametrize(("files", "message"), [
    ({"items": ITEMS.replace("ranged: true,", "ranged: true, range: farr,")},
     "the range band of srd521@1.0.0 'farr' does not exist."),
    ({"blocks": BLOCKS.replace("ac: 13,", "ac: 13, items: [varja, bage], reaction_weapon: bage,")},
     "'bage' is not one of the melee weapons in the block's items."),
])
def test_a_range_and_a_reaction_weapon_name_what_there_is(tmp_path, files, message):
    with pytest.raises(PackageError) as stopped:
        load_package(_path(tmp_path, **files))
    assert any(message in issue.message for issue in stopped.value.issues), [
        issue.message for issue in stopped.value.issues]


def test_two_zones_with_one_name_are_warned_of(tmp_path):
    path = _path(tmp_path, encounter=ZONED.replace("name: däcket", "name: Gången"))
    assert ("encounter strid: the zones bro and dack are both called 'Gången', so a player cannot "
            "tell them apart") in lint(load_package(path).package)
