"""Inspiration: who holds it, how a game gives it, and how a player spends it before a roll."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core.state import HeldCondition
from galdr.core.turn import InputEvent, InputKind, Meant
from galdr.pkg.expressions import needs_encounter
from galdr.pkg.lang import load_lang
from galdr.pkg.loader import PackageError
from galdr.rules.rulesets import load_ruleset
from galdr.runtime.journal import TurnJournal, mask_journal, read_journal, replay_journal

from tests.small_game import Table, package
from tests.test_announcer import _said
from tests.test_encounters import _force
from tests.test_window import EXPLICIT, WAITS, _dice, _struck, _waiting

SCENE = """\
title: Hallen
present: [narrator, torga]
actions:
  - id: lyft
    label: Lyft stenen.
    narration: Någon lyfter.
    check: {use: ability_check, ability: strength, dc: 12}
    outcomes:
      success: [{line: {cast: torga, text: Starkt.}}]
      failure: [{line: {cast: torga, text: Den satt fast.}}]
  - id: be
    label: Be vid altaret
    narration: Någon ber.
    do: [{call: {rule: grant_inspiration, with: {who: VEM}}}]
  - id: visa
    label: Visa upp märket
    narration: Någon visar upp märket.
    available_when: speaker.heroic_inspiration
    do: [{line: {cast: torga, text: Det lyser.}}]
"""
KEY = "heroic_inspiration"


def _hall(tmp_path: Path, who: str = "speaker", *, players: tuple[str, ...] = ("Ada", "Bo", "Cia"),
          line: str = WAITS, extra: str = "") -> Table:
    return Table(_written(tmp_path, who, players=players, line=line, extra=extra))


def _written(tmp_path: Path, who: str = "speaker", *,
             players: tuple[str, ...] = ("Ada", "Bo", "Cia"), line: str = WAITS,
             extra: str = "") -> Path:
    path = package(tmp_path, {"start": SCENE.replace("VEM", who) + extra}, players=players,
                   game=f"\n{line}")
    game = path / "game.yaml"
    game.write_text(game.read_text(encoding="utf-8").replace(
        "galdr-classic@1.0.0", "srd521@1.0.0"), encoding="utf-8")
    return path


def _holders(table: Table) -> list[str]:
    return [actor for actor, pc in table.state.party.items() if pc.marks.get(KEY)]


def _holding(tmp_path: Path, faces: list[int], line: str = WAITS, **pcs: int) -> Table:
    """A fight in which it is Ada's turn and Ada has inspiration."""
    table = _waiting(tmp_path, faces, line, **pcs)
    table.state.party["ada"].marks[KEY] = True
    return table


# How a game gives it


def test_a_scene_gives_inspiration_and_a_second_goes_to_the_next_in_the_party(tmp_path):
    table = _hall(tmp_path)
    given = table.choose("be", seat="Bo")
    assert _said(given) == ["Bo får inspiration.", "*"] and _holders(table) == ["bo"]
    assert given.announced == ["inspiration_given"]
    assert given.effects == ["Bo har inspiration"]
    again = table.choose("be", seat="Bo")
    assert _said(again) == ["Bo har redan inspiration. Den nya inspirationen går till Cia.", "*"]
    # Round the table: after Cia comes Ada.
    assert _said(table.choose("be", seat="Cia"))[0] \
        == "Cia har redan inspiration. Den nya inspirationen går till Ada."
    assert _holders(table) == ["ada", "bo", "cia"]
    lost = table.choose("be", seat="Ada")
    assert _said(lost) == ["Alla har redan inspiration. Den nya går förlorad.", "*"]
    assert lost.effects == []


def test_the_narrator_is_never_told_of_it(tmp_path):
    table = _hall(tmp_path)
    table.choose("be", seat="Bo")
    assert "nspiration" not in table.prompt


def test_nothing_happens_when_nobody_was_named(tmp_path):
    table = _hall(tmp_path, players=("Ada", "Bo"))
    assert _said(table.choose("be")) == ["*"] and _holders(table) == []


def test_a_scene_reads_who_has_it(tmp_path):
    table = _hall(tmp_path)
    assert table.choose("visa", seat="Ada").resolution.action is None
    table.choose("be", seat="Ada")
    assert _said(table.choose("visa", seat="Ada")) == ["Det lyser.", "*"]


