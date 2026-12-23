"""What a game says of a player character who is down or dead when a fight is over.

The game's author decides it. A scene can read ``speaker.hp`` and
``has(speaker, 'dead')``, and ``galdr prove`` warns where a fight left someone
so and the game says nothing of it.
"""

from pathlib import Path

import pytest
from galdr.core.state import GameState
from galdr.pkg.loader import PackageError
from galdr.prove.random_walker import RandomPlay, play_at_random
from galdr.prove.report import Report, report
from galdr.prove.standing import Standing, standing
from galdr.prove.table import Branch, Move, ProofEngine, open_table
from galdr.prove.walker import Walk, walk
from galdr.rules.rulesets import load_ruleset

from tests.small_game import Table
from tests.test_combat import _path
from tests.test_walker import messages

RULESET = load_ruleset("srd521@1.0.0")
PARTY = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada, hp_max: 6}
  bo: {name: Bo, hp_max: 6}
"""
ITEMS = """\
schema: galdr/items@2
yxa: {name: yxan, kind: weapon, category: martial, ability: strength, damage: 1d12, damage_type: slashing}
"""
# He hits nearly always, so that most evenings somebody falls.
BLOCKS = """\
schema: galdr/statblocks@2
vakt:
  name: vakten
  hp: {fixed: 7}
  ac: 13
  initiative: {fixed: 30}
  abilities: {strength: 24}
  items: [yxa]
"""
STRID = """\
schema: galdr/encounter@2
id: strid
mode: combat
combatants:
  - {ref: vakt}
max_rounds: 6
exits:
  victory: {goto: kvall1/efter}
  defeat:
    goto: kvall1/efter
    do: []
  timeout: {goto: kvall1/efter}
"""
START = """\
title: Gården
actions:
  - id: anfall
    label: Gå till anfall
    do: [{start: {encounter: strid}}]
"""
EFTER = """\
title: Efteråt
location: dit
actions:
  - id: ga
    label: Gå hem
    do: [{goto: kvall1/slut}]
"""
STATE = """\
flags:
  bo_borta: {type: bool, default: false}
  sorg: {type: bool, default: false}
