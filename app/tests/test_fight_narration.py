"""How a fight is told: the player's part and the others', in replies or in written lines (decision 14)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, InputKind, TurnResult
from galdr.pkg.game import load_game
from galdr.pkg.lang import REGISTRY, fact_slots
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError
from galdr.prove.table import ProofEngine
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal
from galdr.runtime.profiles import load_profile
from galdr.runtime.providers import turn_options

from tests.small_game import Table
from tests.test_announcer import ANNOUNCER, CLOCK, _aloud, _fight, _said
from tests.test_combat import BLOCKS, FACES, STRID
from tests.test_encounters import _force
from tests.test_standing_orders import ANYONE, BOTH, RUNNER, RUNS
from tests.test_standing_orders import _package as _by_the_quay
from tests.test_tactics import GUARD, SHIP, SWORD, _tabled
from tests.test_window import FALLS, ROCK, WAITS

HYBRID = "narration: {combat: hybrid}\n"
OTHERS = "narration: {combat: hybrid, npc_narration: written}\n"
WRITTEN = "narration: {combat: written}\n"
# An action of the encounter's own that changes nobody in it, and one that is a throw of the dice.
OWN = """\
extra_actions:
  - id: slack
    label: Släck lanternan
    examples: [jag släcker lanternan]
    narration: Rollpersonen släcker lanternan.
    cost: {action: 1}
    do: [{set: {flag.slut: true}}]
  - id: ropa
    label: Ropa på hjälp
    examples: [jag ropar på hjälp]
    narration: Rollpersonen ropar på hjälp.
    cost: {action: 1}
    check: {use: ability_check, ability: charisma, dc: 10}
    outcomes: {success: [], failure: []}
"""
TWO = STRID.replace("  - {ref: vakt}\n", "  - {ref: vakt}\n  - {ref: vakt, id: vakt_2, name: Ek}\n")
# Ada acts at 20, the guards at 15 and Bo at 10, so both of them act after her.
FAST = GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 15}")
LINES = """\
lines: {
    attack_hit: ["{{ slot.target }} får klingan över armen.", "Den skär genom rocken."],
    attack_missed: ["{{ slot.name }} svär."],
    hurt: ["{{ slot.name }} tar sig åt axeln."],
    condition_gained: ["{{ slot.name }} stannar till."],
    condition_gained.dead: ["{{ slot.name }} faller på rygg."]}
