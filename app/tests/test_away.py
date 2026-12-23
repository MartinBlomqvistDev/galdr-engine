"""A player character whose player is away for the evening: it comes along and fights by a table."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.cli import main
from galdr.core import saves
from galdr.core.engine import SeatingError
from galdr.core.turn import InputEvent, InputKind, Meant, Segment
from galdr.pkg.compiler import load_package
from galdr.pkg.lang import load_lang
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.prove.playtest import run_tests
from galdr.prove.random_walker import play_at_random
from galdr.prove.report import render, report
from galdr.prove.table import ProofEngine, open_table
from galdr.prove.trials import try_encounters
from galdr.prove.walker import walk
from galdr.runtime.evening import Evening, GroupSave
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.runtime.text_runner import play

from tests.small_game import Table
from tests.test_buttons import _play
from tests.test_combat import ARMED, FACES, PARTY, STRID, _path, _rolled, _told
from tests.test_encounters import _force
from tests.test_tables import SESSIONS, served

SWEDISH = load_lang("sv-SE")
CREW = PARTY.replace("hp_max: 10, items: [varja, bage, flaska]}",
                     "hp_max: 10, items: [varja, bage, flaska], tactics: slass}") \
    .replace("bo: {name: Bo, hp_max: 10}",
             "bo: {name: Bo, role: faktare, hp_max: 10, items: [varja], tactics: slass}")
KAST = """\
kast:
  rows:
    - target: {pick: lowest_hp}
      do: [{action: kasta, item: flaska}]
"""
ALOUD = "announcer: {odds: never, numbers_aloud: never, confirm: {mode: none}}\n"
ZONES = """\
zones:
  porten: {name: porten, adjacent: [garden]}
  garden: {name: gården, adjacent: [porten]}
start_positions: {party: porten}
"""
THREE = CREW + "  cia: {name: Cia, hp_max: 10, tactics: slass}\n"
SLASS = """\
schema: galdr/tactics@2
slass:
  rows:
    - when: current.hp <= 2
      do: [{action: dodge}]
    - target: {pick: lowest_hp}
      do: [{action: attack, item: varja}]
"""
STRONG = ARMED.replace("hp: {fixed: 7}", "hp: {fixed: 30}")
STRONG_BO = CREW.replace("bo: {name: Bo,", "bo: {name: Bo, abilities: {strength: 15},")
SLACK = "schema: galdr/tactics@2\nslass: {rows: [{do: [{action: slack}]}]}\n"
PUT_OUT = """\
extra_actions:
  - id: slack
    label: Släck facklan
    examples: [jag släcker facklan]
    narration: Rollpersonen försöker släcka facklan.
    cost: {action: 1}
    check: {use: ability_check, ability: strength, dc: 12}
    outcomes:
      success: [{set: {flag.slut: true}}]
      failure: []
"""


@pytest.fixture(autouse=True)
def saves_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    return tmp_path / "saves"


def _game(tmp_path: Path, *, party: str = CREW, tactics: str = SLASS, blocks: str = STRONG,
          game: str = "", **files: str) -> Path:
    path = _path(tmp_path, party=party, blocks=blocks, **files)
    (path / "content" / "tactics.yaml").write_text(tactics, encoding="utf-8")
    if game:
        with (path / "game.yaml").open("a", encoding="utf-8") as file:
            file.write(game)
    return path


def _begun(path: Path, faces: list[int], away: tuple[str, ...] = ("Bo",)) -> Table:
    """The encounter, on Ada's first turn."""
    table = Table(path)
    table.engine.sit_down(table.state, table.engine.absent(away))
    _force(table.engine, [*FACES, *faces])
    table.choose("anfall")
    return table


# -- who can be away --------------------------------------------------------------------


@pytest.mark.parametrize("names, party, reason", [
    (["Cia"], CREW, "no player character is called Cia"),
    (["Bo"], PARTY, "Bo has no tactics in party.yaml"),
    (["Ada", "Bo"], CREW, "the game takes at least 1 players, and 0 are left"),
])
def test_an_evening_that_cannot_be_played_is_refused(tmp_path, names, party, reason):
    engine = Table(_game(tmp_path, party=party)).engine
    with pytest.raises(SeatingError, match=reason):
        engine.absent(names)


def test_a_name_is_heard_as_at_the_table_and_counts_once(tmp_path):
    table = Table(_game(tmp_path))
    assert table.engine.absent(["bo", "Bo", "bo!"]) == ["bo"]
    assert table.engine.absent([]) == []
    told = table.engine.sit_down(table.state, ["bo"])
    assert told.text == "Bo är med i kväll utan spelare."
    # The next evening everybody is back.
    assert table.engine.sit_down(table.state) is None and table.state.seated == ["ada", "bo"]


