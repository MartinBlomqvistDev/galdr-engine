"""Whom a line talks to: the seat's memory, the question whom, and actions for one of the cast."""

import pytest

from tests.small_game import Table, package, spoken

STATE = "counters:\n  guld: {start: 5, min: 0, max: 9}\n"

QUAY = """\
title: Kajen
present: [narrator, torga, ileja]
actions:
  - id: fraga
    label: Fråga om vägen
    addressees: [torga, ileja]
    examples: [vart går vägen, vart går vägen då]
    do: [{add: {counter.guld: 1}}]
  - id: hemlig
    label: Lova att tiga
    examples: [berätta hemligheten]
    available_when: "addressee == 'torga'"
    do: [{add: {counter.guld: -1}}]
"""


@pytest.fixture
def table(tmp_path) -> Table:
    return Table(package(tmp_path, {"start": QUAY}, state=STATE))


def test_a_line_that_matches_no_action_still_decides_whom_the_seat_talks_to(table):
    assert table.say("Torga, vart går vägen").resolution.addressee == "Torga"
    assert table.say("vart går vägen").resolution.addressee == "Torga"
    unmatched = table.say("Ileja, hur mår du idag")
    assert unmatched.resolution.action is None and unmatched.resolution.addressee == "Ileja"
    assert "Repliken riktades till Ileja.\nIngen handling har avgjorts." in table.prompt
    assert table.say("vart går vägen då").resolution.addressee == "Ileja"


@pytest.mark.parametrize(("answer", "name"), [
    ("Torga", "Torga"), ("till Ileja!", "Ileja"), ("ileja.", "Ileja"),
])
def test_a_name_answers_the_question_whom_and_runs_the_action(table, answer, name):
    asked = table.say("vart går vägen")
    assert spoken(asked) == [("Berättaren", "Till vem, Torga eller Ileja?")]
    result = table.say(answer)
    assert result.resolution.action is not None and result.resolution.action.id == "fraga"
    assert result.resolution.addressee == name
    assert table.state.variables["counter.guld"] == 6
    assert [e.text for e in table.state.dialog_history if e.speaker == "player"] == [
        "vart går vägen", answer]


@pytest.mark.parametrize("answer", ["Olle", "inte Torga", "Torga eller Ileja", "Torga, titta där borta"])
def test_an_answer_that_is_not_one_name_runs_nothing(table, answer):
    table.say("vart går vägen")
    table.say(answer)
    assert table.state.variables["counter.guld"] == 5


def test_an_action_offered_only_to_one_who_talks_to_a_cast_member(table):
    assert table.say("berätta hemligheten").resolution.action is None
    assert [a["id"] for a in table.opening.available_actions] == ["fraga"]
    result = table.say("Torga, vad tänker du på")
    assert [a["id"] for a in result.available_actions] == ["fraga", "hemlig"]
    assert table.say("berätta hemligheten").resolution.action.id == "hemlig"
    assert table.state.variables["counter.guld"] == 4
    table.say("Ileja, god morgon")
    assert table.say("berätta hemligheten").resolution.action is None
