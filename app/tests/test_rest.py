"""Rest and levels: what a night's sleep, an hour's rest and ``level_up`` do for the player characters."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind
from galdr.pkg.compiler import compile_package
from galdr.pkg.game import load_game
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.rules.rulesets import load_ruleset
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package
from tests.test_announcer import _said
from tests.test_combat import STRID, _path
from tests.test_encounters import _force
from tests.test_walk_soundness import SLUT, _proofs, _verdicts
from tests.test_walker import proved

SILENT = "announcer: {confirm: {mode: none}}\n"
PARTY = """\
schema: galdr/party@2
creation: standard_array
level: LEVEL
roles:
  faktare: {proficiencies: {skills: [athletics]}}
pcs:
  ada: {name: Ada, role: faktare, abilities: {constitution: 14}, hp_max: 12}
  bo: {name: Bo, hp_max: 10}
"""
CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
hesrin: {name: Hesrin, voice: narrator, statblock: vakt}
"""
BLOCKS = """\
schema: galdr/statblocks@2
vakt: {name: vakten, hp: {fixed: 7}, ac: 13, initiative: {fixed: 5}}
"""
HALL = """\
title: Hallen
actions:
  - {id: vila, label: Vila, narration: Vila., do: [{call: {rule: short_rest}}]}
  - {id: sov, label: Sov, narration: Sov., do: [{call: {rule: long_rest}}]}
  - {id: stig, label: Stig, narration: Stig., do: [{level_up: {}}]}
  - {id: tre, label: Tre, narration: Tre., do: [{level_up: {to: 3}}]}
  - id: lyft
    label: Lyft
    narration: Lyft.
    check: {use: ability_check, ability: strength, skill: athletics, dc: 12}
    outcomes: {pass: [], fail: []}
"""


def _hall(tmp_path: Path, *, line: str = SILENT, level: int = 1, hall: str = HALL,
          party: str = PARTY, rules: str = "", state: str = "", name: str = "skeleton",
          items: str = "") -> Path:
    path = package(tmp_path, {"start": hall}, cast=CAST, game=f"\n{line}", state=state,
                   game_id=name)
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "galdr-classic@1.0.0", "srd521@1.0.0"), encoding="utf-8")
    (path / "party.yaml").write_text(party.replace("LEVEL", str(level)), encoding="utf-8")
    (path / "content").mkdir(exist_ok=True)
    (path / "content" / "statblocks.yaml").write_text(BLOCKS, encoding="utf-8")
    if items:
        (path / "content" / "items.yaml").write_text(items, encoding="utf-8")
    if rules:
        (path / "rules.yaml").write_text(f"schema: galdr/game_rules@1\n{rules}", encoding="utf-8")
    return path


def _table(tmp_path: Path, faces: list[int], **hall) -> Table:
    table = Table(_hall(tmp_path, **hall))
    _force(table.engine, faces)
    return table


def _hurt(table: Table, **hp: int) -> None:
    for actor, now in hp.items():
        table.state.party[actor].hp = now


def _hp(table: Table) -> list[int]:
    return [pc.hp for pc in table.state.party.values()]


def _left(table: Table) -> list[int]:
    """The hit dice each has left, for those who have used any."""
    return [pc.numbers.get("hit_dice", -1) for pc in table.state.party.values()]


# -- a rest ------------------------------------------------------------------------


def test_a_short_rest_spends_hit_dice_and_heals(tmp_path):
    table = _table(tmp_path, [4, 3, 8], level=3)
    _hurt(table, ada=1, bo=6)
    rested = table.choose("vila", seat="Ada")
    # Ada lacks 11, and a die gives 7 on average with Constitution: two of three.
    assert _hp(table) == [12, 10] and _left(table) == [1, 2]
    assert [(roll.name, roll.faces) for roll in rested.rolls] \
        == [("hit_dice", [4, 3]), ("hit_dice", [8])]
    assert _said(rested) == ["Det blir en timmes vila.", "Ada läks och är nu oskadd.",
                             "Bo läks och är nu oskadd.", "*"]
    assert rested.effects == ["Ada: läketärningar 1", "Ada fick 11 HP (nu: 12)",
                              "Bo: läketärningar 2", "Bo fick 4 HP (nu: 10)"]


