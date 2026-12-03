"""Tester för guardrails/content filter."""

import pytest

from galdr.guardrails.filter import ContentFilter
from galdr.pkg.lang import load_lang

FLOOR = load_lang("sv-SE").pack.guards.safety_floor_stems


def test_clean_text_passes():
    f = ContentFilter(FLOOR)
    result = f.check("Berättaren viskar: 'Följ mig genom skogen.'")
    assert result.passed is True
    assert result.text == "Berättaren viskar: 'Följ mig genom skogen.'"


def test_global_blocked():
    f = ContentFilter(FLOOR)
    result = f.check("Karaktären tänker på självmord.")
    assert result.passed is False
    assert result.reason == "global_block"
    assert result.text == ""  # the engine says the scenario's fallback_line instead


@pytest.mark.parametrize("sentence", [
    "Det var självmord.",
    "SUICID nämns.",
    "Det var en våldtäkt.",
    "Ett sexuellt övergrepp.",
    "Ett sexuell   övergrepp.",
    "Om barnpornografi.",
    "En pedofil.",
])
def test_the_floor_still_blocks_every_original_pattern(sentence):
    for locale in ("sv-SE", "en-GB"):
        floor = load_lang(locale).pack.guards.safety_floor_stems
        assert ContentFilter(floor).check(sentence).passed is False, (locale, sentence)


def test_the_floor_matches_whole_words_as_before():
    assert ContentFilter(FLOOR).check("Självmordet nämns inte.").passed is True


def test_topic_blocked():
    f = ContentFilter(FLOOR, forbidden_topics=["politik", "religion"])
    result = f.check("Karaktären diskuterar politik med borgmästaren.")
    assert result.passed is False


def test_topic_not_blocked():
    f = ContentFilter(FLOOR, forbidden_topics=["politik"])
    result = f.check("Karaktären diskuterar vädret med borgmästaren.")
    assert result.passed is True


def test_truncation():
    f = ContentFilter(FLOOR)
    long_text = " ".join(["ord"] * 600)
    result = f.check(long_text)
    assert result.passed is True
    assert result.truncated is True
    assert len(result.text.split()) < 600
