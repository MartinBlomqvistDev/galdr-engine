"""The players' own dice: a roll waits until whoever makes it has said what the die shows
(decision 11)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest
from galdr.core.state import HeldCondition
from galdr.core.turn import InputEvent, InputKind, Meant, TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.lang import check_pack, load_lang
from galdr.pkg.lint import lint
from galdr.pkg.loader import PackageError, SourceDoc
from galdr.prove.random_walker import play_at_random
from galdr.prove.table import ProofEngine, open_table
from galdr.runtime.journal import TurnJournal, mask_journal, read_journal, replay_journal

from tests.small_game import Table
from tests.test_announcer import _aloud, _fight, _hall, _said
from tests.test_combat import FACES, ITEMS, PARTY, STRID, _path
from tests.test_encounters import _force
from tests.test_playtest import _run
from tests.test_standing_orders import LEAVES, ORDER, _package
from tests.test_tactics import GUARD, SWORD, _tabled
from tests.test_window import FALLS, ROCK, SAID, _dice, _problems, _typed

KINDS = "[attack_roll, saving_throw, death_save]"
OWN = f"announcer: {{physical_dice: {KINDS}}}\n"
AT_ONCE = f"announcer: {{physical_dice: {KINDS}, confirm: {{mode: none}}}}\n"
ASKS = "Ada, slå en tjugosidig."
FIXTURE_SHIP = Path(__file__).parents[2] / "packages" / "games" / "fixture_ship"


def _asked(tmp_path: Path, faces: list[int], line: str = OWN, *, held: bool = False,
           **pcs: int) -> Table:
    """Ada strikes the guard, the roll has been let go and the announcer waits for her die."""
    table = _fight(_aloud(_path(tmp_path), line), faces, **pcs)[0]
    if held:
        table.state.party["ada"].marks["heroic_inspiration"] = True
    asked = table.choose("attack/varja/vakt", seat="Ada")
    assert asked.window.phase == "confirm" and asked.announced == ["readback", "odds"]
    asked = table.play(InputEvent.let_go())
    assert _said(asked) == [ASKS] and asked.window.phase == "dice"
    return table


def _whole(table: Table) -> dict:
    return table.state.model_dump(exclude=SAID)


def test_the_player_is_asked_and_the_face_decides_the_roll(tmp_path):
    table = _fight(_aloud(_path(tmp_path), OWN), [3])[0]
    before = _whole(table)
    table.choose("attack/varja/vakt", seat="Ada")
    asked = table.play(InputEvent.let_go())
    roll = asked.window
    assert (roll.by, roll.use, roll.name, roll.sides, roll.keep, roll.stoppable) \
        == ("ada", "attack_roll", "hit", 20, "", False)
    assert _whole(table) == before and _dice(table).faces == [3]

    done = table.say("Fjorton!", seat="Ada")
    assert done.window is None and _dice(table).faces == []
    assert _said(done) == ["Fjorton.", "Träff.", "Vakten är svårt skadad.", "*",
                           "Bo, din tur. Efter dig kommer vakten."]
    assert done.heard is None or done.heard.meant == Meant.FACE
    assert [(one.name, one.faces, one.source) for one in done.rolls] \
        == [("hit", [14], "declared"), ("harm", [3], "rng")]


@pytest.mark.parametrize(("line", "meant", "answer"), [
    ("27", Meant.NO_FACE, "Det finns inte på en tjugosidig. Vad blev det?"),
    ("noll, eller 0", Meant.UNHEARD, "Säg bara siffran."),
    ("0", Meant.NO_FACE, "Det finns inte på en tjugosidig. Vad blev det?"),
    ("9" * 5000, Meant.NO_FACE, "Det finns inte på en tjugosidig. Vad blev det?"),
    ("jag slår den hårt", Meant.UNHEARD, "Säg bara siffran."),
    ("sjutton och tre", Meant.UNHEARD, "Säg bara siffran."),
])
def test_what_is_no_face_of_the_die_is_asked_for_again(tmp_path, line, meant, answer):
    table = _asked(tmp_path, [3])
    before = _whole(table)
    heard = table.say(line, seat="Ada")
    assert (heard.heard.meant, _said(heard)) == (meant, [answer])
    assert heard.window is not None and _whole(table) == before and _dice(table).faces == [3]
    assert table.say("14", seat="Ada").announced == ["die_face", "attack_hit", "hurt", "turn"]


def test_a_client_cannot_send_a_face_the_die_does_not_have(tmp_path):
    table = _asked(tmp_path, [3])
    for face in (0, 21, 99, -1):
        sent = InputEvent.say("").model_copy(
            update={"seat": "Ada", "meant": Meant.FACE, "face": face})
        assert table.play(sent).heard.meant == Meant.NO_FACE
    assert _dice(table).faces == [3]


def test_wait_stops_the_roll_until_the_die_is_asked_for(tmp_path):
    table = _fight(_aloud(_path(tmp_path), OWN), [3])[0]
    table.choose("attack/varja/vakt", seat="Ada")
    assert table.say("vänta", seat="Ada").resolution.stopped == "attack/varja/vakt"
    table.choose("attack/varja/vakt", seat="Ada")
    table.play(InputEvent.let_go())
    before = _whole(table)
    late = table.say("Nej, vänta!", seat="Ada")
    assert (late.heard.meant, late.segments) == (Meant.NOTHING, [])
    assert late.window is not None and _whole(table) == before
    assert table.say("fjorton", seat="Ada").announced[1] == "attack_hit"


def test_the_inspiration_phrase_counts_only_before_the_die_is_asked_for(tmp_path):
    table = _fight(_aloud(_path(tmp_path), OWN), [3, 4])[0]
    table.state.party["ada"].marks["heroic_inspiration"] = True
    table.choose("attack/varja/vakt", seat="Ada")
    asked = table.say("med inspiration", seat="Ada")
    assert _said(asked) == ["Med inspiration.", "Goda odds.",
                            "Ada, slå två och säg den högsta."]
    assert asked.window.keep == "highest"
    assert table.say("tjugo", seat="Ada").announced[:2] == ["die_face", "attack_crit"]
    assert not table.state.party["ada"].marks.get("heroic_inspiration")


def test_inspiration_after_the_die_is_asked_for_is_too_late_and_is_kept(tmp_path):
    table = _asked(tmp_path, [3], held=True)
    late = table.say("med inspiration", seat="Ada")
    assert late.heard.meant == Meant.TOO_LATE and late.window is not None
    assert _said(late) == [load_lang("sv-SE").text("announcer.inspiration_too_late")]
    table.say("fjorton", seat="Ada")
    assert table.state.party["ada"].marks["heroic_inspiration"]


def test_inspiration_takes_a_disadvantage_away_before_the_die_is_asked_for(tmp_path):
    for held, keep, ask in ((False, "lowest", "Ada, slå två och säg den lägsta."),
                            (True, "", ASKS)):
        table = _fight(_aloud(_path(tmp_path / str(held)), OWN), [3])[0]
        table.state.mode.combatants["ada"].conditions.append(HeldCondition(id="poisoned"))
        table.state.party["ada"].marks["heroic_inspiration"] = held
        table.choose("attack/varja/vakt", seat="Ada")
        asked = table.say("med inspiration", seat="Ada") if held \
            else table.play(InputEvent.let_go())
        assert asked.window.keep == keep and _said(asked)[-1] == ask


def test_silence_never_rolls_the_die(tmp_path):
    table = _asked(tmp_path, [3])
    for event in (InputEvent.close_window(), InputEvent.let_go(), InputEvent.say(" ")):
        heard = table.play(event)
        assert (heard.heard.meant, heard.segments) == (Meant.NOTHING, [])
        assert heard.window is not None


def test_another_player_cannot_say_what_the_die_shows(tmp_path):
    table = _asked(tmp_path, [3])
    for line, meant in (("sjutton", Meant.NOTHING), ("slå du", Meant.LATER),
                        ("vad händer nu?", Meant.LATER)):
        assert table.say(line, seat="Bo").heard.meant == meant
    done = table.say("fjorton", seat="Ada")
    assert done.announced[:2] == ["die_face", "attack_hit"]
    assert [event.text for event in done.next] == ["slå du", "vad händer nu?"]


@pytest.mark.parametrize("line", ["slå du", "Kan du slå?", "Jag har ingen tärning."])
def test_a_player_without_a_die_has_the_engine_roll(tmp_path, line):
    table = _asked(tmp_path, [14, 3])
    done = table.say(line, seat="Ada")
    assert _said(done)[:2] == ["Träff.", "Vakten är svårt skadad."]
    assert [(one.name, one.faces, one.source) for one in done.rolls] \
        == [("hit", [14], "rng"), ("harm", [3], "rng")]


def test_the_question_can_be_heard_again_and_others_answered(tmp_path):
    table = _asked(tmp_path, [3])
    assert _said(table.say("en gång till", seat="Ada")) == [ASKS]
    menu = table.say("vad kan jag göra", seat="Ada")
    assert "Slå vakten med värjan" in menu.text and menu.window.phase == "dice"


def test_a_number_said_before_the_question_lets_the_roll_go_and_is_not_played(tmp_path):
    """The player does not know yet whether to roll one die or two."""
    table = _fight(_aloud(_path(tmp_path), OWN), [3])[0]
    table.choose("attack/varja/vakt", seat="Ada")
    asked = table.say("sjutton", seat="Ada")
    assert _said(asked) == [ASKS] and asked.next == []
    assert table.say("fjorton", seat="Ada").next == []


def test_a_natural_twenty_and_a_one_count_as_they_do_on_the_engines_dice(tmp_path):
    crit = _asked(tmp_path / "a", [3, 4]).say("en tjuga!", seat="Ada")
    assert crit.announced[:2] == ["die_face", "attack_crit"]
    miss = _asked(tmp_path / "b", []).say("en etta tyvärr", seat="Ada")
    assert miss.announced[:2] == ["die_face", "attack_missed"]


def test_every_line_is_heard_once_when_two_players_roll_in_one_turn(tmp_path):
    """The guard is drawn to Bo, and the rock falls on both before it is Ada's turn."""
    path = _tabled(tmp_path, SWORD, encounter=STRID + FALLS,
                   blocks=GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}"))
    (path / "rules.yaml").write_text(ROCK, encoding="utf-8")
    table, _ = _fight(_aloud(path, OWN), [1, 2, 19, 3], ada=9, bo=8)
    table.choose("pass_turn", seat="Ada")
    ada = table.choose("pass_turn", seat="Bo")
    assert _said(ada) == ["Taket rasar.", "Ada måste stå emot.", "Jämna odds.", ASKS]
    bo = table.say("femton", seat="Ada")
    assert _said(bo) == ["Femton.", "Ada står emot.", "Bo måste stå emot.", "Jämna odds.",
                         "Bo, slå en tjugosidig."]
    assert _dice(table).faces == [1, 2, 19, 3][2:] and bo.window.by == "bo"
    done = table.say("fem", seat="Bo")
    assert _said(done) == [
        "Fem.", "Bo står inte emot.", "Bo är skadad.", "Vakten anfaller Bo med värjan.",
        "Träff.", "Bo är svårt skadad.", "*", "Ada, din tur. Efter dig kommer Bo."]
    assert [(one.name, one.source) for one in done.rolls] == [
        ("emot", "declared"), ("emot", "declared"), ("hit", "rng"), ("harm", "rng")]


