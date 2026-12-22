"""What a game adds to its encounter: a clock, actions of its own, and exits only it has."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.pkg.compiler import load_package
from galdr.pkg.expressions import ENCOUNTER_EFFECTS, GAME_EFFECTS, RULE_EFFECTS
from galdr.pkg.loader import PackageError
from galdr.prove.playtest import run_tests
from galdr.prove.random_walker import play_at_random
from galdr.prove.report import Report, render, report
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.walker import Limits, Walk, walk
from galdr.rules.conditions import has
from galdr.rules.effects import REGISTRY
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.story import runner

from tests.small_game import Table, spoken
from tests.test_combat import BLOCKS, CAST, FACES, STRID, _path
from tests.test_encounters import _force, _menu
from tests.test_zones import ALONE, YARD, ZONED

VERA = CAST + "vera: {name: Vera, voice: narrator}\n"
STATE = """\
flags:
  slut: {type: bool, default: false}
  strom: {type: bool, default: true}
  vem: {type: actor, default: none}
counters:
  varme: {start: 0, min: 0, max: 9}
"""
CLOCK = """\
clock:
  on_round_start:
    - if: mode.round >= 2
      then: [{add: {counter.varme: 1}}]
    - line: {cast: vera, text: "{{ 5 - mode.round }} varv kvar."}
"""
ACTION = """\
extra_actions:
  - id: nodstopp
    label: Dra i nödstoppet
    examples: [jag drar i nödstoppet]
    narration: Rollpersonen drar i nödstoppet.
    cost: {action: 1}
    check: {use: ability_check, ability: dexterity, dc: 13}
    outcomes:
      success: [{set: {flag.vem: current}}, {exit: stoppad}]
      failure: [{line: {cast: vera, text: "{{ current.name }}, hårdare!"}}]
"""
# However it ends, it cannot be begun again.
ONCE = STRID.replace("goto: kvall1/start", "goto: kvall1/efter")
AFTER = "title: Efteråt\nlocation: dit\nactions:\n  - {id: vila, label: Vila}\n"
STOPPED = STRID + "  stoppad: {goto: kvall1/efter, do: [{line: {cast: vera, text: Nu står den.}}]}\n"


def _with(*parts: str, encounter: str = STOPPED) -> str:
    """The encounter with more parts before its exits."""
    return encounter.replace("exits:\n", "".join(parts) + "exits:\n")


def _game(tmp_path: Path, *parts: str, encounter: str = STOPPED, **files: str) -> Path:
    """The combat tests' game, where Vera can speak, with more in its encounter."""
    return _path(tmp_path, encounter=_with(*parts, encounter=encounter),
                 **{"state": STATE, "cast": VERA, **files})


def _begun(path: Path, faces: list[int] | None = None) -> Table:
    table = Table(path)
    _force(table.engine, [*FACES, *(faces or [])])
    return table


def _value(table: Table, path: str):
    """What a flag or a counter holds."""
    return table.engine.rules.book.store.read(table.state, path)


def test_every_effect_a_fight_may_hold_can_be_played():
    assert set(REGISTRY) >= ENCOUNTER_EFFECTS | RULE_EFFECTS
    assert ENCOUNTER_EFFECTS >= GAME_EFFECTS


def test_an_own_action_with_a_check_that_cannot_be_played_is_refused(tmp_path):
    contest = ACTION.replace("{use: ability_check, ability: dexterity, dc: 13}",
                             "{use: contest, ability: dexterity}")
    assert contest != ACTION
    with pytest.raises(PackageError, match="action 'nodstopp': a contest needs actors"):
        Table(_game(tmp_path, contest, encounter=STOPPED))


@pytest.mark.parametrize("condition", [
    "zone(flag.vem) == zone(current)", "has(flag.vem, 'prone')", "mod(flag.vem, 'dexterity') > 0",
    "distance(current, flag.vem) == 0", "engaged_with(current, flag.vem)"])
def test_a_condition_on_a_flag_that_names_nobody_does_not_hold(tmp_path, condition):
    action = ACTION.replace("    cost:", f'    available_when: "{condition}"\n    cost:')
    table = Table(_game(tmp_path, action, encounter=STOPPED))
    begun = table.choose("anfall", seat="Ada")
    assert not begun.error and table.state.mode is not None and "nodstopp" not in _menu(begun)


