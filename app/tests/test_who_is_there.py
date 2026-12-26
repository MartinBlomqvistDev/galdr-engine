"""Combatants whose place in an encounter depends on the state of the game (``when``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.core.saves import CheckpointError
from galdr.pkg.compiler import load_package
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.prove.playtest import run_tests
from galdr.prove.standing import EVERYWHERE, minded
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.trials import try_encounters

from tests.small_game import Table
from tests.test_combat import ARMED, BLOCKS, FACES, STRID, _menu, _path
from tests.test_encounters import _force
from tests.test_zones import ZONED

# Two guards, and the second one is there only when the game says so.
SECOND = "  - {ref: vakt, id: bror, name: hans bror, when: flag.bror}\n"
TWO = STRID.replace("  - {ref: vakt}\n", "  - {ref: vakt}\n" + SECOND)
STATE = ("flags: {slut: {type: bool, default: false}, bror: {type: bool, default: %s}}\n"
         "counters: {varv: {start: 0, min: 0, max: 9}}\n")
ALWAYS, NEVER = STATE % "true", STATE % "false"
# What a clock does with somebody who may not be there.
CLOCK = """\
clock:
  on_round_start:
    - %s
    - add: {counter.varv: 1}
exits:
"""


def _begun(tmp_path: Path, state: str, encounter: str = TWO, **files: str) -> Table:
    table = Table(_path(tmp_path, encounter=encounter, state=state, **files))
    _force(table.engine, [*FACES, *[10] * 40])
    table.choose("anfall", seat="Ada")
    return table


def _varv(table: Table) -> object:
    return table.engine.rules.book.store.read(table.state, "counter.varv")


def test_who_is_in_a_fight_is_decided_by_the_state_as_it_begins(tmp_path):
    both = _begun(tmp_path / "a", ALWAYS)
    assert list(both.state.mode.combatants) == ["ada", "bo", "vakt", "bror"]
    assert {"attack/varja/vakt", "attack/varja/bror"} <= set(_menu(both))

    one = _begun(tmp_path / "b", NEVER)
    assert list(one.state.mode.combatants) == ["ada", "bo", "vakt"]
    assert sorted(one.state.mode.order) == ["ada", "bo", "vakt"]
    assert not any("bror" in choice for choice in _menu(one))
    # What the flag becomes afterwards lets nobody in or out.
    one.engine.rules.book.store.write(one.state, "flag.bror", True, None)
    one.choose("pass_turn", seat="Ada")
    assert list(one.state.mode.combatants) == ["ada", "bo", "vakt"]


def test_the_model_is_told_only_of_those_who_are_there(tmp_path):
    def told(where: str, state: str) -> str:
        table = Table(_path(tmp_path / where, encounter=TWO, state=state, blocks=ARMED))
        table.choose("anfall", seat="Ada")
        while table.state.mode is not None and table.state.mode.round < 3:
            table.choose("pass_turn", seat=table.state.mode.seat)
        return "\n".join(message["content"] for request in table.ai.requests
                         for message in request).lower()

    assert "hans bror" in told("a", ALWAYS)
    alone = told("b", NEVER)
    assert "vakten" in alone and "bror" not in alone


def test_the_fight_is_won_when_those_who_are_there_are_down(tmp_path):
    def struck(where: str, state: str) -> Table:
        table = Table(_path(tmp_path / where, encounter=TWO, state=state,
                            blocks=BLOCKS.replace("fixed: 7", "fixed: 1")))
        _force(table.engine, [*FACES, 19, 8, *[10] * 40])  # she hits, for all of eight
        table.choose("anfall", seat="Ada")
        table.choose("attack/varja/vakt", seat="Ada")
        return table

    assert struck("a", NEVER).state.mode is None
    assert struck("b", ALWAYS).state.mode is not None


def test_a_fight_with_no_opponent_left_is_won_as_it_begins(tmp_path):
    alone = STRID.replace("{ref: vakt}", "{ref: vakt, when: flag.bror}")
    table = Table(_path(tmp_path, encounter=alone, state=NEVER))
    _force(table.engine, [*FACES, *[10] * 40])
    result = table.choose("anfall", seat="Ada")
    assert not result.error and table.state.mode is None
    assert table.engine.rules.scene_refs[table.state.current_node_id] == "kvall1/efter"
    assert table.engine.rules.book.store.read(table.state, "flag.slut", None) is True
    hint = ("encounter strid: everyone on the hostile side has a when, and when none of them hold "
            "the party has won a fight at once")
    for where, encounter, hinted in (("a", alone, True), ("b", TWO, False)):
        path = _path(tmp_path / where, encounter=encounter, state=NEVER)
        assert (hint in lint(load_package(path).package)) is hinted


def test_nobody_absent_takes_a_place_in_a_zone(tmp_path):
    zoned = ZONED.replace("  - {ref: vakt, zone: bro}\n", "  - {ref: vakt, zone: bro}\n"
                          "  - {ref: vakt, id: bror, name: Ek, zone: kaj, when: flag.bror}\n")
    assert zoned != ZONED
    here = _begun(tmp_path / "a", ALWAYS, zoned).state.mode.combatants
    assert here["bror"].zone == "kaj" and here["vakt"].zone == "bro"
    away = _begun(tmp_path / "b", NEVER, zoned).state.mode.combatants
    assert "bror" not in away and away["vakt"].zone == "bro"


@pytest.mark.parametrize("effect", [
    "apply: {target: \"'bror'\", condition: prone}",
    "remove: {target: \"'bror'\", condition: prone}",
    ("call: {rule: apply_damage, with: {target: \"'bror'\", amount: 2, type: \"'fire'\", "
     "crit: false, nonlethal: false}}"),
    "{if: \"has('bror', 'prone')\", then: [{exit: timeout}]}",
    "{if: \"not has('bror', 'prone')\", then: [{exit: timeout}]}",
])
def test_what_names_somebody_absent_does_nothing_and_the_fight_goes_on(tmp_path, effect):
    clocked = TWO.replace("exits:\n", CLOCK % effect)
    table = _begun(tmp_path / "a", NEVER, clocked)
    assert table.state.mode is not None and _varv(table) == 1
    # Everything after it was done, and with him there it does what it says.
    there = _begun(tmp_path / "b", ALWAYS, clocked)
    if effect.startswith("apply"):
        assert [one.id for one in there.state.mode.combatants["bror"].conditions] == ["prone"]
    elif effect.startswith("call"):
        assert there.state.mode.combatants["bror"].hp == 5
    elif "not has" in effect:
        assert there.state.mode is None


def test_the_state_of_the_game_can_ask_who_is_there(tmp_path):
    asks = CLOCK % "{if: \"'bror' in combatants\", then: [{add: {counter.varv: 5}}]}"
    clocked = TWO.replace("exits:\n", asks)
    assert _varv(_begun(tmp_path / "a", ALWAYS, clocked)) == 6
    assert _varv(_begun(tmp_path / "b", NEVER, clocked)) == 1


def test_a_saved_fight_keeps_who_is_in_it(tmp_path):
    for where, state, later in (("a", NEVER, True), ("b", ALWAYS, False)):
        table = _begun(tmp_path / where, state)
        there = list(table.state.mode.combatants)
        table.engine.rules.book.store.write(table.state, "flag.bror", later, None)
        saved = type(table.state).model_validate_json(table.state.model_dump_json())
        table.engine.resume(saved)
        assert list(saved.mode.combatants) == there
        # The one who is always in it cannot be missing.
        del saved.mode.combatants["vakt"]
        with pytest.raises(CheckpointError, match="with other combatants"):
            table.engine.resume(saved)


def test_a_condition_that_cannot_be_read_as_a_fight_begins_is_stopped(tmp_path):
    def issue(when: str) -> tuple[str, str]:
        path = _path(tmp_path / when.partition(" ")[0],
                     encounter=TWO.replace("when: flag.bror", f"when: \"{when}\""), state=NEVER)
        with pytest.raises(PackageError) as stopped:
            load_package(path)
        [found] = stopped.value.issues
        return found.file, found.message

    file, message = issue("flag.bor")
    assert file == "encounters/strid.yaml" and "flag.bor" in message
    assert "mode.round" in issue("mode.round > 1")[1]
    assert issue("counter.varv")[0] == "encounters/strid.yaml"


def test_the_walk_keeps_the_hit_points_that_decide_who_is_there(tmp_path):
    for where, when, kept in (("a", "any(one in party: one.hp < 3)", {EVERYWHERE: (True, False)}),
                              ("b", "flag.bror", {})):
        path = _path(tmp_path / where, encounter=TWO.replace("flag.bror", f'"{when}"'), state=NEVER)
        assert minded(open_table(path)[0]) == kept


def test_a_trial_is_fought_by_those_its_state_lets_in(tmp_path):
    path = _path(tmp_path, encounter=TWO, state=NEVER, blocks=ARMED)
    (path / "proofs.yaml").write_text(
        "schema: galdr/proofs@2\nencounters: {strid: [{persona: slar, runs: 40}, "
        "{persona: slar, runs: 40, state: {flag.bror: true}}]}\n"
        "personas: {slar: {rows: [{target: {pick: lowest_hp}, do: [{action: attack}]}]}}\n",
        encoding="utf-8")
    checked, game = open_table(path)
    alone, both = try_encounters(checked, ProofEngine(game))
    assert not alone.failed and not both.failed
    assert alone.exits["victory"] > both.exits["victory"]


def test_a_line_test_that_places_somebody_absent_says_so(tmp_path):
    path = _path(tmp_path, encounter=TWO, state=NEVER)
    (path / "tests").mkdir(exist_ok=True)
    case = ("  - {encounter: strid, actor: ada, text: jag slår vakten med värjan, hp: {bror: 1}, "
            "%sexpect: attack/varja/vakt}\n")
    (path / "tests" / "intents.yaml").write_text(
        "schema: galdr/intents@2\ncombat:\n" + case % "" + case % "state: {flag.bror: true}, ",
        encoding="utf-8")
    [offline] = run_tests(*open_table(path)).matchers
    assert (offline.combat, offline.combat_right) == (2, 1)
    [problem] = offline.problems
    assert "bror is not in the encounter strid with the state the line gives" in problem