def test_without_an_announcer_it_is_given_in_silence(tmp_path):
    table = _hall(tmp_path, line="")
    assert _said(table.choose("be", seat="Bo")) == ["*"] and _holders(table) == ["bo"]


@pytest.mark.parametrize(("effect", "message"), [
    ("{call: {rule: grant_inspiration}}", "takes who, not nothing"),
    ("{call: {rule: grant_inspirtion, with: {who: speaker}}}", "does not exist"),
    ("{call: {rule: grant_inspiration, with: {who: speaker.hp}}}", "is an actor id, not"),
    ("{call: {rule: stabilise, with: {who: speaker}}}", "cannot be called in a scene"),
    ("{set: {speaker.heroic_inspiration: true}}", "speaker"),
])
def test_what_a_scene_cannot_do_does_not_compile(tmp_path, effect, message):
    extra = f"  - {{id: fel, label: Fel, narration: Fel., do: [{effect}]}}\n"
    with pytest.raises(PackageError) as stopped:
        _hall(tmp_path, extra=extra)
    assert any(message in issue.message for issue in stopped.value.issues), [
        issue.message for issue in stopped.value.issues]


def test_of_the_rulesets_rules_a_scene_can_call_this_one_and_those_of_a_rest():
    ruleset = load_ruleset("srd521@1.0.0")
    assert {name for name in ruleset.rules if not needs_encounter(ruleset, name)} \
        == {"grant_inspiration", "short_rest", "use_hit_dice", "long_rest"}


# How a player spends it


def test_the_phrase_spends_it_and_the_roll_has_advantage(tmp_path):
    table = _holding(tmp_path, [3, 14, 3])
    asked = _struck(table)
    assert asked.window.inspiration == "held" and _holders(table) == ["ada"]
    done = table.say("Med inspiration!", seat="Ada")
    assert _said(done) == ["Med inspiration.", "Goda odds.", "Träff.", "Vakten är svårt skadad.",
                           "*", "Bo, din tur. Efter dig kommer vakten."]
    assert done.heard.meant == Meant.SPEND and done.next == []
    assert _holders(table) == [] and _dice(table).faces == []
    assert "nspiration" not in table.prompt


def test_the_new_odds_are_said_only_when_they_changed(tmp_path):
    table = _holding(tmp_path, [3, 14, 3], line="announcer: {odds: never}\n")
    assert table.choose("attack/varja/vakt", seat="Ada").announced == ["readback"]
    assert table.say("med inspiration", seat="Ada").announced[:2] \
        == ["inspiration_spent", "attack_hit"]


@pytest.mark.parametrize("answer", ["ja", "Ja, kör.", "med inspiration", "jag använder inspirationen"])
def test_a_line_that_only_names_it_is_asked_about_and_a_yes_spends_it(tmp_path, answer):
    table = _holding(tmp_path, [3, 14, 3])
    _struck(table)
    asked = table.say("kan jag ta min inspiration nu?", seat="Ada")
    assert _said(asked) == ["Med inspiration?"] and asked.window is not None
    assert asked.heard.meant == Meant.ASK and _holders(table) == ["ada"]
    assert table.say(answer, seat="Ada").announced[0] == "inspiration_spent"
    assert _holders(table) == []


@pytest.mark.parametrize("answer", ["", "nej", "nej tack"])
def test_a_no_or_nothing_lets_the_roll_go_without_it(tmp_path, answer):
    table = _holding(tmp_path, [14, 3])
    _struck(table)
    table.say("jag har ju inspiration", seat="Ada")
    done = table.say(answer, seat="Ada") if answer else table.play(InputEvent.close_window())
    assert done.announced == ["attack_hit", "hurt", "turn"] and done.next == []
    assert _holders(table) == ["ada"]


def test_the_question_does_not_take_the_stop_away(tmp_path):
    table = _holding(tmp_path, [14, 3])
    _struck(table)
    table.say("inspiration kanske", seat="Ada")
    assert table.say("vänta", seat="Ada").resolution.stopped == "attack/varja/vakt"
    assert _holders(table) == ["ada"] and _dice(table).faces == [14, 3]