"""
HEAL_ALL = "do: [{heal: {amount: 6, target: ada}}, {heal: {amount: 6, target: bo}}]"


def _made(tmp_path: Path, *, efter: str = EFTER, encounter: str = STRID, state: str = STATE,
          proofs: str = "", **files: str) -> Path:
    path = _path(tmp_path, party=PARTY, items=ITEMS, blocks=BLOCKS, encounter=encounter,
                 start=START, efter=efter, state=state, **files)
    (path / "scenes" / "kvall1" / "slut.yaml").write_text(
        "schema: galdr/scene@2\nid: slut\ntitle: Slut\nend: true\nactions: []\n", encoding="utf-8")
    if proofs:
        (path / "proofs.yaml").write_text(f"schema: galdr/proofs@2\n{proofs}", encoding="utf-8")
    return path


def _proved(path: Path, runs: int = 0) -> tuple[Walk, Report, RandomPlay | None]:
    checked, game = open_table(path)
    engine = ProofEngine(game)
    played = play_at_random(checked, engine, runs=runs, turns=40) if runs else None
    seen = walk(checked, engine, possible=played.fought if played else frozenset())
    return seen, report(checked, engine, seen, played), played


def _after(path: Path, ident: str, name: str) -> list[GameState]:
    """The session after each way the walk takes an exit."""
    checked, game = open_table(path)
    engine = ProofEngine(game)
    engine.rules.standing = standing(checked, engine.rules.book.ruleset)
    begun = engine.play(engine.begin(Branch()).position, Move("act", "ada", "anfall"), Branch())
    ways = [way for way in engine.menu(begun.position, "ada") if way.startswith(f"{name} with")]
    return [engine.play(begun.position, Move("leave", "ada", ident, way), Branch()).position.state
            for way in ways]


def _status(found: Report, what: str) -> str:
    return next(proof.status for proof in found.proofs if what in (proof.kind, proof.what))


def _offered(table: Table, seat: str) -> list[str]:
    node = table.engine.scenario.get_node(table.state.current_node_id)
    return [action.id for action in table.engine.available_actions(table.state, node, seat)]


# What a scene reads


def test_a_scene_closes_an_action_for_one_who_is_down_and_for_one_who_is_dead(tmp_path):
    table = Table(_made(tmp_path, efter=EFTER.replace("    do: [{goto", """\
    available_when: speaker.hp > 0
    do: [{goto""") + """\
  - id: viska
    label: Viska
    available_when: not has(speaker, 'dead')
"""))
    state: GameState = table.state
    state.current_node_id = table.engine.rules.node_ids["kvall1/efter"]
    assert _offered(table, "Bo") == ["ga", "viska"]
    state.party["bo"].hp = 0
    assert _offered(table, "Bo") == ["viska"]
    state.party["bo"].conditions = ["dead"]
    assert _offered(table, "Bo") == []
    assert _offered(table, "Ada") == ["ga", "viska"]


def test_an_exit_can_ask_who_fell(tmp_path):
    asked = STRID.replace("do: []", """do:
      - if: "has('bo', 'dead') and not has('ada', 'dead') and all(pc in party: pc.hp == 0)"
        then: [{set: {flag.bo_borta: true}}]""")
    seen, _, _ = _proved(_made(tmp_path, encounter=asked, proofs="never: [flag.bo_borta]\n"))
    way = seen.told(next(iter(seen.broken.values())))
    assert way[-1] == ("ada: the encounter strid ends by defeat with ada at 0 hit points and "
                       "bo dead, assumed")


@pytest.mark.parametrize("efter,message", [
    ("has(speaker, 'prone')", "the condition 'prone' is not declared"),
    ("speaker.ac > 10", "ac"),
    ("speaker.out", "out"),
])
def test_a_scene_reads_nothing_of_the_fight_itself(tmp_path, efter, message):
    with pytest.raises(PackageError) as caught:
        _proved(_made(tmp_path, efter=EFTER.replace(
            "    do: [{goto", f"    available_when: {efter}\n    do: [{{goto")))
    assert message in str(caught.value)


def test_a_clock_sets_nothing_from_hit_points_or_conditions_while_the_fight_is_on(tmp_path):
    for value in ("count(pc in party: pc.hp == 0) > 0", "has('bo', 'dead')"):
        with pytest.raises(PackageError):
            _proved(_made(tmp_path / value[:3], encounter=STRID.replace(
                "max_rounds: 6", "max_rounds: 6\nclock:\n  on_round_start:\n"
                f"    - set: {{flag.sorg: \"{value}\"}}")))


# What the walk takes a fight to leave


GRAVE = EFTER + """\
  - id: begrav
    label: Begrava den döde
    available_when: "any(pc in party: has(pc, 'dead'))"
    do: [{set: {flag.sorg: true}}]
"""


def test_the_walk_finds_what_only_a_death_opens_and_a_random_death_settles_it(tmp_path):
    path = _made(tmp_path, efter=GRAVE, proofs="no_dead_actions: true\nnever: [flag.sorg]\n")
    seen, found, _ = _proved(path)
    assert ("kvall1/efter", "begrav") in seen.taken
    assert (_status(found, "no_dead_actions"), _status(found, "flag.sorg")) == ("open", "open")
    note = next(proof.note for proof in found.proofs if proof.what == "flag.sorg")
    assert note == "broken if strid can end by defeat with bo dead, which no random run met"
    _, found, _ = _proved(path, runs=8)
    assert (_status(found, "no_dead_actions"), _status(found, "flag.sorg")) == ("proven", "broken")


def test_what_nobody_down_can_do_is_a_dead_action_no_more(tmp_path):
    """Without hit points in what tells states apart, the walk would call it one."""
    seen, _, _ = _proved(_made(tmp_path, efter=EFTER + """\
  - id: kravla
    label: Kravla till dörren
    available_when: speaker.hp == 0
"""))
    assert ("kvall1/efter", "kravla") in seen.taken


def test_a_proof_on_hit_points_holds_after_a_fight_and_says_nothing_of_the_fight(tmp_path):
    never = "never: ['any(pc in party: pc.hp == 0 and not has(pc, ''dead''))']\n"
    healed = STRID.replace("do: []", HEAL_ALL)
    for name in ("victory", "timeout"):
        healed = healed.replace(f"{name}: {{goto: kvall1/efter}}",
                                f"{name}: {{goto: kvall1/efter, {HEAL_ALL}}}")
    # Whoever is down in the fight is up again when the exit has run, unless they died.
    for name, encounter, status in (("healed", healed, "proven"), ("left", STRID, "broken")):
        path = _made(tmp_path / name, encounter=encounter, proofs=never,
                     options="massive_damage: false, death_saves: false")
        _, found, played = _proved(path, runs=6)
        assert played is not None and any("at 0 hit points" in one
                                          for one in played.encounters[0].stood)
        assert _status(found, "never") == status, name


def test_healing_at_an_exit_proves_nothing_of_the_dead(tmp_path):
    healed = STRID.replace("do: []", HEAL_ALL).replace(
        "{goto: kvall1/efter}", "{goto: kvall1/efter, " + HEAL_ALL + "}")
    # The walk does not read which options keep everyone alive, so here it says too little.
    for name, options in (("srd", ""), ("mild", "massive_damage: false, death_saves: false")):
        path = _made(tmp_path / name, encounter=healed, options=options,
                     proofs="never: ['any(pc in party: pc.hp == 0)']\n")
        _, found, _ = _proved(path)
        assert _status(found, "never") == "open", name
        way = next(proof for proof in found.proofs if proof.kind == "never").way
        assert any("dead" in step for step in way), way


def test_an_exit_of_an_own_action_leaves_the_party_in_every_way_too(tmp_path):
    fled = STRID.replace("  timeout: {goto: kvall1/efter}\n", """\
  timeout: {goto: kvall1/efter}
  flykt: {goto: kvall1/efter}
extra_actions:
  - id: fly
    label: Fly
    examples: ["jag flyr"]
    narration: Rollpersonen flyr.
    do: [{exit: flykt}]
""")
    seen, _, _ = _proved(_made(tmp_path, encounter=fled, efter=GRAVE))
    gave = {step.gave for place in seen.places for step in [place.step]
            if step.move.action == "encounters/strid/fly"}
    assert gave == {("everyone up",), ("supposing it leaves ada dead",),
                    ("supposing it leaves bo dead",),
                    ("supposing it leaves ada dead and bo dead",)}


def test_who_is_healed_matters_where_hit_points_are_read(tmp_path):
    seen, _, _ = _proved(_made(tmp_path, efter=EFTER + """\
  - id: vila
    label: Vila
    do: [{heal: {amount: 6}}]
  - id: resa_sig
    label: Resa sig
    available_when: "all(pc in party: pc.hp > 0)"
"""))
    healed = {edge.step.move.seat for edge in seen.edges
              if edge.step.move.action == "vila" and edge.source != edge.target}
    assert healed == {"ada", "bo"}


def test_an_exit_wakes_only_the_one_who_is_down(tmp_path):
    woken = STRID.replace("do: []", """do:
      - if: "any(pc in party: pc == 'bo' and pc.hp == 0)"
        then: [{heal: {target: bo, amount: 1}}]""")
    path = _made(tmp_path, encounter=woken, proofs="never: [flag.sorg]\n")
    seen, _, _ = _proved(path)
    after = {tuple(pc.hp for pc in turn.party.values())
             for turn in _after(path, "strid", "defeat")}
    # Bo is woken from 0 hit points, but not from death.
    assert after == {(6, 6), (0, 6), (6, 1), (0, 1), (6, 0), (0, 0)}
    assert not seen.failed


def test_a_blow_in_a_scene_leaves_what_the_walk_did_not_meet_open(tmp_path):
    hit = EFTER + """\
  - id: snubbla
    label: Snubbla
    do: [{damage: {amount: 2}}]
  - id: vila
    label: Vila
    available_when: speaker.hp == 0
"""
    seen, found, _ = _proved(_made(tmp_path, efter=hit, proofs="never: [flag.sorg]\n"))
    assert seen.partial and _status(found, "never") == "open"
    calm = hit.replace("damage: {amount: 2}", "set: {flag.bo_borta: true}")
    seen, found, _ = _proved(_made(tmp_path / "calm", efter=calm, proofs="never: [flag.sorg]\n"))
    assert not seen.partial and _status(found, "never") == "proven"


def test_a_game_whose_scenes_do_not_ask_is_walked_as_before(tmp_path):
    seen, _, _ = _proved(_made(tmp_path))
    assert {step for place in seen.places for step in [str(place.step)] if "ends by" in step} \
        <= {f"ada: the encounter strid ends by {name}" for name in
            ("victory", "defeat", "timeout")} | {
                f"the encounter strid ends by {name}" for name in ("victory", "defeat", "timeout")}


def test_hit_points_no_condition_tells_apart_are_one(tmp_path):
    table = Table(_made(tmp_path))
    asked = Standing(hp=True, marks=(0, 3), conditions=("dead",), partial=False)
    names = list(asked.ways(RULESET, table.state))
    assert names[0] == "everyone up"
    assert [name for name in names if "bo" not in name] == [
        "everyone up", "ada at 3 hit points", "ada at 2 hit points", "ada at 0 hit points",
        "ada dead"]
    assert asked.name(RULESET, table.state, {"ada": (1, ()), "bo": (0, ("dead",))}) \
        == "ada at 2 hit points and bo dead"
    assert len(names) == len(set(names)) == 25


# Whom the game forgets


FORGOTTEN = "and kvall1/efter then lets"


def _forgot(tmp_path: Path, **files: str) -> list[str]:
    return messages(_proved(_made(tmp_path, **files), runs=8)[1], "fallen")


def test_a_fight_that_leaves_someone_down_or_dead_and_says_nothing_of_it_is_a_warning(tmp_path):
    _, found, played = _proved(_made(tmp_path), runs=8)
    said = messages(found, "fallen")
    assert played is not None
    fight = played.encounters[0]
    # Two who fall in the same fight are one time.
    assert all(one.times <= fight.exits[one.exit] for one in fight.fallen)
    assert any("by defeat with" in one and "at 0 hit points" in one for one in said)
    assert any("dead" in one and "has(speaker, 'dead')" in one for one in said)
    assert all(FORGOTTEN in one for one in said)


@pytest.mark.parametrize("files", [
    {"efter": EFTER.replace("    do: [{goto", "    available_when: speaker.hp > 0\n    do: [{goto")},
    {"state": STATE + """\
hooks:
  on_scene_enter:
    - if: "any(pc in party: pc.hp == 0)"
      then: [{set: {flag.sorg: true}}]
"""},
    {"encounter": STRID.replace("efter", "slut")},
])
def test_a_game_that_says_what_happens_then_or_is_over_gets_no_warning(tmp_path, files):
    assert _forgot(tmp_path, **files) == []


def test_a_scene_that_asks_settles_it_for_itself_alone(tmp_path):
    asked = """\
title: Efteråt
location: dit
actions:
  - id: ga
    label: Gå in
    available_when: speaker.hp > 0
    do: [{goto: kvall1/start}]
"""
    # Ada, if she lives, is up again and can go in; Bo is not.
    said = _forgot(tmp_path, efter=asked, encounter=STRID.replace(
        "do: []", "do: [{heal: {amount: 6, target: ada}}]"))
    assert said and all("and kvall1/start then lets" in one for one in said)


def test_a_scene_that_asks_only_for_the_dead_forgets_who_is_down(tmp_path):
    said = _forgot(tmp_path, efter=EFTER.replace(
        "    do: [{goto", "    available_when: not has(speaker, 'dead')\n    do: [{goto"))
    assert said and all("at 0 hit points" in one for one in said)
