"""Which lines say that the group goes somewhere (step 7.6)."""

import pytest
from galdr.pkg.lang import load_lang
from galdr.story.walk import group_goes


@pytest.mark.parametrize("line", [
    "go to the deck",
    "we go to the deck",
    "Torga, let's go to the deck",
    "I'll go to the deck with Torga",
])
def test_the_group_goes(line):
    assert group_goes(line, load_lang("en-GB"), ["Torga"])


@pytest.mark.parametrize("line", [
    "the deck",
    "I don't want to go to the deck",
    "we should never go to the deck",
    "who would go to the deck at night",
    "Torga, have you seen anyone go to the deck",
    "I saw Torga go to the deck",
    "Torga, go to the deck",
    "she wants to go to the deck",
])
def test_the_line_is_only_about_going(line):
    assert not group_goes(line, load_lang("en-GB"), ["Torga"])
