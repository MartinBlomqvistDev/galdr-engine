"""The window before a roll: nothing happens until its player has let it go (decision 13)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from galdr.core.turn import InputEvent, InputKind, Meant, SegmentKind, SegmentSource, TurnResult
from galdr.pkg.game import load_game
from galdr.pkg.lang import load_lang
from galdr.rules.rng import ForcedRng
from galdr.runtime.journal import TurnJournal, mask_journal, read_journal, replay_journal
from galdr.runtime.text_runner import play

from tests.small_game import Table
from tests.test_announcer import _aloud, _fight, _hall, _said
from tests.test_combat import STRID, _path
from tests.test_encounters import _force
from tests.test_playtest import _run
from tests.test_tactics import GUARD, SWORD, _tabled

WAITS = "announcer: {}\n"
# What saying a line changes in a session, whatever it means.
SAID = {"dialog_history", "updated_at"}
EXPLICIT = "announcer: {confirm: {mode: explicit}}\n"


def _waiting(tmp_path: Path, faces: list[int], line: str = WAITS, **pcs: int) -> Table:
    """A fight in which it is Ada's turn."""
    return _fight(_aloud(_path(tmp_path), line), faces, **pcs)[0]


def _struck(table: Table) -> TurnResult:
    """Ada strikes, and the roll waits."""
    result = table.choose("attack/varja/vakt", seat="Ada")
    assert result.window is not None and _said(result) == ["Slå vakten med värjan.", "Jämna odds."]
    return result


def _dice(table: Table) -> ForcedRng:
    return table.engine.rules.book.dice(table.state, "keyed")