def test_a_table_that_is_not_there_and_a_weapon_nobody_has_are_named(tmp_path):
    with pytest.raises(PackageError, match="'smyger'"):
        load_package(_game(tmp_path / "a", party=CREW.replace("slass", "smyger")))
    with pytest.raises(PackageError, match="bage"):
        load_package(_game(tmp_path / "b", tactics=SLASS.replace("varja", "bage"),
                           party=CREW.replace("varja, bage", "varja")))


def test_a_characters_table_is_checked_as_a_players(tmp_path):
    # Its menu is the player's: nobody else can throw a flask.
    throws = SLASS.replace("do: [{action: dodge}]", "target: {pick: lowest_hp}\n"
                           "      do: [{action: kasta, item: flaska}]")
    only_ada = CREW.replace("items: [varja], tactics: slass", "items: [varja]")
    assert load_package(_game(tmp_path / "a", tactics=throws, party=only_ada))
    shared = STRONG.replace("  items: [varja]", "  items: [varja]\n  tactics: slass")
    with pytest.raises(PackageError, match="the action for someone no player plays 'kasta'"):
        load_package(_game(tmp_path / "b", tactics=throws, party=only_ada, blocks=shared))


def test_a_character_nobody_can_stand_in_for_is_warned_of(tmp_path):
    def warned(name: str, **files: str) -> list[str]:
        return [line for line in lint(load_package(_game(tmp_path / name, **files)).package)
                if "away" in line]
    assert warned("a") == []
    assert load_package(_game(tmp_path / "c", party=CREW.replace(
        "items: [varja], tactics: slass", "items: [varja]"))).package.can_be_away == ["ada"]
    for name, party in ("d", CREW), ("e", PARTY):
        everybody = _game(tmp_path / name, party=party)
        text = (everybody / "game.yaml").read_text(encoding="utf-8")
        (everybody / "game.yaml").write_text(text.replace("min: 1", "min: 2"), encoding="utf-8")
        package = load_package(everybody).package
        assert package.can_be_away == [] and not [one for one in lint(package) if "away" in one]
    assert warned("b", party=PARTY) == [
        f"party.yaml: {one} has no tactics, so its player cannot be away for an evening"
        for one in ("ada", "bo")]


# -- in an encounter --------------------------------------------------------------------


def test_the_character_fights_by_its_table_and_the_game_waits_for_the_others(tmp_path):
    # Bo hits with 18 and does 4; the guard then misses.
    table = _begun(_game(tmp_path), [18, 4, 1, 2])
    result = table.choose("pass_turn")
    assert _rolled(result)[:2] == [("hit", [18]), ("harm", [4])]
    assert table.state.mode.combatants["vakt"].hp < 30
    assert (table.state.mode.seat, table.state.mode.round) == ("ada", 2)
    assert "Bo träffar vakten med värjan." in _told(table)
    assert "Bo, din tur" not in _told(table)


def test_the_others_turn_is_said_and_only_theirs(tmp_path):
    path = _game(tmp_path, game=ALOUD)
    table = _begun(path, [18, 4, 1, 2])
    said = " ".join(one.text for one in table.choose("pass_turn").segments)
    assert said.startswith("Bo anfaller vakten med värjan. Träff.") and "Ada, din tur." in said
    assert "Bo, din tur" not in said


def test_a_fight_can_begin_with_the_turn_of_someone_away(tmp_path):
    table = Table(_game(tmp_path))
    table.engine.sit_down(table.state, ["bo"])
    _force(table.engine, [1, 19, 17, 3, 1, 2])  # Bo goes first, and then the guard
    result = table.choose("anfall")
    assert [name for name, _ in _rolled(result)] == ["ini", "ini", "hit", "harm", "choice", "hit"]
    assert table.state.mode.seat == "ada" and table.state.mode.round == 1


def test_when_no_row_fits_the_turn_is_given_on(tmp_path):
    table = _begun(_game(tmp_path, tactics=SLASS.replace("current.hp <= 2", "mode.round > 3")
                         .replace("pick: lowest_hp", "pick: lowest_hp, among: target.hp > 90")),
                   [1, 2])
    assert [name for name, _ in _rolled(table.choose("pass_turn"))] == ["choice", "hit"]
    assert table.state.mode.seat == "ada" and table.state.mode.round == 2


