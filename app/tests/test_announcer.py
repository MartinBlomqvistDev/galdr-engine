"""The announcer: what the rules decide, said by a voice of the game's own (decision 13)."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.core.state import HeldCondition
from galdr.core.turn import SegmentKind, SegmentSource, TurnResult
from galdr.pkg.game import load_game
from galdr.pkg.lang import REGISTRY, Lang, load_lang, ruleset_word_issues
from galdr.pkg.loader import PackageError
from galdr.pkg.schemas import ModeRoute
from galdr.prove.playtest import run_tests
from galdr.prove.table import open_table
from galdr.regi.guards import GuardSpec, ReplyGuard
from galdr.rules.checks import Roller, check_odds
from galdr.rules.rulesets import CLASSIC, load_ruleset

from tests.small_game import Table, package
from tests.test_combat import FACES, STRID, _path
from tests.test_encounters import _force
from tests.test_tactics import GUARD, SWORD, _tabled

# These rolls are let go at once; tests/test_window.py has those that wait.
ANNOUNCER = "announcer: {confirm: {mode: none}}\n"


def _aloud(path: Path, line: str = ANNOUNCER) -> Path:
    """The package with an announcer."""
    game = path / "game.yaml"
    game.write_text(f"{game.read_text(encoding='utf-8')}\n{line}", encoding="utf-8")
    return path


def _fight(path: Path, faces: list[int], **pcs: int) -> tuple[Table, TurnResult]:
    """The table when the fight has begun, the characters' hit points as given."""
    table = Table(path)
    _force(table.engine, [*FACES, *faces])
    begun = table.choose("anfall", seat="Ada")
    for name, hp in pcs.items():
        table.state.party[name].hp = hp
    return table, begun


def _said(result: TurnResult) -> list[str]:
    """What was said, with ``*`` for the narrator's own sentences."""
    return ["*" if one.source == SegmentSource.GENERATED else one.text for one in result.segments]


def test_a_fight_is_told_by_the_announcer_before_the_narrator(tmp_path):
    table, begun = _fight(_aloud(_path(tmp_path)), [14, 3])
    assert _said(begun) == [
        "Nu blir det strid. Ordningen är Ada, Bo och vakten.", "*",
        "Ada, din tur. Efter dig kommer Bo."]
    hit = table.choose("attack/varja/vakt", seat="Ada")
    assert _said(hit) == [
        "Slå vakten med värjan.", "Jämna odds.", "Träff.", "Vakten är svårt skadad.", "*",
        "Bo, din tur. Efter dig kommer vakten."]
    assert hit.announced == ["readback", "odds", "attack_hit", "hurt", "turn"]
    kinds = {one.kind for one in hit.segments if one.source == SegmentSource.AUTHORED}
    assert kinds == {SegmentKind.ANNOUNCER}
    assert {one.speaker for one in hit.segments if one.kind == SegmentKind.ANNOUNCER} \
        == {"Utroparen"}


def test_a_game_without_an_announcer_says_none_of_it(tmp_path):
    table, begun = _fight(_path(tmp_path), [14, 3])
    assert _said(begun) == ["*"] and begun.announced == []
    assert _said(table.choose("attack/varja/vakt", seat="Ada")) == ["*"]
    # The question is a line like any other.
    assert table.say("vad slog jag", seat="Bo").resolution is not None


def test_what_an_opponent_does_is_read_out_without_odds(tmp_path):
    table, _ = _fight(_aloud(_tabled(tmp_path, SWORD)), [19, 3], ada=9, bo=4)
    table.choose("pass_turn", seat="Ada")
    struck = table.choose("pass_turn", seat="Bo")
    assert _said(struck) == [
        "Vakten anfaller Bo med värjan.", "Träff.", "Bo är svårt skadad.", "*",
        "Ada, din tur. Efter dig kommer Bo."]


def test_a_dying_character_rolls_with_the_announcer(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [12], bo=0)
    turned = table.choose("pass_turn", seat="Ada")
    assert _said(turned) == [
        "Bo kämpar för sitt liv.", "Bo håller sig kvar i livet.", "*",
        "Ada, din tur. Efter dig kommer vakten."]


def test_the_end_of_a_fight_is_said_before_the_narrator_tells_it(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [20, 8, 8])
    won = table.choose("attack/varja/vakt", seat="Ada")
    assert _said(won)[-3:] == ["Vakten är död.", "Striden är över.", "*"]
    assert won.announced == ["readback", "odds", "attack_crit", "condition_gained", "victory"]


