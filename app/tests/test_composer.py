"""The prompt composer: slot classes, their order, and every fixed word from the language."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import NarrativeNode, Scenario
from galdr.core.turn import InputEvent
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
    scenario_direction,
    scene_slots,
    stable_slots,
    validate_order,
)
from galdr.services.mock_service import MockAIService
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


# ---------------------------------------------------------------------------
# Through the engine: a format 1 scenario with narrator_input outcome
# ---------------------------------------------------------------------------

CALLOUSED = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"


def _outcome_engine() -> tuple[GaldrEngine, MockAIService]:
    scenario = Scenario.load_from_file(CALLOUSED)
    scenario.narrator_input = "outcome"
    scenario.unmatched_input = "generate"
    for node in scenario.nodes.values():
        node.unmatched_input = None
    ai = MockAIService()
    return GaldrEngine(scenario, ai, ai), ai


def test_the_system_message_is_identical_between_turns_in_a_node():
    engine, ai = _outcome_engine()
    state = engine.create_session(rng_seed=3)
    state.current_node_id = "the_dark"
    for line in ("Where am I?", "What was that?", "Hello?"):
        asyncio.run(engine.process_turn(state.session_id, InputEvent.say(line)))
    systems = [request[0]["content"] for request in ai.requests]
    assert len(systems) == 3 and len(set(systems)) == 1
    assert systems[0] == engine.system_prompt(engine.scenario.nodes["the_dark"], state)
    assert [len(request) for request in ai.requests] == [2, 4, 6]
    assert ai.requests[2][1:5] == ai.requests[1][1:3] + ai.requests[2][3:5]


def test_the_stable_part_is_identical_between_nodes():
    engine, _ = _outcome_engine()
    state = engine.create_session(rng_seed=3)
    stable = "\n\n".join(
        s.text for s in stable_slots(engine.lang, scenario_direction(engine.scenario))
    )
    prompts = {
        node.id: engine.system_prompt(node, state) for node in engine.scenario.nodes.values()
    }
    assert all(prompt.startswith(stable + "\n\n## Present\n") for prompt in prompts.values())
    assert len(set(prompts.values())) == len(prompts)


def test_the_engine_rule_never_comes_after_the_scene_direction():
    engine, _ = _outcome_engine()
    node = engine.scenario.nodes["the_dark"]
    prompt = engine.system_prompt(node, engine.create_session(rng_seed=3))
    scene = scene_slots(engine.lang, node_direction(node))[-1].text
    assert prompt.endswith("\n\n" + scene)
    assert scene.startswith(f"## The scene: {node.title}\n{node.system_prompt.strip()}\n")
    assert scene.endswith(f"\nAt most {node.max_response_length} words.")
    for rule in ("Drive the story forward", "End with an implicit or explicit question", "ENGLISH ONLY"):
        assert rule not in prompt
