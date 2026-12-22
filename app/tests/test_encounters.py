"""Encounters: a ruleset's mode played from its start to an exit and back into the scenes."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core import saves
from galdr.core.engine import GaldrEngine
from galdr.core.saves import CheckpointError
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind
from galdr.expr.evaluator import ExprError
from galdr.pkg.expressions import MODE
from galdr.pkg.game import load_game
from galdr.pkg.loader import PackageError
from galdr.rules.context import Frame
from galdr.rules.effects import EffectError
from galdr.rules.rng import ForcedRng
from galdr.runtime.journal import ReplayMismatch, TurnJournal, read_journal, replay_journal
from galdr.services.mock_service import MockAIService
from galdr.story import runner

from tests.small_game import Table, package, spoken

PARTY = """\
schema: galdr/party@2
creation: standard_array
pcs:
  ada: {name: Ada, abilities: {dexterity: 14}, hp_max: 10}
  bo: {name: Bo, hp_max: 10}
"""

CAST = """\
schema: galdr/cast@2
narrator: {name: Berättaren, voice: narrator}
vera: {name: Vera, voice: narrator, statblock: kapten}
olle: {name: Olle, voice: narrator}
"""

BLOCKS = """\
schema: galdr/statblocks@2
kapten: {name: En kapten, side: party, hp: {fixed: 20}, initiative: {fixed: 10}}
vakt: {name: En vakt, hp: {fixed: 7}, initiative: {fixed: 12}}
hund: {name: En hund, hp: {fixed: 5}, initiative: {fixed: 12}, abilities: {dexterity: 14}}
"""

STRID = """\
schema: galdr/encounter@2
id: strid
mode: combat
combatants:
  - {ref: vera}
  - {ref: vakt, id: vakt_1}
  - {ref: hund}
  - {ref: vakt, id: vakt_2}
max_rounds: 2
exits:
  victory: {goto: kvall1/start}
  defeat: {goto: kvall1/start}
  timeout:
    goto: kvall1/efter
    do: [{set: {flag.slut: true}}]
"""

STATE = """\
flags:
  slut: {type: bool, default: false}
  fara: {type: bool, default: false}
counters:
  varv: {start: 0, min: 0, max: 100}
  klockan: {start: 0, min: 0, max: 100}
hooks:
  after_turn:
    - {add: {counter.varv: 1}}
"""

START = """\
title: Gården
exits: {dit: efter}
actions:
  - id: vanta
    label: Vänta
  - id: anfall
    label: Gå till anfall
    do: [{start: {encounter: strid}}]
  - id: skada
    label: Skada Vera
    do: [{damage: {amount: 3, target: vera}}]
  - id: vila
    label: Vila
    do: [{heal: {amount: 10, target: ada}}, {heal: {amount: 10, target: bo}}]
  - id: lat_bli
    label: Låt bli
    do: [{set: {flag.fara: true}}]
triggers:
  - id: klocka
    when: scene.player_turns >= 2
    do: [{add: {counter.klockan: 1}}]
"""

EFTER = """\
title: Efteråt
location: dit
enter_when: flag.slut
actions:
  - id: igen
    label: En gång till
    do: [{start: {encounter: strid}}]
"""

ROOMS = "rooms:\n  dit: {name: ladan}\n"
# Ada rolls 15 + 2 and Bo 3. The dog's Dexterity puts it before the guards at
# 12, and Vera has 10.
FACES = [15, 3]
ORDER = ["ada", "hund", "vakt_1", "vakt_2", "vera", "bo"]


def _game(tmp_path: Path, *, encounter: str = STRID, start: str = START, efter: str = EFTER,
          blocks: str = BLOCKS, party: str = PARTY, state: str = STATE, cast: str = CAST,
          game: str = ROOMS) -> Path:
    path = package(tmp_path, {"start": start, "efter": efter}, state=state, cast=cast, game=game)
    yaml = (path / "game.yaml").read_text(encoding="utf-8")
    (path / "game.yaml").write_text(
        yaml.replace("galdr-classic@1.0.0", "srd521@1.0.0"), encoding="utf-8")
    (path / "party.yaml").write_text(party, encoding="utf-8")
    for name, text in (("content/statblocks.yaml", blocks), ("encounters/strid.yaml", encounter)):
        (path / name).parent.mkdir(exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    return path


def _force(engine: GaldrEngine, faces: list[int]) -> None:
    dice = ForcedRng(faces)
    engine.rules.book.dice = lambda state, mode: dice


def _table(tmp_path: Path, faces: list[int] | None = None, **files: str) -> Table:
    table = Table(_game(tmp_path, **files))
    _force(table.engine, FACES if faces is None else faces)
    return table


def _menu(result) -> list[str]:
    return [action["id"] for action in result.available_actions]


def _pass_to_the_end(table: Table) -> int:
    """Pass every player's turn until the encounter is over; the number of turns it took."""
    turns = 0
    while table.state.mode is not None:
        table.choose("pass_turn", seat=table.state.mode.seat)
        turns += 1
        assert turns < 100
    return turns