def test_an_explicit_window_reads_the_action_back_after_a_no(tmp_path):
    table = _holding(tmp_path, [3, 14, 3], line=EXPLICIT)
    _struck(table)
    table.say("inspiration kanske", seat="Ada")
    assert table.say("nej", seat="Ada").announced == ["readback", "odds"]
    # A yes now lets the roll go, and is no answer to the question any more.
    assert table.say("ja", seat="Ada").announced[0] != "inspiration_spent"
    assert _holders(table) == ["ada"]


@pytest.mark.parametrize("line", ["med inspiration", "jag tar inspiration"])
def test_a_player_without_any_is_told_so_and_the_roll_waits_on(tmp_path, line):
    table = _waiting(tmp_path, [14, 3])
    assert _struck(table).window.inspiration == "none"
    told = table.say(line, seat="Ada")
    assert _said(told) == ["Du har ingen inspiration."] and told.window is not None
    assert table.play(InputEvent.close_window()).announced == ["attack_hit", "hurt", "turn"]


def test_it_is_kept_when_the_roll_has_advantage_already(tmp_path):
    table = _holding(tmp_path, [3, 14, 3])
    table.state.mode.combatants["vakt"].conditions.append(HeldCondition(id="stunned"))
    asked = table.choose("attack/varja/vakt", seat="Ada")
    assert asked.window.inspiration == "no_change"
    told = table.say("med inspiration", seat="Ada")
    assert _said(told) == ["Inspirationen ändrar inget på det här slaget. Du behåller den."]
    assert table.play(InputEvent.close_window()).announced[0] == "attack_hit"
    assert _holders(table) == ["ada"]


def test_it_takes_a_disadvantage_away(tmp_path):
    table = _holding(tmp_path, [14, 3])
    table.state.mode.combatants["ada"].conditions.append(HeldCondition(id="poisoned"))
    asked = table.choose("attack/varja/vakt", seat="Ada")
    assert (asked.window.band, asked.window.inspiration) == ("hard", "held")
    done = table.say("med inspiration", seat="Ada")
    # One die, as when nothing weighs either way.
    assert _said(done)[:3] == ["Med inspiration.", "Jämna odds.", "Träff."]
    assert _dice(table).faces == []


def test_only_the_one_who_rolls_can_spend_it(tmp_path):
    table = _holding(tmp_path, [14, 3])
    table.state.party["bo"].marks[KEY] = True
    _struck(table)
    heard = table.say("med inspiration", seat="Bo")
    assert (heard.heard.meant, heard.segments) == (Meant.WRONG_SEAT, [])
    done = table.play(InputEvent.close_window())
    assert done.announced == ["attack_hit", "hurt", "turn"]
    told = table.play(done.next[0])
    assert _said(told) == ["Bara den som slår kan använda sin inspiration."]
    assert _holders(table) == ["ada", "bo"]


def test_a_check_in_a_scene_takes_it_too(tmp_path):
    table = _hall(tmp_path)
    table.choose("be", seat="Ada")
    _force(table.engine, [2, 18])
    assert table.choose("lyft", seat="Ada").announced == ["readback", "odds"]
    assert _said(table.say("med inspiration", seat="Ada")) \
        == ["Med inspiration.", "Det lyckas.", "Starkt.", "*"]  # 45 and 70 percent are both even
    assert _holders(table) == []


def test_a_death_save_waits_for_someone_who_has_it_and_cannot_be_stopped(tmp_path):
    table = _waiting(tmp_path, [2, 4, 17], bo=0)
    table.state.party["bo"].marks[KEY] = True
    _struck(table)
    asked = table.play(InputEvent.close_window())
    roll = asked.window
    assert (roll.by, roll.use, roll.stoppable, roll.inspiration) \
        == ("bo", "death_save", False, "held")
    # The blow is over before Bo is asked.
    assert _said(asked) == ["Miss.", "Bo kämpar för sitt liv.", "Jämna odds."]
    assert _said(table.say("en gång till", seat="Bo")) == ["Bo kämpar för sitt liv.", "Jämna odds."]
    assert _dice(table).faces == [2, 4, 17]
    done = table.say("med inspiration", seat="Bo")
    assert _said(done)[:3] == ["Med inspiration.", "Goda odds.", "Bo håller sig kvar i livet."]
    assert _holders(table) == []