# A lever that brings the roof down on everyone, whoever pulls it.
LEVER = ITEMS + """\
spak:
  name: spaken
  kind: device
  actions:
    - id: dra
      label: "Dra i spaken"
      examples: ["jag drar i spaken"]
      narration: "Rollpersonen drar i spaken, och taket rasar."
      cost: {action: 1}
      do: [{for_each: {in: party, as: one, do: [{call: {rule: fallande_sten, with: {who: one}}}]}}]
"""


def test_a_roll_after_another_players_die_cannot_be_stopped(tmp_path):
    """Bo pulls the lever, and Ada's die is on the table before his own roll."""
    path = _path(tmp_path, items=LEVER, party=PARTY.replace(
        "bo: {name: Bo,", "bo: {name: Bo, items: [spak],"))
    (path / "rules.yaml").write_text(ROCK, encoding="utf-8")
    table = _fight(_aloud(path, OWN), [])[0]
    table.choose("pass_turn", seat="Ada")
    ada = table.choose("spak/dra", seat="Bo")
    assert (ada.window.by, ada.window.phase) == ("ada", "dice")
    bo = table.say("femton", seat="Ada")
    assert bo.window.phase == "dice" and not bo.window.stoppable
    assert _said(bo) == ["Femton.", "Ada står emot.", "Bo måste stå emot.", "Jämna odds.",
                         "Bo, slå en tjugosidig."]
    assert table.say("vänta", seat="Bo").window is not None


