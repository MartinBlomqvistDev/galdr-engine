"""Package schemas: strict, closed, located errors, and a reference generated from them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from galdr.pkg.loader import PackageError, load_yaml_text, validate_doc
from galdr.pkg.schemas import (
    EFFECT_NAMES,
    FILE_SCHEMAS,
    CastFile,
    Effect,
    SceneFile,
    field_reference,
)

REFERENCE = Path(__file__).parent.parent.parent / "Calloused_game" / "PACKAGE_REFERENCE.md"

SCENE = """\
schema: galdr/scene@2
id: luckan
title: Den frusna luckan
present: [narrator, ines]
max_words: 40
direction: |
  Spelarna står vid fyrens servicelucka.
opening:
  - narrator: "Serviceluckan sitter i en ram av is."
actions:
  - id: tvinga_luckan
    label: Bryt upp luckan
    examples: [jag bryter upp luckan]
    narration: "{{ actor.name }} försöker bryta upp luckan."
    check: {use: skill_check, ability: strength, skill: athletics, dc: 13,
            advantage_when: "flag.ines_varnade"}
    outcomes:
      success: [{goto: maskinrummet}]
      failure:
        - {add: {counter.forsok: 1}}
        - if: "counter.forsok >= 2"
          then: [{line: {cast: ines, text: "Vänta, jag hjälper er."}}]
triggers:
  - {id: ines_hjalper, when: "counter.forsok >= 2", once: true, do: [{goto: maskinrummet}]}