def test_a_natural_20_wakes_someone_away_to_act_at_once(tmp_path):
    table = _begun(_game(tmp_path, tactics=SLASS.replace("current.hp <= 2", "current.hp > 90")),
                   [20, 16, 5, 1, 2])
    result = table.choose("flaska/kasta/bo")
    assert [name for name, _ in _rolled(result)][:3] == ["save", "hit", "harm"]
    assert table.state.mode.seat == "ada"


def test_nobody_is_told_that_it_is_the_turn_of_someone_away(tmp_path):
    # Bo is woken by a natural 20, moves and attacks, and Ada never hears "Bo, din tur".
    path = _game(tmp_path, game=ALOUD,
                 encounter=STRID.replace("{ref: vakt}", "{ref: vakt, zone: garden}") + ZONES,
                 tactics=_closing(SLASS))
    table = _begun(path, [20, 16, 5, 1, 2])
    result = table.choose("flaska/kasta/bo")
    said = " ".join(one.text for one in result.segments)
    assert [name for name, _ in _rolled(result)][:3] == ["save", "hit", "harm"]
    assert "Bo anfaller vakten med värjan." in said and "Ada, din tur." in said
    assert "Bo, " not in said


def _closing(tactics: str) -> str:
    """A table that first takes its owner to the target's zone."""
    return tactics.replace("current.hp <= 2", "false == true").replace(
        "do: [{action: attack, item: varja}]",
        "do: [{action: move, toward: zone(target)}, {action: attack, item: varja}]")


def test_someone_away_who_moves_and_wins_leaves_nothing_said_of_a_turn(tmp_path):
    path = _game(tmp_path, game=ALOUD, blocks=ARMED, tactics=_closing(SLASS), encounter=STRID.replace(
        "{ref: vakt}", "{ref: vakt, zone: garden}") + ZONES)
    result = _begun(path, [18, 7]).choose("pass_turn")
    assert result.left == [("strid", "victory")]
    assert not [one.text for one in result.segments if "Bo, " in one.text or "tur" in one.text]


def test_a_table_is_read_once_a_turn(tmp_path):
    # Bo goes to the yard in one turn and strikes in the next, for the row that moves holds no blow.
    path = _game(tmp_path, tactics="""\
schema: galdr/tactics@2
slass:
  rows:
    - when: "distance(current, 'vakt') > 0"
      target: {pick: nearest}
      do: [{action: move, toward: zone(target)}]
    - target: {pick: nearest}
      do: [{action: attack, item: varja}]
""", encounter=STRID.replace("{ref: vakt}", "{ref: vakt, zone: garden}") + ZONES)
    table = _begun(path, [1, 18, 4, 1])
    assert "Bo anfaller" not in " ".join(table.choose("pass_turn").effects)
    assert table.state.mode.combatants["bo"].zone == "garden"
    assert table.state.mode.combatants["vakt"].hp == 30
    table.choose("pass_turn")
    assert table.state.mode.combatants["vakt"].hp < 30


def test_what_someone_away_does_belongs_to_the_others_part_of_the_turn(tmp_path):
    table = _begun(_game(tmp_path, game=ALOUD +
                                        "narration: {combat: hybrid}\n"), [15, 3, 18, 4, 1, 2])
    table.ai.requests.clear()
    table.choose("attack/varja/vakt")
    own, others = [request[-1]["content"] for request in table.ai.requests]
    assert "Ada träffar vakten med värjan." in own and "Bo träffar" not in own
    assert "Bo träffar vakten med värjan." in others and "Ada träffar" not in others


def test_what_someone_away_does_with_a_device_is_told(tmp_path):
    crew = CREW.replace("items: [varja], tactics: slass", "items: [varja, flaska], tactics: kast")
    table = _begun(_game(tmp_path, party=crew, tactics=SLASS + KAST), [1, 2])
    table.choose("pass_turn")
    assert table.state.mode.combatants["vakt"].hp == 18
    assert "Bo gör så här: Kasta flaskan på vakten." in _told(table)


@pytest.mark.parametrize("face, went", [(10, "Bo lyckas."), (9, "Bo misslyckas.")])
def test_a_check_someone_away_makes_is_their_own(tmp_path, face, went):
    # Bo's strength gives +2 and Ada's nothing, so that a 10 is enough for him alone.
    path = _game(tmp_path, encounter=STRID + PUT_OUT, tactics=SLACK, party=STRONG_BO,
                 game=ALOUD.replace("}}", "}, physical_dice: [ability_check]}"))
    table = _begun(path, [face, 1, 2])
    done = table.choose("pass_turn")
    assert done.window is None
    said = [part.text for part in done.segments]
    assert said[:2] == ["Bo väljer: Släck facklan.",
                        "Det lyckas." if face == 10 else "Det lyckas inte."]
    assert table.state.narrative_flags.flags.get("slut", False) is (face == 10)
    assert went in _told(table) and "Ada lyckas" not in _told(table)