def test_an_encounter_where_everyone_passes_runs_out_and_leads_back_to_the_scenes(tmp_path):
    table = _table(tmp_path)
    result = table.choose("anfall", seat="Ada")
    fight = table.state.mode
    assert fight is not None and (fight.id, fight.round, fight.order) == ("strid", 1, ORDER)
    assert fight.seat == "ada" and _menu(result) == ["dodge", "pass_turn"]
    assert [(roll.name, roll.faces) for roll in result.rolls] == [("ini", [15]), ("ini", [3])]

    # Between Ada's turn and Bo's the creatures take theirs.
    result = table.choose("pass_turn", seat="Ada")
    assert (fight.seat, fight.round) == ("bo", 1) and not result.left
    table.choose("pass_turn", seat="Bo")
    assert (fight.seat, fight.round) == ("ada", 2)
    table.choose("pass_turn", seat="Ada")
    result = table.choose("pass_turn", seat="Bo")

    # Two rounds have passed: the exit's effect let the group into its scene.
    assert table.state.mode is None and result.left == [("strid", "timeout")]
    assert table.state.current_node_id == "efter" and result.path == ["efter"]
    assert _menu(result) == ["igen"]
    assert table.state.player_turns == 5


@pytest.mark.parametrize("rounds", [1, 2, 7])
def test_an_encounter_ends_within_max_rounds(tmp_path, rounds):
    table = _table(tmp_path, encounter=STRID.replace("max_rounds: 2", f"max_rounds: {rounds}"))
    table.choose("anfall", seat="Ada")
    assert _pass_to_the_end(table) == 2 * rounds


def test_an_encounter_ends_by_timeout_when_the_mode_itself_forgets(tmp_path, house):
    house("modes/combat.yaml",
          ("      - {when: mode.round > encounter.max_rounds, exit: timeout}\n", ""))
    table = _table(tmp_path)
    table.choose("anfall", seat="Ada")
    assert _pass_to_the_end(table) == 4
    assert table.state.current_node_id == "efter"


def test_no_scene_trigger_fires_while_the_encounter_is_played(tmp_path):
    table = _table(tmp_path, efter=EFTER.replace("enter_when: flag.slut", "enter_when: flag.fara"))
    table.choose("vanta", seat="Ada")
    counted = lambda: (table.state.variables["counter.klockan"],
                       table.state.variables["counter.varv"], table.state.turns_in_node)
    assert counted() == (0, 1, 1)
    # The trigger was due after this turn, and the encounter came first.
    table.choose("anfall", seat="Ada")
    assert counted() == (0, 1, 2)
    for seat in ("Ada", "Bo", "Ada"):
        table.choose("pass_turn", seat=seat)
        assert counted() == (0, 1, 2)
    # The exit's scene lets nobody in, so the group is back where it was, and
    # there the trigger and the hook are read again. The encounter's turns
    # were none of the scene's.
    result = table.choose("pass_turn", seat="Bo")
    assert result.blocked == ["efter"] and table.state.current_node_id == "start"
    assert table.state.narrative_flags.flags["slut"] is True
    assert counted() == (1, 2, 2)


def test_a_trigger_can_begin_an_encounter_and_is_the_last_of_its_turn(tmp_path):
    start = START.replace("do: [{add: {counter.klockan: 1}}]", "do: [{start: {encounter: strid}}]") \
        + "  - {id: sedan, when: 'true', do: [{add: {counter.klockan: 1}}]}\n"
    table = _table(tmp_path, start=start)
    table.choose("vanta", seat="Ada")
    assert table.state.variables["counter.klockan"] == 1
    result = table.choose("vanta", seat="Ada")
    assert table.state.mode is not None and _menu(result) == ["dodge", "pass_turn"]
    assert table.state.variables["counter.klockan"] == 1


