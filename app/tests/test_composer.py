"""The prompt composer: slot classes, their order, and every fixed word from the language."""

from __future__ import annotations

import pytest
from galdr.core.nodes import NarrativeNode
from galdr.pkg.lang import load_lang
from galdr.regi.composer import (
    CastDirection,
    GameDirection,
    PromptClass,
    PromptOrderError,
    PromptSlot,
    SceneDirection,
    compose,
    node_direction,
    scene_slots,
    stable_slots,
    validate_order,
)
from pydantic import ValidationError

GAME = GameDirection(identity="Du är berättaren på en båt.", rules=["Svara kort."])
SCENE = SceneDirection(
    title="Däcket",
    direction="Det regnar.",
    max_words=40,
    present=[CastDirection(name="Berättaren", direction="Torr och nära.")],
)
TURN = [PromptSlot(name="player", prompt_class=PromptClass.TURN, text="Kestrel: Hallå?")]


def _slot(name: str, prompt_class: PromptClass) -> PromptSlot:
    return PromptSlot(name=name, prompt_class=prompt_class, text=name)


def test_a_stable_slot_after_a_turn_slot_is_rejected():
    with pytest.raises(PromptOrderError, match="stable slot 'identity' comes after the turn slot"):
        validate_order([_slot("player", PromptClass.TURN), _slot("identity", PromptClass.STABLE)])
    with pytest.raises(PromptOrderError, match="stable slot 'rules' comes after the scene slot"):
        validate_order([_slot("scene", PromptClass.SCENE), _slot("rules", PromptClass.STABLE)])
    with pytest.raises(PromptOrderError, match="scene slot 'cast' comes after the turn slot"):
        validate_order([_slot("player", PromptClass.TURN), _slot("cast", PromptClass.SCENE)])


def test_slots_in_class_order_pass():
    validate_order([
        _slot("language_rule", PromptClass.STABLE),
        _slot("identity", PromptClass.STABLE),
        _slot("cast", PromptClass.SCENE),
        _slot("scene", PromptClass.SCENE),
        _slot("player", PromptClass.TURN),
        _slot("outcome", PromptClass.TURN),
    ])


def test_compose_rejects_a_stable_slot_among_the_turn_slots():
    lang = load_lang("sv-SE")
    with pytest.raises(PromptOrderError):
        compose(lang, GAME, SCENE, [*TURN, _slot("identity", PromptClass.STABLE)])


def test_stable_and_scene_slots_make_the_system_message_and_turn_slots_the_user_message():
    lang = load_lang("sv-SE")
    history = [{"role": "user", "content": "Kestrel: Förut."}, {"role": "assistant", "content": "Ja."}]
    composition = compose(lang, GAME, SCENE, TURN, history)
    assert [s.name for s in composition.slots] == [
        "language_rule", "invariants", "identity", "rules", "tiers", "cast", "scene", "player",
    ]
    assert composition.messages[1:3] == history
    assert composition.messages[-1] == {"role": "user", "content": "Kestrel: Hallå?"}
    system = composition.messages[0]["content"]
    assert system == composition.prefix
    assert system.startswith("Svara alltid på svenska. Varje ord ska vara svenska, utom namn.\n\n")
    assert system.endswith("## Scenen: Däcket\nDet regnar.\nHögst 40 ord.")
    assert composition.prefix_hash.startswith("sha256:") and len(composition.prefix_hash) == 71


def test_the_stable_slots_in_full():
    text = "\n\n".join(s.text for s in stable_slots(load_lang("sv-SE"), GAME))
    assert text == (
        "Svara alltid på svenska. Varje ord ska vara svenska, utom namn.\n\n"
        "Du avgör aldrig ett utfall. Utfallet står under Utfall och är redan avgjort.\n"
        "Säg aldrig siffror från tärningar, svårighetsgrader eller förmågor.\n"
        "Berätta aldrig om händelser som inte står under Utfall.\n"
        "Ge bara röst åt de gestalter som står under Närvarande.\n\n"
        "## Spelet\nDu är berättaren på en båt.\n\n"
        "## Regler\n- Svara kort.\n\n"
        "## Utfallens ton\n"
        "- Lysande framgång. Beskriv ett enastående resultat, bättre än någon vågat hoppas.\n"
        "- Framgång. Beskriv ett kunnigt och säkert resultat.\n"
        "- Knapp framgång. Beskriv hur det nästan gick fel men lyckades i sista stund.\n"
        "- Misslyckande. Beskriv ett trovärdigt misslyckande: inte pinsamt, uppgiften var för "
        "svår just nu.\n"
        "- Allvarligt misslyckande. Beskriv ett misslyckande med följder som driver berättelsen "
        "framåt."
    )


def test_a_game_that_allows_numbers_drops_only_the_numbers_invariant():
    lang = load_lang("sv-SE")
    quiet = {s.name: s.text for s in stable_slots(lang, GAME)}
    loud = {s.name: s.text for s in stable_slots(lang, GAME.model_copy(update={"numbers_aloud": True}))}
    assert lang.text("prompt.invariants.no_numbers") in quiet["invariants"]
    assert lang.text("prompt.invariants.no_numbers") not in loud["invariants"]
    assert loud["invariants"].count("\n") == quiet["invariants"].count("\n") - 1


def test_the_scene_heading_and_word_cap_are_rendered_without_direction():
    bare = SceneDirection(title="Tomt", max_words=300, present=[CastDirection(name="Berättaren")])
    scene = {s.name: s.text for s in scene_slots(load_lang("sv-SE"), bare)}
    assert scene == {"cast": "## Närvarande\nBerättaren", "scene": "## Scenen: Tomt\nHögst 300 ord."}


def test_a_node_without_system_prompt_still_gets_its_heading_and_word_cap():
    node = NarrativeNode(id="hall", title="The hall", description="", opening_text="It is dark.")
    scene = {s.name: s.text for s in scene_slots(load_lang("en-GB"), node_direction(node))}
    assert scene["scene"] == "## The scene: The hall\nAt most 300 words."


def test_the_cover_line_is_rendered_and_there_is_no_field_for_a_secret():
    member = CastDirection(
        name="Ines Varg", direction="Du är fyrvaktare.", cover="Ines undviker frågan.",
    )
    scene = SCENE.model_copy(update={"present": [SCENE.present[0], member]})
    cast = scene_slots(load_lang("sv-SE"), scene)[0].text
    assert cast == (
        "## Närvarande\nBerättaren\nTorr och nära.\n"
        "Ines Varg\nDu är fyrvaktare.\nInes undviker frågan."
    )
    with pytest.raises(ValidationError):
        CastDirection(name="Ines Varg", never_reveal=["Ines stängde av spärrarna."])


@pytest.mark.parametrize("locale, other", [("sv-SE", "en-GB"), ("en-GB", "sv-SE")])
def test_every_fixed_word_comes_from_the_game_language(locale, other):
    lang, other_lang = load_lang(locale), load_lang(other)
    system = compose(lang, GAME, SCENE, TURN).prefix
    keys = [
        "prompt.language_rule", "prompt.invariants.no_outcomes", "prompt.headings.identity",
        "prompt.headings.rules", "prompt.headings.tiers", "prompt.headings.cast",
        "prompt.headings.scene", "prompt.tiers.solid",
    ]
    for key in keys:
        assert lang.text(key) in system, key
        assert other_lang.text(key) not in system, key
    assert lang.text("prompt.word_cap", words=40) in system
