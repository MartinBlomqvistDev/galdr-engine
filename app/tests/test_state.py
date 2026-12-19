"""Tests for state management."""

from galdr.core.state import (
    Character,
    GameState,
    InventoryItem,
)
from galdr.rules.rulesets import CLASSIC, load_ruleset


def test_ability_modifier():
    ruleset = load_ruleset(CLASSIC)
    stats = {"strength": 16, "dexterity": 8}
    assert ruleset.modifier(stats, "strength") == 3   # (16-10)//2
    assert ruleset.modifier(stats, "dexterity") == -1  # (8-10)//2


def test_ability_modifier_ten():
    ruleset = load_ruleset(CLASSIC)
    assert ruleset.modifier({}, "strength") == 0  # an unset score is the default, 10


def test_character_defaults():
    char = Character()
    assert char.name == "Traveler"
    assert char.hp == 20
    assert len(char.inventory) == 0


def test_game_state_record_dialog():
    state = GameState()
    state.record_dialog("player", "Hello!")
    state.record_dialog("Narrator", "Welcome, traveler.")
    assert len(state.dialog_history) == 2
    assert state.dialog_history[0].speaker == "player"


def test_dialog_lines_are_not_turns():
    state = GameState()
    state.record_dialog("player", "Hello!")
    state.record_dialog("Narrator", "Welcome, traveler.")
    assert state.player_turns == 0
    assert state.turns_in_node == 0


def test_game_state_visit_location():
    state = GameState()
    state.visit_location("crater", "Glass Crater Basin")
    assert "crater" in state.world.locations
    assert state.world.locations["crater"].visited is True
    assert state.world.locations["crater"].visit_count == 1

    state.visit_location("crater", "Glass Crater Basin")
    assert state.world.locations["crater"].visit_count == 2


def test_narrative_flags():
    state = GameState()
    state.narrative_flags.set_flag("met_elder", True)
    assert state.narrative_flags.check("met_elder", True) is True
    assert state.narrative_flags.check("met_elder", False) is False
    assert state.narrative_flags.get_flag("nonexistent", "default") == "default"


def test_get_recent_context():
    state = GameState()
    for i in range(15):
        state.record_dialog("player", f"Message {i}")
    recent = state.get_recent_context(5)
    assert len(recent) == 5
    assert recent[0].text == "Message 10"


def test_state_serialization():
    state = GameState()
    state.character.name = "Sigurd"
    state.character.inventory.append(InventoryItem(name="Blade", description="Old and worn."))
    state.narrative_flags.set_flag("quest_started", True)

    json_str = state.model_dump_json()
    restored = GameState.model_validate_json(json_str)

    assert restored.character.name == "Sigurd"
    assert len(restored.character.inventory) == 1
    assert restored.narrative_flags.check("quest_started", True)