def test_a_short_rest_without_hit_dice_says_who_needs_a_night(tmp_path):
    table = _table(tmp_path, [1])
    _hurt(table, ada=5, bo=0)
    rested = table.choose("vila", seat="Ada")
    assert _hp(table) == [8, 0]
    assert _said(rested) == ["Det blir en timmes vila.", "Ada läks och är nu skadad.",
                             "Bo behöver sova en natt för att bli bättre.", "*"]
    again = table.choose("vila", seat="Ada")
    assert again.rolls == [] and _hp(table) == [8, 0]
    assert _said(again)[1:] == ["Ada behöver sova en natt för att bli bättre.",
                                "Bo behöver sova en natt för att bli bättre.", "*"]


def test_a_rest_nobody_needs_only_says_that_the_hour_passes(tmp_path):
    table = _table(tmp_path, [])
    rested = table.choose("vila", seat="Ada")
    assert _said(rested) == ["Det blir en timmes vila.", "*"] and rested.effects == []


def test_a_long_rest_wakes_the_downed_and_leaves_the_dead(tmp_path):
    table = _table(tmp_path, [2])
    _hurt(table, ada=11, bo=0)
    table.choose("vila", seat="Ada")
    slept = table.choose("sov", seat="Ada")
    assert _hp(table) == [12, 10] and _left(table) == [1, -1]
    assert _said(slept) == ["Det blir en hel natts sömn.", "Bo läks och är nu oskadd.", "*"]
    _hurt(table, bo=0)
    table.state.party["bo"].conditions = ["dead"]
    table.choose("sov", seat="Ada")
    assert _hp(table) == [12, 0]


def test_a_rest_for_the_party_does_not_heal_a_cast_member(tmp_path):
    table = _table(tmp_path, [4], hall=HALL.replace(
        "  - {id: vila,", "  - {id: slag, label: Slag, narration: Slag., "
                          "do: [{damage: {amount: 3, target: hesrin}}]}\n  - {id: vila,", 1))
    table.choose("slag", seat="Ada")
    assert table.state.cast_hp == {"hesrin": 4}
    _hurt(table, ada=5)
    for rest in ("vila", "sov"):
        table.choose(rest, seat="Ada")
        assert table.state.cast_hp == {"hesrin": 4}


def test_a_game_without_an_announcer_rests_in_silence(tmp_path):
    table = _table(tmp_path, [4], line="")
    _hurt(table, ada=5)
    assert table.choose("vila", seat="Ada").announced == [] and _hp(table) == [11, 10]


# -- devices that a rest fills ---------------------------------------------------------


ITEMS = """\
schema: galdr/items@2
stav: {name: staven, kind: device, charges: {max: 3}, recharge: long_rest}
flaska: {name: flaskan, kind: device, charges: {max: 2, start: 1}, recharge: short_rest}
fackla: {name: facklan, kind: device, charges: {max: 1}}
"""
CARRIED = PARTY.replace("hp_max: 12}", "hp_max: 12, items: [stav, flaska, fackla]}").replace(
    "hp_max: 10}", "hp_max: 10, items: [stav]}")


def _spent(tmp_path: Path, **hall: str) -> Table:
    """Two characters whose devices are empty."""
    table = _table(tmp_path, [], **{"items": ITEMS, "party": CARRIED, **hall})
    for pc in table.state.party.values():
        pc.charges = {"stav": 0, "flaska": 0, "fackla": 0} if pc.name == "Ada" else {"stav": 1}
    return table


def _charges(table: Table) -> list[dict[str, int]]:
    return [pc.charges for pc in table.state.party.values()]


def test_a_short_rest_fills_what_a_short_rest_recharges(tmp_path):
    table = _spent(tmp_path)
    rested = table.choose("vila", seat="Ada")
    assert _charges(table) == [{"stav": 0, "flaska": 2, "fackla": 0}, {"stav": 1}]
    assert rested.effects == ["flaskan: alla användningar är tillbaka (kvar: 2)"]
    assert _said(rested) == ["Det blir en timmes vila.", "*"]
    assert table.choose("vila", seat="Ada").effects == []  # nothing more to give back


def test_a_long_rest_fills_that_too_and_leaves_what_nothing_recharges(tmp_path):
    table = _spent(tmp_path)
    table.choose("sov", seat="Ada")
    assert _charges(table) == [{"stav": 3, "flaska": 2, "fackla": 0}, {"stav": 3}]


def test_a_device_that_was_never_used_is_filled_from_what_it_started_with(tmp_path):
    table = _table(tmp_path, [], items=ITEMS, party=CARRIED)
    assert table.engine.rules.context(table.state, "start").charges("ada", "flaska") == 1
    table.choose("vila", seat="Ada")
    assert _charges(table) == [{"flaska": 2}, {}]