"""


def _with_lines(blocks: str) -> str:
    """The guard of a small game, whose stat block comes last, with written lines of its own."""
    return blocks.rstrip().removesuffix("}") + ", " + LINES.rstrip() + "}\n"


def _path(tmp_path: Path, how: str = HYBRID, blocks: str = FAST, encounter: str = TWO,
          announcer: str = ANNOUNCER) -> Path:
    """A fight in which Bo has a sword too, told as ``how`` says."""
    path = _tabled(tmp_path, SWORD, encounter=encounter, blocks=blocks)
    party = path / "party.yaml"
    party.write_text(party.read_text(encoding="utf-8").replace(
        "bo: {name: Bo, hp_max: 10}", "bo: {name: Bo, hp_max: 10, items: [varja]}"),
        encoding="utf-8")
    return _aloud(path, announcer + how)


def _strikes(path: Path, faces: list[int], text: str = "", **pcs: int) -> tuple[Table, TurnResult]:
    """Ada strikes the guard, and both guards act before Bo."""
    table, _ = _fight(path, faces, **{"ada": 10, "bo": 9, **pcs})
    table.ai.requests.clear()
    return table, table.choose("attack/varja/vakt", text, seat="Ada")


def _asked(table: Table) -> list[str]:
    """What the narrator was given, one text for each reply."""
    return [request[-1]["content"] for request in table.ai.requests]


# -- in two replies ----------------------------------------------------------------

# Ada misses, the first guard hits Bo and the second misses him.
MISS = [2, 19, 3, 1]


def test_what_the_others_do_is_told_in_one_reply_of_its_own(tmp_path):
    table, turn = _strikes(_path(tmp_path), MISS)
    assert _said(turn) == [
        "Slå vakten med värjan.", "Jämna odds.", "Miss.", "*",
        "Vakten anfaller Bo med värjan.", "Träff.", "Bo är skadad.",
        "Ek anfaller Bo med värjan.", "Miss.", "*",
        "Bo, din tur. Efter dig kommer Ada."]
    own, others = _asked(table)
    assert "Ada anfaller vakten med värjan och missar." in own and "Bo" not in own.split("\n\n")[-1]
    assert "Vakten träffar Bo med värjan." in others and "Ek" in others and "Ada anfaller" not in others
    assert turn.usage.llm_calls == 2


def test_a_game_that_does_not_ask_for_it_is_told_in_one_reply(tmp_path):
    table, turn = _strikes(_path(tmp_path, how=""), MISS)
    assert _said(turn).count("*") == 1 and _said(turn)[-2] == "*"
    assert len(_asked(table)) == 1


def test_the_players_part_is_told_as_things_stood_then(tmp_path):
    # The first guard fells Bo, whom the narrator knows as hurt until the announcer has said so.
    # Ek then misses Ada, and Bo's death save ends his turn.
    table, _ = _strikes(_path(tmp_path), [2, 19, 8, 1, 10], bo=3)
    own, others = ([line for line in text.splitlines() if line.startswith("Bo: ")]
                   for text in _asked(table))
    assert own == ["Bo: svårt skadad"] and others == ["Bo: medvetslös"]


@pytest.mark.parametrize(("action", "bo", "faces"), [
    ("pass_turn", 9, [19, 3, 1]),  # nothing was decided in Ada's part
    ("attack/varja/vakt", 10, [2]),  # Bo is next
])
def test_a_turn_with_something_decided_in_one_part_is_told_in_one_reply(tmp_path, action, bo, faces):
    blocks = FAST if action == "pass_turn" else GUARD
    table, _ = _fight(_path(tmp_path, blocks=blocks), faces, bo=bo)
    turn = table.choose(action, seat="Ada")
    assert _said(turn).count("*") == 1


def test_the_half_of_a_line_that_was_missed_is_said_before_what_the_others_do(tmp_path):
    table, _ = _fight(_path(tmp_path, encounter=TWO.replace("exits:", OWN + "exits:")), MISS,
                      ada=10, bo=9)
    said = _said(table.say("jag slår vakten med värjan och släcker lanternan", seat="Ada"))
    assert said[2:5] == ["Miss.", "*", "Ada, resten hann du inte med."]
    assert said[5].startswith("Vakten anfaller Bo")


def test_a_roll_that_leaves_no_fact_is_answered_before_the_others_act(tmp_path):
    path = _path(tmp_path, encounter=TWO + OWN)
    table, _ = _fight(path, [2, 19, 3, 1], bo=9)
    table.ai.requests.clear()
    said = _said(table.choose("ropa", seat="Ada"))
    assert said.index("Det lyckas inte.") + 1 == said.index("*")
    assert said.index("*") < said.index("Vakten anfaller Bo med värjan.") and said.count("*") == 2
    own, others = _asked(table)
    assert "Misslyckande" in own and "Vakten" not in own.split("\n\n")[-1]
    assert "Misslyckande" not in others and "Vakten träffar Bo med värjan." in others


def test_the_guard_against_a_false_hit_reads_each_part_by_itself(tmp_path):
    table, _ = _fight(_path(tmp_path), MISS, bo=9)
    table.ai.mock_reply("Klingan träffar vakten.")
    table.ai.mock_reply("Klingan träffar Bo.")
    turn = table.choose("attack/varja/vakt", seat="Ada")
    assert [event.sentence for event in turn.guard_events] == ["Klingan träffar vakten."]


def test_the_second_request_has_the_players_line_and_the_first_reply_before_it(tmp_path):
    table, _ = _strikes(_path(tmp_path), MISS, "jag hugger mot vakten")
    first, second = table.ai.requests
    assert [message["role"] for message in second[-3:]] == ["user", "assistant", "user"]
    assert second[-3]["content"] == "jag hugger mot vakten"
    assert first[0] == second[0], "the system message is the same, so a provider can reuse it"


def test_what_a_rounds_clock_directs_belongs_to_the_others_part(tmp_path):
    clock = CLOCK.replace("WHO", "bo").replace("AMOUNT", "2") \
        + "    - direct: {text: Regnet tilltar.}\n"
    path = _path(tmp_path, encounter=STRID + clock)
    table, _ = _fight(path, [2, 1, 2], bo=9)
    table.choose("attack/varja/vakt", seat="Ada")
    table.ai.requests.clear()
    turn = table.choose("attack/varja/vakt", seat="Bo")
    own, others = _asked(table)
    assert "Regnet tilltar." in others and "Regnet tilltar." not in own
    assert _said(turn).index("Klockan slår två.") < _said(turn).index("Bo är skadad.")


@pytest.mark.parametrize("held", [False, True])
def test_a_roll_that_waits_in_the_others_part_is_told_once(tmp_path, held):
    path = _path(tmp_path, encounter=STRID + FALLS, announcer=WAITS,
                 blocks=GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}"))
    (path / "rules.yaml").write_text(ROCK, encoding="utf-8")
    # The guard is drawn to Ada as the fight begins, and misses. Bo misses, then Ada saves, Bo
    # does not, and the guard strikes Bo.
    table, _ = _fight(path, [1, 2, 2, 15, 5, 19, 3], ada=9, bo=8)
    table.choose("pass_turn", seat="Ada")
    if held:
        table.state.party["ada"].marks["heroic_inspiration"] = True
    result = table.choose("attack/varja/vakt", seat="Bo")
    said = _said(result)
    while result.window is not None:
        result = table.play(InputEvent.let_go())
        said += _said(result)
    # The table has heard of the rock before Ada's roll, so there is one reply to all of it.
    assert said.count("*") == (1 if held else 2)
    told = [line for line in said if line != "*" and not line.endswith("odds.")]
    assert len(told) == len(set(told))


def test_a_turn_that_leads_to_another_scene_is_told_in_one_reply(tmp_path):
    said = []
    for name, how in (("a", ""), ("b", HYBRID)):
        (tmp_path / name).mkdir()
        # The guard is felled at once, which ends the fight in another scene.
        table, _ = _fight(_path(tmp_path / name, how, GUARD, STRID), [20, 8, 8])
        said.append(_said(table.choose("attack/varja/vakt", seat="Ada")))
    assert said[0] == said[1]


# -- the word cap ------------------------------------------------------------------


def test_a_reply_in_a_fight_has_a_word_cap_of_its_own(tmp_path):
    table, _ = _fight(_path(tmp_path, HYBRID + "limits: {combat_words: 6}\n"), MISS, bo=9)
    table.ai.requests.clear()
    table.ai.mock_reply("Klingan glider av ringbrynjan. Vakten backar ett steg och skrattar.")
    turn = table.choose("attack/varja/vakt", seat="Ada")
    assert all("Högst 6 ord den här gången." in text for text in _asked(table))
    assert "Klingan glider av ringbrynjan." in [segment.text for segment in turn.segments]
    assert not any("Vakten backar" in segment.text for segment in turn.segments)


def test_the_scenes_own_cap_holds_outside_a_fight(tmp_path):
    table = Table(_path(tmp_path, "limits: {combat_words: 6}\n"))
    table.choose("vila", seat="Ada")
    assert "den här gången" not in _asked(table)[-1]


def test_the_walk_counts_the_words_a_reply_in_a_fight_may_have(tmp_path):
    path = _path(tmp_path, HYBRID + "limits: {combat_words: 6}\n")
    engine = ProofEngine(load_game(path).package)
    state, words = engine.create_session(rng_seed=1), []
    _force(engine, [*FACES, *MISS])
    for action in ("anfall", "attack/varja/vakt"):
        event = InputEvent(kind=InputKind.CHOOSE, action_id=action, seat="Ada")
        asyncio.run(engine.process_turn(state.session_id, event))
        words.append((engine.said.replies, engine.said.words))
        state.party["bo"].hp = 9  # the guards go for whoever has the least left
    assert words == [(1, 6), (2, 12)]


# -- in written lines --------------------------------------------------------------


def test_a_fight_in_written_lines_never_asks_the_narrator(tmp_path):
    table, turn = _strikes(_path(tmp_path, WRITTEN, _with_lines(FAST)), [15, 2, 19, 3, 1])
    assert _asked(table) == []
    assert _said(turn) == [
        "Slå vakten med värjan.", "Jämna odds.", "Träff.", "Vakten är svårt skadad.",
        "Vakten tar sig åt axeln.",
        "Vakten anfaller Bo med värjan.", "Träff.", "Bo får klingan över armen.", "Bo är skadad.",
        "Ek anfaller Bo med värjan.", "Miss.", "Ek svär.",
        "Bo, din tur. Efter dig kommer Ada."]
    assert "Vakten tar sig åt axeln." in [entry.text for entry in table.state.dialog_history]


@pytest.mark.parametrize(("how", "action", "named"), [
    (WRITTEN, "slack", ["Släck lanternan."]), (WRITTEN, "pass_turn", ["Avstå."]),
    (WRITTEN, "dodge", []), (HYBRID, "slack", []), (OTHERS, "slack", []),
])
def test_an_action_nothing_else_is_said_of_is_named_in_a_written_fight(tmp_path, how, action, named):
    path = _path(tmp_path, how, _with_lines(FAST), TWO + OWN)
    table, _ = _fight(path, [19, 3, 1, 2], bo=9)
    table.ai.requests.clear()
    said = _said(table.choose(action, seat="Ada"))
    labels = {"Släck lanternan.", "Avstå.", "Undvik."}
    assert [line for line in said if line in labels] == named
    assert not named or said[0] == named[0], "before anybody else acts"
    assert (said.count("*") == 0) == (how == WRITTEN)


@pytest.mark.parametrize("opening", [False, True])
@pytest.mark.parametrize("direct", [False, True])
def test_how_a_written_fight_ended_is_not_told_again_in_the_next_scene(tmp_path, opening, direct):
    encounter = STRID if not direct else STRID.replace(
        "[{set: {flag.slut: true}}]",
        "[{set: {flag.slut: true}}, {direct: {text: Regnet tilltar.}}]")
    path = _path(tmp_path, WRITTEN, _with_lines(GUARD), encounter)
    if opening:
        scene = path / "scenes/kvall1/efter.yaml"
        scene.write_text(scene.read_text(encoding="utf-8")
                         + "opening:\n  - narrator: Ljuset silar in.\n", encoding="utf-8")
    table, turn = _strikes(path, [20, 8, 8])
    told = "\n".join(_asked(table))
    assert table.state.current_node_id == "efter"
    assert "Vakten faller på rygg." in _said(turn)
    assert "träffar vakten" not in told and "vakten är död" not in told.lower()
    assert ("Regnet tilltar." in told) == direct
    assert ("[Ankomst]" in told) != opening
    assert len(_asked(table)) == (1 if direct or not opening else 0)
    assert not opening or _said(turn)[-1] == "Ljuset silar in."


def test_the_action_that_begins_a_written_fight_is_answered_and_what_follows_is_not(tmp_path):
    blocks = _with_lines(GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}"))
    # The guard is drawn to Ada and hits her before she can do anything.
    table, begun = _fight(_path(tmp_path, WRITTEN, blocks, STRID), [1, 19, 3])
    (_, asked) = _asked(table)
    assert "Gå till anfall" in asked and "Vakten" not in asked.split("\n\n")[-1]
    said = _said(begun)
    assert said.index("*") < said.index("Ada får klingan över armen.") and said.count("*") == 1


def test_a_line_that_means_nothing_in_a_written_fight_is_answered_as_before(tmp_path):
    table, _ = _fight(_path(tmp_path, WRITTEN), [])
    table.ai.requests.clear()
    table.say("jag undrar vad klockan är", seat="Ada")
    assert len(_asked(table)) == 1


def test_only_what_the_others_do_is_said_in_written_lines(tmp_path):
    table, turn = _strikes(_path(tmp_path, OTHERS, _with_lines(FAST)), [15, 2, 19, 3, 1])
    said = _said(turn)
    assert said.count("*") == 1 and "Vakten tar sig åt axeln." not in said, "Ada's blow is told"
    assert said.index("*") < said.index("Bo får klingan över armen.") < said.index("Ek svär.")
    assert "Bo" not in _asked(table)[0].split("\n\n")[-1]


def test_the_lines_of_an_outcome_are_taken_in_turn(tmp_path):
    _, turn = _strikes(_path(tmp_path, WRITTEN, _with_lines(FAST)), [2, 19, 1, 19, 1])
    hits = {"Bo får klingan över armen.", "Den skär genom rocken."}
    assert [line for line in _said(turn) if line in hits] == [
        "Bo får klingan över armen.", "Den skär genom rocken."]


def test_two_players_who_hurt_the_same_creature_do_not_hear_the_same_line(tmp_path):
    blocks = _with_lines(GUARD.replace("hp: {fixed: 7}", "hp: {fixed: 80}")).replace(
        "[\"{{ slot.name }} tar sig åt axeln.\"]", "[Han vacklar., Han biter ihop.]")
    table, _ = _fight(_path(tmp_path, WRITTEN, blocks, STRID), [15, 2, 15, 2, 1] * 2, bo=9)
    said = []
    for who in ("Ada", "Bo", "Ada"):
        said += _said(table.choose("attack/varja/vakt", seat=who))
    assert [line for line in said if line.startswith("Han ")] == [
        "Han vacklar.", "Han biter ihop.", "Han vacklar."]


def test_a_stat_block_can_have_a_line_for_what_the_reference_says_it_can():
    said, told = ({key.split(".")[-1] for key in REGISTRY if key.startswith(f"{section}.")}
                  for section in ("announcer", "prompt.encounter"))
    assert said & told == set(fact_slots())


def test_a_condition_with_a_line_of_its_own_has_that_one(tmp_path):
    table, _ = _fight(_path(tmp_path, WRITTEN, _with_lines(FAST)), [20, 8, 8, 1], bo=9)
    said = _said(table.choose("attack/varja/vakt", seat="Ada"))
    assert "Vakten faller på rygg." in said and "Vakten stannar till." not in said


def test_what_a_clock_does_to_a_creature_is_followed_by_its_line(tmp_path):
    clock = CLOCK.replace("WHO", "vakt").replace("AMOUNT", "3")
    path = _path(tmp_path, WRITTEN, _with_lines(GUARD), STRID + clock)
    table, _ = _fight(path, [1, 2])
    table.choose("pass_turn", seat="Ada")
    said = _said(table.choose("pass_turn", seat="Bo"))
    hurt = said.index("Vakten är skadad.")
    assert said[hurt + 1] == "Vakten tar sig åt axeln."
    assert said.index("Klockan slår två.") == hurt - 1


def test_a_direction_is_given_to_the_narrator_in_a_written_fight_too(tmp_path):
    clock = "clock: {on_round_start: [{if: mode.round == 2, then: " \
        "[{direct: {text: Regnet tilltar.}}]}]}\n"
    table, _ = _fight(_path(tmp_path, WRITTEN, GUARD, STRID + clock), [1, 2])
    table.choose("pass_turn", seat="Ada")
    table.ai.requests.clear()
    turn = table.choose("pass_turn", seat="Bo")
    (asked,) = _asked(table)
    assert asked.endswith("Regnet tilltar.") and _said(turn).count("*") == 1


def test_the_blow_of_a_standing_order_is_told_among_the_others_written_lines(tmp_path):
    path = _by_the_quay(tmp_path, BOTH, RUNS, blocks=_with_lines(RUNNER))
    table, _ = _fight(_aloud(path, ANNOUNCER + OTHERS), [15, 3, 15, 3])
    table.choose(ANYONE, seat="Ada")
    table.choose("pass_turn", seat="Ada")
    table.ai.requests.clear()
    turn = table.choose("pass_turn", seat="Bo")
    others = _asked(table)[-1]
    assert "Ada är beredd när vakten ger sig av." in others and "Ada träffar vakten" in others
    assert "tar sig till landgången" not in others, "the guards' own moves are the announcer's"
    assert "Vakten tar sig åt axeln." not in _said(turn), "the narrator tells what the blow did"


# -- what does not change ----------------------------------------------------------


@pytest.mark.parametrize("how", [HYBRID, OTHERS, WRITTEN])
def test_the_dice_and_the_encounter_are_the_same_however_it_is_told(tmp_path, how):
    ends = []
    for name, line in (("a", how), ("b", "")):
        (tmp_path / name).mkdir()
        table = Table(_path(tmp_path / name, line, _with_lines(FAST)),
                      journal=TurnJournal(tmp_path / f"{name}.jsonl"))
        table.choose("anfall", seat="Ada")
        for _ in range(8):
            if table.state.mode is None:
                break
            seat = table.state.party[table.state.mode.seat].name
            node = table.engine.scenario.get_node(table.state.current_node_id)
            menu = [one.id for one in table.engine.available_actions(table.state, node, seat)]
            table.choose(next((one for one in menu if one.startswith("attack")), menu[0]), seat=seat)
        ends.append(_stood(table.state))
    assert ends[0] == ends[1]
    # A journal played one way is played again in a game that is told another way.
    (tmp_path / "c").mkdir()
    plain = Table(_path(tmp_path / "c", "", _with_lines(FAST)))
    again = asyncio.run(replay_journal(plain.engine, read_journal(tmp_path / "a.jsonl")))
    assert _stood(again) == ends[0]


def _stood(state: GameState) -> tuple[object, ...]:
    return (state.draw_index, state.mode, state.current_node_id,
            [pc.model_dump(exclude={"id"}) for pc in state.party.values()])


# -- the runtime profile -----------------------------------------------------------


def test_a_profile_has_fights_told_in_written_lines_where_the_game_says_how_they_are_told(tmp_path):
    written = turn_options(load_profile("local"))
    assert written["written_fights"] and not turn_options(load_profile("mock"))["written_fights"]
    for name, how, replies in (("a", HYBRID, 0), ("b", "", 1)):
        (tmp_path / name).mkdir()
        table, _ = _fight(_path(tmp_path / name, how), MISS, bo=9)
        table.engine.set_turn_options(**written)
        assert _said(table.choose("attack/varja/vakt", seat="Ada")).count("*") == replies


def test_a_switch_while_a_roll_waits_takes_hold_with_the_next_turn(tmp_path):
    """The lines heard before the roll are dropped by number, so a turn keeps the way it began."""
    table, _ = _fight(_path(tmp_path, blocks=_with_lines(FAST), announcer=WAITS),
                      [*MISS, 2, 2, 2], bo=9)
    asked = table.choose("attack/varja/vakt", seat="Ada")
    assert asked.window is not None
    table.engine.set_turn_options(**turn_options(load_profile("local")))
    turn = table.play(InputEvent.let_go())
    assert _said(turn)[0] == "Miss." and _said(turn).count("*") == 2
    assert "Ek svär." not in _said(turn)
    turn = table.choose("attack/varja/vakt", seat="Bo")
    said = _said(turn)
    while turn.window is not None:
        turn = table.play(InputEvent.let_go())
        said += _said(turn)
    assert "*" not in said


# -- in the ship -------------------------------------------------------------------


def _by_the_railing(**options: bool) -> tuple[Table, list[str]]:
    """Hanna fells one of the customs men, and then Märta and the other act; what was said."""
    table = Table(SHIP)
    if options:
        table.engine.set_turn_options(**{**turn_options(load_profile("mock")), **options})
    table.say("Vi går till däcket", seat="Hanna")
    _force(table.engine, [15, 14, 6, 15, 1, 12, 2])
    table.say("Vi ställer oss vid relingen mot tullarna", seat="Hanna")
    table.ai.requests.clear()
    turn = table.say("Jag slår tullaren Holm med båtshaken", seat="Hanna")
    said = _said(turn)
    while turn.window is not None:
        turn = table.play(InputEvent.let_go())
        said += _said(turn)
    return table, said


def test_the_ship_tells_the_customs_mens_part_in_one_reply():
    table, said = _by_the_railing()
    own, others = _asked(table)
    assert "Hanna träffar tullaren Holm med båtshaken." in own
    assert "Hanna träffar" not in others and "Märta Lind" in others
    assert "tullaren Ek" in others and "tullaren Ek" not in own.split("\n\n")[-1]
    assert said.count("*") == 2


def test_the_ship_is_told_in_written_lines_with_the_local_profile():
    table, said = _by_the_railing(written_fights=True)
    assert _asked(table) == []
    assert "Tullaren Holm släpper batongen och håller upp händerna." in said


# -- what cannot be played ---------------------------------------------------------


@pytest.mark.parametrize(("game", "lines", "message"), [
    (ANNOUNCER + "narration: {combat: written, npc_narration: batched}\n", "",
     "never asks the narrator to tell what the rules decide, so there is nothing to batch"),
    (WRITTEN, "", "a fight told in written lines needs an announcer"),
    (OTHERS, "", "a fight told in written lines needs an announcer"),
    ("", "atack_hit: [Aj]", "the outcome 'atack_hit' does not exist. Did you mean 'attack_hit'?"),
    ("", "condition_gained.ded: [Aj]", "the condition 'ded' does not exist. Did you mean 'dead'?"),
    ("", "hurt.dead: [Aj]",
     "'hurt' is said of no condition; only condition_gained and condition_lost take one"),
    ("", "hurt: ['{{ slot.weapon }}']", "has no slot 'weapon'; its slots are: hp_band, name."),
    ("", "hurt: []", "at least 1 item"),
])
def test_what_does_not_compile(tmp_path, game, lines, message):
    blocks = BLOCKS.replace("}}\n", f"}}, lines: {{{lines}}}}}\n") if lines else BLOCKS
    path = _aloud(_tabled(tmp_path, SWORD, blocks=blocks), game)
    with pytest.raises(PackageError) as error:
        load_game(path)
    assert message in str(error.value)


@pytest.mark.parametrize(("game", "blocks", "warning"), [
    (ANNOUNCER + WRITTEN, GUARD, "stat block vakt has no lines, so only the announcer says"),
    (ANNOUNCER, _with_lines(GUARD), "stat block vakt has lines and nothing says them"),
    ("limits: {combat_words: 60}\n", GUARD, "limits.combat_words is 60 and limits.max_words 60"),
    (ANNOUNCER + HYBRID, _with_lines(GUARD), ""),
])
def test_what_is_warned_of(tmp_path, game, blocks, warning):
    path = _aloud(_tabled(tmp_path, SWORD, blocks=blocks), game)
    warnings = [one for one in lint(load_game(path).package.compiled)
                if one.startswith(("stat block", "game.yaml"))]
    assert [warning in one for one in warnings] == ([True] if warning else [])
