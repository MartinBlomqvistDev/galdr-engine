"""The prompt composer: slot classes, their order, and every fixed word from the language."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import NarrativeNode, NodeAction, Scenario
from galdr.core.state import GameState
from galdr.core.turn import InputEvent, TurnResolution
from galdr.pkg.compiler import compile_package
from galdr.pkg.lang import load_lang
from galdr.regi.composer import (
    CastDirection,
    GameDirection,
    LegacyPackageError,
    PromptClass,
    PromptOrderError,
    PromptSlot,
    SceneDirection,
    compose,
    compose_package,
    node_direction,
    outcome_turn_slots,
    package_lang,
    scenario_direction,
    scene_slots,
    stable_slots,
    validate_order,
)
from galdr.rules.checks import Roller, resolve_check
from galdr.rules.rng import StreamRng
from galdr.rules.rulesets import CLASSIC, load_ruleset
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
    assert scene == {"cast": "## Närvarande\n- Berättaren", "scene": "## Scenen: Tomt\nHögst 300 ord."}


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
        "## Närvarande\n- Berättaren\nTorr och nära.\n"
        "- Ines Varg\nDu är fyrvaktare.\nInes undviker frågan."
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
        "prompt.headings.scene",
    ]
    for key in keys:
        assert lang.text(key) in system, key
        assert other_lang.text(key) not in system, key
    assert lang.ruleset_word("prompt.tiers.solid") in system
    assert other_lang.ruleset_word("prompt.tiers.solid") not in system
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


def test_the_outcome_system_prompt_has_no_action_list():
    engine, _ = _outcome_engine()
    state = engine.create_session(rng_seed=3)
    with_actions = [node for node in engine.scenario.nodes.values() if node.actions]
    assert with_actions
    for node in with_actions:
        prompt = engine.system_prompt(node, state)
        for action in node.actions:
            assert f"- {action.label}: {action.description}" not in prompt, (node.id, action.id)
            if action.description.strip():
                assert action.description.strip() not in prompt, (node.id, action.id)


# ---------------------------------------------------------------------------
# Game packages: fixture_ship in Swedish, lighthouse_en in English
# ---------------------------------------------------------------------------

REPO = Path(__file__).resolve().parents[2]
FIXTURE_SHIP = REPO / "packages" / "games" / "fixture_ship"
LIGHTHOUSE = Path(__file__).parent / "fixtures" / "packages" / "lighthouse_en"


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+", text.lower()))


def _rolled_turn(package, scene_ref: str, action_id: str, seed: int):
    """Turn slots for an action of the scene that rolled, and the roll."""
    action = next(a for a in package.scenes[scene_ref].actions if a.id == action_id)
    state = GameState(rng_seed=seed)
    ruleset = load_ruleset(CLASSIC)
    score = ruleset.score(state.pc().stats, action.check.ability)
    dice = resolve_check(ruleset, "skill_check", action.check.ability, [Roller(score=score)],
                         StreamRng(state), dc=action.check.dc)
    resolution = TurnResolution(
        action=NodeAction(id=action.id, label=action.label, description=action.narration),
        method="choose", dice=dice, from_node=scene_ref, node_id=scene_ref,
    )
    lang = package_lang(package)
    return outcome_turn_slots(lang, "reply", "Kestrel", action.examples[0], resolution, ""), dice


def test_fixture_ship_prompt_has_no_english_no_calloused_no_lo_and_no_dice_numbers():
    package = compile_package(FIXTURE_SHIP)
    english = set(load_lang("en-GB").pack.guards.language_check.marker_words)
    word_cap = re.compile(r"^Högst \d+ ord\.$", re.MULTILINE)
    for seed in range(1, 30):
        turn, dice = _rolled_turn(package, "kvall1/kajen", "oppna_luckan", seed)
        messages = compose_package(package, "kvall1/kajen", turn).messages
        text = "\n".join(m["content"] for m in messages)
        assert not _words(text) & english
        assert "calloused" not in text.lower() and "lo" not in _words(text)
        assert not any(ch.isdigit() for ch in word_cap.sub("", text)), seed
        assert "Resultat (styrka):" in messages[-1]["content"]
    assert dice.dc == 12


def test_never_reveal_reaches_no_prompt():
    for folder in (FIXTURE_SHIP, LIGHTHOUSE):
        package = compile_package(folder)
        members = package.cast.members
        secrets = [text for m in members.values() for text in m.never_reveal]
        assert secrets, folder.name
        for scene_ref, scene in package.scenes.items():
            turn = [PromptSlot(name="player", prompt_class=PromptClass.TURN, text="Kestrel: Varför?")]
            composition = compose_package(package, scene_ref, turn)
            text = "\n".join(m["content"] for m in composition.messages)
            for secret in secrets:
                assert secret not in text, (folder.name, scene_ref)
                assert secret[:30] not in text, (folder.name, scene_ref)
            for member_id in scene.present:
                if members[member_id].cover:
                    assert members[member_id].cover in composition.prefix


def test_the_stable_prefix_is_identical_between_turns_in_a_scene():
    package = compile_package(FIXTURE_SHIP)
    first, _ = _rolled_turn(package, "kvall1/kajen", "oppna_luckan", 1)
    second, _ = _rolled_turn(package, "kvall1/kajen", "oppna_luckan", 2)
    history = [{"role": "user", "content": "Kestrel: Hallå?"}, {"role": "assistant", "content": "Ja."}]
    one = compose_package(package, "kvall1/kajen", first)
    two = compose_package(package, "kvall1/kajen", second, history)
    assert one.messages[0] == two.messages[0]
    assert one.prefix_hash == two.prefix_hash
    other = compose_package(package, "kvall1/lastrummet", first)
    stable = "\n\n".join(s.text for s in one.slots if s.prompt_class == PromptClass.STABLE)
    assert one.prefix.startswith(stable + "\n\n") and other.prefix.startswith(stable + "\n\n")
    assert one.prefix != other.prefix


def test_two_packages_in_different_languages_get_their_own_prompt_from_the_same_code():
    turn = [PromptSlot(name="player", prompt_class=PromptClass.TURN, text="Kestrel: ?")]
    ship = compile_package(FIXTURE_SHIP)
    lighthouse = compile_package(LIGHTHOUSE)
    swedish = compose_package(ship, "kvall1/kajen", turn).prefix
    english = compose_package(lighthouse, "night1/gallery", turn).prefix
    sv, en = load_lang("sv-SE"), load_lang("en-GB")
    assert swedish.startswith(sv.text("prompt.language_rule") + "\n\n")
    assert english.startswith(en.text("prompt.language_rule") + "\n\n")
    assert "## Scenen: Kajen i dimman\n" in swedish and "Högst 40 ord." in swedish
    assert "## The scene: The lamp gallery\n" in english and "At most 60 words." in english
    assert not _words(swedish) & set(en.pack.guards.language_check.marker_words)
    assert not _words(english) & set(sv.pack.guards.language_check.marker_words)
    assert "- Svara kort, högst två meningar åt gången." in swedish
    assert "- Answer briefly, two sentences at most." in english


def test_a_package_that_chooses_the_legacy_composer_is_not_composed_here():
    package = compile_package(FIXTURE_SHIP)
    legacy = package.model_copy(
        update={"game": package.game.model_copy(update={"narrator_input": "legacy"})}
    )
    with pytest.raises(LegacyPackageError, match="narrator_input: legacy"):
        compose_package(legacy, "kvall1/kajen", [])


def test_fixture_ship_composes_all_three_classes_with_state_party_names_and_tags():
    from galdr.core.turn import InputKind
    from galdr.pkg.game import load_game

    game = load_game(FIXTURE_SHIP)
    ai = MockAIService()
    engine = GaldrEngine(game.scenario, ai, ai, package=game.package)
    state = engine.create_session(rng_seed=3)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.start()))
    event = InputEvent(kind=InputKind.CHOOSE, action_id="oppna_luckan", text="Styrman, hjälp mig")
    asyncio.run(engine.process_turn(state.session_id, event))
    asyncio.run(engine.process_turn(state.session_id, InputEvent.let_go()))
    system, *history, user = ai.last_messages
    assert "Taggarna i scenen: [narrator], [styrman]." in system["content"]
    assert "## Rollpersonerna\nHanna: oskadd" in user["content"]
    assert "Repliken riktades till " in user["content"]
    named = [m["content"] for m in history if m["role"] == "assistant"]
    assert named and all(": " in text for text in named)
    composition = compose_package(game.package.compiled, "kvall1/kajen",
                                  _rolled_turn(game.package.compiled, "kvall1/kajen",
                                               "oppna_luckan", 3)[0])
    assert {s.prompt_class for s in composition.slots} == set(PromptClass)


def test_the_outcome_slot_holds_no_totals_and_no_difficulty():
    package = compile_package(FIXTURE_SHIP)
    for seed in range(1, 20):
        turn, _ = _rolled_turn(package, "kvall1/kajen", "oppna_luckan", seed)
        outcome = next(s.text for s in turn if s.name == "outcome")
        assert not re.search(r"\d", outcome), outcome
