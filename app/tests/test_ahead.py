"""The walk forgets what nothing ahead reads, and says the same as one that forgets nothing.

Small games are drawn from a seed, with flags, counters, visits, triggers and a
fight that some of their scenes and proofs ask about. Each is walked in both
ways, and the reports are compared.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from galdr.prove import walker
from galdr.prove.ahead import Ahead, Kept
from galdr.prove.random_walker import play_at_random
from galdr.prove.reads import reads
from galdr.prove.report import Report, report
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.walker import Walk, walk

from tests.small_game import package
from tests.test_after_fight import BLOCKS, ITEMS, PARTY, STRID
from tests.test_combat import _path

STATE = """\
flags:
  a: {type: bool, default: false}
  b: {type: bool, default: false}
  c: {type: bool, default: false}
counters:
  x: {start: 0, min: 0, max: 3, narrator: hidden}
  y: {start: 0, min: 0, max: 3, narrator: hidden}
"""
SCENES = ("start", "gard", "kok", "brunn")
END = "title: Slutet\nend: true\nactions: []\n"


class Everything(Ahead):
    """A walk that keeps all a game reads, wherever the group stands."""

    def __init__(self, checked, ruleset, standing):
        super().__init__(checked, ruleset, standing)
        self.standing = standing
        found = reads(checked)
        self.all = Kept(
            scenes=frozenset(checked.package.scenes), variables=frozenset(found.variables),
            visited=frozenset(found.visited), turns=True, hp=True, conditions=True, exact=True,
            speaker=True, rests=True)

    def of(self, scene, encounter=""):
        return self.all


def _condition(dice: random.Random, fight: bool) -> str:
    one = dice.choice([
        "flag.a", "not flag.b", "flag.c", "counter.x >= 2", "counter.y == 1",
        "counter.x + counter.y > 2", f"visited('kvall1/{dice.choice(SCENES)}')",
        "scene.player_turns >= 2",
        *(["speaker.hp > 3", "any(p in party: has(p, 'dead'))", "all(p in party: p.hp > 0)"]
          if fight else [])])
    return one if dice.random() < 0.7 else f"{one} and {dice.choice(['flag.a', 'not flag.c'])}"


def _effect(dice: random.Random, fight: bool) -> str:
    return dice.choice([
        "{set: {flag.a: true}}", "{set: {flag.b: true}}", "{set: {flag.c: true}}",
        "{set: {flag.a: false}}", "{add: {counter.x: 1}}", "{add: {counter.y: 1}}",
        "{set: {counter.y: 0}}",
        *(["{damage: {amount: 3, target: ada}}", "{heal: {amount: 6, target: bo}}",
           "{call: {rule: long_rest}}"]
          if fight else [])])


def _scene(dice: random.Random, name: str, fight: bool) -> str:
    # Later scenes seldom lead back, so that there is something to forget.
    ahead = [*SCENES[SCENES.index(name) + 1:], "slut", "slut"]
    actions = []
    for number in range(dice.randint(2, 3)):
        do = [_effect(dice, fight)]
        if number == 0 or dice.random() < 0.4:
            do.append(f"{{goto: {dice.choice(ahead if dice.random() < 0.8 else SCENES)}}}")
        elif fight and name in ("start", "kok"):
            do.append("{start: {encounter: strid}}")
        when = f", available_when: \"{_condition(dice, fight)}\"" \
            if number and dice.random() < 0.6 else ""
        actions.append(f"  - {{id: h{number}, label: Hopp {number}, narration: Hopp.{when}, "
                       f"do: [{', '.join(do)}]}}\n")
    more = ""
    if dice.random() < 0.5:
        more = (f"triggers:\n  - {{id: t, when: \"{_condition(dice, False)}\", once: true, "
                f"do: [{_effect(dice, fight)}]}}\n")
    return f"title: {name.title()}\nactions:\n{''.join(actions)}{more}"


def _game(tmp_path: Path, seed: int, fight: bool) -> Path:
    dice = random.Random(seed)
    scenes = {name: _scene(dice, name, fight) for name in SCENES} | {"slut": END}
    if fight:
        out = "{goto: kvall1/%s, do: [%s]}"
        strid = STRID.partition("exits:")[0] + "exits:\n" + "".join(
            f"  {name}: {out % (dice.choice(['gard', 'brunn', 'slut']), _effect(dice, True))}\n"
            for name in ("victory", "defeat", "timeout"))
        path = _path(tmp_path, party=PARTY, items=ITEMS, blocks=BLOCKS, encounter=strid,
                     state=STATE, start=scenes["start"], efter=END)
        for name in SCENES[1:] + ("slut",):
            (path / "scenes" / "kvall1" / f"{name}.yaml").write_text(
                f"schema: galdr/scene@2\nid: {name}\n{scenes[name]}", encoding="utf-8")
    else:
        path = package(tmp_path, scenes, state=STATE)
    never = {_condition(dice, fight).replace("speaker.hp > 3", "counter.x > 1") for _ in range(3)}
    (path / "proofs.yaml").write_text(
        "schema: galdr/proofs@2\nreachable: [kvall1/slut]\nnever:\n"
        + "".join(f"  - \"{one}\"\n" for one in sorted(never))
        + f"at: {{kvall1/{dice.choice(SCENES)}: \"counter.x < 3 or flag.a\"}}\n", encoding="utf-8")
    return path


def _walked(path: Path) -> tuple[Walk, Report, ProofEngine]:
    checked, game = open_table(path)
    engine = ProofEngine(game)
    seen = walk(checked, engine)
    return seen, report(checked, engine, seen), engine


def _said(seen: Walk, found: Report) -> dict[str, object]:
    """What a report says that has nothing to do with how many states there were.

    What can be repeated without end is left out: a counter that nothing ahead
    reads may stand at its lowest in the one session that is played on from.
    """
    return {
        "findings": sorted((one.level, one.code, one.scene, one.message.partition(" (not met")[0])
                           for one in found.findings if one.code != "repeats"),
        "ways": sorted((way.scene, way.turns) for way in found.ways),
        "odds": sorted(one.model_dump_json() for one in found.odds),
        "loops": sorted(map(sorted, found.loops)),
        "entered": sorted(seen.entered), "taken": sorted(seen.taken), "fired": sorted(seen.fired),
        "begun": sorted(seen.begun), "left": sorted(seen.left), "lines": sorted(seen.lines),
        "failed": sorted(seen.failed),
    }


@pytest.mark.parametrize("seed", range(24))
def test_a_walk_that_forgets_says_what_one_that_forgets_nothing_says(tmp_path, monkeypatch, seed):
    path = _game(tmp_path, seed, fight=False)
    seen, found, _ = _walked(path)
    monkeypatch.setattr(walker, "Ahead", Everything)
    whole, all_found, _ = _walked(path)
    assert not seen.cut and not whole.cut and len(seen.places) <= len(whole.places)
    assert _said(seen, found) == _said(whole, all_found)
    assert [proof.status for proof in found.proofs] == [proof.status for proof in all_found.proofs]


@pytest.mark.parametrize("seed", range(8))
def test_it_does_so_where_a_fight_leaves_the_party_in_many_ways(tmp_path, monkeypatch, seed):
    path = _game(tmp_path, seed, fight=True)
    seen, found, engine = _walked(path)
    # What it calls proven is nothing an evening can break.
    checked, _ = open_table(path)
    played = play_at_random(checked, engine, runs=10, turns=30)
    met = {scene for scene, _ in played.met if not scene.startswith("encounters/")}
    assert met <= {engine.rules.scene_refs[node] for node in seen.entered} or seen.partial
    broken = [one.failure.message for one in played.failures]
    assert not [proof.what for proof in found.proofs if proof.status == "proven"
                and proof.kind != "reachable" and proof.what in broken]
    monkeypatch.setattr(walker, "Ahead", Everything)
    whole, all_found, _ = _walked(path)
    assert not seen.cut and not whole.cut and len(seen.places) <= len(whole.places)
    assert _said(seen, found) == _said(whole, all_found)
    for proof, other in zip(found.proofs, all_found.proofs, strict=True):
        # Judged per way out of the fight, a proof can be settled where it was open before.
        assert other.status in (proof.status, "open")