def test_what_the_dead_carry_is_not_filled(tmp_path):
    table = _spent(tmp_path)
    table.state.party["bo"].hp, table.state.party["bo"].conditions = 0, ["dead"]
    table.choose("sov", seat="Ada")
    assert _charges(table)[1] == {"stav": 1}


def test_a_rest_of_the_games_own_fills_devices(tmp_path):
    dawn = ("rules: {gryning: {outside_encounters: true, do: [{for_each: {in: party, as: who, "
            "do: [{restore: {target: who, recharge: [gryning]}}]}}]}}\n")
    table = _spent(tmp_path, rules=dawn, items=ITEMS.replace("long_rest", "gryning"),
                   hall=HALL.replace("rule: long_rest", "rule: gryning"))
    table.choose("sov", seat="Ada")
    assert _charges(table) == [{"stav": 3, "flaska": 0, "fackla": 0}, {"stav": 3}]


REPLACED = ("rules: {long_rest: {do: [{for_each: {in: party, as: who, do: "
            "[{restore: {target: who, WHAT}}]}}]}}\n")


@pytest.mark.parametrize(("change", "message"), [
    ({"items": ITEMS.replace("recharge: long_rest", "recharge: long_rst")},
     "'long_rst' is no rest that gives charges back; those that do are long_rest, short_rest."),
    # A long rest of the game's own that forgets them.
    ({"rules": REPLACED.replace("WHAT", "resource: hit_dice")},
     "'long_rest' is no rest that gives charges back; those that do are short_rest."),
    ({"rules": REPLACED.replace("WHAT", "recharge: [long_rst]")},
     "the rule 'long_rst' does not exist."),
    ({"rules": REPLACED.replace("WHAT", "recharge: [long_rest], resource: hit_dice")},
     "recharge fills devices, and takes no resource and no amount"),
    ({"items": ITEMS.replace("charges: {max: 3}, ", "")},
     "recharge gives charges back, and the item has none"),
    ({"hall": HALL.replace("{call: {rule: long_rest}}",
                           "{restore: {target: speaker, recharge: [long_rest]}}")},
     "restore in a scene names a resource"),
])
def test_a_recharge_that_nothing_gives_does_not_compile(tmp_path, change, message):
    with pytest.raises(PackageError) as stopped:
        load_game(_hall(tmp_path, **{"items": ITEMS, "party": CARRIED, **change}))
    assert any(message in issue.message for issue in stopped.value.issues), [
        issue.message for issue in stopped.value.issues]


def test_a_ruleset_without_rests_recharges_nothing(tmp_path):
    path = package(tmp_path, {"start": "title: Hallen\nactions: []\n"})
    (path / "content").mkdir(exist_ok=True)
    (path / "content" / "items.yaml").write_text(ITEMS, encoding="utf-8")
    with pytest.raises(PackageError, match="galdr-classic@1.0.0 has none that does"):
        load_game(path)


# -- a level -----------------------------------------------------------------------


def test_level_up_raises_the_level_and_the_bonus_follows_progression_yaml(tmp_path):
    table = _table(tmp_path, [9, 9], level=4)
    low = table.choose("lyft", seat="Ada").dice
    # 9 + 2 against 12, and at level 5 the bonus is 3.
    assert (low.modifier, low.success) == (2, False)
    risen = table.choose("stig", seat="Ada")
    assert risen.announced == ["level_gained"]
    assert _said(risen) == ["Ada och Bo går upp i nivå.", "*"]
    assert risen.effects == ["Ada är nu på nivå 5", "Bo är nu på nivå 5"]
    high = table.choose("lyft", seat="Ada").dice
    assert (high.modifier, high.success) == (3, True)
    assert load_ruleset("srd521@1.0.0").proficiency(5) == 3


def test_a_level_adds_hit_points_and_a_hit_die(tmp_path):
    table = _table(tmp_path, [1, 1])
    _hurt(table, ada=3, bo=0)
    table.choose("vila", seat="Ada")
    assert _hp(table) == [6, 0] and _left(table) == [0, -1]
    table.choose("tre", seat="Ada")
    ada, bo = table.state.party.values()
    # Two levels of 5 and Constitution. Whoever is at 0 stays there.
    assert (ada.level, ada.max_hp, ada.hp) == (3, 26, 20)
    assert (bo.level, bo.max_hp, bo.hp) == (3, 20, 0)
    assert _left(table) == [2, -1]
    table.choose("vila", seat="Ada")
    assert _left(table) == [1, -1]