def test_a_trial_where_someone_away_begins_with_a_check(tmp_path):
    path = _game(tmp_path, encounter=STRID + PUT_OUT, tactics=SLACK, party=STRONG_BO)
    checked, game = open_table(_proofs(path, "{persona: star, runs: 30, away: [bo]}"))
    [seen] = try_encounters(checked, ProofEngine(game))
    assert (seen.failed, seen.failure) == (0, "")


def test_inspiration_someone_away_has_is_never_waited_for_or_spent(tmp_path):
    aloud = ("announcer:\n  odds: before_roll\n  numbers_aloud: on_request\n"
             "  confirm: {mode: explicit, window_ms: 900}\n")
    table = _begun(_game(tmp_path, game=aloud), [18, 4, 1, 2])
    table.state.party["bo"].marks["heroic_inspiration"] = True
    result = table.choose("pass_turn")
    assert result.window is None and table.state.mode.seat == "ada"
    assert table.state.party["bo"].marks["heroic_inspiration"]


def test_the_fight_is_lost_when_nobody_is_left_standing(tmp_path):
    # The guard fells Ada; Bo goes on alone, without anybody to wait for, until the time is out.
    fells = STRONG.replace("dexterity: 12", "dexterity: 30").replace("fixed: 5", "fixed: 40")
    path = _game(tmp_path, blocks=fells)
    table = Table(path, seed=4)
    table.engine.sit_down(table.state, ["bo"])
    result = table.choose("anfall")
    for _ in range(8):
        if table.state.mode is None:
            break
        assert table.state.mode.seat == "ada"
        result = table.choose("pass_turn")
    assert table.state.mode is None and result.left


def test_rolls_of_someone_away_wait_for_nobody(tmp_path):
    aloud = ("announcer:\n  odds: before_roll\n  numbers_aloud: on_request\n"
             "  confirm: {mode: explicit, window_ms: 900}\n"
             "  physical_dice: [attack_roll, death_save]\n")
    table = _begun(_game(tmp_path, game=aloud), [18, 4, 1, 2])
    result = table.choose("pass_turn")
    assert result.window is None and table.state.mode.seat == "ada"
    assert ("hit", [18]) in _rolled(result)
    asked = table.say("jag slår vakten med värjan")
    assert asked.window is not None and asked.window.by == "ada"


# -- at the table -----------------------------------------------------------------------


def test_with_one_player_left_every_line_is_theirs(tmp_path):
    table = _begun(_game(tmp_path), [18, 4, 1, 2])
    for seat in ("", "Bo", "Ada"):
        event = InputEvent.say("jag väntar").model_copy(update={"seat": seat})
        assert table.engine.who_speaks(table.state, event) == []
    assert table.choose("pass_turn", seat="Bo").event.seat == "ada"


def test_with_several_left_a_line_for_someone_away_is_for_nobody(tmp_path):
    table = Table(_game(tmp_path, party=THREE))
    table.engine.sit_down(table.state, ["bo"])
    line = InputEvent.say("jag lyfter stenen")
    for seat, asked in [("", ["Ada", "Cia"]), ("Bo", ["Ada", "Cia"]), ("Cia", [])]:
        event = line.model_copy(update={"seat": seat})
        assert table.engine.who_speaks(table.state, event) == asked


def test_a_roll_that_waits_for_someone_here_is_theirs(tmp_path):
    aloud = "announcer: {confirm: {mode: explicit, window_ms: 900}}\n"
    table = _begun(_game(tmp_path, game=aloud), [18, 4, 1, 2, 18, 4, 1, 2])
    asked = table.say("jag slår vakten med värjan")
    assert asked.window is not None and asked.window.by == "ada"
    assert table.engine.stand_in(table.state) is None


def test_the_narrator_is_told_who_has_no_player(tmp_path):
    table = Table(_game(tmp_path))
    table.engine.sit_down(table.state, ["bo"])
    table.say("vad händer här?")
    assert "Ada: oskadd\n" in table.prompt
    assert "Bo: oskadd. Spelaren är borta i kväll." in table.prompt