def test_a_player_rolls_for_the_blow_they_have_ordered(tmp_path):
    """It is struck in the guard's turn, which Bo's line led to."""
    table = Table(_aloud(_package(tmp_path), OWN))
    _force(table.engine, [*FACES, 3])
    table.choose("anfall", seat="Ada")
    table.choose(ORDER, seat="Ada")
    table.choose("pass_turn", seat="Ada")
    asked = table.choose("pass_turn", seat="Bo")
    assert (asked.window.by, asked.window.phase) == ("ada", "dice")
    assert _said(asked) == [LEAVES, "Ada anfaller vakten med värjan.", "Jämna odds.", ASKS]
    done = table.say("femton", seat="Ada")
    assert done.announced[:2] == ["die_face", "attack_hit"]
    assert table.state.mode.combatants["vakt"].hp == 2


@pytest.mark.parametrize("line", [OWN, AT_ONCE])
def test_a_check_in_a_scene_waits_for_the_die_whether_or_not_the_read_back_does(tmp_path, line):
    path = _hall(tmp_path, line=line.replace(KINDS, "[skill_check]"))
    table = Table(path)
    before = _whole(table)
    asked = table.choose("lyft", "jag lyfter stenen", seat="Ada")
    if line == OWN:
        asked = table.play(InputEvent.let_go())
    assert _said(asked)[-1] == ASKS and _whole(table) == {
        **before, "player_turns": table.state.player_turns}
    lifted = table.say("arton", seat="Ada")
    assert _said(lifted) == ["Arton.", "Det lyckas.", "Starkt.", "*"]
    assert lifted.resolution.dice.declared and lifted.resolution.dice.faces == [18]