def test_nothing_has_happened_until_the_roll_is_let_go(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    before = table.state.model_dump(exclude=SAID)
    asked = _struck(table)
    assert table.state.model_dump(exclude=SAID) == before
    assert _dice(table).faces == [14, 3]
    roll = asked.window
    assert (roll.by, roll.action, roll.use, roll.name, roll.target, roll.band, roll.stoppable) \
        == ("ada", "attack/varja/vakt", "attack_roll", "hit", "vakt", "even", True)
    assert roll.window_ms == 1200

    done = table.play(InputEvent.close_window())
    assert done.window is None and _dice(table).faces == []
    assert _said(done) == ["Träff.", "Vakten är svårt skadad.", "*",
                           "Bo, din tur. Efter dig kommer vakten."]
    assert done.announced == ["attack_hit", "hurt", "turn"]
    assert done.resolution.action.id == "attack/varja/vakt"
    assert done.event.action_id == "attack/varja/vakt"


@pytest.mark.parametrize("line", ["vänta", "Nej, vänta, vänta!", "nej, inte honom", "Nej."])
def test_the_player_stops_the_roll_and_keeps_the_turn_and_the_action(tmp_path, line):
    table = _waiting(tmp_path, [14, 3])
    table.say("jag slår vakten med värjan", seat="Ada")
    before = table.state.model_dump(exclude={*SAID, "player_turns"})
    stopped = table.say(line, seat="Ada")
    assert _dice(table).faces == [14, 3]
    assert table.state.model_dump(exclude={*SAID, "player_turns"}) == before
    assert _said(stopped) == [load_lang("sv-SE").text("engine_lines.listen")]
    assert stopped.segments[0].kind == SegmentKind.LISTEN
    assert (stopped.resolution.action, stopped.resolution.stopped) == (None, "attack/varja/vakt")
    # The line that asked for it stays said; what stopped it was never said in the game.
    assert [entry.text for entry in table.state.dialog_history if entry.speaker == "player"][-1] \
        == "jag slår vakten med värjan"

    again = table.say("jag slår vakten med värjan", seat="Ada")
    assert again.window is not None and again.announced == ["readback", "odds"]
    assert table.play(InputEvent.let_go()).announced == ["attack_hit", "hurt", "turn"]


def test_a_stopped_roll_in_a_scene_leaves_a_line_that_meant_nothing(tmp_path):
    table = Table(_hall(tmp_path, line=WAITS))
    _force(table.engine, [18])
    turns = table.state.player_turns
    assert table.choose("lyft", "jag lyfter stenen", seat="Ada").announced == ["readback", "odds"]
    assert table.state.player_turns == turns
    stopped = table.say("vänta", seat="Ada")
    assert _said(stopped) == ["*"] and "jag lyfter stenen" in table.prompt
    assert table.state.player_turns == turns + 1


def test_the_player_hears_it_again_and_can_ask_what_the_engine_answers(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    for line in ("en gång till", "repetera"):
        again = table.say(line, seat="Ada")
        assert _said(again) == ["Slå vakten med värjan.", "Jämna odds."]
        assert again.window is not None
    menu = table.say("vad kan jag göra", seat="Ada")
    assert menu.window is not None and "Slå vakten med värjan" in menu.text
    assert table.say("vad slog jag", seat="Ada").window is not None
    assert table.play(InputEvent.close_window()).announced == ["attack_hit", "hurt", "turn"]


@pytest.mark.parametrize("line", ["ja", "kör", "Ja, kör!"])
def test_a_yes_lets_the_roll_go(tmp_path, line):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    done = table.say(line, seat="Ada")
    assert done.announced == ["attack_hit", "hurt", "turn"] and done.next == []


def test_another_line_lets_the_roll_go_and_is_played_next(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    done = table.say("hör ni något?", seat="Ada")
    assert done.announced == ["attack_hit", "hurt", "turn"]
    assert [(event.text, event.seat) for event in done.next] == [("hör ni något?", "Ada")]


def test_what_others_say_stops_nothing_and_is_played_after_the_roll(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    for line, meant in (("vänta", Meant.NOTHING), ("repetera", Meant.LATER), ("ja", Meant.LATER)):
        said = table.say(line, seat="Bo")
        assert (said.heard.meant, said.window is not None, said.segments) == (meant, True, [])
    done = table.play(InputEvent.close_window())
    assert done.announced == ["attack_hit", "hurt", "turn"]
    assert [event.text for event in done.next] == ["repetera", "ja"]


def test_a_line_without_a_name_is_the_rollers(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    assert table.engine.who_speaks(table.state, InputEvent.say("vänta")) == []
    assert table.say("vänta").resolution.stopped == "attack/varja/vakt"


def test_only_the_first_roll_of_what_the_player_chose_waits(tmp_path):
    # The guard strikes Bo, and Ada rolls to stay alive at the start of a turn she did not choose.
    table = _fight(_aloud(_tabled(tmp_path, SWORD), WAITS), [19, 3, 12], ada=9, bo=4)[0]
    assert table.choose("pass_turn", seat="Ada").window is None
    assert table.choose("pass_turn", seat="Bo").window is None


def test_a_death_save_after_the_action_is_not_read_back_as_the_action(tmp_path):
    table = _waiting(tmp_path, [12], bo=0)
    turned = table.choose("pass_turn", seat="Ada")
    assert turned.window is None and turned.announced == ["roll_death_save", "death_save_made",
                                                          "turn"]


def test_an_action_without_a_roll_does_not_wait(tmp_path):
    table = Table(_hall(tmp_path, line=WAITS))
    assert table.choose("ropa", seat="Ada").window is None


def test_an_explicit_window_lets_the_roll_go_only_on_a_yes(tmp_path):
    table = _waiting(tmp_path, [14, 3], EXPLICIT)
    _struck(table)
    quiet = table.play(InputEvent.close_window())
    assert quiet.window is not None and quiet.segments == []
    other = table.say("hör ni något?", seat="Ada")
    assert other.window is not None and other.announced == ["readback", "odds"]
    assert table.say("kör", seat="Ada").announced == ["attack_hit", "hurt", "turn"]


def test_a_client_that_reads_the_scene_hears_that_a_roll_waits(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    opened = _struck(table).window
    assert table.engine.read_turn(table.state.session_id).window == opened
    assert table.play(InputEvent.start()).window == opened


def test_a_window_that_is_not_open_cannot_be_closed(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    history = len(table.state.dialog_history)
    closed = table.play(InputEvent.close_window())
    assert closed.segments == [] and closed.resolution is None
    assert len(table.state.dialog_history) == history


def test_the_journal_replays_every_stop_without_a_clock_or_the_words(tmp_path):
    path = _aloud(_path(tmp_path), WAITS)

    def table(journal: TurnJournal | None = None) -> Table:
        return Table(path, journal=journal)

    played = table(TurnJournal(tmp_path / "kvall.jsonl"))
    played.choose("anfall", seat="Ada")
    while played.state.mode.seat != "ada":
        played.choose("pass_turn", seat=played.state.mode.seat)
    for event in (
        InputEvent(kind=InputKind.CHOOSE, action_id="attack/varja/vakt", seat="Ada"),
        InputEvent.say("Nej, vänta, inte nu!").model_copy(update={"seat": "Ada"}),
        InputEvent(kind=InputKind.CHOOSE, action_id="attack/varja/vakt", seat="Ada"),
        InputEvent.say("vad tänker du på?").model_copy(update={"seat": "Bo"}),
        InputEvent.say("en gång till").model_copy(update={"seat": "Ada"}),
        InputEvent.close_window(),
    ):
        done = played.play(event)
    records = read_journal(tmp_path / "kvall.jsonl")
    assert [record.meant for record in records[-6:]] == [
        None, Meant.STOP, None, Meant.LATER, Meant.AGAIN, Meant.GO]
    stopped = records[-5]
    assert (stopped.waited.by, stopped.waited.action, stopped.waited.target, stopped.waited.band) \
        == ("ada", "attack/varja/vakt", "vakt", "even")
    assert stopped.seat == "Ada" and stopped.text == "Nej, vänta, inte nu!"
    masked = mask_journal(records, load_lang("sv-SE").phrases("meta.again"))
    assert masked[-5].text == masked[-3].text == "" and masked[-2].text == "en gång till"
    for journal in (records, masked):
        again = asyncio.run(replay_journal(table().engine, journal))
        assert again.mode == played.state.mode and again.draw_index == played.state.draw_index
    assert done.window is None


def test_the_outcome_comes_before_anything_the_narrator_says(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    opened = _struck(table)
    assert all(one.source == SegmentSource.AUTHORED for one in opened.segments)
    done = table.play(InputEvent.let_go())
    first = next(i for i, one in enumerate(done.segments) if one.source == SegmentSource.GENERATED)
    assert [one.text for one in done.segments[:first]] == ["Träff.", "Vakten är svårt skadad."]


def _typed(path: Path, *lines: str) -> str:
    """What the text runner writes when these lines are typed."""
    out, left = io.StringIO(), list(lines)

    async def read() -> str | None:
        return left.pop(0) if left else None

    asyncio.run(play(path, read, out, seed=1))
    return out.getvalue()


def test_the_text_runner_waits_for_a_line_before_the_roll(tmp_path):
    lang = load_lang("sv-SE")
    wrote = _typed(_hall(tmp_path, line=WAITS),
                   "Ada: jag lyfter stenen", "Bo: ropa", "", "Ada: jag lyfter stenen", "vänta")
    assert f"[{lang.text('engine_lines.roll_call_wait')}]" in wrote
    waits = f"[{lang.text('engine_lines.play_window')}]\n"
    assert wrote.count(waits) == 3
    before, _, after = wrote.partition("Utroparen: Lyft stenen.\nUtroparen: Jämna odds.\n")
    assert before.count("Det lyckas.") + before.count("Det misslyckas.") == 0
    rolled = after.split(waits, 2)[2]  # Bo spoke while it waited, and is heard after it
    assert rolled.index("Det ") < rolled.index("Alla i hallen hör Bo.")


STEP = """
  - seat: 1
    say: jag slår vakten med värjan
    window: [{seat: 2, say: vänta}, {say: "vänta"}]
    expect: {action: none, announce: [readback, odds]}
  - seat: 1
    say: jag slår vakten med värjan
    force: {faces: [14, 3]}
    expect: {action: attack/varja/vakt, announce: [readback, odds, attack_hit, hurt, turn]}
"""


def test_a_playthrough_says_lines_in_the_window_and_then_lets_the_roll_go(tmp_path):
    path = _aloud(_path(tmp_path), WAITS)
    opening = ("  - {seat: 1, say: anfall, force: {faces: [18, 10]}}\n")
    assert _problems(path, opening + STEP.lstrip("\n")) == []
    unheard = opening + '  - {seat: 1, say: avsluta turen, window: [{say: vänta}]}\n'
    assert "no roll waited" in " ".join(_problems(path, unheard))


def _problems(path: Path, steps: str) -> list[str]:
    folder = path / "tests" / "playthroughs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "strid.yaml").write_text(
        f"schema: galdr/playthrough@2\nseed: 1\nplayers: 2\nsteps:\n{steps}", encoding="utf-8")
    return [problem for one in _run(path).plays for problem in one.problems]


def test_the_game_loads_with_every_way_to_confirm(tmp_path):
    for mode in ("implicit", "explicit", "none"):
        path = _aloud(_path(tmp_path / mode), f"announcer: {{confirm: {{mode: {mode}}}}}\n")
        assert load_game(path).package.compiled.game.announcer.confirm.mode == mode


# A roll that waits where a fight's own effects are played

ROCK = """\
schema: galdr/game_rules@1
rules:
  fallande_sten:
    params: {who: actor}
    do:
      - check: {name: emot, use: saving_throw, by: who, ability: constitution, dc: 10}
      - if: not emot.success
        then:
          - call: {rule: apply_damage, with: {target: who, amount: 2, type: "'fire'", crit: false, nonlethal: false}}
"""
FALLS = """\
clock:
  on_round_start:
    - if: mode.round == 2
      then:
        - line: {cast: narrator, text: "Taket rasar."}
        - for_each: {in: party, as: one, do: [{call: {rule: fallande_sten, with: {who: one}}}]}
"""


def _told(table: Table, result: TurnResult) -> list[str]:
    """Everything said until no roll waits, each roll let go at once."""
    said = _said(result)
    while result.window is not None:
        result = table.play(InputEvent.let_go())
        said += _said(result)
    return said


@pytest.mark.parametrize("held", [False, True])
def test_a_roll_the_rounds_clock_forces_waits_and_every_line_is_heard_once(tmp_path, held):
    """The clock's own line closes the turn, but comes before a roll that waits for its player."""
    path = _tabled(tmp_path, SWORD, encounter=STRID + FALLS,
                   blocks=GUARD.replace("initiative: {fixed: 5}", "initiative: {fixed: 30}"))
    (path / "rules.yaml").write_text(ROCK, encoding="utf-8")
    # The guard is drawn to Ada as the fight begins, and misses. Then Ada saves, Bo does not,
    # and the guard strikes Bo.
    table, _ = _fight(_aloud(path, WAITS), [1, 2, 15, 5, 19, 3], ada=9, bo=8)
    table.choose("pass_turn", seat="Ada")
    if held:
        table.state.party["ada"].marks["heroic_inspiration"] = True
    said = _told(table, table.choose("pass_turn", seat="Bo"))
    odds = [line for line in said if line.endswith("odds.")]
    falls = ["Taket rasar."]
    assert [line for line in said if line not in odds] == [
        *(falls if held else []),
        "Ada måste stå emot.", "Ada står emot.", "Bo måste stå emot.", "Bo står inte emot.",
        "Bo är skadad.", "Vakten anfaller Bo med värjan.", "Träff.", "Bo är svårt skadad.",
        "*", *([] if held else falls), "Ada, din tur. Efter dig kommer Bo."]
    assert len(odds) == 2 and _dice(table).faces == []


@pytest.mark.parametrize("held", [False, True])
def test_a_roll_an_exit_asks_for_waits_and_the_group_comes_out(tmp_path, held):
    way = "victory: {goto: kvall1/efter, do: [{set: {flag.slut: true}}]}"
    assert way in STRID
    encounter = STRID.replace(way, """victory:
    goto: kvall1/efter
    do:
      - set: {flag.slut: true}
      - line: {cast: narrator, text: "Porten faller."}
      - check:
          use: ability_check
          ability: strength
          dc: 12
          outcomes: {pass: [{line: {cast: narrator, text: "Den stannar."}}]}""")
    table, _ = _fight(_aloud(_path(tmp_path, encounter=encounter), WAITS), [20, 8, 8, 15])
    if held:
        table.state.party["ada"].marks["heroic_inspiration"] = True
    said = _told(table, table.choose("attack/varja/vakt", seat="Ada"))
    assert (table.state.current_node_id, table.state.mode, _dice(table).faces) == ("efter", None, [])
    for line in ("Vakten är död.", "Striden är över.", "Porten faller.", "Ada gör ett försök.",
                 "Det lyckas.", "Den stannar."):
        assert said.count(line) == 1, (line, said)
    assert said.index("Porten faller.") < said.index("Den stannar.")


def test_a_streams_dice_are_the_same_when_a_later_roll_waits(tmp_path):
    def rolled(name: str, held: bool, seed: int) -> list:
        table = Table(_aloud(_path(tmp_path / name), f"{WAITS}dice: stream\n"), seed=seed)
        table.choose("anfall", seat="Ada")
        while table.state.mode.seat != "ada":
            table.choose("pass_turn", seat=table.state.mode.seat)
        table.state.party["bo"].hp = 0
        table.state.party["bo"].marks["heroic_inspiration"] = held
        result = table.choose("attack/varja/vakt", seat="Ada")
        waits = 0
        while result.window is not None:
            result, waits = table.play(InputEvent.let_go()), waits + 1
        assert waits == 1 + held
        return [(one.name, one.faces) for one in result.rolls]
    for seed in range(1, 6):
        assert rolled(f"med{seed}", True, seed) == rolled(f"utan{seed}", False, seed)


def test_the_numbers_asked_for_are_those_of_the_roll_just_heard(tmp_path):
    table = _waiting(tmp_path, [3, 7, 12, 4], bo=8)
    _struck(table)
    table.play(InputEvent.let_go())
    table.choose("pass_turn", seat="Bo")
    table.state.party["bo"].hp = 0
    table.state.party["bo"].marks["heroic_inspiration"] = True
    _struck(table)
    assert table.play(InputEvent.let_go()).window.by == "bo"
    assert _said(table.say("vad slog jag", seat="Bo")) == [
        "Ada slog senast. Tärningen visade 7. Totalt blev det 11."]


def test_one_more_time_after_a_stopped_roll_says_the_turn_again(tmp_path):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    stopped = _said(table.say("vänta", seat="Ada"))
    assert _said(table.say("en gång till", seat="Ada")) == stopped


@pytest.mark.parametrize(("line", "meant"), [
    ("vänta lite", Meant.NOTHING),
    ("nej, vänta", Meant.NOTHING),
    ("vänta på mig, jag ropar på hjälp", Meant.LATER),
])
def test_only_a_bare_wait_from_another_player_is_let_pass(tmp_path, line, meant):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    assert table.say(line, seat="Bo").heard.meant == meant
    done = table.play(InputEvent.let_go())
    assert [event.text for event in done.next] == ([line] if meant == Meant.LATER else [])


@pytest.mark.parametrize(("line", "goes_on"), [
    ("ja, kör på bara nu", True), ("ja, kör på nu", False), ("ja tack", False),
    ("ja, sen springer jag", True),
    ("Ja, och sen skriker jag åt vakten att ge upp", True),
])
def test_a_yes_that_goes_on_is_played_after_the_roll(tmp_path, line, goes_on):
    table = _waiting(tmp_path, [14, 3])
    _struck(table)
    done = table.say(line, seat="Ada")
    assert done.announced == ["attack_hit", "hurt", "turn"]
    assert [(event.text, event.seat) for event in done.next] == ([(line, "Ada")] if goes_on else [])


def test_a_line_without_a_name_is_given_back_with_the_rollers(tmp_path):
    table = Table(_hall(tmp_path, line=WAITS))
    _force(table.engine, [18])
    table.choose("lyft", "jag lyfter stenen", seat="Ada")
    [line] = table.say("ropa").next
    assert line.seat == "ada" and table.engine.who_speaks(table.state, line) == []
    assert table.play(line).resolution.action.id == "ropa"


def test_a_journal_replays_a_session_taken_up_again_while_a_roll_waited(tmp_path):
    path, file = _aloud(_path(tmp_path), WAITS), tmp_path / "j.jsonl"
    table = Table(path, journal=TurnJournal(file))
    table.choose("anfall", seat="Ada")
    while table.state.mode.seat != "ada":
        table.choose("pass_turn", seat=table.state.mode.seat)
    assert table.choose("attack/varja/vakt", seat="Ada").window is not None
    table.state = table.engine.resume(type(table.state).model_validate_json(
        table.state.model_dump_json()))
    table.choose("pass_turn", seat="Ada")
    again = asyncio.run(replay_journal(Table(path).engine, read_journal(file)))
    assert (again.mode, again.draw_index) == (table.state.mode, table.state.draw_index)
