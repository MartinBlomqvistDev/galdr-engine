"""Language packages: the key registry, templates, overrides and phrase matching."""

from __future__ import annotations

from pathlib import Path

import pytest
from galdr.pkg.compiler import compile_package
from galdr.pkg.lang import (
    LANG_ROOT,
    REGISTRY,
    load_lang,
    load_override_file,
    normalize_phrase,
    render,
    validate_lang_pack,
)
from galdr.pkg.loader import PackageError
from galdr.rules.rulesets import CLASSIC, load_ruleset

from tests.test_pkg_compiler import SKELETON, _issues, _package

LOCALES = ("en-GB", "sv-SE")


def _pack_text(locale: str) -> str:
    return (LANG_ROOT / locale / "lang.yaml").read_text(encoding="utf-8")


def _write_pack(tmp_path: Path, text: str, locale: str = "sv-SE") -> Path:
    pack_dir = tmp_path / locale
    pack_dir.mkdir()
    (pack_dir / "lang.yaml").write_text(text, encoding="utf-8")
    return pack_dir


def _line_of(text: str, needle: str) -> int:
    return next(i for i, line in enumerate(text.splitlines(), 1) if needle in line)


@pytest.mark.parametrize("locale", LOCALES)
def test_the_shipped_language_packages_hold_every_registered_key(locale):
    pack = validate_lang_pack(LANG_ROOT / locale)
    lang = load_lang(locale)
    assert pack.locale == lang.locale == locale
    for key, slots in REGISTRY.items():
        assert lang.text(key, **{name: "x" for name in slots}), key


def test_every_ability_has_a_name_in_each_language():
    english, swedish = load_lang("en-GB"), load_lang("sv-SE")
    for ability in load_ruleset(CLASSIC).abilities:
        assert english.ruleset_word(f"prompt.abilities.{ability}") == ability
        assert swedish.ruleset_word(f"prompt.abilities.{ability}") != ability


def test_a_missing_language_key_stops_the_load(tmp_path):
    text = _pack_text("sv-SE")
    pack_dir = _write_pack(tmp_path, text.replace('  listen: "Jag lyssnar."\n', ""))
    with pytest.raises(PackageError) as excinfo:
        validate_lang_pack(pack_dir)
    [issue] = excinfo.value.issues
    assert issue.code == "err.missing_lang_key"
    assert "engine_lines.listen" in issue.message
    assert issue.line == _line_of(text, "engine_lines:")


def test_nothing_falls_back_to_another_language(tmp_path):
    text = _pack_text("sv-SE")
    text = text.replace("  quit: [sluta, avsluta", "  quot: [sluta, avsluta")
    pack_dir = _write_pack(tmp_path, text)
    with pytest.raises(PackageError) as excinfo:
        validate_lang_pack(pack_dir)
    codes = {(issue.code, issue.suggestion) for issue in excinfo.value.issues}
    assert codes == {("err.missing_lang_key", None), ("err.unknown_field", "quit")}


def test_an_unknown_language_key_names_the_closest_key(tmp_path):
    text = _pack_text("sv-SE").replace("  listen:", "  lisen:")
    with pytest.raises(PackageError) as excinfo:
        validate_lang_pack(_write_pack(tmp_path, text))
    unknown = [i for i in excinfo.value.issues if i.code == "err.unknown_field"]
    assert [(i.line, i.suggestion) for i in unknown] == [(_line_of(text, "lisen:"), "listen")]


def test_a_template_uses_only_the_slots_of_its_key(tmp_path):
    text = _pack_text("sv-SE").replace("{{ slot.name }}. Vi", "{{ slot.nam }}. Vi")
    with pytest.raises(PackageError) as excinfo:
        validate_lang_pack(_write_pack(tmp_path, text))
    [issue] = excinfo.value.issues
    assert (issue.code, issue.suggestion) == ("err.template", "name")
    assert issue.line == _line_of(text, "slot.nam }}")
    stray = _pack_text("sv-SE").replace("{{ slot.name }}. Vi", "{{ name }}. Vi")
    (tmp_path / "b").mkdir()
    with pytest.raises(PackageError) as excinfo:
        validate_lang_pack(_write_pack(tmp_path / "b", stray))
    assert [i.code for i in excinfo.value.issues] == ["err.template"]


def test_render_fills_every_slot():
    assert render("Välkommen, {{ slot.name }}. {{slot.name}}!", {"name": "Ines"}) == (
        "Välkommen, Ines. Ines!"
    )
    with pytest.raises(KeyError):
        render("{{ slot.name }}", {})