def test_the_band_said_is_the_one_the_roll_is_made_in(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [14, 9, 3])
    table.state.mode.combatants["ada"].conditions.append(HeldCondition(id="poisoned"))
    # +4 against 13 needs a 9: 12 faces of 20, and 144 pairs of 400 when the lower one counts.
    aimed = table.choose("attack/varja/vakt", seat="Ada")
    assert _said(aimed)[:3] == ["Slå vakten med värjan.", "Svåra odds.", "Träff."]


@pytest.mark.parametrize(("advantage", "disadvantage"), [
    (False, False), (True, False), (False, True), (True, True)])
def test_the_odds_are_what_the_faces_give(advantage, disadvantage):
    ruleset, roller = load_ruleset("srd521@1.0.0"), Roller(score=14)
    pairs = [(a, b) for a in range(1, 21) for b in range(1, 21)]
    kept = {(True, False): max, (False, True): min}.get((advantage, disadvantage), lambda p: p[0])
    for dc in range(5, 31, 5):
        wins = sum(kept(pair) + 2 >= dc for pair in pairs)
        assert check_odds(ruleset, "ability_check", "strength", [roller], dc=dc,
                          advantage=advantage, disadvantage=disadvantage) == wins * 1000 // 400


def test_the_odds_can_be_kept_from_the_table(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path), "announcer: {odds: never, confirm: {mode: none}}\n"), [3])
    assert table.choose("attack/varja/vakt", seat="Ada").announced == [
        "readback", "attack_missed", "turn"]


# What the narrator says against it


@pytest.mark.parametrize(("faces", "reply", "stopped"), [
    ([3], "Klingan träffar vakten i sidan.", True),
    ([3], "Klingan träffar inte.", False),
    ([3], "Klingan träffar inte marken utan mannen. Du tvekar inte och skär in i porten.", True),
    ([3], "Porten är tung och dörren står på glänt.", False),
    ([14, 3], "Klingan träffar vakten i sidan.", False),
    ([14, 3], "Vakten dör på fläcken.", True),
    ([14, 3], "Vakten är inte död.", False),
    ([20, 8, 8], "Vakten är död.", False),
])
def test_the_narrator_cannot_contradict_the_announcer(tmp_path, faces, reply, stopped):
    for name, path in (("med", _aloud(_path(tmp_path / "med"))), ("utan", _path(tmp_path / "utan"))):
        table, _ = _fight(path, faces)
        table.ai.mock_reply(reply)
        told = table.choose("attack/varja/vakt", seat="Ada")
        kinds = [event.kind for event in told.guard_events]
        assert kinds == (["contradiction"] if stopped and name == "med" else [])
        said = " ".join(one.text for one in told.segments if one.source == SegmentSource.GENERATED)
        assert (reply in said) == (name == "utan" or not stopped)
        assert said.strip()


def test_a_failed_check_in_a_scene_hits_nothing_either(tmp_path):
    table = Table(_hall(tmp_path))
    _force(table.engine, [2])
    table.ai.mock_reply("Spettet träffar stenen mitt på.")
    assert [event.kind for event in table.choose("lyft", seat="Ada").guard_events] \
        == ["contradiction"]


# Numbers


def _heard_by_the_narrator(table: Table) -> str:
    return "\n".join([*(message["content"] for asked in table.ai.requests for message in asked
                        if message["role"] != "system"),
                      *(entry.text for entry in table.state.dialog_history)])


def test_the_dice_are_said_in_numbers_when_somebody_asks_and_never_to_the_narrator(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [17, 3])
    none = table.say("vad slog jag?", seat="Ada")
    assert _said(none) == ["Jag har inget slag att läsa upp."] and none.resolution is None
    table.choose("attack/varja/vakt", seat="Ada")
    turns = table.state.player_turns
    asked = table.say("vad visade tärningen", seat="Bo")
    assert _said(asked) == ["Ada slog senast. Tärningen visade 17. Totalt blev det 21."]
    assert table.state.player_turns == turns and table.state.mode.seat == "bo"
    table.choose("pass_turn", seat="Bo")
    heard = _heard_by_the_narrator(table)
    assert "17" not in heard and "21" not in heard and "odds" not in heard


def test_a_game_can_say_every_roll_in_numbers_or_none(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path), "announcer: {numbers_aloud: always, confirm: {mode: none}}\n"), [17, 3])
    hit = table.choose("attack/varja/vakt", seat="Ada")
    assert _said(hit)[1:4] == ["Jämna odds.", "Tärningen visade 17. Totalt blev det 21.", "Träff."]
    assert "17" not in _heard_by_the_narrator(table)
    path = _aloud(_path(tmp_path / "tyst"), "announcer: {numbers_aloud: never, confirm: {mode: none}}\n")
    table, _ = _fight(path, [17, 3])
    table.choose("attack/varja/vakt", seat="Ada")
    assert _said(table.say("vad slog jag", seat="Bo")) == [
        "I det här spelet säger jag inte vad tärningen visade."]


