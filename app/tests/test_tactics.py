"""Tactics tables: what those no player plays do on their turns, and what they never do."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.pkg.compiler import load_package
from galdr.pkg.loader import PackageError
from galdr.services.mock_service import MockAIService
from galdr.story import runner

from tests.small_game import Table
from tests.test_combat import BLOCKS, FACES, STRID, _path
from tests.test_encounters import _force
from tests.test_zones import ZONED, _mode, _stands

SHIP = Path(__file__).resolve().parents[2] / "packages" / "games" / "fixture_ship"
# A guard with a sword and a bow who acts by the game's own table.
GUARD = BLOCKS.replace(
    "ac: 13,", "ac: 13, items: [varja, bage], abilities: {dexterity: 10}, tactics: vaktens,")
SWORD = "target: {pick: lowest_hp}, do: [{action: attack, item: varja}]"


def _tabled(tmp_path: Path, rows: str, *, encounter: str = STRID, blocks: str = GUARD,
            table: str = "vaktens") -> Path:
    """A package whose guard acts by the rows given, one per line."""
    path = _path(tmp_path, encounter=encounter, blocks=blocks)
    lines = "".join(f"    - {{{row}}}\n" for row in rows.splitlines())
    (path / "content" / "tactics.yaml").write_text(
        f"schema: galdr/tactics@2\n{table}:\n  rows:\n{lines}", encoding="utf-8")
    return path


def _round(path: Path, faces: list[int], *, ada: int = 10, bo: int = 10) -> tuple[Table, list[str]]:
    """Ada and Bo pass their turns; the table, and what the guard then did."""
    table = Table(path)
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall", seat="Ada")
    table.state.party["ada"].hp, table.state.party["bo"].hp = ada, bo
    table.choose("pass_turn", seat="Ada")
    return table, table.choose("pass_turn", seat="Bo").effects


@pytest.mark.parametrize(("pick", "ada", "bo", "faces", "struck"), [
    ("lowest_hp", 9, 4, [], "Bo"),
    ("highest_hp", 9, 4, [], "Ada"),
    ("lowest_hp", 7, 7, [2], "Bo"),
    ("any", 9, 4, [1], "Ada"),
    ("nearest", 9, 4, [2], "Bo"),
])
def test_a_row_picks_its_target_and_draws_between_equals(tmp_path, pick, ada, bo, faces, struck):
    path = _tabled(tmp_path, SWORD.replace("lowest_hp", pick))
    _, told = _round(path, [*faces, 2], ada=ada, bo=bo)
    assert told == [f"vakten missade {struck} med värjan"]


def test_the_rows_are_tried_from_the_top(tmp_path):
    rows = ("when: mode.round > 1, " + SWORD + "\n"
            "when: 'any(e in enemies: e.hp < 5)', target: {pick: any, among: target.hp < 5}, "
            "do: [{action: attack, item: bage}]\n"
            "do: [{action: dodge}]")
    _, told = _round(_tabled(tmp_path / "a", rows), [2], bo=4)
    assert told == ["vakten missade Bo med bågen"]
    table, told = _round(_tabled(tmp_path / "b", rows), [])
    assert not any("missade" in line for line in told)
    assert [one.id for one in _mode(table).combatants["vakt"].conditions] == ["dodging"]


def test_a_row_whose_actions_cannot_be_done_is_passed_over(tmp_path):
    # The sword does not reach from the gangway to the quay; the bow does.
    rows = SWORD + "\ntarget: {pick: lowest_hp}, do: [{action: attack, item: bage}]"
    table, told = _round(_tabled(tmp_path, rows, encounter=ZONED), [2], bo=4)
    assert told == ["vakten missade Bo med bågen"]
    assert _stands(table)["vakt"] == "bro"


def test_someone_no_row_fits_does_nothing_and_draws_nothing(tmp_path):
    table, told = _round(_tabled(tmp_path, SWORD, encounter=ZONED), [])
    assert told == [] and _mode(table).round == 2


def test_a_target_nothing_can_be_done_to_is_not_picked(tmp_path):
    # Bo is the weaker, but the sword reaches only Ada, who stands on the gangway too.
    path = _tabled(tmp_path, SWORD, encounter=ZONED)
    table = Table(path)
    _force(table.engine, [*FACES, 2])
    table.choose("anfall", seat="Ada")
    table.state.party["bo"].hp = 3
    table.choose("move/bro", seat="Ada")
    table.choose("pass_turn", seat="Ada")
    assert table.choose("pass_turn", seat="Bo").effects == ["vakten missade Ada med värjan"]


STEPS = ("target: {pick: lowest_hp}, do: [{action: move, toward: zone(target)}, "
         "{action: attack, item: varja}]")


def test_the_steps_of_a_row_are_taken_in_order_as_far_as_they_go(tmp_path):
    table, told = _round(_tabled(tmp_path / "a", STEPS, encounter=ZONED), [2], bo=4)
    assert _stands(table)["vakt"] == "kaj" and told[-1] == "vakten missade Bo med värjan"
    # Two steps away it gets half way, and the blow is left out.
    far = ZONED.replace("zone: bro}", "zone: dack}")
    table, told = _round(_tabled(tmp_path / "b", STEPS, encounter=far), [], bo=4)
    assert _stands(table)["vakt"] == "bro" and not any("missade" in line for line in told)
    # Next to him it has nowhere to go, and strikes.
    near = ZONED.replace("zone: bro}", "zone: kaj}")
    table, told = _round(_tabled(tmp_path / "c", STEPS, encounter=near), [2], bo=4)
    assert _stands(table)["vakt"] == "kaj" and told == ["vakten missade Bo med värjan"]


def test_a_step_can_have_a_condition_of_its_own(tmp_path):
    rows = STEPS.replace("toward: zone(target)}", "toward: zone(target), when: target.hp > 5}")
    table, _ = _round(_tabled(tmp_path, rows, encounter=ZONED), [], bo=5, ada=4)
    assert _stands(table)["vakt"] == "bro"


def test_a_table_can_name_a_zone_to_make_for(tmp_path):
    rows = "when: current.hp < 5, do: [{action: withdraw, toward: \"'dack'\"}, {action: move, toward: \"'dack'\"}]"
    path = _tabled(tmp_path, rows, encounter=ZONED)
    table = Table(path)
    _force(table.engine, FACES)
    table.choose("anfall", seat="Ada")
    _mode(table).combatants["vakt"].hp = 2
    table.choose("pass_turn", seat="Ada")
    table.choose("pass_turn", seat="Bo")
    assert _stands(table)["vakt"] == "dack"


def test_a_creature_felled_on_its_way_does_not_strike(tmp_path, monkeypatch):
    # What fells it, such as a blow as it leaves a melee, is put in by hand.
    take, spent = runner._take, []

    def fall(ctx, choice):
        take(ctx, choice)
        spent.append(choice.name)
        if choice.name == "move":
            ctx.state.mode.combatants["vakt"].hp = 0

    monkeypatch.setattr(runner, "_take", fall)
    table, _ = _round(_tabled(tmp_path, STEPS, encounter=ZONED), [], bo=4)
    assert spent == ["pass_turn", "pass_turn", "move"] and table.state.mode is None


# -- several attacks in one action ----------------------------------------------------


TWICE = GUARD.replace("tactics: vaktens,", "multiattack: [varja, varja], tactics: vaktens,")


def test_a_creature_with_several_attacks_makes_them_all_at_one_target(tmp_path):
    rows = "target: {pick: lowest_hp}, do: [{action: multiattack}]"
    # 15 hits for 3, then 2 misses.
    table, told = _round(_tabled(tmp_path, rows, blocks=TWICE), [15, 3, 2], bo=9)
    assert told[0].startswith("vakten träffade Bo med värjan") and told[-1] == \
        "vakten missade Bo med värjan"
    assert table.state.party["bo"].hp == 6


def test_the_attacks_left_when_the_target_falls_are_lost(tmp_path):
    rows = "target: {pick: lowest_hp}, do: [{action: multiattack}]"
    table, told = _round(_tabled(tmp_path, rows, blocks=TWICE), [15, 8], bo=2)
    assert table.state.party["bo"].hp == 0 and sum("värjan" in line for line in told) == 1


def test_a_creature_without_several_attacks_never_makes_them(tmp_path):
    rows = "target: {pick: lowest_hp}, do: [{action: multiattack}]"
    assert _round(_tabled(tmp_path, rows), [])[1] == []


# -- both sides ----------------------------------------------------------------------


ALLY = BLOCKS + ("hesa: {name: Hesa, side: party, hp: {fixed: 9}, ac: 12, items: [varja], "
                 "abilities: {dexterity: 10}, initiative: {fixed: 3}, tactics: vaktens}\n")
BESIDE = STRID.replace("  - {ref: vakt}\n", "  - {ref: vakt}\n  - {ref: vakt, id: ek, name: Ek}\n"
                       "  - {ref: hesa}\n")


def test_someone_on_the_partys_side_strikes_only_the_other_side(tmp_path):
    path = _tabled(tmp_path, SWORD, encounter=BESIDE, blocks=ALLY)
    for seed in range(4):
        table = Table(path)
        _force(table.engine, [*FACES, 1 + seed % 2, 2])
        table.choose("anfall", seat="Ada")
        table.choose("pass_turn", seat="Ada")
        told = table.choose("pass_turn", seat="Bo").effects
        assert told == [f"Hesa missade {('vakten', 'Ek')[seed % 2]} med värjan"]


def test_an_opponent_can_pick_someone_on_the_partys_side(tmp_path):
    blocks = ALLY.replace("ac: 13,", "ac: 13, items: [varja], abilities: {dexterity: 10}, "
                          "tactics: vaktens,")
    path = _tabled(tmp_path, SWORD, encounter=BESIDE.replace(
        "  - {ref: vakt, id: ek, name: Ek}\n", ""), blocks=blocks)
    table = Table(path)
    _force(table.engine, [*FACES, 2, 2])
    table.choose("anfall", seat="Ada")
    _mode(table).combatants["hesa"].hp = 1
    table.choose("pass_turn", seat="Ada")
    assert table.choose("pass_turn", seat="Bo").effects == [
        "vakten missade Hesa med värjan", "Hesa missade vakten med värjan"]


# -- draws and what the menu allows ----------------------------------------------------


def _evening(path: Path, seed: int) -> list[str]:
    """What an encounter tells when both characters pass every turn, on a session's own dice."""
    table = Table(path, seed=seed)
    table.choose("anfall", seat="Ada")
    told: list[str] = []
    while table.state.mode is not None:
        told += table.choose("pass_turn", seat=table.state.mode.seat).effects
    return told


