"""Zones: who stands where, what reaches whom, and what leaving a melee costs.

The rules have their own cases in ``srd521/tests/rules.yaml``; here they are
played from what a player says to what the narrator is told.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.state import EncounterState, GameState, HeldCondition
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.expressions import RULE
from galdr.pkg.game import load_game
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import Effect, RuleCase, Zone
from galdr.prove.rule_cases import check_rule_case
from galdr.rules import spatial
from galdr.rules.context import Frame
from galdr.rules.effects import EffectError, run
from galdr.rules.rulesets import load_ruleset, rule_cases
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, spoken
from tests.test_combat import BLOCKS, FACES, ITEMS, PARTY, START, STRID, _menu, _path, _told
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
OUT_OF_REACH = "Det går inte just nu: du når inte dit härifrån."
# From the quay everything out of reach is closer from the gangway.
CLOSER = f"{OUT_OF_REACH} Gå till landgången först."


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
    assert spoken(result) == [("Berättaren", CLOSER)]
    assert _asked(result) == CLOSER
    # Nothing is rolled, spent, counted or narrated, and it is still Ada's turn.
    assert table.state.model_dump_json(exclude=talk) == before
    assert len(table.ai.requests) == told and result.effects == []


def test_a_choice_out_of_reach_gets_the_same_line(tmp_path):
    table = _fight(tmp_path, [])
    assert spoken(table.choose("subdue/varja/vakt", seat="Ada")) == [("Berättaren", CLOSER)]
    assert _mode(table).seat == "ada"
    # What Ada chose stands in the dialogue as a choice within reach does.
    assert table.state.dialog_history[-1].text == "Slå ner vakten med värjan utan att döda"


def test_two_weapons_out_of_reach_give_the_reason_and_no_device_is_used_instead(tmp_path):
    # Two zones away neither the rapier nor the bow reaches, but the bottle can be thrown.
    table = _fight(tmp_path, [], ZONED.replace("zone: bro}", "zone: dack}"))
    assert "flaska/kasta/vakt" in _menu(table)
    for line in ("jag slår vakten", "jag hugger mot vakten"):
        assert _asked(table.say(line, seat="Ada")) == CLOSER
    assert _mode(table).combatants["vakt"].hp == 7


@pytest.mark.parametrize("line", [
    "Vad gör vakten?", "Vem är vakten", "Vad finns på landgången?", "jag tittar på vakten",
    "jag hälsar på vakten", "jag säger till Bo att vänta"])
def test_a_question_or_a_remark_is_no_choice(tmp_path, line):
    table = _fight(tmp_path, [])
    told = len(table.ai.requests)
    result = table.say(line, seat="Ada")
    assert result.resolution is None or (
        result.resolution.action is None and not result.resolution.asked)
    assert len(table.ai.requests) == told + 1 and result.effects == []
    assert _stands(table)["ada"] == "kaj" and _mode(table).seat == "ada"


def test_a_line_about_someone_out_of_reach_is_not_taken_for_someone_within_it(tmp_path):
    table = _fight(tmp_path, [2], TWO)
    assert "attack/varja/vakt" in _menu(table) and "attack/varja/ek" not in _menu(table)
    assert _asked(table.say("jag slår Ek med värjan", seat="Ada")) == CLOSER
    # Without a weapon in the line the bow is the one that can.
    assert table.say("jag slår Ek", seat="Ada").resolution.action.id == "attack/bage/ek"


@pytest.mark.parametrize(("line", "action"), [
    ("jag hugger vakten med värjan så hårt jag kan", "attack/varja/vakt"),
    ("jag hugger vakten med värjan utan att döda", "subdue/varja/vakt")])
def test_only_a_line_that_says_so_is_a_blow_meant_to_knock_out(tmp_path, line, action):
    table = _fight(tmp_path, [2], TWO)
    assert table.say(line, seat="Ada").resolution.action.id == action


def test_the_intent_model_reads_what_is_out_of_reach_too(tmp_path):
    table = _fight(tmp_path, [], TWO)
    table.engine.intent_llm = ScriptedLLM([json.dumps({
        "action": "attack", "slots": {"weapon": "varja", "target": "ek"}, "confidence": 0.9})])
    assert _asked(table.say("jag vill åt han där borta", seat="Ada")) == CLOSER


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
    assert [record.asked for record in records[-2:]] == [CLOSER, ""]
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


def test_the_narrator_is_told_who_has_fallen_where_they_lie(tmp_path):
    # Ada's natural 20 kills the guard beside her, and Ek stands on the gangway.
    table = _fight(tmp_path, [20, 8, 8], TWO)
    assert "Plats: kajen. Där är Ada, Bo, vakten." in _told(table)
    table.choose("attack/varja/vakt", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _mode(table).seat == "ada" and _mode(table).combatants["vakt"].hp == 0
    table.say("jag tittar ut över vattnet", seat="Ada")
    assert "Plats: kajen. Där är Ada, Bo, vakten (död)." in _told(table)
    assert "Plats: landgången. Där är Ek." in _told(table)


def test_the_creature_strikes_with_the_weapon_its_block_names(tmp_path):
    blocks = ARMED.replace("[varja]", "[varja, paken], reaction_weapon: paken")
    items = ITEMS + ("paken: {name: påken, kind: weapon, category: simple, ability: strength, "
                     "damage: 1d4, damage_type: bludgeoning}\n")
    table = _fight(tmp_path, [15, 2], ZONED.replace("zone: bro}", "zone: kaj}"),
                   blocks=blocks, items=items)
    spatial.engage(_mode(table), "ada", "vakt")
    assert "vakten träffade Ada med påken" in table.choose("move/bro", seat="Ada").effects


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


@pytest.mark.parametrize(("line", "reason"), [
    ("jag går till däcket", "det är för långt att gå på en gång. Gå till landgången först"),
    ("jag springer till kajen", "du är redan där"),
])
def test_a_zone_one_cannot_go_to_gets_the_line_with_the_reason(tmp_path, line, reason):
    table = _fight(tmp_path, [])
    result = table.say(line, seat="Ada")
    assert spoken(result) == [("Berättaren", f"Det går inte just nu: {reason}.")]
    assert _stands(table)["ada"] == "kaj" and _mode(table).combatants["ada"].budget["move"] == 1


def test_a_second_move_in_a_turn_gets_the_reason(tmp_path):
    table = _fight(tmp_path, [])
    table.choose("move/bro", seat="Ada")
    assert _asked(table.say("jag går till däcket", seat="Ada")) == (
        "Det går inte just nu: du har redan förflyttat dig den här turen.")
    assert _stands(table)["ada"] == "bro" and _mode(table).seat == "ada"


def test_nobody_is_told_to_go_when_the_move_of_the_turn_is_spent(tmp_path):
    table = _fight(tmp_path, [], ZONED.replace("zone: bro}", "zone: dack}"))
    table.choose("move/bro", seat="Ada")
    assert _asked(table.say("jag slår vakten med värjan", seat="Ada")) == OUT_OF_REACH


@pytest.mark.parametrize("condition", ["grappled", "restrained"])
def test_whoever_is_held_goes_nowhere(tmp_path, condition):
    table = _fight(tmp_path, [], ZONED.replace("zone: bro}", "zone: kaj}"))
    spatial.engage(_mode(table), "ada", "vakt")
    _mode(table).combatants["ada"].conditions.append(HeldCondition(id=condition, source="vakt"))
    assert not [one for one in _menu(table) if one.startswith(("move", "withdraw"))]
    for line in ("jag går till landgången", "jag drar mig undan till landgången"):
        assert _asked(table.say(line, seat="Ada")) == "Det går inte just nu: du sitter fast."
    assert _stands(table)["ada"] == "kaj" and _mode(table).engaged == [("ada", "vakt")]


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
    # Ada and Bo stand as near, so a draw says whom it is after.
    table = _fight(tmp_path, [1], ZONED.replace("zone: bro}", "zone: dack}"), blocks=ARMED)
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


def test_a_creature_that_is_held_goes_nowhere(tmp_path):
    table = _fight(tmp_path, [], blocks=ARMED)
    _mode(table).combatants["vakt"].conditions.append(HeldCondition(id="grappled", source="ada"))
    table.choose("pass_turn", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _stands(table)["vakt"] == "bro"


@pytest.mark.parametrize(("hp", "zone"), [(10, "mast"), (0, "bro")])
def test_a_creature_goes_to_the_nearest_who_is_still_standing(tmp_path, hp, zone):
    # The guard on the deck has Ada two zones away and Bo one, up in the mast.
    longer = ZONED.replace("zone: bro}", "zone: dack}").replace(
        "dack: {name: däcket, adjacent: [bro]}",
        "dack: {name: däcket, adjacent: [bro, mast]}\n  mast: {name: masten, adjacent: [dack]}")
    table = _fight(tmp_path, [15, 1, 12], longer, blocks=ARMED)
    spatial.place(_mode(table), "bo", "mast")
    table.state.party["bo"].hp = hp
    table.choose("pass_turn", seat="Ada")
    if hp:
        table.choose("pass_turn", seat="Bo")
    assert _stands(table)["vakt"] == zone


def test_a_melee_weapon_with_a_longer_range_reaches_into_the_next_zone(tmp_path):
    pike = ITEMS.replace("varja: {name: värjan,", "varja: {name: värjan, range: far,")
    table = _fight(tmp_path, [15, 3], items=pike)
    result = table.say("jag slår vakten med värjan", seat="Ada")
    assert "Ada träffade vakten med värjan" in result.effects
    assert _mode(table).engaged == []  # not in one zone, so not in melee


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
    table = _fight(tmp_path, [1, 2], ring, blocks=ARMED)  # after Ada, by the other way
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


def test_without_zones_the_rule_that_moves_moves_nobody_either(tmp_path):
    ways = ROPE.replace("- place: {target: vem, zone: zone(current)}",
                        "- call: {rule: move, with: {mover: vem, to: zone(current), withdrawing: true}}")
    table = _fight(tmp_path, [], STRID, items=ways, party=WITH_ROPE)
    assert table.choose("rep/dra/vakt", seat="Ada").effects == []
    assert _stands(table)["vakt"] is None


# A lamp that shines on someone from beside them. Its slots are written in the
# order they are read, and a compiled package has them by the alphabet.
LAMP = ITEMS + """\
lykta:
  name: lyktan
  kind: device
  actions:
    - id: lys
      label: "Lys på {{ slot.vem }} från {{ slot.hall }}"
      examples: ["jag lyser på {{ slot.vem }} från {{ slot.hall }}"]
      narration: "Rollpersonen lyser på {{ slot.vem }} från {{ slot.hall }}."
      slots:
        vem: {from: combatants, where: vem != current}
        hall: {from: zones, where: "distance(vem, hall) == 1"}
      cost: {action: 1}
      do:
        - place: {target: current, zone: hall}