def test_repeat_says_what_the_announcer_said_too(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [3])
    missed = table.choose("attack/varja/vakt", seat="Ada")
    assert _said(table.say("repetera", seat="Bo")) == _said(missed)


# In a scene


SCENE = """\
title: Hallen
present: [narrator, torga]
actions:
  - id: lyft
    label: Lyft stenen.
    narration: Någon lyfter.
    check: {use: skill_check, ability: strength, dc: 12}
    outcomes:
      success: [{line: {cast: torga, text: Starkt.}}]
      failure: [{line: {cast: torga, text: Den satt fast.}}]
  - id: ropa
    label: Ropa
    narration: Någon ropar.
    do: [{announce: ROP}]
"""
WORDS = """\
schema: galdr/lang@1
locale: sv-SE
override:
  announcer.rop: "Alla i hallen hör {{ slot.vem }}."
"""


def _hall(tmp_path: Path, call: str = "{key: rop, slots: {vem: speaker}}", *,
          words: str = WORDS, line: str = ANNOUNCER) -> Path:
    path = package(tmp_path, {"start": SCENE.replace("ROP", call)}, players=("Ada", "Bo"),
                   game=f"\n{line}")
    (path / "lang").mkdir(exist_ok=True)
    (path / "lang" / "sv-SE.yaml").write_text(words, encoding="utf-8")
    return path


def test_a_check_in_a_scene_is_read_back_and_judged_before_the_scenes_own_line(tmp_path):
    table = Table(_hall(tmp_path))
    _force(table.engine, [18, 2])
    lifted = table.choose("lyft", seat="Ada")
    assert _said(lifted) == ["Lyft stenen.", "Jämna odds.", "Det lyckas.", "Starkt.", "*"]
    assert lifted.announced == ["readback", "odds", "made"]
    assert table.choose("lyft", seat="Ada").announced == ["readback", "odds", "failed"]


def test_a_game_has_the_announcer_say_a_line_of_its_own(tmp_path):
    table = Table(_hall(tmp_path))
    assert _said(table.choose("ropa", seat="Bo")) == ["Alla i hallen hör Bo.", "*"]


@pytest.mark.parametrize(("call", "said"), [
    ("{key: rop, slots: {vem: party}}", ["Alla i hallen hör Ada och Bo.", "*"]),
    ("{key: rop, slots: {vem: {from: party, where: vem != speaker}}}",
     ["Alla i hallen hör Ada.", "*"]),
    ("{key: rop, slots: {vem: {from: party, where: vem.hp > 50}}}", ["*"]),
    ("{key: rop, slots: {vem: speaker}, last: true}", ["*", "Alla i hallen hör Bo."]),
])
def test_a_slot_names_one_or_several_or_nobody(tmp_path, call, said):
    assert _said(Table(_hall(tmp_path, call)).choose("ropa", seat="Bo")) == said


@pytest.mark.parametrize(("call", "words", "message"), [
    ("{key: rap, slots: {vem: speaker}}", WORDS, "there is no line announcer.rap"),
    ("{key: rop}", WORDS, "has no slot 'vem'"),
    ("{key: rop, slots: {vem: speaker.hp}}", WORDS, "says names and words, not"),
    ("{key: rop, slots: {vem: {from: speaker}}}", WORDS, "takes the first of a list"),
    ("{key: rop, slots: {vem: spaeker}}", WORDS, "spaeker"),
])
def test_an_announcement_that_could_not_be_said_does_not_compile(tmp_path, call, words, message):
    with pytest.raises(PackageError) as stopped:
        load_game(_hall(tmp_path, call, words=words))
    assert any(message in issue.message for issue in stopped.value.issues), [
        issue.message for issue in stopped.value.issues]


def test_the_announcer_has_a_voice_of_its_own_or_the_one_the_scene_is_told_in(tmp_path):
    path = _hall(tmp_path)
    game = load_game(path).package
    told = game.voice("start", "narrator")
    assert game.announcer("start", "Utroparen") == told.model_copy(
        update={"character_name": "Utroparen"})
    voices = path / "voices.yaml"
    voices.write_text(voices.read_text(encoding="utf-8") + (
        "\nsystem:\n  announcer: {tempo: 1.2, bind: {mock: {voice: utropare}}}\n"),
        encoding="utf-8")
    assert load_game(path).package.announcer("start", "Utroparen").tempo == 1.2