# -- the clock ---------------------------------------------------------------------


def test_the_clock_says_its_line_and_runs_its_effects_as_each_round_begins(tmp_path):
    table = _begun(_game(tmp_path, CLOCK, encounter=STRID))
    said, heat = [], []
    result = table.choose("anfall", seat="Ada")
    while True:
        said.append([text for speaker, text in spoken(result) if speaker == "Vera"])
        heat.append(_value(table, "counter.varme"))
        if table.state.mode is None:
            break
        result = table.choose("pass_turn", seat=table.state.mode.seat)
    # Ada and Bo each pass four times; a round begins on the turn that Bo ends.
    assert said == [["4 varv kvar."], [], ["3 varv kvar."], [], ["2 varv kvar."], [],
                    ["1 varv kvar."], [], []]
    assert heat == [0, 0, 1, 1, 2, 2, 3, 3, 3]


def test_the_clock_can_end_the_encounter_by_an_exit_of_the_games_own(tmp_path):
    clock = """\
clock:
  on_round_start:
    - if: mode.round == 2
      then: [{exit: stoppad}, {set: {flag.strom: false}}]
"""
    table = _begun(_game(tmp_path, clock))
    table.choose("anfall", seat="Ada")
    table.choose("pass_turn", seat="Ada")
    result = table.choose("pass_turn", seat="Bo")
    assert table.state.mode is None and result.left == [("strid", "stoppad")]
    assert table.state.current_node_id.endswith("efter")
    assert _value(table, "flag.strom") is False  # the effects beside an exit run first
    assert ("Vera", "Nu står den.") in spoken(result)


def test_an_encounter_can_end_before_its_first_turn(tmp_path):
    table = _begun(_game(tmp_path, "clock: {on_round_start: [{exit: stoppad}]}\n"))
    result = table.choose("anfall", seat="Ada")
    assert table.state.mode is None and result.left == [("strid", "stoppad")]


@pytest.mark.parametrize(("side", "way"), [("enemies", "victory"), ("party", "defeat")])
@pytest.mark.parametrize("number", [1, 2])
def test_the_clock_can_fell_the_last_of_a_side(tmp_path, monkeypatch, side, way, number):
    clock = f"""\
clock:
  on_round_start:
    - if: mode.round == {number}
      then:
        - for_each:
            in: {side}
            as: one
            do: [{{call: {{rule: apply_damage, with: {{target: one, amount: 40, type: "'fire'", crit: false, nonlethal: false}}}}}}]
"""
    # Whoever would act first stands, and has no turn to take.
    blocks = BLOCKS.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}") \
        if side == "party" else BLOCKS
    acted = []
    monkeypatch.setattr(runner, "_by_table", lambda ctx, how: acted.append(ctx.state.mode.round))
    table = _begun(_game(tmp_path, clock, encounter=STRID, blocks=blocks))
    result = table.choose("anfall", seat="Ada")
    if number == 2:
        table.choose("pass_turn", seat="Ada")
        result = table.choose("pass_turn", seat="Bo")
    assert number not in acted
    assert result.left == [("strid", way)] and table.state.mode is None


def test_the_clock_speaks_after_the_narrator_has_told_what_was_done(tmp_path):
    table = _begun(_game(tmp_path, CLOCK, encounter=STRID))
    for action, seat, line in [("anfall", "Ada", "4 varv kvar."), ("pass_turn", "Ada", None),
                               ("pass_turn", "Bo", "3 varv kvar.")]:
        result = table.choose(action, seat=seat)
        kinds = [segment.source.value for segment in result.segments]
        if line is None:
            assert kinds == ["generated"]
        else:
            assert kinds == ["generated", "authored"] and spoken(result)[-1] == ("Vera", line)