def test_level_up_to_a_level_leaves_those_who_are_there(tmp_path):
    table = _table(tmp_path, [])
    table.state.party["bo"].level = 4
    assert table.choose("tre", seat="Ada").effects == ["Ada är nu på nivå 3"]
    assert table.choose("tre", seat="Ada").announced == []
    table.state.party["bo"].conditions = ["dead"]
    table.choose("stig", seat="Ada")
    assert [pc.level for pc in table.state.party.values()] == [4, 4]


def test_one_level_more_stops_at_the_last(tmp_path):
    table = _table(tmp_path, [], level=20)
    risen = table.choose("stig", seat="Ada")
    assert risen.effects == [] and risen.announced == []


def test_a_game_without_a_party_file_has_a_character_at_level_1(tmp_path):
    path = _hall(tmp_path)
    (path / "party.yaml").unlink()
    (path / "cast.yaml").write_text(CAST.partition("hesrin")[0], encoding="utf-8")
    table = Table(path)
    assert table.choose("tre").announced == ["level_gained"]
    [pc] = table.state.party.values()
    assert (pc.level, pc.max_hp, pc.hp) == (3, 30, 30)


def test_ready_made_characters_are_raised_when_the_evening_begins(tmp_path):
    table = _table(tmp_path, [], state="hooks: {on_session_start: [{level_up: {to: 3}}]}\n")
    assert [pc.level for pc in table.state.party.values()] == [3, 3] and _hp(table) == [26, 20]
    assert table.opening.announced == []


def test_an_exit_can_give_a_level_and_a_nights_sleep(tmp_path):
    encounter = STRID.replace("do: [{set: {flag.slut: true}}]",
                              "do: [{level_up: {}}, {call: {rule: long_rest}}]")
    table = Table(_path(tmp_path, encounter=encounter))
    _force(table.engine, [18, 10, 15, 8])
    table.choose("anfall", seat="Ada")
    table.state.party["bo"].conditions = ["dead"]
    _hurt(table, ada=1)
    table.choose("attack/varja/vakt", seat="Ada")
    ada, bo = table.state.party.values()
    assert table.state.mode is None and (ada.level, bo.level) == (2, 1)
    assert ada.hp == ada.max_hp > 10


# -- between the evenings ----------------------------------------------------------


@pytest.fixture
def saves_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    return tmp_path / "saves"


def test_a_group_brings_its_levels_to_the_next_package(tmp_path, saves_dir):
    first = load_game(_hall(tmp_path / "a", name="kvallen"))
    ai = MockAIService()
    state = GaldrEngine(first.scenario, ai, ai, package=first.package).create_session()
    pc = state.party["ada"]
    pc.level, pc.max_hp, pc.hp, pc.numbers = 3, 26, 20, {"hit_dice": 1}
    saves.save_group(state, "gruppen", "kvallen")
    second = load_game(_hall(tmp_path / "b", name="nasta"))
    state = GaldrEngine(second.scenario, ai, ai, package=second.package).create_session(
        group=saves.group_party("gruppen"))
    ada = state.party["ada"]
    assert (ada.level, ada.max_hp, ada.hp, ada.numbers) == (3, 26, 20, {"hit_dice": 1})


def test_a_save_from_before_levels_has_the_partys(tmp_path):
    table = _table(tmp_path, [9], level=5)
    before = table.state.model_dump(mode="json")
    for pc in before["party"].values():
        del pc["level"]
    loaded = GameState.model_validate(before)
    assert loaded.party["ada"].level is None
    table.state.party["ada"].level = None
    assert table.choose("lyft", seat="Ada").dice.modifier == 3
    table.choose("stig", seat="Ada")
    assert table.state.party["ada"].level == 6


def test_a_journal_with_rests_and_levels_replays(tmp_path):
    path = _hall(tmp_path, hall=HALL + (
        "  - {id: slag, label: Slag, narration: Slag., do: "
        "[{roll: {name: sten, dice: 2d4}}, {damage: {amount: sten.total}}]}\n"))
    game, ai = load_game(path), MockAIService()

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(tmp_path / "kvall.jsonl"))
    state = first.create_session(rng_seed=5)
    asyncio.run(first.process_turn(state.session_id, InputEvent.start()))
    for action in ("slag", "vila", "tre", "slag", "vila", "sov", "stig", "lyft"):
        asyncio.run(first.process_turn(state.session_id, InputEvent(
            kind=InputKind.CHOOSE, action_id=action, seat="Ada")))
    records = read_journal(tmp_path / "kvall.jsonl")
    assert [roll.name for record in records for roll in record.rolls or ()].count("hit_dice") == 2
    replayed = asyncio.run(replay_journal(engine(), records))
    assert [pc.model_dump(exclude={"id"}) for pc in replayed.party.values()] \
        == [pc.model_dump(exclude={"id"}) for pc in state.party.values()]