# Words


def test_every_fact_the_narrator_gets_has_a_line_of_the_announcers():
    facts = {key.removeprefix("prompt.encounter.") for key in REGISTRY
             if key.startswith("prompt.encounter.")} - {"heading", "standing", "with_conditions",
                                                        "only", "same_turn", "free_line"}
    for fact in facts:
        assert REGISTRY[f"announcer.{fact}"] == REGISTRY[f"prompt.encounter.{fact}"], fact


@pytest.mark.parametrize("ruleset", ["srd521@1.0.0", CLASSIC])
@pytest.mark.parametrize("locale", ["sv-SE", "en-GB"])
def test_both_languages_have_the_lines_of_both_rulesets(ruleset, locale):
    assert ruleset_word_issues(load_lang(locale), load_ruleset(ruleset)) == []


def test_a_line_a_mode_announces_needs_words(house):
    ruleset = house("modes/combat.yaml", ("announce: {key: fight, slots: {order: order}}",
                                          "announce: {key: skirmish, slots: {order: order}}"))
    [missing] = ruleset_word_issues(load_lang("sv-SE"), ruleset)
    assert missing.startswith("sv-SE: there is no line announcer.skirmish")
    pack = load_lang("sv-SE").pack
    short = pack.model_copy(update={"announcer": {
        key: text for key, text in pack.announcer.items() if key != "roll_saving_throw"}})
    assert any("roll_saving_throw" in issue
               for issue in ruleset_word_issues(Lang(short), load_ruleset("srd521@1.0.0")))


def test_only_a_way_out_of_an_encounter_announces():
    ModeRoute.model_validate({"when": "true", "exit": "victory", "announce": {"key": "victory"}})
    with pytest.raises(ValueError, match="leaves by an 'exit'"):
        ModeRoute.model_validate({"when": "true", "goto": "next", "announce": {"key": "victory"}})


def test_a_playthrough_expects_the_announcers_lines(tmp_path):
    path = _aloud(_path(tmp_path))
    plays = path / "tests" / "playthroughs"
    plays.mkdir(parents=True)
    step = ("  - {{seat: 1, say: jag slår vakten med värjan, force: {{faces: [3]}}, "
            "expect: {{announce: [{0}]}}}}\n")
    (plays / "striden.yaml").write_text(
        "schema: galdr/playthrough@2\nseed: 3\nplayers: 2\nsteps:\n"
        "  - {seat: 1, say: Gå till anfall, force: {faces: [18, 10]}}\n"
        + step.format("readback, odds, attack_missed, turn"), encoding="utf-8")
    checked, game = open_table(path)
    assert run_tests(checked, game).ok, run_tests(checked, game).plays[0].problems
    file = plays / "striden.yaml"
    file.write_text(file.read_text(encoding="utf-8").replace("attack_missed", "attack_hit"),
                    encoding="utf-8")
    checked, game = open_table(path)
    [problem] = run_tests(checked, game).plays[0].problems
    assert "the announcer said" in problem


# What a clock, an exit and a scene do to somebody


CLOCK = """\
clock:
  on_round_start:
    - if: mode.round == 2
      then:
        - line: {cast: narrator, text: "Klockan slår två."}
        - call: {rule: take_damage, with: {target: "'WHO'", amount: AMOUNT, crit: false, nonlethal: false}}
"""


@pytest.mark.parametrize(("who", "amount", "faces", "said"), [
    # What the clock says is heard before whom it hurts, and the guard acts after that.
    ("ada", "3", [19, 3], ["Klockan slår två.", "Ada är skadad.",
                           "Vakten anfaller Ada med värjan.", "Träff.", "Ada är svårt skadad.",
                           "*", "Ada, din tur. Efter dig kommer Bo."]),
    # The clock fells the last opponent, which is said before the fight is over.
    ("vakt", "50", [], ["Klockan slår två.", "Vakten är död.", "Striden är över.", "*"]),
])
def test_what_a_clock_does_is_said_when_it_happens(tmp_path, who, amount, faces, said):
    encounter = STRID + CLOCK.replace("WHO", who).replace("AMOUNT", amount)
    path = _tabled(tmp_path, SWORD, encounter=encounter,
                   blocks=GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}"))
    table, _ = _fight(_aloud(path), [1, 2, *faces], ada=9, bo=9)
    table.choose("pass_turn", seat="Ada")
    assert _said(table.choose("pass_turn", seat="Bo")) == said


