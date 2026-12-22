"""Zones: who stands where, what reaches whom, and what leaving a melee costs.

The rules have their own cases in ``srd521/tests/rules.yaml``; here they are
played from what a player says to what the narrator is told.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.state import EncounterState, GameState
from galdr.pkg.compiler import load_package
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import Zone
from galdr.rules import spatial

from tests.small_game import Table
from tests.test_combat import BLOCKS, FACES, ITEMS, PARTY, STRID, _path
from tests.test_encounters import _force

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