def test_the_engine_rolls_what_the_game_does_not_list(tmp_path):
    table = _fight(_aloud(_path(tmp_path), OWN.replace(KINDS, "[saving_throw]")), [14, 3])[0]
    table.choose("attack/varja/vakt", seat="Ada")
    assert table.play(InputEvent.let_go()).announced == ["attack_hit", "hurt", "turn"]


def test_no_number_a_player_says_reaches_the_narrator(tmp_path):
    table = _asked(tmp_path, [3])
    table.say("fjorton", seat="Ada")
    asked = " ".join(message["content"] for message in table.ai.requests[-1]).lower()
    assert "fjorton" not in asked and "14" not in asked
    assert all("jorton" not in entry.text for entry in table.state.dialog_history)


def test_the_journal_replays_the_players_dice_without_their_words(tmp_path):
    path = _aloud(_path(tmp_path), OWN)

    def table(journal: TurnJournal | None = None) -> Table:
        return Table(path, journal=journal)

    played = table(TurnJournal(tmp_path / "kvall.jsonl"))
    played.choose("anfall", seat="Ada")
    while played.state.mode.seat != "ada":
        _until_asked_nothing(played, played.choose("pass_turn", seat=played.state.mode.seat))
    strike = InputEvent(kind=InputKind.CHOOSE, action_id="attack/varja/vakt", seat="Ada")
    for event in (strike, InputEvent.let_go(), *(
            InputEvent.say(line).model_copy(update={"seat": "Ada"})
            for line in ("den ligger under bordet", "nitton"))):
        result = played.play(event)
    _until_asked_nothing(played, result)
    records = read_journal(tmp_path / "kvall.jsonl")
    said = next(one for one in records if one.meant == Meant.FACE and one.text == "nitton")
    assert said.face == 19 and said.waited.phase == "dice"
    assert ("hit", [19], "declared") in [(one.name, one.faces, one.source) for one in said.rolls]
    masked = mask_journal(records, [])
    assert all(not one.text for one in masked if one.meant is not None)
    for journal in (records, masked):
        again = asyncio.run(replay_journal(table().engine, journal))
        assert again.mode == played.state.mode and again.draw_index == played.state.draw_index
        assert {name: pc.hp for name, pc in again.party.items()} \
            == {name: pc.hp for name, pc in played.state.party.items()}