def test_inspiration_passes_by_someone_away(tmp_path):
    start = """\
title: Gården
actions:
  - {id: heja, label: Heja, do: [{call: {rule: grant_inspiration, with: {who: speaker}}}]}
  - {id: anfall, label: Gå till anfall, do: [{start: {encounter: strid}}]}
"""
    crew = CREW + "  cia: {name: Cia, hp_max: 10}\n"
    table = Table(_game(tmp_path, party=crew, start=start,
                        game=ALOUD))
    table.engine.sit_down(table.state, ["bo"])
    held = [table.choose("heja", seat="Ada") and [
        actor for actor, pc in table.state.party.items() if pc.marks.get("heroic_inspiration")]
        for _ in range(3)]
    assert held == [["ada"], ["ada", "cia"], ["ada", "cia"]]
    assert "Alla har redan inspiration. Den nya går förlorad." in [
        one.text for one in table.choose("heja", seat="Ada").segments]


def test_a_journal_says_who_was_away_and_is_played_again(tmp_path):
    path, journal = _game(tmp_path), tmp_path / "j.jsonl"
    table = Table(path, journal=TurnJournal(journal))
    table.engine.sit_down(table.state, ["bo"])
    for action in ("anfall", "pass_turn"):
        table.choose(action)
    table.engine.sit_down(table.state)  # and then Bo's player comes
    table.choose("pass_turn", seat=table.state.mode.seat)
    records = read_journal(journal)
    assert [record.away for record in records] == [[], ["bo"], ["bo"], []]
    again = asyncio.run(replay_journal(Table(path).engine, records))
    assert again.mode == table.state.mode
    assert [pc.hp for pc in again.party.values()] == [pc.hp for pc in table.state.party.values()]


# -- the next evening -------------------------------------------------------------------


async def _silent(segment: Segment, stream: Any) -> None:
    if stream is not None:
        async for _ in stream:
            pass


def _on(evening: Evening) -> list[InputEvent]:
    """Play what needs no player, as a client does before it asks for a line."""
    played = []
    while (event := evening.said_meanwhile()) is not None:
        assert evening.engine.who_speaks(evening.state, event) == []
        asyncio.run(evening.take(event))
        played.append(event)
    return played


def test_a_fight_that_waited_for_someone_now_away_goes_on(tmp_path):
    table = _begun(_game(tmp_path, party=CREW + "  cia: {name: Cia, hp_max: 10}\n"),
                   [2, 18, 4, 1, 2], away=())
    table.choose("pass_turn", seat="Ada")
    assert table.state.mode.seat == "bo"
    save = GroupSave(table.engine, "g")
    save.write(table.state)
    back = save.load()
    table.engine.sit_down(back, ["bo"])
    evening = Evening(table.engine, back, _silent, save)
    [event] = _on(evening)
    assert (event.kind, event.seat) == (InputKind.CHOOSE, "bo")
    assert event.action_id.startswith("attack/varja")
    assert back.mode.seat == "cia"
    assert saves.load_group("g", save.package).away == ["bo"]


@pytest.mark.parametrize("dice", [False, True], ids=["read back", "on the table"])
def test_a_roll_that_waited_for_someone_now_away_is_let_go(tmp_path, dice):
    # Ada fells Bo with the flask on her own turn, and Bo's death save waits when it is his.
    aloud = ("announcer:\n  odds: before_roll\n  numbers_aloud: on_request\n"
             "  confirm: {mode: explicit, window_ms: 900}\n"
             + ("  physical_dice: [death_save]\n" if dice else ""))
    table = _begun(_game(tmp_path, game=aloud), [12, 1, 2, 12, 1, 2], away=())
    # A death save read back waits only for a player who can spend something on it.
    table.state.party["bo"].marks["heroic_inspiration"] = not dice
    asked = table.choose("flaska/kasta/bo", seat="Ada")
    assert asked.window is not None and asked.window.by == "bo"
    save = GroupSave(table.engine, "g")
    save.write(table.state)
    back = save.load()
    table.engine.sit_down(back, ["bo"])
    evening = Evening(table.engine, back, _silent, save)
    assert evening.result.window is not None and evening.result.window.by == "bo"
    [event] = _on(evening)
    assert event.meant == (Meant.ENGINE_ROLLS if dice else Meant.GO)
    assert evening.result.window is None
    assert [roll.name for roll in evening.result.rolls][:1] == ["save"]


def _taken_up(table: Table, away: list[str]) -> Evening:
    """The evening saved and taken up again, with these players away."""
    save = GroupSave(table.engine, "g")
    save.write(table.state)
    back = save.load()
    table.engine.sit_down(back, away)
    return Evening(table.engine, back, _silent, save)


def _says(evening: Evening, text: str, seat: str) -> list[tuple[str, list[int], str]]:
    done = asyncio.run(evening.take(InputEvent.say(text).model_copy(update={"seat": seat})))
    return [(roll.name, roll.faces, roll.source) for roll in done.rolls]