# -- a game's own ------------------------------------------------------------------


def test_a_game_rests_in_its_own_way(tmp_path):
    rules = """\
hp_per_level: 6
rules:
  use_hit_dice:
    outside_encounters: true
    params: {who: actor, dice: int}
    do:
      - roll: {name: hit_dice, dice: 1d10}
      - spend: {target: who, resource: hit_dice}
      - set: {who.hp: who.hp + hit_dice.total}
"""
    table = _table(tmp_path, [10], rules=rules)
    _hurt(table, bo=1)
    table.choose("vila", seat="Ada")
    assert _hp(table) == [12, 10] and _left(table) == [-1, 0]
    table.choose("stig", seat="Ada")
    assert [pc.max_hp for pc in table.state.party.values()] == [18, 16]


# -- what cannot be played ---------------------------------------------------------


@pytest.mark.parametrize(("change", "message"), [
    ({"hall": HALL.replace("to: 3", "to: 21")},
     "level_up goes to level 21, and the last level of srd521@1.0.0 is 20"),
    ({"hall": HALL.replace("to: 3", "to: 1")}, "greater than or equal to 2"),
    ({"level": 21}, "the party is at level 21, and the last level of srd521@1.0.0 is 20."),
    ({"rules": "hp_per_level: self.hp\n"}, "hp"),
    ({"rules": "hp_per_level: \"10 // mod(self, 'constitution')\"\n"},
     "what a level adds has '//' only with a number other than 0"),
    ({"rules": "numbers: {mana: {start: 3}}\n"},
     "the ruleset has no number mana, so it needs a name of its own."),
    ({"rules": "numbers: {mana: {name: mana, start: 3}}\n"
               "rules: {short_rest: {do: [{for_each: {in: party, as: who, do: "
               "[{spend: {target: who, resource: mana}}]}}]}}\n"},
     "mana is spent and given back in an encounter alone."),
    ({"rules": "rules: {short_rest: {do: [{announce: {key: short_rest}}]}, "
               "stand_up: {params: {who: actor}, do: [{call: {rule: long_rest}}]}}\n"},
     "the rule long_rest is called outside encounters alone."),
    ({"rules": "rules: {long_rest: {do: [{roll: {name: r, dice: 2d6kh1, times: '2'}}]}}\n"},
     "times goes with dice that all count, such as 1d8"),
])
def test_rest_and_levels_that_cannot_be_played_do_not_compile(tmp_path, change, message):
    with pytest.raises(PackageError) as stopped:
        load_game(_hall(tmp_path, **change))
    assert any(message in issue.message for issue in stopped.value.issues), [
        issue.message for issue in stopped.value.issues]


@pytest.mark.parametrize("change", [
    {"encounter": f"{STRID}clock: {{on_round_start: [{{call: {{rule: long_rest}}}}]}}\n"},
    {"encounter": f"{STRID}extra_actions:\n  - {{id: vila, label: Vila, narration: Vila., "
                  "examples: [vi vilar], do: [{call: {rule: short_rest}}]}\n"},
])
def test_nobody_rests_in_a_fight(tmp_path, change):
    with pytest.raises(PackageError) as stopped:
        load_game(_path(tmp_path, **change))
    assert any("is called outside encounters alone." in issue.message
               for issue in stopped.value.issues), [i.message for i in stopped.value.issues]


def test_a_ruleset_without_levels_has_none_to_give(tmp_path):
    hall = "title: Hallen\nactions: [{id: a, label: A, narration: A., do: [{level_up: {}}]}]\n"
    with pytest.raises(PackageError, match="level_up needs a progression.yaml in the ruleset, "
                                           "and galdr-classic@1.0.0 has none"):
        load_game(package(tmp_path / "a", {"start": hall}))
    path = package(tmp_path / "b", {"start": "title: Hallen\nactions: []\n"})
    (path / "rules.yaml").write_text(
        "schema: galdr/game_rules@1\nhp_per_level: 4\n", encoding="utf-8")
    with pytest.raises(PackageError, match="has no progression.yaml, so no level adds"):
        load_game(path)