"""


def test_a_slot_can_read_one_that_comes_later_in_the_alphabet(tmp_path):
    table = _fight(tmp_path, [], TWO, items=LAMP, party=PARTY.replace("bage, flaska", "bage, lykta"))
    assert [one for one in _menu(table) if one.startswith("lykta")] == [
        "lykta/lys/bo/bro", "lykta/lys/vakt/bro", "lykta/lys/ek/dack", "lykta/lys/ek/kaj"]
    table.choose("lykta/lys/ek/dack", seat="Ada")
    assert _stands(table)["ada"] == "dack"


SHORT_ROPE = ROPE.replace("      cost: {action: 1}\n      do:\n        - place:", """\
      legal_when: {for_kort: "distance(current, vem) <= 1"}
      cost: {action: 1}
      do:
        - place:""")
WORDS = """\
schema: galdr/lang@1
locale: sv-SE
override: {reason_words.for_kort: "repet är för kort"}
"""


def test_a_device_gives_a_reason_in_the_games_own_words(tmp_path):
    assert SHORT_ROPE != ROPE
    path = _path(tmp_path, encounter=ZONED.replace("zone: bro}", "zone: dack}"),
                 items=SHORT_ROPE, party=WITH_ROPE)
    with pytest.raises(PackageError) as stopped:
        load_package(path)
    assert any("reason_words.for_kort" in issue.message for issue in stopped.value.issues)
    (path / "lang").mkdir(exist_ok=True)
    (path / "lang" / "sv-SE.yaml").write_text(WORDS, encoding="utf-8")
    table = Table(path)
    _force(table.engine, FACES)
    table.choose("anfall", seat="Ada")
    assert "rep/dra/vakt" not in _menu(table) and "rep/dra/bo" in _menu(table)
    said = table.say("jag drar vakten till mig med repet", seat="Ada")
    assert _asked(said) == "Det går inte just nu: repet är för kort. Gå till landgången först."


@pytest.mark.parametrize(("old", "new"), [
    ("zone: zone(current)}", "zone: none}"),
    ("zone: zone(current)}", "zone: \"if vem == current then none else zone(current)\"}"),
    ("target: vem,", "target: none,"),
    ("b: vem}", "b: \"if vem == current then vem else none\"}"),
])
def test_a_device_cannot_move_nobody_or_to_nowhere(tmp_path, old, new):
    assert old in ROPE
    with pytest.raises(PackageError) as stopped:
        load_package(_path(tmp_path, encounter=ZONED, party=WITH_ROPE, items=ROPE.replace(old, new)))
    [issue] = stopped.value.issues
    assert "can be none, and it has to name" in issue.message and issue.file == "content/items.yaml"


def test_an_effect_that_names_nobody_says_so_when_it_is_played(tmp_path):
    table = _fight(tmp_path, [])
    ctx = table.engine.rules.context(table.state, "start", speaker="ada")
    nobody = Effect.model_validate({"engage": {"a": "'ada'", "b": "none"}})
    with pytest.raises(EffectError, match="'none' is nobody, and an effect needs someone"):
        run([nobody], ctx, Frame(RULE))


def test_moving_and_melee_stand_in_no_scene(tmp_path):
    for effect in ("place: {target: ada, zone: kaj}", "engage: {a: ada, b: bo}"):
        start = START.replace("[{heal: {amount: 5, target: bo}}]", f"[{{{effect}}}]")
        assert start != START
        with pytest.raises(PackageError) as stopped:
            load_game(_path(tmp_path / effect[:5], encounter=ZONED, start=start))
        name = effect.partition(":")[0]
        assert any(f"{name} stands in a ruleset's rules" in issue.message
                   for issue in stopped.value.issues), [i.message for i in stopped.value.issues]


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
    ("{party: kaj}", "{party: none}", "party 'none' can be none, and it has to name"),
    ("{ref: vakt, zone: bro}", "{ref: vakt, zone: \"if flag.slut then 'bro' else none\"}",
     "can be none, and it has to name"),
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
    ({"items": ITEMS.replace("name: flaskan\n", "name: flaskan\n  range: far\n")},
     ("only a weapon has category, ability, damage, damage_type, ranged, range, "
      "attack_bonus and damage_bonus")),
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


def test_two_who_answer_to_the_same_word_are_warned_of(tmp_path):
    encounter = TWO.replace("name: Ek,", "name: Ek, spoken_aliases: [vakten, sergeanten],")
    path = _path(tmp_path, encounter=encounter)
    warned = [one for one in lint(load_package(path).package) if "is asked which" in one]
    assert warned == [("encounter strid: vakt and ek are both called 'vakten', so a player who says "
                       "it is asked which")]


def test_bands_need_to_say_which_one_a_weapon_has_by_itself(house):
    with pytest.raises(PackageError) as stopped:
        house("ruleset.yaml", ("weapon_range: {melee: engaged, ranged: far}\n", ""))
    assert any("range_bands and weapon_range come together" in issue.message
               for issue in stopped.value.issues)


# -- the ruleset's own cases ----------------------------------------------------------


CASE = {
    "name": "someone moves", "rule": "move",
    "zones": {"kaj": ["bro"], "bro": ["kaj"]},
    "actors": {"p": {"is_pc": True, "hp": 9, "hp_max": 9, "zone": "kaj", "engaged": ["t"]},
               "t": {"is_pc": False, "hp": 9, "hp_max": 9, "zone": "kaj"}},
    "with": {"mover": "p", "to": "'bro'", "withdrawing": False},
    "expect": {"p.zone": "bro"},
}


def _case(**changes: object) -> RuleCase:
    return RuleCase.model_validate({**CASE, **changes})


@pytest.mark.parametrize(("changes", "message"), [
    ({"zones": {"kaj": ["bro"], "bro": []}}, "bro is not another zone that names kaj back"),
    ({"zones": {"kaj": ["kaj", "bro"], "bro": ["kaj"]}}, "kaj is not another zone"),
    ({"zones": {"kaj": ["bro"], "bro": ["kaj", "t"], "t": ["bro"]}}, "t is both a zone and an actor"),
    ({"actors": {**CASE["actors"], "t": {**CASE["actors"]["t"], "zone": "bro"}}},
     "p and t are engaged and stand in no zone together"),
])
def test_a_case_whose_zones_do_not_fit_is_no_case(changes, message):
    with pytest.raises(ValueError, match=message):
        _case(**changes)


def test_a_case_names_only_parts_of_a_turn_that_there_are():
    ruleset = load_ruleset("srd521@1.0.0")
    tests = rule_cases(ruleset)
    assert check_rule_case(ruleset, tests, _case()) == []
    actors = {**CASE["actors"], "t": {**CASE["actors"]["t"], "budget": {"reactions": 1}}}
    assert check_rule_case(ruleset, tests, _case(actors=actors)) == [
        "a turn has no reactions in the ruleset"]