DEATH_DICE = ("announcer:\n  odds: never\n  numbers_aloud: never\n"
              "  confirm: {mode: explicit, window_ms: 900}\n  physical_dice: [death_save]\n")


def test_what_someone_away_did_before_a_die_holds_when_they_are_back(tmp_path):
    # Bo hits by his table and the guard fells Ada, whose die waits as they stop for the night.
    table = _begun(_game(tmp_path, game=DEATH_DICE), [18, 4, 1, 15, 5, 6, 1, 1])
    table.state.party["ada"].hp = 3
    asked = table.choose("pass_turn", seat="Ada")
    assert asked.window is not None and asked.window.by == "ada"
    evening = _taken_up(table, [])
    _says(evening, "tjugo", "Ada")  # which brings her round at once
    state = evening.state
    assert state.away == [] and state.mode.seat == "ada" and state.party["ada"].hp == 1
    assert state.mode.combatants["vakt"].hp < 30


def test_a_die_told_before_its_player_was_away_is_still_theirs(tmp_path):
    table = Table(_game(tmp_path, game=DEATH_DICE, party=THREE))
    _force(table.engine, [18, 15, 12, *[7] * 10])
    table.choose("anfall", seat="Cia")
    fight = table.state.mode
    table.state.party["ada"].hp = table.state.party["bo"].hp = 0
    fight.order, fight.turn, fight.seat = ["cia", "bo", "ada", "vakt"], 0, "cia"
    assert table.choose("pass_turn", seat="Cia").window.by == "bo"
    assert table.say("femton", seat="Bo").window.by == "ada"
    evening = _taken_up(table, ["bo"])
    rolls = _says(evening, "tre", "Ada")
    assert rolls[:2] == [("save", [15], "declared"), ("save", [3], "declared")]
    fight = evening.state.mode
    assert (fight.combatants["bo"].death_s, fight.combatants["ada"].death_f) == (1, 1)
    assert evening.state.away == ["bo"]


@pytest.mark.parametrize("party", [CREW, THREE], ids=["two", "three"])
def test_what_someone_now_away_said_is_not_said_by_another(tmp_path, party):
    dice = DEATH_DICE.replace("death_save", "ability_check")
    table = Table(_game(tmp_path, game=dice, party=party))
    table.choose("lyft", seat="Ada")
    assert table.play(InputEvent.let_go()).window.by == "ada"
    assert table.say("Vila", seat="Bo").heard.meant == Meant.LATER
    evening = _taken_up(table, ["bo"])
    _says(evening, "14", "ada")
    assert evening.said_meanwhile() is None


def test_nobody_is_asked_for_the_die_of_someone_now_away(tmp_path):
    dice = DEATH_DICE.replace("death_save", "ability_check")
    table = Table(_game(tmp_path, game=dice))
    table.choose("lyft", seat="Bo")
    table.play(InputEvent.let_go())
    here = [part.text for part in table.engine.where(_taken_up(table, []).state)]
    gone = [part.text for part in table.engine.where(_taken_up(table, ["bo"]).state)]
    assert "Bo, slå en tjugosidig." in here and here[:-1] == gone


def test_nobody_is_told_that_someone_now_away_is_waited_for(tmp_path):
    table = _begun(_game(tmp_path), [18, 4, 1, 2], away=())
    table.choose("pass_turn", seat="Ada")
    assert table.state.mode.seat == "bo"
    evening = _taken_up(table, ["bo"])
    said = " ".join(part.text for part in table.engine.where(evening.state))
    assert "Bo" in said and "tur" not in said
    [event] = _on(evening)
    # What comes next is Ada's, and so is the menu.
    assert event.seat == "bo" and evening.state.mode.seat == "ada"
    assert "dodge" in [action["id"] for action in evening.result.available_actions]


# -- the clients ------------------------------------------------------------------------


def test_the_text_runner_says_who_is_along_and_never_asks_who_spoke(tmp_path):
    lines, out = iter(["Gå till anfall", "Avsluta"]), io.StringIO()

    async def read() -> str | None:
        return next(lines, None)

    path = _game(tmp_path)
    asyncio.run(play(path, read, out, seed=1, away=["Bo"]))
    assert "[Bo är med i kväll utan spelare.]" in out.getvalue()
    assert "Vem var det" not in out.getvalue()
    with pytest.raises(SeatingError):
        asyncio.run(play(path, read, out, seed=1, away=["Cia"]))