def test_the_same_seed_gives_the_same_moves_on_both_sides(tmp_path):
    rows = "target: {pick: any}, do: [{action: attack}]"
    path = _tabled(tmp_path, rows, encounter=BESIDE, blocks=ALLY.replace(
        "ac: 13,", "ac: 13, items: [varja, bage], abilities: {dexterity: 10}, tactics: vaktens,"))
    evenings = [_evening(path, seed) for seed in range(1, 7)]
    assert evenings == [_evening(path, seed) for seed in range(1, 7)]
    assert len({tuple(one) for one in evenings}) > 1


def test_nobody_does_what_is_not_on_its_menu(tmp_path, monkeypatch):
    """Every move taken is one the menu gave right then, with nothing barring it."""
    rows = "target: {pick: any}, do: [{action: multiattack}, {action: attack}]\n" + STEPS
    path = _tabled(tmp_path, rows, encounter=ZONED.replace("  - {ref: vakt, zone: bro}\n", (
        "  - {ref: vakt, zone: dack}\n  - {ref: vakt, id: ek, name: Ek, zone: bro}\n"
        "  - {ref: hesa, zone: kaj}\n")), blocks=ALLY.replace(
            "ac: 13,", "ac: 13, items: [varja, bage], abilities: {dexterity: 10}, "
            "multiattack: [bage, bage], tactics: vaktens,"))
    take, taken = runner._take, []

    def watched(ctx, choice):
        fight = ctx.state.mode
        actor = fight.order[fight.turn]
        if actor not in ctx.state.party:
            open_ = {one.id for one in runner._open(ctx, "npc_actions") if not one.reason}
            assert choice.id in open_
            taken.append(choice.name)
        take(ctx, choice)

    monkeypatch.setattr(runner, "_take", watched)
    for seed in range(1, 9):
        _evening(path, seed)
    assert set(taken) == {"attack", "multiattack", "move"}