def test_a_forced_roll_that_is_told_to_wait_goes(tmp_path):
    table = _waiting(tmp_path, [2, 17], bo=0)
    table.state.party["bo"].marks[KEY] = True
    _struck(table)
    table.play(InputEvent.close_window())
    done = table.say("vänta", seat="Bo")
    assert done.resolution.stopped == "" and _holders(table) == ["bo"]
    assert "death_save_made" in done.announced


# Outside the window


def test_afterwards_it_is_too_late(tmp_path):
    table = _holding(tmp_path, [14, 3])
    _struck(table)
    table.play(InputEvent.close_window())
    for line in ("med inspiration", "en gång till"):
        late = table.say(line, seat="Ada")
        assert _said(late) == ["Inspirationen används före slaget."]
        assert late.resolution is None or late.resolution.action is None
    # What was said last is still what "repetera" says.
    assert _said(table.say("repetera", seat="Ada"))[0] == "Träff."
    assert _holders(table) == ["ada"]


def test_a_late_phrase_is_never_an_actions_line(tmp_path):
    path = _written(tmp_path)
    (path / "scenes" / "kvall1" / "start.yaml").write_text("""\
schema: galdr/scene@2
id: start
title: Altaret
present: [narrator, torga]
actions:
  - id: lova
    label: Avge löftet
    narration: Någon avger löftet.
    match: any
    do: [{line: {cast: torga, text: Det är hört.}}]
""", encoding="utf-8")
    table = Table(path)
    assert "Det är hört." in _said(table.say("i nöd och lust", seat="Ada"))
    assert _said(table.say("med inspiration", seat="Ada")) == ["Inspirationen används före slaget."]


def test_one_more_time_repeats_a_turn_without_a_roll(tmp_path):
    table = _hall(tmp_path)
    table.choose("be", seat="Bo")
    assert _said(table.say("en gång till", seat="Bo"))[0] == "Bo får inspiration."


def test_a_game_without_an_announcer_has_no_such_line(tmp_path):
    table = _hall(tmp_path, line="")
    assert table.engine._meta_command(
        table.state, InputEvent.say("med inspiration")) is None


def test_the_journal_replays_what_was_spent_without_the_words(tmp_path):
    path = _written(tmp_path)
    played = Table(path, journal=TurnJournal(tmp_path / "kvall.jsonl"))
    for event in (
        InputEvent(kind=InputKind.CHOOSE, action_id="be", seat="Ada"),
        InputEvent(kind=InputKind.CHOOSE, action_id="lyft", seat="Ada"),
        InputEvent.say("med inspiration").model_copy(update={"seat": "Bo"}),
        InputEvent.say("har jag inspiration?").model_copy(update={"seat": "Ada"}),
        InputEvent.say("ja").model_copy(update={"seat": "Ada"}),
    ):
        done = played.play(event)
    played.play(done.next[0])
    records = read_journal(tmp_path / "kvall.jsonl")
    assert [record.meant for record in records[-5:]] == [
        None, Meant.WRONG_SEAT, Meant.ASK, Meant.SPEND, Meant.WRONG_SEAT]
    assert records[-3].waited.inspiration == "held" and records[-1].waited is None
    masked = mask_journal(records, load_lang("sv-SE").phrases("meta.spend_inspiration"))
    assert [record.text for record in masked[-4:]] \
        == ["med inspiration", "", "", "med inspiration"]
    for journal in (records, masked):
        again = asyncio.run(replay_journal(Table(path).engine, journal))
        assert not any(pc.marks.get(KEY) for pc in again.party.values())
        assert again.draw_index == played.state.draw_index


def test_the_words_are_in_both_languages():
    for locale in ("sv-SE", "en-GB"):
        lang = load_lang(locale)
        for key in ("spent", "question", "none", "no_change", "wrong_seat", "too_late", "lost"):
            assert lang.text(f"announcer.inspiration_{key}")
        assert lang.phrases("meta.spend_inspiration") and lang.phrases("meta.inspiration_words")