def test_what_the_clock_gives_until_the_end_of_a_turn_ends_with_that_turn(tmp_path):
    clock = """\
clock:
  on_round_start:
    - if: mode.round == 2
      then:
        - for_each:
            in: party
            as: one
            do: [{apply: {target: one, condition: prone, until: turn_end}}]
"""
    table = _begun(_game(tmp_path, clock, encounter=STRID))
    held = table.engine.rules.book.ruleset
    for action, seat, prone in [("anfall", "Ada", []), ("pass_turn", "Ada", []),
                                ("pass_turn", "Bo", ["ada", "bo"]), ("pass_turn", "Ada", ["bo"]),
                                ("pass_turn", "Bo", [])]:
        table.choose(action, seat=seat)
        assert [one for one in ("ada", "bo") if has(held, table.state, one, "prone")] == prone


def test_a_list_of_nobodys_holds_nothing(tmp_path):
    clock = """\
clock:
  on_round_start:
    - for_each: {in: flag.vem.items, as: sak, do: [{apply: {target: flag.vem, condition: prone}}]}
"""
    slots = ACTION.replace("    cost:", "    slots: {sak: {from: flag.vem.items}}\n    cost:")
    begun = Table(_game(tmp_path, clock, slots)).choose("anfall", seat="Ada")
    assert not begun.error and not any("nodstopp" in one for one in _menu(begun))


# -- the encounter's own actions -----------------------------------------------------


def test_an_own_action_stands_last_and_rolls_the_check_of_whoever_acts(tmp_path):
    table = _begun(_game(tmp_path, ACTION), [10, 3, 11])
    begun = table.choose("anfall", seat="Ada")
    assert _menu(begun)[-1] == "nodstopp"
    # Bo has no modifier: 10 against 13 is a failure, and the action is spent.
    table.choose("pass_turn", seat="Ada")
    missed = table.say("jag drar i nödstoppet", seat="Bo")
    assert missed.resolution is not None and missed.resolution.dice is not None
    assert missed.resolution.dice.total == 10 and not missed.resolution.dice.success
    assert ("Vera", "Bo, hårdare!") in spoken(missed)
    assert table.state.mode is not None and table.state.mode.round == 2
    # Ada has 2: 3 fails, and next round 11 is enough.
    assert table.choose("nodstopp", seat="Ada").resolution.dice.total == 5
    table.choose("pass_turn", seat="Bo")
    ended = table.choose("nodstopp", seat="Ada")
    assert ended.resolution.dice.success and ended.left == [("strid", "stoppad")]
    assert _value(table, "flag.vem") == "ada"


def test_the_narrator_is_told_what_the_own_action_means_and_what_the_check_gave(tmp_path):
    table = _begun(_game(tmp_path, ACTION), [10])
    table.choose("anfall", seat="Ada")
    table.choose("nodstopp", seat="Ada")
    assert "Rollpersonen drar i nödstoppet." in table.prompt


def test_an_own_action_is_offered_where_its_conditions_hold(tmp_path):
    away = ACTION.replace("    cost:", "    available_when: zone(current) == 'bro' and flag.strom\n"
                                      "    cost:")
    table = _begun(_game(tmp_path, away, encounter=ZONED + STOPPED.rpartition("}\n  ")[2].join(
        ["  ", ""])))
    menu = _menu(table.choose("anfall", seat="Ada"))
    assert "nodstopp" not in menu
    assert _menu(table.choose("move/bro", seat="Ada"))[-1] == "nodstopp"
    table.engine.rules.book.store.write(table.state, "flag.strom", False)
    assert "nodstopp" not in _menu(table.say("vad kan jag göra?", seat="Ada"))


def test_an_own_action_without_a_cost_leaves_the_turn_on(tmp_path):
    free = """\
extra_actions:
  - id: ropa
    label: Ropa på Vera
    examples: [jag ropar på vera]
    narration: Rollpersonen ropar.
    do: [{add: {counter.varme: 1}}]
"""
    table = _begun(_game(tmp_path, free, encounter=STRID))
    table.choose("anfall", seat="Ada")
    assert _menu(table.choose("ropa", seat="Ada"))[-1] == "ropa"
    assert table.state.mode is not None and table.state.mode.seat == "ada"