def _until_asked_nothing(table: Table, result: TurnResult) -> None:
    while result.window is not None:
        result = table.play(InputEvent.let_go()) if result.window.phase == "confirm" \
            else table.say("nio", seat=result.window.by)


@pytest.mark.parametrize(("locale", "line", "face"), [
    ("sv-SE", "17", 17), ("sv-SE", "sjutton", 17), ("sv-SE", "Jag fick en sjua.", 7),
    ("sv-SE", "det blev ett", 1), ("sv-SE", "en etta, tyvärr", 1), ("sv-SE", "Ja, tolv!", 12),
    ("sv-SE", "högsta var arton", 18), ("sv-SE", "sju, sju", 7), ("sv-SE", "naturlig tjuga", 20),
    ("sv-SE", "37", 37), ("sv-SE", "en", None), ("sv-SE", "", None),
    ("sv-SE", "för sjutton", None), ("sv-SE", "ett ögonblick", None),
    ("sv-SE", "sju eller åtta", None), ("sv-SE", "tjugo ett", None),
    ("sv-SE", "jag går två steg", None), ("sv-SE", "inte sju", None),
    ("sv-SE", "är det en tjuga?", None), ("sv-SE", "sju?", 7),
    ("en-GB", "It's a 17.", 17), ("en-GB", "seventeen", 17), ("en-GB", "I rolled a two", 2),
    ("en-GB", "nat twenty", 20), ("en-GB", "Yes, the die shows nine", 9), ("en-GB", "got one", 1),
    ("en-GB", "one sec", None), ("en-GB", "no one", None), ("en-GB", "ten or eleven", None),
    ("en-GB", "I take two steps", None), ("en-GB", "not a ten", None),
])
def test_what_a_line_says_that_the_die_shows(locale, line, face):
    assert load_lang(locale).face(line) == face


@pytest.mark.parametrize("locale", ["sv-SE", "en-GB"])
def test_every_word_the_announcer_repeats_is_heard_as_the_same_number(locale):
    lang = load_lang(locale)
    assert [lang.face(lang.number(face)) for face in range(1, 21)] == list(range(1, 21))


@pytest.mark.parametrize(("dice", "message"), [
    ({"also": {5: ["femma", "sexa"], 6: ["sexa"]}}, "'sexa' stands for both"),
    ({"beside": ["jag", "ett"]}, "'ett' stands for 1, so it cannot stand beside a number."),
])
def test_a_word_for_a_number_means_one_thing(dice, message):
    pack = load_lang("sv-SE").pack
    changed = pack.model_copy(update={"dice": pack.dice.model_copy(update=dice)})
    with pytest.raises(PackageError, match=message):
        check_pack(SourceDoc(file="lang.yaml", data={}, lines={}), changed)


@pytest.mark.parametrize(("kinds", "message"), [
    ("[attack_rol]", "the check kind of srd521@1.0.0 'attack_rol' does not exist."),
    ("[attack_roll, contest]", "a contest is more than one roll, so no one player can say its die"),
    ("[attack_roll, attack_roll]", "the check kind 'attack_roll' appears twice"),
    ("[]", "physical_dice"),
])
def test_dice_that_no_player_can_say_do_not_compile(tmp_path, kinds, message):
    path = _aloud(_path(tmp_path), OWN.replace(KINDS, kinds))
    with pytest.raises(PackageError) as refused:
        load_package(path)
    assert message in str(refused.value)


def test_a_language_without_the_words_for_dice_is_refused(tmp_path, monkeypatch):
    from galdr.pkg import compiler

    lang = load_lang("sv-SE")
    for change, lacks in (({"dice": None}, "dice.names.20"),
                          ({"numbers": {1: "ett"}}, "numbers.2")):
        bare = type(lang)(lang.pack.model_copy(update=change))
        monkeypatch.setattr(compiler, "load_lang", lambda *_, bare=bare: bare)
        with pytest.raises(PackageError, match=f"no word for {lacks}, which announcer"):
            load_package(_aloud(_path(tmp_path / lacks), OWN))