def _back(encounter: str = STRID) -> str:
    """The encounter, with every exit back to the scene it began in."""
    return encounter.replace("kvall1/efter", "kvall1/start")


@pytest.mark.parametrize("once", ["", "    once: true\n"])
def test_an_encounter_and_the_trigger_that_began_it_are_one_turn(tmp_path, once):
    start = START.replace("  - id: klocka\n    when: scene.player_turns >= 2\n",
                          "  - {id: fore, when: scene.player_turns == 2, "
                          "do: [{add: {counter.klockan: 1}}]}\n"
                          f"  - id: klocka\n{once}    when: scene.player_turns == 2\n") \
        .replace("    do: [{add: {counter.klockan: 1}}]\n", "    do: [{start: {encounter: strid}}]\n") \
        + "  - {id: efterat, when: flag.slut, do: [{add: {counter.klockan: 10}}]}\n"
    table = _table(tmp_path, start=start, encounter=_back())
    counted = lambda: (table.state.variables["counter.klockan"],
                       table.state.variables["counter.varv"], table.state.turns_in_node)
    table.choose("vanta", seat="Ada")
    table.choose("vanta", seat="Ada")
    assert table.state.mode is not None and counted() == (1, 2, 2)
    # The hook and the first trigger have had this turn; the one after has not.
    _pass_to_the_end(table)
    assert table.state.mode is None and counted() == (11, 2, 2)


def test_a_turn_reports_every_encounter_that_ended_in_it(tmp_path):
    path = _game(tmp_path, efter=EFTER.replace("enter_when: flag.slut\n", "") + """\
triggers:
  - {id: ater, once: true, when: 'true', do: [{start: {encounter: strid}}]}
""", encounter=STRID.replace("defeat: {goto: kvall1/start}", "defeat: {goto: kvall1/efter}"))
    game, ai = load_game(path), MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package,
                         journal=TurnJournal(tmp_path / "kvall.jsonl"))
    state = engine.create_session(rng_seed=3)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    for pc in state.party.values():
        pc.hp = 0  # with every player character out, an encounter is lost as it begins
    result = asyncio.run(engine.process_turn(
        state.session_id, InputEvent(kind=InputKind.CHOOSE, action_id="anfall", seat="Ada")))
    assert result.left == [("strid", "defeat"), ("strid", "defeat")]
    assert read_journal(tmp_path / "kvall.jsonl")[-1].left == result.left


def test_cast_members_with_the_same_stat_block_act_together(tmp_path):
    cast = CAST + "nils: {name: Nils, voice: narrator, statblock: vakt}\n" \
        "per: {name: Per, voice: narrator, statblock: vakt}\n"
    encounter = STRID.replace("{ref: vakt, id: vakt_1}", "{ref: nils}") \
        .replace("{ref: hund}", "{ref: per}")
    # Bo and the guards are equal, so one draw decides; three guards are one place.
    table = _table(tmp_path, [8, 12, 2], cast=cast, encounter=encounter)
    table.choose("anfall", seat="Ada")
    assert table.state.mode.order == ["nils", "per", "vakt_2", "bo", "ada", "vera"]


def test_equal_initiative_goes_to_the_higher_dexterity_and_then_to_a_journaled_draw(tmp_path):
    # Both guards share one place. Bo and the guards have 12 and Dexterity 10,
    # the dog 12 and Dexterity 14; Ada and Vera have 10, and Ada's is 14.
    table = _table(tmp_path, faces=[8, 12, 2])
    result = table.choose("anfall", seat="Ada")
    assert table.state.mode.order == ["hund", "vakt_1", "vakt_2", "bo", "ada", "vera"]
    assert [(roll.name, roll.sides, roll.faces) for roll in result.rolls] == [
        ("ini", 20, [8]), ("ini", 20, [12]), ("turn_order", 2, [2])]