def test_an_own_action_can_be_aimed_and_be_barred_with_a_reason(tmp_path):
    aimed = """\
extra_actions:
  - id: tippa
    label: "Tippa lasten över {{ slot.vem }}"
    examples: ["jag tippar lasten över {{ slot.vem }}"]
    narration: "Rollpersonen tippar lasten över {{ slot.vem }}."
    slots: {vem: {from: enemies}}
    legal_when: {held: flag.strom}
    cost: {action: 1}
    do: [{apply: {condition: prone, target: vem}}]
"""
    path = _game(tmp_path, aimed, encounter=STRID)
    table = _begun(path)
    assert _menu(table.choose("anfall", seat="Ada"))[-1] == "tippa/vakt"
    table.engine.rules.book.store.write(table.state, "flag.strom", False)
    told = table.say("jag tippar lasten över vakten", seat="Ada")
    assert told.resolution is not None and "du sitter fast" in told.resolution.asked
    table.engine.rules.book.store.write(table.state, "flag.strom", True)
    table.choose("tippa/vakt", seat="Ada")
    assert table.state.mode is not None
    assert [one.id for one in table.state.mode.combatants["vakt"].conditions] == ["prone"]


def test_the_journal_plays_the_clock_and_the_own_action_again(tmp_path):
    path = _game(tmp_path, CLOCK, ACTION)
    journal = tmp_path / "journal.jsonl"
    table = Table(path, journal=TurnJournal(journal))
    table.choose("anfall", seat="Ada")
    while table.state.mode is not None:
        table.choose("nodstopp", seat=table.state.mode.seat)
    records = read_journal(journal)
    assert len(records) > 2
    asyncio.run(replay_journal(Table(path).engine, records))


# -- what the compiler refuses --------------------------------------------------------


@pytest.mark.parametrize(("parts", "told"), [
    (["clock: {on_round_start: [{exit: borta}]}\n"], "the exit 'borta' does not exist"),
    (["clock: {on_round_start: [{set: {counter.varme: enemies.size}}]}\n"], "counter.varme"),
    (["clock: {on_round_start: [{line: {cast: vera, text: '{{ current.name }}'}}]}\n"], "current"),
    (["clock: {on_round_start: [{line: {cast: ingen, text: Hej.}}]}\n"], "'ingen' does not exist"),
    (["clock: {on_round_start: [{goto: kvall1/efter}]}\n"], "goto cannot stand in an encounter"),
    (["clock: {on_round_start: [{direct: {text: Det blåser.}}]}\n"],
     "direct cannot stand in an encounter"),
    (["clock: {on_round_start: [{for_each: {in: party, as: en, do: [{add: {counter.varme: 1}}]}}]}\n"],
     "the effect add stands outside for_each"),
    ([ACTION.replace("id: nodstopp", "id: dodge")], "'dodge' is an action of the ruleset already"),
    ([ACTION.replace("id: nodstopp", "id: varja")], "'varja' is an item already"),
    ([ACTION, ACTION.partition("\n")[2]], "'nodstopp' is another action of the encounter already"),
    ([ACTION.replace("ability: dexterity", "ability: styrka")], "'styrka' does not exist"),
    ([ACTION.replace("cost: {action: 1}", "cost: {tid: 1}")], "tid"),
    ([ACTION.replace("label: Dra i nödstoppet", 'label: "Dra i {{ slot.vad }}"')], "slot.vad"),
    ([ACTION.replace("    cost:", "    legal_when: {for_varmt: counter.varme < 3}\n    cost:")],
     "no word for reason_words.for_varmt"),
    ([ACTION.replace("flag.vem: current", "flag.vem: \"if zone(current) == 'bro' then current else none\"")],
     "zone"),
])
def test_what_an_encounter_cannot_do_is_refused(tmp_path, parts, told):
    path = _game(tmp_path, *parts, encounter=STOPPED if "stoppad" in "".join(parts) else STRID)
    with pytest.raises(PackageError) as refused:
        load_package(path)
    assert told in str(refused.value)


def test_an_exit_nothing_leads_to_is_refused(tmp_path):
    with pytest.raises(PackageError, match="stoppad"):
        load_package(_game(tmp_path, CLOCK))