def test_the_command_lines_refuse_a_name_nobody_has(tmp_path, capsys):
    path = _game(tmp_path)
    assert main(["play", str(path), "--away", "Cia"]) == 2
    assert main(["prove", str(path), "--away", "Cia"]) == 2
    assert capsys.readouterr().err.count("no player character is called Cia") == 2
    with pytest.raises(SystemExit) as stopped:
        voice_play.main(["--game", str(path), "--profile", "mock_voice", "--away", "Cia"])
    assert stopped.value.code == 2
    assert "no player character is called Cia" in capsys.readouterr().err


def test_only_those_who_are_here_get_a_button(tmp_path):
    speaker, table = _play(_game(tmp_path, party=THREE), [("1", "Ada"), ("2", "")], away=["Bo"])
    assert speaker.texts[0] == SWEDISH.text(
        "engine_lines.roll_call_button", names="Ada eller Cia")
    assert "Bo är med i kväll utan spelare." in speaker.texts
    assert [table.seat(key) for key in "12"] == ["ada", "cia"]


def test_with_one_player_left_nobody_presses_to_be_known(tmp_path):
    speaker, _ = _play(_game(tmp_path), [("1", "Gå till anfall")], away=["Bo"])
    assert speaker.texts[0] == "Bo är med i kväll utan spelare."
    assert not any("knapp" in text or "Vem var det" in text for text in speaker.texts)


def test_the_voice_loop_takes_no_line_from_someone_away(tmp_path):
    speaker, _ = _play(_game(tmp_path, party=THREE), [
        ("1", "Ada"), ("2", ""), ("3", "jag lyfter stenen"), ("3", "Bo"), ("3", "Cia"),
        ("1", "Avsluta")], away=["Bo"])
    assert speaker.texts.count("Vem var det som sa det, Ada eller Cia?") == 2


def test_the_voice_loop_takes_a_saved_evening_up_with_those_who_are_here(tmp_path):
    path = _game(tmp_path, party=THREE)
    _play(path, [("1", "Ada"), ("2", "Bo"), ("3", ""), ("1", "Avsluta")], group="g")
    speaker, _ = _play(path, [(None, "ja"), ("1", "Ada"), ("2", "")], group="g", away=["Bo"])
    assert SWEDISH.text("engine_lines.resume", name="Ada och Cia") in speaker.texts
    assert speaker.texts.count("Bo är med i kväll utan spelare.") == 1


def test_the_server_seats_those_who_are_here(tmp_path):
    client, tables = served(_game(tmp_path))
    game = client.get("/api/v1/scenario").json()
    assert game["can_be_away"] == ["Ada", "Bo"]
    refused = client.post(SESSIONS, json={"group": "g", "away": ["Ada", "Bo"]})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "too_few")
    refused = client.post(SESSIONS, json={"group": "g", "away": ["Nils"]})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "away")
    opened = client.post(SESSIONS, json={"group": "g", "away": ["Bo"]}).json()
    assert opened["seats"] == []
    first = client.post(f"{SESSIONS}/{opened['session_id']}/enter").json()
    assert first["segments"][0]["text"] == "Bo är med i kväll utan spelare."
    # Another phone that joins the table does not change who is here.
    joined = client.post(SESSIONS, json={"group": "g"}).json()
    assert joined["session_id"] == opened["session_id"]
    assert tables.get(opened["session_id"]).state.away == ["bo"]


def test_the_server_goes_on_for_someone_now_away_as_the_evening_is_taken_up(tmp_path):
    path = _game(tmp_path)
    client, _ = served(path)
    session = client.post(SESSIONS, json={"group": "g", "seed": 2}).json()["session_id"]
    client.post(f"{SESSIONS}/{session}/enter")
    choose = f"{SESSIONS}/{session}/input"
    client.post(choose, json={"action_id": "anfall", "seat": "Ada"})
    while _waited_for(client, session) == "ada":  # until it is Bo's turn, however the dice fell
        client.post(choose, json={"action_id": "pass_turn", "seat": "Ada"})
    assert _waited_for(client, session) == "bo"
    client, tables = served(path)
    opened = client.post(SESSIONS, json={
        "group": "g", "away": ["Bo"], "answers": {"resume_question": "ja"}}).json()
    back = client.post(f"{SESSIONS}/{opened['session_id']}/enter").json()
    assert back["segments"][0]["text"] == "Bo är med i kväll utan spelare."
    state = tables.get(opened["session_id"]).state
    assert state.mode is None or state.mode.seat == "ada"


def _waited_for(client: Any, session: str) -> str:
    """Whom the encounter of a session waits for."""
    mode = client.app.state.tables.get(session).state.mode
    return mode.seat if mode is not None else ""


