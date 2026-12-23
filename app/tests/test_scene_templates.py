"""Written texts that change with the session, and what an effect tells the narrator."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core.turn import TurnResult
from galdr.pkg.compiler import load_package
from galdr.pkg.game import load_game
from galdr.pkg.loader import PackageError
from galdr.prove.reads import reads
from galdr.prove.table import open_table
from galdr.regi.guards import package_guard_spec
from galdr.runtime.journal import TurnJournal, read_journal, replay_journal

from tests.small_game import Table, package, spoken
from tests.test_combat import STRID
from tests.test_encounter_clock import CLOCK, _begun
from tests.test_encounter_clock import _game as _fight

STATE = """\
flags:
  lampa: {type: bool, default: false}
  vem: {type: actor, default: none}
counters:
  varme: {start: 3, min: 0, max: 9}
"""
START = """\
title: Start
opening:
  - torga: "Klockan är {{ counter.varme }}."
  - ileja: "{{ if flag.lampa then 'Lampan lyser.' else '' }}"
actions:
  - id: vrid
    label: "Vrid {{ if flag.lampa then 'ner' else 'upp' }} lampan"
    examples: ["{{ speaker.name }} vrider {{ if flag.lampa then 'ner' else 'upp' }} den"]
    narration: "Rollpersonen vrider {{ if flag.lampa then 'ner' else 'upp' }} lampan."
    do:
      - set: {flag.lampa: not flag.lampa}
      - direct: {text: "Värmen är {{ counter.varme }} nu."}
  - {id: vidare, label: Gå vidare, do: [{goto: efter}]}
"""
AFTER = """\
title: Efter
opening:
  - torga: "{{ if flag.lampa then 'Här är det ljust.' else 'Här är det mörkt.' }}"
on_enter:
  - direct: {text: "Rummet är {{ if flag.lampa then 'ljust' else 'mörkt' }}."}
actions:
  - {id: tillbaka, label: Gå tillbaka, do: [{goto: start}]}