@pytest.mark.parametrize(("effect", "hp", "said"), [
    ("{damage: {target: speaker, amount: 3}}", 10, ["Ada är skadad.", "*"]),
    ("{damage: {target: speaker, amount: 50}}", 10, ["Ada är medvetslös.", "*"]),
    ("{heal: {target: speaker, amount: 2}}", 3, ["Ada läks och är nu skadad.", "*"]),
    ("{heal: {target: speaker, amount: 2}}", 10, ["*"]),
])
def test_harm_in_a_scene_is_said_too(tmp_path, effect, hp, said):
    for name, line in (("med", ANNOUNCER), ("utan", "")):
        path = _hall(tmp_path / name, line=line)
        scene = path / "scenes" / "kvall1" / "start.yaml"
        scene.write_text(scene.read_text(encoding="utf-8").replace(
            "{announce: {key: rop, slots: {vem: speaker}}}", effect), encoding="utf-8")
        table = Table(path)
        table.state.party["ada"].hp = hp
        told = table.choose("ropa", seat="Ada")
        assert _said(told) == (said if line else ["*"])
        # The narrator is asked for the same with an announcer as without one.
        assert told.resolution.facts == []


@pytest.mark.parametrize(("label", "said"), [
    ("Lyft stenen!", "Lyft stenen!"), ("Vem där?", "Vem där?"), ("Lyft stenen...", "Lyft stenen..."),
    ("Lyft stenen.", "Lyft stenen."), ("Lyft stenen", "Lyft stenen."),
])
def test_an_action_is_read_back_with_one_end_mark(tmp_path, label, said):
    path = _hall(tmp_path)
    scene = path / "scenes" / "kvall1" / "start.yaml"
    scene.write_text(scene.read_text(encoding="utf-8").replace(
        "label: Lyft stenen.", f'label: "{label}"'), encoding="utf-8")
    assert _said(Table(path).choose("lyft", seat="Ada"))[0] == said


def test_someone_a_natural_20_gets_on_their_feet_hears_that_it_is_their_turn(tmp_path):
    table, _ = _fight(_aloud(_path(tmp_path)), [20], bo=0)
    risen = table.choose("pass_turn", seat="Ada")
    assert _said(risen)[-1] == "Bo, din tur. Efter dig kommer vakten."
    assert "turn_again" not in risen.announced and table.state.mode.seat == "bo"


# What the narrator may say after a roll, beside what the dice ruled out


BOTH = "  - {ref: vakt}\n  - {ref: vakt, id: ek, name: Ek}\n"


@pytest.mark.parametrize(("sentence", "stopped"), [
    ("Vakten väjer inte, träffas i sidan och vacklar.", True),
    ("Klingan träffar, inte i armen utan i bröstet.", True),
    ("Klingan träffar bara luft.", False),
    ("Klingan träffar bara armen.", True),
    ("Ingen träffas.", False),
    ("Ingen dör här i kväll.", False),
    ("Ekot dör bort.", False),
    ("Vakten faller inte, död på stället.", True),
    ("Vågorna slår in mot kajen.", False),
])
def test_a_word_beside_it_makes_a_hit_or_a_death_something_else(tmp_path, sentence, stopped):
    table, _ = _fight(_aloud(_path(tmp_path)), [3])
    table.ai.mock_reply(sentence)
    told = table.choose("attack/varja/vakt", seat="Ada")
    assert [event.kind for event in told.guard_events] == (["contradiction"] if stopped else [])


@pytest.mark.parametrize(("sentence", "stopped"), [
    ("Nobody died.", False), ("No one dies here.", False), ("He stops dead in his tracks.", False),
    ("The guard is dead.", True), ("The blow hits, not once but twice.", True),
    ("The blade hits only air.", False),
])
def test_the_same_in_english(sentence, stopped):
    guard = ReplyGuard(load_lang("en-GB"), GuardSpec(max_words=60, ruled_out=["hit", "death"]))
    assert (guard.check(sentence) is not None) == stopped


def test_a_miss_rules_out_no_hit_when_somebody_was_felled_in_the_same_turn(tmp_path):
    """Ada fells one guard, and the other then misses Ada."""
    path = _tabled(tmp_path, SWORD, encounter=STRID.replace("  - {ref: vakt}\n", BOTH))
    table, _ = _fight(_aloud(path), [19, 8, 8, 2, 2], ada=9, bo=0)
    table.state.party["bo"].conditions.append("dead")
    table.ai.mock_reply("Klingan träffar vakten, och han faller.")
    felled = table.choose("attack/varja/vakt", seat="Ada")
    assert "attack_missed" in felled.announced and felled.guard_events == []