def test_the_fight_at_the_rail_is_steered_by_tables_and_no_model_picks_a_move(monkeypatch):
    package = load_package(SHIP).package
    assert {block.tactics for block in package.statblocks.values()} == set(package.tactics)

    class Silent(MockAIService):
        """A matcher that must not be asked."""

        async def generate_text(self, messages, **kwargs):
            raise AssertionError("a model was asked in the fight")

    steered, planned = [], runner.plan

    def followed(ctx, actor, table, *rest):
        steered.append((actor, *(name for name, one in package.tactics.items() if one == table)))
        return planned(ctx, actor, table, *rest)

    monkeypatch.setattr(runner, "plan", followed)
    fights = []
    for _ in range(2):
        table = Table(SHIP, intent=Silent(), seed=5)
        table.say("Vi går till däcket", seat="Hanna")
        steered.clear()
        told = len(table.ai.requests)
        table.choose("mota_tullen", seat="Hanna")
        turns = 1
        while table.state.mode is not None:
            table.choose("pass_turn", seat="Hanna")
            turns += 1
        # The narrator is asked once a turn, for words, and nobody else is.
        assert len(table.ai.requests) - told == turns
        fights.append((list(steered), table.state.current_node_id, table.state.pc("hanna").hp))
    # Whoever falls before its first turn gets none, so not all three need to be there.
    assert set(fights[0][0]) <= {
        ("styrman", "styrman"), ("tullare_1", "tullare"), ("tullare_2", "tullare")}
    assert {name for _, name in fights[0][0]} == {"styrman", "tullare"}
    assert fights[0] == fights[1]