@pytest.mark.parametrize("wrong", [
    ACTION.partition("    outcomes:")[0],
    ACTION.partition("    check:")[0],
    ACTION + "    do: [{add: {counter.varme: 1}}]\n",
])
def test_an_own_action_has_effects_or_a_check_with_outcomes(tmp_path, wrong):
    with pytest.raises(PackageError, match="effects under do|check and outcomes"):
        load_package(_game(tmp_path, wrong))


def test_a_scene_cannot_leave_an_encounter(tmp_path):
    with pytest.raises(PackageError, match="exit stands in an encounter's clock"):
        Table(_game(tmp_path, encounter=STRID, start="""\
title: Gården
actions:
  - {id: anfall, label: Gå till anfall, do: [{start: {encounter: strid}}]}
  - {id: ut, label: Ut, do: [{exit: timeout}]}
"""))


# -- galdr prove ------------------------------------------------------------------------


def _proved(path: Path, proofs: str = "", runs: int = 0) -> tuple[Walk, Report]:
    if proofs:
        (path / "proofs.yaml").write_text(f"schema: galdr/proofs@2\n{proofs}", encoding="utf-8")
    checked, game = open_table(path)
    engine = ProofEngine(game)
    played = play_at_random(checked, engine, runs=runs, turns=40) if runs else None
    seen = walk(checked, engine, Limits(states=5000),
                possible=played.fought if played else frozenset())
    return seen, report(checked, engine, seen, played)


def _ends(seen: Walk) -> dict[str, set[int]]:
    """By each assumed exit, the rounds the walk left the encounter in."""
    rounds: dict[str, set[int]] = {}
    for edge in seen.edges:
        if edge.step.move.kind == "leave":
            way = seen.way(edge.source)
            last = way[-1].move
            rounds.setdefault(edge.step.move.to, set()).add(
                int(last.to) if last.kind == "round" else 1)
    return rounds


def test_the_walk_goes_round_by_round_and_only_the_last_can_run_out(tmp_path):
    proofs = "never:\n  - counter.varme > 3\n  - counter.varme == 3\n"
    seen, found = _proved(_game(tmp_path, CLOCK, encounter=ONCE, efter=AFTER), proofs)
    # Victory and defeat lead to one scene, so the walk notes the one it tries first.
    assert _ends(seen)["defeat"] == {1, 2, 3, 4}
    # The shortest way out by the last round goes through all of them.
    ran_out = [step.move for step in seen.way(seen.left["strid", "timeout"])]
    assert [move.to for move in ran_out if move.kind == "round"] == ["2", "3", "4"]
    # Three rounds add one each: never more, and in the fourth it is three.
    assert [proof.status for proof in found.proofs if proof.kind == "never"] == ["proven", "open"]
    note = next(proof.note for proof in found.proofs if proof.what == "counter.varme == 3")
    assert "strid can come to round 4" in note


def test_a_round_that_random_play_came_to_is_no_doubt(tmp_path):
    seen, found = _proved(_game(tmp_path, CLOCK, encounter=ONCE, efter=AFTER),
                          "never: [counter.varme == 3]\n", runs=5)
    assert ("encounters/strid", "4") in seen.possible
    assert next(p.status for p in found.proofs if p.kind == "never") == "broken"


def test_the_walk_takes_an_own_action_as_often_as_its_cost_allows(tmp_path):
    add = """\
extra_actions:
  - id: elda
    label: Elda på
    examples: [jag eldar på]
    narration: Rollpersonen eldar på.
    cost: {action: 1}
    do: [{add: {counter.varme: 1}}]
"""
    once = ONCE.replace("max_rounds: 4", "max_rounds: 1")
    twice = "never:\n  - counter.varme > 2\n  - counter.varme == 2\n"
    _, found = _proved(_game(tmp_path / "a", add, encounter=once, efter=AFTER), twice)
    # Ada and Bo have one action each.
    assert [proof.status for proof in found.proofs if proof.kind == "never"] == ["proven", "open"]
    free = add.replace("    cost: {action: 1}\n", "")
    _, found = _proved(_game(tmp_path / "b", free, encounter=once, efter=AFTER),
                       "never: [counter.varme > 2]\n")
    assert next(p.status for p in found.proofs if p.kind == "never") == "open"