def test_a_check_no_action_makes_is_warned_about(tmp_path):
    path = _hall(tmp_path, line=OWN.replace(KINDS, "[skill_check]"))
    scene = path / "scenes" / "kvall1" / "start.yaml"
    text = scene.read_text(encoding="utf-8")
    assert not [line for line in lint(load_package(path).package) if "the engine rolls" in line]
    scene.write_text(text + (
        "triggers:\n  - id: muren\n    when: 'scene.player_turns >= 3'\n    do:\n"
        "      - check: {use: skill_check, ability: strength, dc: 10,\n"
        "                outcomes: {success: [], failure: []}}\n"), encoding="utf-8")
    assert [line for line in lint(load_package(path).package) if "the engine rolls" in line] == [(
        "scene kvall1/start, trigger muren: the engine rolls this skill_check, though the "
        "players roll their own; only a roll that an action leads to waits for a die")]


def test_the_text_runner_asks_for_the_die(tmp_path):
    lang = load_lang("sv-SE")
    wrote = _typed(_hall(tmp_path, line=OWN.replace(KINDS, "[skill_check]")),
                   "Ada: jag lyfter stenen", "", "", "arton")
    assert f"[{lang.text('engine_lines.roll_call_dice')}]" in wrote
    assert wrote.count(f"[{lang.text('engine_lines.play_die')}]\n") == 2  # Enter rolls nothing
    assert "Utroparen: Arton.\nUtroparen: Det lyckas.\n" in wrote


OPENING = "  - {seat: 1, say: anfall, force: {faces: [18, 10]}}\n"
STRIKE = "  - {seat: 1, say: jag slår vakten med värjan, force: {faces: [3]}%s}\n"


@pytest.mark.parametrize(("dice", "problem"), [
    (", dice: [{seat: 2, say: '4'}, {say: '27'}, {say: fjorton}]", ""),
    ("", "ada is asked to roll a d20 and the step has nothing more under dice"),
    (", dice: [{say: fjorton}, {say: nio}]", "nobody was asked to roll, so nobody could say \"nio\""),
])
def test_a_playthrough_says_what_the_dice_show(tmp_path, dice, problem):
    path = _aloud(_path(tmp_path), OWN)
    found = _problems(path, OPENING + STRIKE % dice)
    assert problem in " ".join(found) if problem else found == []


def test_a_forced_tier_needs_no_die(tmp_path):
    path = _hall(tmp_path, line=OWN.replace(KINDS, "[skill_check]"))
    step = "  - {seat: 1, say: jag lyfter stenen, force: {tier: solid}, expect: {action: lyft}}\n"
    assert _problems(path, step) == []


# Played on a copy: with dice of the players' own in the game itself, every playthrough of it
# would have to say them.

STEP = """\
schema: galdr/playthrough@2
seed: 7
steps:
  - say: Jag hejdar snokaren
    force: {faces: [15]}
  - say: Jag går till landgången
  - say: Jag avstår
    force: {faces: [3]}
  - say: Jag slår snokaren
    # The first is on no such die, and it is too late to stop the blow. The six is its damage.
    dice: [{say: "27"}, {say: vänta}, {say: sexton}]
    force: {faces: [6]}
    expect:
      action: attack/batshake/snokare
      announce: [readback, odds, die_ask, die_face, attack_hit, condition_gained, victory]
      set: {flag.snokaren_har_gatt: true}
"""


@pytest.fixture(scope="module")
def ship(tmp_path_factory) -> Path:
    """fixture_ship, where the players roll their attacks, saves and death saves."""
    path = tmp_path_factory.mktemp("ship") / "fixture_ship"
    shutil.copytree(FIXTURE_SHIP, path, ignore=shutil.ignore_patterns("build"))
    game = path / "game.yaml"
    text = game.read_text(encoding="utf-8")
    game.write_text(text.replace("announcer:\n", f"announcer:\n  physical_dice: {KINDS}\n"),
                    encoding="utf-8")
    for old in (path / "tests" / "playthroughs").glob("*.yaml"):
        old.unlink()
    (path / "tests" / "playthroughs" / "egna_tarningar.yaml").write_text(STEP, encoding="utf-8")
    return path


def test_fixture_ship_is_played_with_real_dice(ship):
    assert [play.problems for play in _run(ship).plays] == [[]]


def test_random_play_ends_with_real_dice(ship):
    checked, game = open_table(ship)
    play = play_at_random(checked, ProofEngine(game), runs=4)
    assert not play.failures and all(one.runs == 4 for one in play.personas)