def test_a_game_can_replace_the_rulesets_own_table(tmp_path):
    blocks = GUARD.replace(", tactics: vaktens", "")
    plain = _path(tmp_path / "a", blocks=blocks)
    assert "missade" in _round(plain, [1, 1, 2])[1][0]
    own = _tabled(tmp_path / "b", "do: [{action: dodge}]", blocks=blocks, table="default")
    assert _round(own, [])[1] == ["vakten är nu på sin vakt"]


# -- what the compiler refuses ----------------------------------------------------------


@pytest.mark.parametrize(("rows", "message"), [
    ("do: [{action: fly}]", "the action for someone no player plays 'fly' does not exist."),
    ("do: [{action: attack}]", "attack is aimed at someone, so the row needs a target."),
    ("do: [{action: move}]", "move goes to a zone, so the step says toward which."),
    ("target: {pick: any}, do: [{action: attack, toward: zone(target)}]", "attack goes to no zone."),
    ("do: [{action: dodge, item: varja}]", "dodge is done with no item."),
    ("target: {pick: any}, do: [{action: attack, item: spjut}]", "the item 'spjut' does not exist."),
    ("target: {pick: any}, do: [{action: attack, item: flaska}]",
     "nobody who acts by vaktens carries 'flaska'."),
    ("do: [{action: move, toward: \"'mast'\"}]", "mast"),
    ("when: target.hp > 2, do: [{action: dodge}]", "target"),
    ("target: {pick: weakest}, do: [{action: dodge}]", "pick"),
])
def test_a_row_that_cannot_be_played_is_refused(tmp_path, rows, message):
    with pytest.raises(PackageError) as caught:
        load_package(_tabled(tmp_path, rows, encounter=ZONED))
    assert any(message in issue.message and issue.file == "content/tactics.yaml"
               for issue in caught.value.issues), caught.value.issues


@pytest.mark.parametrize(("blocks", "message"), [
    (GUARD.replace("tactics: vaktens", "tactics: vaktans"),
     "the tactics table 'vaktans' does not exist."),
    (GUARD.replace("tactics: vaktens", "multiattack: [klo], tactics: vaktens"),
     "'klo' is not one of the weapons in the block's items."),
])
def test_a_stat_block_names_what_there_is(tmp_path, blocks, message):
    with pytest.raises(PackageError, match=message):
        load_package(_tabled(tmp_path, SWORD, blocks=blocks))


@pytest.mark.parametrize(("change", "message"), [
    (("tactics: default", "tactics: defualt"), "the tactics table 'defualt' does not exist."),
    (("while: current.can_act", "while: current.can_fly"), "can_fly"),
])
def test_a_mode_names_a_table_and_conditions_that_exist(house, change, message):
    with pytest.raises(PackageError, match=message):
        house("modes/combat.yaml", change)