# -- tests and proofs -------------------------------------------------------------------


def _proofs(path: Path, trial: str) -> Path:
    (path / "proofs.yaml").write_text(
        f"schema: galdr/proofs@2\nencounters: {{strid: [{trial}]}}\n"
        "personas: {star: {rows: [{when: mode.round > 9, do: [{action: dodge}]}]}}\n",
        encoding="utf-8")
    return path


def test_a_trial_leaves_someone_to_its_own_table(tmp_path):
    soft = ARMED.replace("hp: {fixed: 7}", "hp: {fixed: 1}").replace("ac: 13", "ac: 1")
    path = _game(tmp_path, blocks=soft)
    # The persona does nothing at all, so only Bo's own table can win.
    for away, wins in [("", 0), (", away: [bo]", 12)]:
        checked, game = open_table(_proofs(path, f"{{persona: star, runs: 12{away}}}"))
        [seen] = try_encounters(checked, ProofEngine(game))
        assert (seen.exits["victory"] >= 10) == bool(wins) and seen.failed == 0
    checked, game = open_table(_proofs(path, "{persona: star, runs: 12}"))
    engine = ProofEngine(game)
    engine.away = ["bo"]  # ``--away`` holds for the fights too
    [seen] = try_encounters(checked, engine)
    assert seen.exits["victory"] >= 10


@pytest.mark.parametrize("away, reason", [
    ("[cia]", "'cia'"), ("[ada, bo]", "the game takes at least 1 players"),
    ("[ada]", "ada has no tactics in party.yaml")])
def test_a_trial_can_only_leave_out_who_can_be_away(tmp_path, away, reason):
    crew = CREW if away != "[ada]" else CREW.replace("flaska], tactics: slass", "flaska]")
    path = _proofs(_game(tmp_path, party=crew), f"{{persona: star, away: {away}}}")
    with pytest.raises(PackageError, match=reason):
        open_table(path)


def test_an_evening_for_fewer_can_be_proved(tmp_path):
    path = _game(tmp_path, blocks=ARMED)
    checked, game = open_table(path)
    engine = ProofEngine(game)
    whole = report(checked, engine, walk(checked, engine), play_at_random(checked, engine, runs=2))
    assert any("--away NAME" in line for line in whole.limits)
    engine.away = engine.absent(["Bo"])
    assert engine.create_session().away == ["bo"]
    seen, played = walk(checked, engine), play_at_random(checked, engine, runs=6)
    assert seen.seats == ["ada"] and not played.failures
    text = render(report(checked, engine, seen, played))
    assert "The players of bo were away from the walk" in " ".join(text.split())


def test_nobody_forgets_someone_who_could_not_speak(tmp_path):
    # Bo comes out of the fight at 0 hit points, but nobody is there to play him afterwards.
    fells = STRONG.replace("dexterity: 12", "dexterity: 30")
    checked, game = open_table(_game(tmp_path, blocks=fells))
    engine = ProofEngine(game)
    engine.away = ["bo"]
    played = play_at_random(checked, engine, runs=6)
    assert not played.failures
    assert {one.who for one in played.encounters[0].fallen} <= {"ada"}


def test_a_playthrough_for_fewer_leaves_the_others_without_a_player(tmp_path):
    path = _game(tmp_path)
    (path / "tests" / "playthroughs").mkdir(parents=True, exist_ok=True)
    (path / "tests" / "playthroughs" / "ensam.yaml").write_text("""\
schema: galdr/playthrough@2
seed: 1
players: 1
steps:
  - {say: Gå till anfall, expect: {action: anfall}}
  - {say: Jag väntar, expect: {action: pass_turn}}
  - {say: Jag väntar, expect: {action: pass_turn}}
""", encoding="utf-8")
    checked, game = open_table(path)
    [done] = run_tests(checked, game).plays
    assert done.problems == []


def test_a_playthrough_leaves_nobody_out_whom_no_table_plays(tmp_path):
    path = _game(tmp_path, party=PARTY)
    (path / "tests" / "playthroughs").mkdir(parents=True, exist_ok=True)
    (path / "tests" / "playthroughs" / "ensam.yaml").write_text(
        "schema: galdr/playthrough@2\nseed: 1\n"
        "steps: [{say: Gå till anfall, expect: {action: anfall}}]\n", encoding="utf-8")
    checked, game = open_table(path)
    [done] = run_tests(checked, game).plays
    assert done.problems == []


def test_the_voices_of_the_two_packs_say_it():
    for locale in ("sv-SE", "en-GB"):
        assert "Bo" in load_lang(locale).text("engine_lines.away_tonight", names="Bo")