def test_the_other_face_of_the_draw_puts_the_player_first(tmp_path):
    table = _table(tmp_path, faces=[8, 12, 1])
    table.choose("anfall", seat="Ada")
    assert table.state.mode.order == ["hund", "bo", "vakt_1", "vakt_2", "ada", "vera"]


def test_an_exit_runs_its_effects_before_its_goto(tmp_path):
    efter = EFTER + "on_enter:\n  - {if: flag.slut, then: [{add: {counter.klockan: 50}}]}\n"
    table = _table(tmp_path, efter=efter)
    table.choose("anfall", seat="Ada")
    _pass_to_the_end(table)
    assert table.state.variables["counter.klockan"] == 50


def test_only_the_player_whose_turn_it_is_has_a_menu(tmp_path):
    table = _table(tmp_path)
    table.choose("anfall", seat="Ada")
    before = table.state.mode.model_copy(deep=True)
    for seat, line in (("Bo", "Avstå"), ("Ada", "jag går till ladan"), ("Ada", "vänta"),
                       ("Bo", "gå till anfall")):
        result = table.say(line, seat=seat)
        assert result.resolution.action is None, line
        assert table.state.mode == before and table.state.current_node_id == "start"
    assert table.choose("vanta", seat="Ada").resolution.action is None
    result = table.say("Avstå", seat="Ada")
    assert result.resolution.action.id == "pass_turn"
    assert table.state.mode.seat == "bo"


def test_who_asks_out_of_turn_what_there_is_to_do_hears_no_empty_menu(tmp_path):
    table = _table(tmp_path)
    table.choose("anfall", seat="Ada")
    assert spoken(table.say("vad kan jag göra", seat="Bo"))[-1][1] == "Jag lyssnar."
    assert spoken(table.say("vad kan jag göra", seat="Ada"))[-1][1] == \
        "Ni kan: Ducka och parera, Avstå."


def test_a_question_asked_before_an_encounter_is_not_waiting_in_it_or_after_it(tmp_path):
    start = START.replace("    label: Låt bli\n", "    label: Låt bli\n    confirm: true\n")
    table = _table(tmp_path, FACES * 2, start=start, encounter=_back())
    table.choose("lat_bli", seat="Ada")
    assert table.state.session_id in table.engine._pending
    table.choose("anfall", seat="Bo")
    assert table.state.session_id not in table.engine._pending
    assert table.say("Ja, jag avstår", seat="Ada").resolution.action.id == "pass_turn"

    # An encounter that is over as it begins takes the question with it too.
    for pc in table.state.party.values():
        pc.hp = 0
    _pass_to_the_end(table)
    table.choose("lat_bli", seat="Ada")
    assert table.choose("anfall", seat="Bo").left == [("strid", "defeat")]
    table.say("Ja", seat="Ada")
    assert table.state.narrative_flags.flags.get("fara") is not True


def test_a_cast_member_on_the_partys_side_is_not_in_the_party(tmp_path):
    table = _table(tmp_path)
    table.choose("anfall", seat="Ada")
    rules = table.engine.rules
    ctx = rules.context(table.state, "start", speaker="ada")
    assert list(table.state.party) == ["ada", "bo"]
    assert ctx.value("party") == ("ada", "bo")
    assert ctx.value("enemies") == ("vakt_1", "hund", "vakt_2")
    assert ctx.value("combatants") == ("ada", "bo", "vera", "vakt_1", "hund", "vakt_2")
    assert ctx.holds("all(p in party: p.is_pc)", Frame(MODE))
    assert ctx.field("actor", "vera", "side") == "party"
    assert ctx.field("actor", "vera", "is_pc") is False
    with pytest.raises(ExprError):
        ctx.field("actor", "ada", "init_fixed")