def test_an_exit_only_an_effect_names_is_not_assumed(tmp_path):
    seen, found = _proved(_game(tmp_path / "a", ACTION))
    assert "stoppad" not in _ends(seen) and ("strid", "stoppad") in seen.left
    assert ("encounters/strid", "nodstopp") in seen.taken
    assert not [one for one in found.findings if one.code in ("dead_exit", "dead_action")]
    # Nothing ever turns the power off, so nobody can pull it and nothing ends it that way.
    never = ACTION.replace("    cost:", "    available_when: not flag.strom\n    cost:")
    seen, found = _proved(_game(tmp_path / "b", never))
    assert {(one.code, one.scene) for one in found.findings} >= {
        ("dead_exit", "encounters/strid"), ("dead_action", "encounters/strid")}
    assert "stoppad" not in render(found).partition("Encounters")[2].partition("Limits")[0]


def test_what_the_walk_cannot_know_of_the_fight_can_go_both_ways(tmp_path):
    where = ACTION.replace("    cost:", "    available_when: zone(current) == 'bro' and flag.strom\n"
                                       "    cost:")
    own = ZONED + "  stoppad: {goto: kvall1/efter}\n"
    seen, _ = _proved(_game(tmp_path / "a", where, encounter=own))
    assert ("encounters/strid", "nodstopp") in seen.taken
    clock = """\
clock:
  on_round_start:
    - if: "any(p in party: p.out)"
      then: [{set: {flag.strom: false}}]
"""
    _, found = _proved(_game(tmp_path / "b", clock, encounter=STRID),
                       "never: [not flag.strom, flag.strom]\n")
    assert [proof.status for proof in found.proofs if proof.kind == "never"] == ["open", "broken"]


def test_the_walk_rolls_a_check_whose_advantage_only_the_fight_knows(tmp_path):
    aimed = """\
extra_actions:
  - id: snava
    label: "Snäva in {{ slot.vem }}"
    examples: ["jag snävar in {{ slot.vem }}"]
    narration: "Rollpersonen snävar in {{ slot.vem }}."
    slots: {vem: {from: enemies}}
    check: {use: ability_check, ability: dexterity, dc: 13, advantage_when: "has(vem, 'prone')"}
    outcomes: {success: [{add: {counter.varme: 1}}], failure: []}
"""
    seen, found = _proved(_game(tmp_path, aimed, encounter=STRID))
    assert not seen.failed and seen.given["encounters/strid", "snava"] == {"pass", "fail"}
    assert found.ok


# An own action without a check.
LEVER = """\
extra_actions:
  - id: dra
    label: Dra i spaken
    examples: [jag drar i spaken]
    narration: Rollpersonen drar i spaken.
    cost: {action: 1}
"""
AIMED = """\
extra_actions:
  - id: dra
    label: "Dra {{ slot.vem }}"
    examples: ["jag drar {{ slot.vem }}"]
    narration: "Rollpersonen drar {{ slot.vem }}."
    cost: {action: 1}
"""


def _status(found: Report) -> list[str]:
    return [proof.status for proof in found.proofs if proof.kind == "never"]


@pytest.mark.parametrize("condition", [
    "available_when: current == 'ada'", "available_when: current.name == 'Ada' and flag.strom",
    "legal_when: {held: \"current == 'ada'\"}",
])
def test_the_walk_reads_who_acts_with_several_at_the_table(tmp_path, condition):
    path = _game(tmp_path, LEVER, f"    {condition}\n    do: [{{exit: stoppad}}]\n", efter=AFTER)
    seen, found = _proved(path)
    assert not seen.failed and found.ok
    assert ("encounters/strid", "dra") in seen.taken and ("strid", "stoppad") in seen.left