def test_a_level_each_time_somebody_comes_in_is_warned_about(tmp_path):
    def warned(hall: str, name: str) -> list[str]:
        found = lint(compile_package(_hall(tmp_path / name, hall=hall)))
        return [line for line in found if "level_up" in line]

    assert warned(HALL + "on_enter: [{level_up: {to: 2}}]\n", "a") == []
    assert warned(HALL + "on_enter: [{level_up: {}}]\n", "b") == [
        ("scene kvall1/start, on_enter: level_up gives everyone one level more each time this is "
         "played; say which level they come to, with to")]


# -- what the walk may claim -------------------------------------------------------

# She is healed by a plaster or by a die, so how many dice are left cannot be told from how she
# feels. The last wound is there after a rest only when both dice have been used.
TWICE = """\
title: Hallen
actions:
  - id: stot
    label: Stöt
    narration: Stöt.
    available_when: speaker.hp == 10 and not flag.sista
    do: [{damage: {amount: 1}}]
  - id: plaster
    label: Plåster
    narration: Plåster.
    available_when: speaker.hp == 9 and not flag.sista
    do: [{heal: {amount: 1}}]
  - id: vila
    label: Vila
    narration: Vila.
    do: [{call: {rule: short_rest}}, {set: {flag.vilat: true}}]
  - id: fall
    label: Fall
    narration: Fall.
    available_when: speaker.hp == 10 and not flag.sista
    do: [{damage: {amount: 1}}, {set: {flag.sista: true, flag.vilat: false}}]
  - id: hem
    label: Hem
    narration: Hem.
    available_when: speaker.hp == 9 and flag.sista and flag.vilat
    do: [{goto: slut}]
"""
ALONE = """\
schema: galdr/party@2
creation: standard_array
level: 2
pcs:
  ada: {name: Ada, hp_max: 10}
"""


def _with_end(path: Path, proofs: str) -> Path:
    (path / "scenes" / "kvall1" / "slut.yaml").write_text(
        f"schema: galdr/scene@2\nid: slut\n{SLUT}", encoding="utf-8")
    return _proofs(path, proofs)


def test_the_walk_counts_the_hit_dice_that_are_left(tmp_path):
    _, found = proved(_with_end(
        _hall(tmp_path, hall=TWICE, party=ALONE, line="", state="flags:\n"
              "  sista: {type: bool, default: false}\n  vilat: {type: bool, default: false}\n"),
        "reachable: [kvall1/slut]\n"))
    assert _verdicts(found)["reachable kvall1/slut"][0] == "proven"


def test_the_walk_tells_two_wounds_before_a_rest_apart(tmp_path):
    """With Constitution 1 her one die gives 1 to 3, so only the lighter wound can heal to 9."""
    hall = """\
title: Hallen
actions:
  - {id: stort, label: Stort, narration: Stort., do: [{damage: {amount: 6}}, {goto: rum}]}
  - {id: litet, label: Litet, narration: Litet., do: [{damage: {amount: 3}}, {goto: rum}]}
"""
    party = ALONE.replace("level: 2\n", "").replace(
        "hp_max: 10", "hp_max: 10, abilities: {constitution: 1}")
    path = _with_end(_hall(tmp_path, hall=hall, party=party, line=""),
                     "at: {kvall1/slut: \"all(p in party: p.hp < 9)\"}\n")
    (path / "scenes" / "kvall1" / "rum.yaml").write_text(
        "schema: galdr/scene@2\nid: rum\ntitle: Rummet\nactions:\n"
        "  - {id: vila, label: Vila, narration: Vila., "
        "do: [{call: {rule: short_rest}}, {goto: slut}]}\n", encoding="utf-8")
    _, found = proved(path)
    assert [verdict[0] for verdict in _verdicts(found).values()] == ["broken"]


def test_after_a_fight_what_a_rest_gives_is_for_random_play_to_say(tmp_path):
    efter = ("title: Efteråt\nlocation: dit\nactions:\n"
             "  - {id: vila, label: Vila, narration: Vila., do: [{call: {rule: short_rest}}]}\n"
             "  - {id: hem, label: Hem, narration: Hem., available_when: \"speaker.hp == 3\", "
             "do: [{goto: slut}]}\n")
    _, found = proved(_with_end(_path(tmp_path, efter=efter),
                                "at: {kvall1/slut: \"all(p in party: p.hp != 2)\"}\n"))
    assert [verdict[0] for verdict in _verdicts(found).values()] == ["open"], _verdicts(found)