def test_overrides_replace_texts_and_are_validated_again():
    lang = load_lang("sv-SE", {"engine_lines.listen": "Radion är öppen."})
    assert lang.text("engine_lines.listen") == "Radion är öppen."
    assert load_lang("sv-SE").text("engine_lines.listen") == "Jag lyssnar."
    for overrides, code in [
        ({"engine_lines.lisen": "x"}, "err.unknown_field"),
        ({"prompt.invariants.no_numbers": "Säg siffror."}, "err.invalid"),
        ({"stt.locale": "svenska"}, "err.invalid"),
        ({"engine_lines.resume": "Hej {{ slot.namn }}"}, "err.template"),
    ]:
        with pytest.raises(PackageError) as excinfo:
            load_lang("sv-SE", overrides)
        assert excinfo.value.issues[0].code == code, overrides


def test_a_game_override_names_a_key_the_engine_reads(tmp_path):
    override = (
        "schema: galdr/lang@1\nlocale: sv-SE\n"
        "override:\n  engine_lines.listen: Radion är öppen.\n  engine_lines.lisen: Hallå.\n"
    )
    [issue] = _issues(_package(tmp_path, {"lang/sv-SE.yaml": override}))
    assert (issue.file, issue.line, issue.code) == ("lang/sv-SE.yaml", 5, "err.unknown_field")
    assert issue.suggestion == "engine_lines.listen"
    good = override.replace("  engine_lines.lisen: Hallå.\n", "")
    compiled = compile_package(_package(tmp_path, {"lang/sv-SE.yaml": good}, name="b"))
    assert compiled.lang["sv-SE"].override == {"engine_lines.listen": "Radion är öppen."}


def test_a_game_language_needs_an_engine_language_package(tmp_path):
    with pytest.raises(PackageError) as excinfo:
        load_lang("de-DE")
    assert excinfo.value.issues[0].code == "err.missing_lang_pack"
    game = (SKELETON / "game.yaml").read_text(encoding="utf-8")
    german = game.replace("language: sv-SE", "language: de-DE")
    line = german.splitlines().index("language: de-DE") + 1
    [issue] = _issues(_package(tmp_path, {"game.yaml": german}, name="plain"))
    assert (issue.file, issue.line, issue.code) == ("game.yaml", line, "err.missing_lang_pack")
    override = "schema: galdr/lang@1\nlocale: de-DE\noverride:\n  engine_lines.listen: Ja?\n"
    package_dir = _package(tmp_path, {"game.yaml": german, "lang/de-DE.yaml": override})
    [issue] = _issues(package_dir)
    assert (issue.file, issue.line, issue.code) == ("game.yaml", line, "err.missing_lang_pack")


def test_yes_and_quit_ignore_case_and_punctuation():
    en, sv = load_lang("en-GB"), load_lang("sv-SE")
    assert normalize_phrase("  Stop. ") == "stop"
    assert en.is_phrase("Stop.", "meta.quit") and en.is_phrase("QUIT!", "meta.quit")
    assert not en.is_phrase("stop the drone", "meta.quit")
    assert sv.is_phrase("Avsluta spelet.", "meta.quit")
    assert en.is_yes("Yes, please.") and en.is_yes("y") and en.is_yes("Sure")
    assert not en.is_yes("you know what, no") and not en.is_yes("no")
    assert sv.is_yes("Ja!") and sv.is_yes("ja tack") and not sv.is_yes("nej")
    assert not sv.is_yes("japansk")
    for answer in ("absolut inte", "Kör inte!", "ja nej", "okej nej tack", "ja, aldrig"):
        assert not sv.is_yes(answer), answer
    for answer in ("ok no", "Sure, not now.", "yes, never mind"):
        assert not en.is_yes(answer), answer
    assert sv.is_yes("Ja tack.") and en.is_yes("Okay, go on.")


def test_calloused_hears_en_us_and_speaks_en_gb():
    package = LANG_ROOT.parent / "games" / "calloused"
    doc, override = load_override_file(package / "lang" / "en-GB.yaml", "lang/en-GB.yaml")
    lang = load_lang(override.locale, override.override, override_doc=doc)
    assert lang.pack.stt.locale == "en-US"
    assert lang.pack.tts.language == "en-GB"
    plain = load_lang("en-GB")
    assert (plain.pack.stt.locale, plain.pack.tts.language) == ("en-GB", "en-GB")


def test_calloused_overrides_the_same_texts_in_its_package_and_its_scenario():
    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario
    from galdr.services.mock_service import MockAIService

    package = LANG_ROOT.parent / "games" / "calloused"
    _, override = load_override_file(package / "lang" / "en-GB.yaml", "lang/en-GB.yaml")
    scenario = Scenario.load_from_file(
        Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
    )
    assert scenario.lang_override == override.override
    ai = MockAIService()
    assert GaldrEngine(scenario, ai, ai).lang.pack.stt.locale == "en-US"


def test_a_change_to_one_loaded_package_does_not_reach_the_next_load():
    first = load_lang("sv-SE")
    first.pack.matcher.min_prefix = 99
    first.pack.matcher.stopwords.append("robot")
    second = load_lang("sv-SE")
    assert second.pack.matcher.min_prefix == 4
    assert "robot" not in second.pack.matcher.stopwords