def test_a_hurt_cast_member_goes_into_the_next_encounter_as_it_is(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    table = _table(tmp_path, faces=[15, 3, 15, 3])
    result = table.choose("skada", seat="Ada")
    assert result.effects[0] == "Vera förlorade 3 HP (nu: 17)"
    table.choose("vila", seat="Ada")  # healing the party does not heal Vera

    def hit_points(state: GameState) -> int:
        return table.engine.rules.context(state, state.current_node_id, speaker="ada") \
            .field("actor", "vera", "hp")

    table.choose("anfall", seat="Ada")
    assert hit_points(table.state) == 17
    # The guards' are their own, and are gone with the encounter.
    assert table.state.mode.combatants["vakt_1"].hp == 7
    table.engine.rules.book.creatures.write_hp(table.state, "vera", 9)
    table.engine.rules.book.creatures.write_hp(table.state, "vakt_1", 1)
    _pass_to_the_end(table)
    saves.save_group(table.state, "gruppen", "skeleton")
    loaded = saves.load_group("gruppen", "skeleton")
    assert loaded is not None and loaded.cast_hp == {"vera": 9}
    table.engine.resume(loaded)
    table.state = loaded
    table.choose("igen", seat="Ada")
    assert hit_points(loaded) == 9
    assert loaded.mode.combatants["vakt_1"].hp == 7


def test_healing_stops_at_the_most_the_stat_block_gives(tmp_path):
    start = START.replace("{damage: {amount: 3, target: vera}}",
                          "{damage: {amount: 3, target: vera}}, {heal: {amount: 9, target: vera}}")
    table = _table(tmp_path, start=start)
    result = table.choose("skada", seat="Ada")
    assert result.effects[:2] == ["Vera förlorade 3 HP (nu: 17)", "Vera fick 9 HP (nu: 20)"]
    assert table.state.cast_hp == {"vera": 20}


def test_an_encounter_goes_on_after_the_save_is_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "_SAVES_DIR", tmp_path / "saves")
    table = _table(tmp_path)
    table.choose("anfall", seat="Ada")
    table.choose("pass_turn", seat="Ada")
    saves.save_group(table.state, "gruppen", "skeleton")
    loaded = saves.load_group("gruppen", "skeleton")
    assert loaded is not None and loaded.mode == table.state.mode
    table.engine.resume(loaded)
    table.state = loaded
    assert _pass_to_the_end(table) == 3
    assert loaded.current_node_id == "efter"


@pytest.mark.parametrize(("change", "reason"), [
    (lambda fight: setattr(fight, "id", "slaget"), "which the game no longer has"),
    (lambda fight: setattr(fight, "at", "npc_turn"), "in a state its mode no longer has"),
    (lambda fight: fight.combatants.pop("hund"), "with other combatants"),
    (lambda fight: fight.order.remove("hund"), "with other combatants"),
    (lambda fight: setattr(fight, "turn", 6), "with other combatants"),
    (lambda fight: setattr(fight.combatants["hund"], "side", "party"), "with other combatants"),
])
def test_a_save_in_an_encounter_the_game_has_changed_is_refused(tmp_path, change, reason):
    table = _table(tmp_path)
    table.choose("anfall", seat="Ada")
    change(table.state.mode)
    with pytest.raises(CheckpointError, match=reason):
        table.engine.resume(table.state)


def test_a_player_character_the_game_no_longer_has_is_waited_for_in_no_encounter(tmp_path):
    before = _table(tmp_path / "forr")
    now = _table(tmp_path / "nu", party=PARTY.replace("  bo: {name: Bo, hp_max: 10}\n", ""),
                 start=START.replace(", {heal: {amount: 10, target: bo}}", ""))
    saved = before.state.model_copy(deep=True)
    now.state = now.engine.resume(saved)
    assert list(saved.party) == ["ada"]
    now.choose("anfall", seat="Ada")
    _pass_to_the_end(now)
    assert saved.current_node_id == "efter"
    # In the middle of an encounter there is no going on without one of its combatants.
    before.choose("anfall", seat="Ada")
    with pytest.raises(CheckpointError, match="with other combatants"):
        now.engine.resume(before.state)