"""


def _two(tmp_path: Path, start: str = START, after: str = AFTER, **files) -> Path:
    return package(tmp_path, {"start": start, "efter": after}, state=STATE,
                   players=("Ada", "Bo"), **files)


def _labels(result: TurnResult) -> list[str]:
    return [one["label"] for one in result.available_actions]


# -- a written opening ----------------------------------------------------------------


def test_an_opening_is_read_as_the_session_makes_it(tmp_path):
    table = Table(_two(tmp_path))
    # Ileja's words come out empty, so nothing of them is read.
    assert spoken(table.opening) == [("Torga", "Klockan är 3.")]


def test_an_opening_is_filled_as_the_session_comes_there(tmp_path):
    table = Table(_two(tmp_path))
    table.choose("vrid", seat="Ada")
    result = table.choose("vidare", seat="Ada")
    assert ("Torga", "Här är det ljust.") in spoken(result)


# -- an action's words ------------------------------------------------------------------


def test_a_label_changes_with_the_session(tmp_path):
    table = Table(_two(tmp_path))
    assert _labels(table.opening)[0] == "Vrid upp lampan"
    result = table.choose("vrid", seat="Ada")
    assert _labels(result)[0] == "Vrid ner lampan"


def test_the_narrator_reads_the_actions_words_as_they_were_when_it_was_chosen(tmp_path):
    table = Table(_two(tmp_path))
    table.choose("vrid", seat="Ada")
    assert "Rollpersonen vrider upp lampan." in table.prompt
    assert "Vrid upp lampan" in table.prompt and "{{" not in table.prompt


def test_an_example_is_matched_as_the_session_makes_it(tmp_path):
    table = Table(_two(tmp_path))
    result = table.say("Ada vrider upp den", seat="Ada")
    assert result.resolution is not None and result.resolution.action.id == "vrid"


def test_before_anyone_has_spoken_the_speakers_name_is_the_languages_word(tmp_path):
    path = _two(tmp_path, START.replace("label: Gå vidare", 'label: "Låt {{ speaker.name }} gå"'))
    table = Table(path)
    word = table.engine.lang.text("prompt.headings.player")
    assert _labels(table.opening)[1] == f"Låt {word} gå"
    # It is the last one's name once someone has.
    assert _labels(table.choose("vrid", seat="Bo"))[1] == "Låt Bo gå"


def test_the_guards_know_a_label_by_what_stands_outside_its_holes(tmp_path):
    compiled = load_package(_two(tmp_path)).package
    spec = package_guard_spec(compiled, "kvall1/start", [], unresolved=True)
    assert spec.action_labels[0].split() == ["Vrid", "lampan"]


# -- direct -----------------------------------------------------------------------------


def test_what_an_effect_directs_stands_last_in_the_outcome_and_is_never_said(tmp_path):
    table = Table(_two(tmp_path))
    result = table.choose("vrid", seat="Ada")
    assert result.resolution is not None
    assert result.resolution.directions == ["Värmen är 3 nu."]
    outcome = table.prompt.split("Rollpersonen vrider upp lampan.")[1]
    assert "Värmen är 3 nu." in outcome
    assert all("Värmen" not in words for _, words in spoken(result))


def test_what_a_scene_directs_as_it_is_entered_reaches_who_tells_of_it(tmp_path):
    table = Table(_two(tmp_path, after=AFTER.replace(
        "opening:\n  - torga: \"{{ if flag.lampa then 'Här är det ljust.' else 'Här är det mörkt.' }}\"\n",
        "")))
    table.choose("vidare", seat="Ada")
    assert "Rummet är mörkt." in table.prompt


def test_what_a_trigger_directs_reaches_the_turn_it_fires_in(tmp_path):
    start = START + ("triggers:\n  - {id: natt, when: flag.lampa, once: true, "
                     "do: [{direct: {text: Nu är det natt.}}]}\n")
    table = Table(_two(tmp_path, start))
    result = table.choose("vrid", seat="Ada")
    assert result.resolution.directions == ["Värmen är 3 nu.", "Nu är det natt."]
    table.choose("vrid", seat="Ada")
    assert "Nu är det natt." not in table.prompt.split("Rollpersonen vrider ner lampan.")[1]


def test_a_direction_that_comes_out_empty_is_not_given(tmp_path):
    start = START.replace('"Värmen är {{ counter.varme }} nu."',
                          "\"{{ if counter.varme > 5 then 'Det är hett.' else '' }}\"")
    assert start != START
    result = Table(_two(tmp_path, start)).choose("vrid", seat="Ada")
    assert result.resolution.directions == []


def test_a_fights_clock_tells_the_narrator_and_nobody_else(tmp_path):
    clock = CLOCK.replace("    - line: {cast: vera, text: \"{{ 5 - mode.round }} varv kvar.\"}",
                          "    - direct: {text: \"Det är varv {{ mode.round }}.\"}")
    assert clock != CLOCK
    table = _begun(_fight(tmp_path, clock, encounter=STRID))
    result = table.choose("anfall", seat="Ada")
    assert "Det är varv 1." in table.prompt
    assert all("varv" not in words for _, words in spoken(result))


def test_the_journal_plays_the_texts_and_the_directions_again(tmp_path):
    path = _two(tmp_path)
    table = Table(path, journal=TurnJournal(tmp_path / "journal.jsonl"))
    table.choose("vrid", seat="Ada")
    table.choose("vidare", seat="Bo")
    records = read_journal(tmp_path / "journal.jsonl")
    assert len(records) == 3
    asyncio.run(replay_journal(Table(path).engine, records))


# -- damage and healing by an expression ----------------------------------------------


HURT = """\
title: Start
actions:
  - id: fall
    label: Fall
    do:
      - roll: {name: fall, dice: 1d6, plus: counter.varme}
      - damage: {amount: fall.total, target: bo}
  - {id: vila, label: Vila, do: [{heal: {amount: counter.varme, target: bo}}]}
  - {id: inget, label: Inget, do: [{damage: {amount: counter.varme - 5, target: bo}}]}
"""


def test_damage_and_healing_take_a_rolls_total_or_a_counter(tmp_path):
    table = Table(package(tmp_path, {"start": HURT}, state=STATE, players=("Ada", "Bo")))
    bo = table.state.party["bo"]
    result = table.choose("fall", seat="Ada")
    hurt = bo.hp
    assert hurt == 10 - (sum(result.rolls[0].faces) + 3)
    table.choose("vila", seat="Ada")
    assert bo.hp == min(10, hurt + 3)
    # Below zero is nothing: harm by an expression never heals.
    healed = bo.hp
    table.choose("inget", seat="Ada")
    assert bo.hp == healed


@pytest.mark.parametrize(("old", "new", "message"), [
    ("amount: counter.varme, target", "amount: flag.lampa, target", "flag.lampa"),
    ("amount: counter.varme, target", "amount: counter.kyla, target", "counter.kyla"),
    ("amount: counter.varme, target", "amount: 0, target", "a whole number above 0"),
])
def test_an_amount_that_is_no_number_is_refused(tmp_path, old, new, message):
    assert HURT.count(old) == 1
    with pytest.raises((PackageError, ValueError), match=message):
        load_game(package(tmp_path, {"start": HURT.replace(old, new)}, state=STATE,
                          players=("Ada", "Bo")))


# -- what stays the same through a scene ------------------------------------------------


def test_a_direction_with_a_template_is_refused_with_what_to_do_instead(tmp_path):
    path = _two(tmp_path, START + "direction: 'Värmen är {{ counter.varme }}.'\n")
    with pytest.raises(PackageError, match="told by a narrator text in state.yaml or by a direct"):
        load_game(path)


def test_the_proofs_read_what_such_a_text_shows_and_not_what_only_it_reads(tmp_path):
    """A counter only a text reads decides nothing, so it tells no two places apart."""
    checked, _ = open_table(_two(tmp_path))
    assert "counter.varme" not in reads(checked).variables