"""


def _validate(text: str, kind: str = "scene") -> Any:
    return validate_doc(load_yaml_text(text, f"{kind}.yaml"), FILE_SCHEMAS[kind])


def _issues(text: str, kind: str = "scene") -> list:
    with pytest.raises(PackageError) as excinfo:
        _validate(text, kind)
    return excinfo.value.issues


def test_a_scene_in_the_package_format_validates():
    scene = _validate(SCENE)
    assert isinstance(scene, SceneFile)
    assert scene.actions[0].check.dc == 13
    assert scene.actions[0].outcomes["failure"][1].if_ == "counter.forsok >= 2"


def test_a_misspelt_scene_field_has_file_line_and_suggestion():
    [issue] = _issues(SCENE.replace("    examples:", "    exampels:"))
    assert issue.code == "err.unknown_field"
    assert (issue.file, issue.line) == ("scene.yaml", 13)
    assert issue.suggestion == "examples"


def test_an_unknown_effect_names_the_closest_effect():
    issues = _issues(SCENE.replace("success: [{goto:", "success: [{gotoo:"))
    unknown = [issue for issue in issues if issue.code == "err.unknown_field"]
    assert unknown[0].suggestion == "goto"
    assert unknown[0].line == 18


@pytest.mark.parametrize("word", ["on", "yes", "y", "True"])
def test_a_yaml_1_1_boolean_word_is_not_a_boolean(word):
    [issue] = _issues(SCENE.replace("title: Den frusna luckan", f"title: T\nend: {word}"))
    assert issue.line == 4
    assert "end" in issue.message


def test_strict_types_refuse_text_for_numbers():
    [issue] = _issues(SCENE.replace("dc: 13", 'dc: "13"'))
    assert "actions.0.check.dc" in issue.message


def test_the_schema_line_must_match_the_kind():
    issues = _issues(SCENE.replace("galdr/scene@2", "galdr/cast@2"))
    assert issues[0].line == 1


@pytest.mark.parametrize(
    "effect",
    [{}, {"goto": "a", "set": {"flag.x": True}}, {"then": [{"goto": "a"}]}, {"if": "x"}],
)
def test_an_effect_names_exactly_one_effect(effect):
    with pytest.raises(ValueError):
        Effect.model_validate(effect)


def test_the_effect_list_is_closed_and_every_name_is_a_field():
    schema = Effect.model_json_schema()
    names = set(schema["$defs"]["Effect"]["properties"]) - {"then", "else"}
    assert names == set(EFFECT_NAMES)
    assert len(EFFECT_NAMES) == 29


def test_set_and_add_name_a_variable_by_its_namespace():
    # A game's set on anything but a flag or a counter stops the compiler (test_pkg_compiler).
    for name in ("hp", "character.hp.max"):
        with pytest.raises(ValueError):
            Effect.model_validate({"set": {name: 5}})
    with pytest.raises(ValueError):
        Effect.model_validate({"add": {"flag.x": 1}})


def test_cast_members_are_top_level_ids_and_need_a_narrator():
    cast = _validate(
        "schema: galdr/cast@2\nnarrator: {name: Berättaren, voice: narrator}\n"
        "ines:\n  name: Ines\n  voice: ines\n  never_reveal: [hemligheten]\n"
        "  cover: Ines undviker frågan.\n",
        "cast",
    )
    assert isinstance(cast, CastFile)
    assert set(cast.members) == {"narrator", "ines"}
    [issue] = _issues("schema: galdr/cast@2\nines: {name: Ines, voice: ines}\n", "cast")
    assert "narrator" in issue.message


def test_a_misspelt_cast_top_level_key_names_the_field():
    issues = _issues("schmea: galdr/cast@2\nnarrator: {name: N, voice: narrator}\n", "cast")
    [unknown] = [issue for issue in issues if issue.code == "err.unknown_field"]
    assert (unknown.line, unknown.suggestion) == (1, "schema")
    assert "schmea" in unknown.message
    [issue] = _issues(
        "schema: galdr/cast@2\nines: {name: Ines, voice: ines}\n"
        "narator: {name: N, voice: narrator}\n",
        "cast",
    )
    assert (issue.line, issue.suggestion) == (3, "narrator")
    assert "needs a narrator" in issue.message


def test_never_reveal_needs_a_cover_line():
    issues = _issues(
        "schema: galdr/cast@2\nnarrator: {name: N, voice: narrator}\n"
        "ines: {name: Ines, voice: ines, never_reveal: [hemligheten]}\n",
        "cast",
    )
    assert "cover" in issues[0].message
    assert issues[0].line == 3


def test_a_misspelt_cast_member_field_is_located():
    [issue] = _issues(
        "schema: galdr/cast@2\nnarrator:\n  name: N\n  voice: narrator\n  covr: x\n", "cast"
    )
    assert (issue.line, issue.suggestion) == (5, "cover")


def test_flags_and_counters_are_checked():
    state = (
        "schema: galdr/state@2\n"
        "counters:\n  forsok: {start: 0, min: 0, max: 3}\n"
        "flags:\n"
        "  ines_varnade: {type: bool, default: false, narrator: {\"true\": Spelarna vet.}}\n"
        "  strom: {type: enum, values: [pa, av], default: pa, narrator: {av: Strömlöst.}}\n"
    )
    assert _validate(state, "state").flags["strom"].default == "pa"
    for broken in [
        state.replace("start: 0, min: 0", "start: 5, min: 0"),
        state.replace("default: pa", "default: kanske"),
        state.replace("{av: Strömlöst.}", "{ja: Strömlöst.}"),
        state.replace("type: bool, default: false", "type: bool, default: \"false\""),
    ]:
        assert _issues(broken, "state")


def test_a_game_override_cannot_touch_the_engine_invariants():
    text = (
        "schema: galdr/lang@1\nlocale: sv-SE\noverride:\n"
        "  engine_lines.listen: Radion är öppen.\n"
    )
    assert _validate(text, "lang").override == {"engine_lines.listen": "Radion är öppen."}
    issues = _issues(text + "  prompt.invariants.no_numbers: Säg siffror.\n", "lang")
    assert "invariant" in issues[0].message


def _property_names(node: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(node, dict):
        names |= set(node.get("properties", {}))
        for value in node.values():
            names |= _property_names(value)
    elif isinstance(node, list):
        for value in node:
            names |= _property_names(value)
    return names


def test_no_schema_key_is_a_yaml_1_1_boolean_word():
    words = {"on", "off", "yes", "no", "y", "n"}
    for model in FILE_SCHEMAS.values():
        names = {name.lower() for name in _property_names(model.model_json_schema())}
        assert not names & words, model.__name__


def test_field_reference_is_current():
    assert REFERENCE.read_text(encoding="utf-8") == field_reference(), (
        "Calloused_game/PACKAGE_REFERENCE.md is out of date; regenerate it from the schemas"
    )


def test_a_game_chooses_its_composer_with_narrator_input():
    game = (Path(__file__).parent / "fixtures" / "packages" / "skeleton" / "game.yaml").read_text(
        encoding="utf-8"
    )
    assert _validate(game, "game").narrator_input == "outcome"
    assert _validate(game + "narrator_input: legacy\n", "game").narrator_input == "legacy"
    issues = _issues(game + "narrator_input: classic\n", "game")
    line = len(game.splitlines()) + 1
    assert [(issue.file, issue.line) for issue in issues] == [("game.yaml", line)]


def test_a_scene_with_a_route_has_no_actions_and_a_scene_voice_needs_the_member():
    base = "schema: galdr/scene@2\nid: kajen\ntitle: Kajen\n"
    route = "route: {goto: luckan}\n"
    action = "actions: [{id: ga, label: Gå, do: [{goto: luckan}]}]\n"
    assert _validate(base + route).route.pause == 0.0
    assert "route has no actions" in _issues(base + route + action)[0].message
    assert "needs 'ines' in present" in _issues(base + "voices: {ines: narrator}\n")[0].message


def test_a_voice_has_an_emotion_and_a_style_and_a_save_a_line():
    voices = _validate(
        "schema: galdr/voices@2\nvoices:\n  narrator: {emotion: whisper, tempo: 0.85}\n",
        "voices",
    )
    assert (voices.voices["narrator"].emotion, voices.voices["narrator"].style) == (
        "whisper", "narrator",
    )
    save = Effect.model_validate({"save": {"slot": "checkpoint", "line": "Sparat."}})
    assert save.save is not None and save.save.line == "Sparat."