def test_the_journal_holds_the_encounter_and_replays_it(tmp_path):
    path = _game(tmp_path)

    def engine(journal: TurnJournal | None = None) -> GaldrEngine:
        game, ai = load_game(path), MockAIService()
        return GaldrEngine(game.scenario, ai, ai, package=game.package, journal=journal)

    first = engine(TurnJournal(tmp_path / "kvall.jsonl"))
    state = first.create_session(rng_seed=11)

    def chosen(action: str, seat: str) -> InputEvent:
        return InputEvent(kind=InputKind.CHOOSE, action_id=action, seat=seat)

    async def play() -> None:
        await first.process_turn(state.session_id, InputEvent.start())
        await first.process_turn(state.session_id, chosen("anfall", "Ada"))
        while state.mode is not None:
            await first.process_turn(state.session_id, chosen("pass_turn", state.mode.seat))

    asyncio.run(play())
    records = read_journal(tmp_path / "kvall.jsonl")
    began = next(record for record in records if record.matched == "anfall")
    assert [roll.name for roll in began.rolls][:2] == ["ini", "ini"]
    assert began.encounter is not None and began.encounter.order
    assert records[-1].left == [("strid", "timeout")] and records[-1].encounter is None
    replayed = asyncio.run(replay_journal(engine(), records))
    assert replayed.current_node_id == "efter"
    began.encounter.order.reverse()
    with pytest.raises(ReplayMismatch, match="encounter"):
        asyncio.run(replay_journal(engine(), records))
    # A journal from before the rolls were written is replayed without them.
    began.encounter.order.reverse()
    began.rolls = None
    asyncio.run(replay_journal(engine(), records))


def test_a_mode_that_passes_too_many_states_stops_with_its_chain(tmp_path):
    table = _table(tmp_path)
    limits = table.engine.rules.book.compiled.game.limits.model_copy(update={"steps_per_turn": 4})
    object.__setattr__(table.engine.rules.book.compiled.game, "limits", limits)
    ctx = table.engine.rules.context(table.state, "start", speaker="ada")
    runner.begin(ctx, "strid")  # start, turn_start and await_pc are three of the four
    # Ada's pass leads over end_check to advance; the dog's turn is one too long.
    with pytest.raises(EffectError, match="turn_start -> npc_approach -> npc_turn -> end_check -> advance"):
        runner.act(ctx, "pass_turn")


@pytest.mark.parametrize(("files", "file", "reason"), [
    ({"state": STATE.replace("{add: {counter.varv: 1}}", "{start: {encounter: strid}}")},
     "state.yaml", "after_turn cannot begin an encounter"),
    ({"efter": EFTER + "on_enter: [{start: {encounter: strid}}]\n"},
     "scenes/kvall1/efter.yaml", "on_enter cannot begin an encounter"),
    ({"encounter": STRID.replace("{set: {flag.slut: true}}", "{start: {encounter: strid}}")},
     "encounters/strid.yaml", "exit 'timeout' cannot begin an encounter"),
    ({"encounter": STRID.replace("{set: {flag.slut: true}}", "{goto: kvall1/start}")},
     "encounters/strid.yaml", "exit 'timeout': its effects cannot move the scene on"),
    ({"start": START.replace("[{start: {encounter: strid}}]",
                             "[{start: {encounter: strid}}, {goto: efter}]")},
     "scenes/kvall1/start.yaml", "start stands with another start or a goto on the same way"),
    ({"start": START.replace(
        "[{start: {encounter: strid}}]",
        "[{if: flag.fara, then: [{goto: efter}]}, {start: {encounter: strid}}]")},
     "scenes/kvall1/start.yaml", "start stands with another start or a goto on the same way"),
    ({"start": START.replace(
        "[{start: {encounter: strid}}]",
        "[{for_each: {in: party, as: p, do: [{start: {encounter: strid}}]}}]")},
     "scenes/kvall1/start.yaml", "start stands in a for_each"),
    # Nobody can play it when the evening has ended.
    ({"efter": "title: Slut\nend: true\nlocation: dit\ntriggers:\n"
               "  - {id: sist, when: 'true', do: [{start: {encounter: strid}}]}\n"},
     "scenes/kvall1/efter.yaml", "trigger 'sist' of an end scene cannot begin an encounter"),
    ({"start": START.replace("target: vera", "target: olle")},
     "scenes/kvall1/start.yaml", "a cast member with a stat block"),
])
def test_an_encounter_begins_where_a_player_has_just_acted(tmp_path, files, file, reason):
    with pytest.raises(PackageError) as stopped:
        load_game(_game(tmp_path, **files))
    [issue] = stopped.value.issues
    assert issue.file == file and reason in issue.message


def test_an_encounter_or_a_goto_may_stand_on_different_ways(tmp_path):
    start = START.replace(
        "[{start: {encounter: strid}}]",
        "[{if: flag.fara, then: [{goto: efter}], else: [{start: {encounter: strid}}]}]")
    table = _table(tmp_path, start=start)
    table.choose("anfall", seat="Ada")
    assert table.state.mode is not None
