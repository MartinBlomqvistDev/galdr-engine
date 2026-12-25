"""Which lines say that the group goes somewhere (step 7.6)."""

import pytest
from galdr.pkg.lang import load_lang
from galdr.story.walk import group_goes


@pytest.mark.parametrize("line", [
    "go to the deck",
    "we go to the deck",
    "Torga, let's go to the deck",
    "I'll go to the deck with Torga",
    "Are you coming? I'll head over there, we go to the deck",
    "Don't wait for me. I go to the deck",
    "We go to the deck, not the hold",
])
def test_the_group_goes(line):
    assert group_goes(line, load_lang("en-GB"), ["Torga"])


@pytest.mark.parametrize(("line", "where"), [
    ("Who was that? We go to the deck now.", "the deck now"),
    ("We leave the hold. We head for the deck, then the quay.", "the deck then the quay"),
])
def test_where_the_group_goes_is_what_its_sentence_says_next(line, where):
    assert group_goes(line, load_lang("en-GB"), []) == where


@pytest.mark.parametrize("line", [
    "vi drar till däcket", "Nej, vänta. Jag går bort till däcket", "vi tar oss till däcket",
    "Vad var det? Vi går fram till däcket",
])
def test_the_group_goes_in_many_ways(line):
    assert group_goes(line, load_lang("sv-SE"), ["Torga"]) == "däcket"


@pytest.mark.parametrize("line", [
    "the deck",
    "I don't want to go to the deck",
    "we should never go to the deck",
    "who would go to the deck at night",
    "Torga, have you seen anyone go to the deck",
    "I saw Torga go to the deck",
    "Torga, go to the deck",
    "she wants to go to the deck",
    "Fine. Who would go to the deck?",
])
def test_the_line_is_only_about_going(line):
    assert not group_goes(line, load_lang("en-GB"), ["Torga"])
