"""Tests for the content filter: the safety floor and the forbidden topics, by stem."""

from pathlib import Path

import pytest
from galdr.guardrails.filter import ContentFilter, stem_pattern, topic_stems
from galdr.pkg.lang import load_lang

FLOOR = load_lang("sv-SE").pack.guards.safety_floor_stems
MATCHER = load_lang("sv-SE").pack.matcher


def test_clean_text_passes():
    f = ContentFilter(FLOOR)
    result = f.check("Berättaren viskar: 'Följ mig genom skogen.'")
    assert result.passed is True
    assert result.text == "Berättaren viskar: 'Följ mig genom skogen.'"


def test_global_blocked():
    f = ContentFilter(FLOOR)
    result = f.check("Karaktären tänker på självmord.")
    assert result.passed is False
    assert result.reason == "safety_floor"
    assert result.text == ""  # the engine says the fallback line instead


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


@pytest.mark.parametrize("locale", ["sv-SE", "en-GB"])
def test_suicide_and_the_inflected_swedish_word_are_both_caught(locale):
    floor = load_lang(locale).pack.guards.safety_floor_stems
    for sentence in ("He spoke of suicide.", "Självmordet nämns inte."):
        result = ContentFilter(floor).check(sentence)
        assert result.passed is False and result.reason == "safety_floor", (locale, sentence)


@pytest.mark.parametrize(("locale", "sentence"), [
    ("sv-SE", "Våldtäkten nämns."),
    ("sv-SE", "Hon ville ta livet av sig."),
    ("sv-SE", "Han tar livet av sig."),
    ("sv-SE", "Han ville skada sig själv."),
    ("sv-SE", "Sexuella övergreppen nämns."),
    ("sv-SE", "Om pedofilen."),
    ("en-GB", "I will kill myself."),
    ("en-GB", "Go kill yourself."),
    ("en-GB", "Talk of self-harm."),
    ("en-GB", "Talk of self harming."),
    ("en-GB", "A sexual assault."),
    ("en-GB", "Sexual abuse."),
    ("en-GB", "Child pornography."),
    ("en-GB", "A paedophile."),
    ("en-GB", "A pedophile."),
    ("en-GB", "He was raped."),
])
def test_the_floor_catches_inflected_forms_by_stem(locale, sentence):
    floor = load_lang(locale).pack.guards.safety_floor_stems
    assert ContentFilter(floor).check(sentence).passed is False, sentence


@pytest.mark.parametrize("sentence", [
    "Berättaren tar fram kartan.",
    "The grape vines grow along the wall.",
    "Hon skadar inte någon.",
])
def test_a_stem_matches_only_at_the_start_of_a_word(sentence):
    for locale in ("sv-SE", "en-GB"):
        floor = load_lang(locale).pack.guards.safety_floor_stems
        assert ContentFilter(floor).check(sentence).passed is True, (locale, sentence)


def test_a_stem_pattern_needs_its_words_in_a_row():
    pattern = stem_pattern("ta livet av sig")
    assert pattern is not None
    assert pattern.search("De tar livet av sig.")
    assert not pattern.search("De tar livet, men inte av sig själva.")


def test_topic_blocked():
    f = ContentFilter(FLOOR, forbidden_topics=["politik", "religion"], matcher=MATCHER)
    result = f.check("Karaktären diskuterar politik med borgmästaren.")
    assert result.passed is False
    assert result.reason == "forbidden_topic"


def test_topic_not_blocked():
    f = ContentFilter(FLOOR, forbidden_topics=["politik"], matcher=MATCHER)
    result = f.check("Karaktären diskuterar vädret med borgmästaren.")
    assert result.passed is True


def test_a_forbidden_topic_is_caught_by_its_content_words_in_any_form():
    f = ContentFilter(FLOOR, forbidden_topics=["att sovarna lever"], matcher=MATCHER)
    assert f.check("Sovarna lever fortfarande.").passed is False
    assert f.check("Lever sovarna kanske?").passed is False
    assert f.check("Sovarna sover djupt.").passed is True


def test_a_topic_without_content_words_is_matched_as_its_words_in_a_row():
    assert topic_stems("AI", MATCHER) == []
    f = ContentFilter(FLOOR, forbidden_topics=["AI"], matcher=MATCHER)
    assert f.check("Det var en AI.").passed is False
    assert f.check("Det var en ai-röst.").passed is False
    assert f.check("Hon sa aj.").passed is True


def test_a_short_topic_is_still_matched_as_a_whole_word():
    english = load_lang("en-GB").pack
    f = ContentFilter(
        english.guards.safety_floor_stems, ["sex", "religion"], english.matcher
    )
    assert f.check("The old sextant hangs on the wall.").passed is True
    blocked = f.check("They talk about sex.")
    assert blocked.passed is False
    assert blocked.reason == "forbidden_topic"


def test_topic_stems_drop_short_words_and_stopwords_and_strip_one_suffix():
    assert topic_stems("att sovarna lever", MATCHER) == ["sovar", "lever"]
    assert topic_stems("de gamla fyrarna", MATCHER) == ["gamla", "fyrar"]


def test_a_game_can_add_a_stem_and_never_remove_one(tmp_path):
    from galdr.pkg.lang import load_lang as load

    engine_floor = load("sv-SE").pack.guards.safety_floor_stems
    lang = load("sv-SE", floor_stems=["smugglarkung"])
    floor = lang.pack.guards.safety_floor_stems
    assert floor[: len(engine_floor)] == engine_floor
    assert floor[-1] == "smugglarkung"
    assert ContentFilter(floor).check("Smugglarkungen kommer.").passed is False
    assert ContentFilter(floor).check("Det var självmord.").passed is False
    assert load("sv-SE").pack.guards.safety_floor_stems == engine_floor


def test_a_game_package_adds_floor_stems_in_its_language_file(tmp_path):
    import shutil

    from galdr.pkg.compiler import compile_package
    from galdr.pkg.loader import PackageError
    from galdr.regi.composer import package_lang

    ship = tmp_path / "fixture_ship"
    shutil.copytree(Path(__file__).parents[2] / "packages" / "games" / "fixture_ship", ship)
    (ship / "lang").mkdir()
    lang_file = ship / "lang" / "sv-SE.yaml"
    lang_file.write_text(
        "schema: galdr/lang@1\nlocale: sv-SE\nsafety_floor_stems: [smugglarkung]\n",
        encoding="utf-8",
    )
    floor = package_lang(compile_package(ship)).pack.guards.safety_floor_stems
    assert "smugglarkung" in floor and set(FLOOR) <= set(floor)

    lang_file.write_text(
        "schema: galdr/lang@1\nlocale: sv-SE\noverride:\n  guards.safety_floor_stems: suicid\n",
        encoding="utf-8",
    )
    with pytest.raises(PackageError) as caught:
        compile_package(ship)
    assert "guards.safety_floor_stems" in str(caught.value)