def test_a_condition_from_the_fight_can_make_an_own_check_fail(tmp_path):
    check = ("    check: {use: ability_check, ability: dexterity, dc: 3}\n    outcomes:\n"
             "      success: [{add: {counter.varme: 1}}]\n      failure: [{set: {flag.strom: false}}]\n")
    tired = ("clock: {on_round_start: [{for_each: {in: party, as: en, do: "
             "[{apply: {target: en, condition: exhaustion, levels: 2}}]}}]}\n")
    proofs = "never: [not flag.strom]\n"
    # Alone, with a dexterity that never fails it.
    game = {"encounter": ONCE, "party": ALONE, "start": YARD, "efter": AFTER}
    sure = _game(tmp_path / "sure", LEVER, check, **game)
    assert _status(_proved(sure, proofs)[1]) == ["proven"]
    path = _game(tmp_path / "tired", tired, LEVER, check, **game)
    seen, found = _proved(path, proofs)
    assert _status(found) == ["open"]
    assert seen.given[("encounters/strid", "dra")] == {"pass", "fail"}
    note = next(proof.note for proof in found.proofs)
    assert "the conditions make it fail there" in note


def test_an_encounter_that_ends_as_it_begins_has_begun(tmp_path):
    path = _game(tmp_path, "clock: {on_round_start: [{exit: stoppad}]}\n", efter=AFTER)
    seen, found = _proved(path)
    assert set(seen.begun) == {("strid", "kvall1/start")}
    assert not [one for one in found.findings if one.code == "unreached"], found


@pytest.mark.parametrize(("between", "status"), [
    ("", "proven"),
    # What was so of the fight need not be so when something has been done in it.
    ("    - apply: {target: vakt, condition: prone}\n", "open"),
])
def test_what_the_walk_took_for_so_of_the_fight_stays_so(tmp_path, between, status):
    clock = "clock:\n  on_round_start:\n"
    first = "    - {if: \"mode.round == 1 and %s\", then: [{add: {counter.varme: 1}}]}\n"
    hurt = "any(e in enemies: e.hp < 5)"
    path = _game(tmp_path, clock, first % hurt, between, first % f"not {hurt}", encounter=ONCE,
                 efter=AFTER)
    seen, found = _proved(path, "never: [counter.varme >= 2]\n")
    assert not seen.failed and _status(found) == [status]


def test_an_own_action_nobody_can_aim_is_never_taken(tmp_path):
    rest = "    slots: {vem: {from: enemies, where: %s}}\n    do: [{set: {flag.slut: true}}]\n"
    for number, (where, taken) in enumerate([("not flag.strom", False), ("vem.hp > 3", True),
                                             ("vem != current and flag.strom", True)]):
        path = _game(tmp_path / str(number), AIMED, rest % where, encounter=ONCE, efter=AFTER)
        seen, found = _proved(path)
        assert (("encounters/strid", "dra") in seen.taken) is taken
        assert any(one.code == "dead_action" for one in found.findings) is not taken


def test_random_play_counts_the_own_actions(tmp_path):
    checked, game = open_table(_game(tmp_path, ACTION))
    played = play_at_random(checked, ProofEngine(game), runs=8, turns=40)
    assert not played.failures
    hits = played.encounters[0]
    assert hits.actions["nodstopp"] > 0 and hits.exits["stoppad"] > 0
    assert ("encounters/strid", "nodstopp") in played.met & played.fought


def test_a_playthrough_can_take_an_own_action(tmp_path):
    path = _game(tmp_path, ACTION)
    played = path / "tests" / "playthroughs"
    played.mkdir(parents=True)
    (played / "stopp.yaml").write_text("""\
schema: galdr/playthrough@2
seed: 7
steps:
  - {say: Gå till anfall, force: {faces: [15, 3]}, expect: {action: anfall}}
  - say: jag drar i nödstoppet
    force: {faces: [11]}
    expect:
      action: nodstopp
      scene: kvall1/efter
      lines: [{cast: vera, text: Nu står den.}]
""", encoding="utf-8")
    tried = run_tests(*open_table(path))
    assert [(play.name, play.problems) for play in tried.plays] == [("stopp", [])]


def test_a_game_without_a_clock_is_walked_as_before(tmp_path):
    seen, _ = _proved(_game(tmp_path, encounter=STRID))
    assert not [edge for edge in seen.edges if edge.step.move.kind == "round"]
    assert seen.left.keys() == {("strid", name) for name in ("victory", "defeat", "timeout")}


