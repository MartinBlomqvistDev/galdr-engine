"""Test the legacy composer's system prompt with flag combinations and edge cases.

Checks, line for line, that:
- Active narrative flags are the lines of the Narrative State section
- False flags are left out, and no section is written without an active flag
- Conflicting flags both appear (the model sees them and must resolve them)
- Pressure directives fire at the right thresholds, on both sides of each
- Lo trust is described at each level
- No unicode arrows appear in the output
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from galdr.core.nodes import Scenario
from galdr.core.state import GameState
from galdr.regi.legacy_calloused import build_system_prompt

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "calloused_prologue.json"

_UNICODE_ARROW = re.compile(r'[→←]')

ITEMS_LINE = (
    "The player ONLY has the items listed above. Never invent, grant, or reference any item "
    "not in this list."
)
PRESSURE_4_6 = (
    "PRESSURE 4-6: Narrator is harsher. Shorter sentences. Less description, more weight."
)
PRESSURE_7_9 = (
    "PRESSURE 7-9: Disorientation. Misdirect occasionally. Sentences fragment. Reality slips "
    "at the edges."
)
PRESSURE_10 = (
    "PRESSURE 10: COLLAPSE. Player cannot continue. Force an incapacitation beat immediately."
)


def make_state(**flags) -> GameState:
    state = GameState()
    for k, v in flags.items():
        state.narrative_flags.set_flag(k, v)
    return state


def get_prompt(node_id: str = "cryo_room", **flags) -> str:
    scenario = Scenario.load_from_file(SCENARIO_PATH)
    node = scenario.get_node(node_id)
    state = make_state(**flags)
    return build_system_prompt(scenario, node, state)


def state_prompt(node_id: str = "cryo_room", pressure: int = 0, lo_trust: int = 3) -> str:
    scenario = Scenario.load_from_file(SCENARIO_PATH)
    state = GameState()
    state.variables["counter.pressure"] = pressure
    state.variables["counter.lo_trust"] = lo_trust
    return build_system_prompt(scenario, scenario.get_node(node_id), state)


def section(prompt: str, heading: str) -> list[str] | None:
    """The lines of a ``## heading`` section up to the blank line that ends it, or None."""
    marker = f"\n\n## {heading}\n"
    if marker not in prompt:
        return None
    return prompt.split(marker, 1)[1].split("\n\n", 1)[0].splitlines()


# --- Flag injection ---

def test_truthy_flag_appears():
    assert section(get_prompt(bruised_by_unit=True), "Narrative State") == [
        "- bruised_by_unit: True"
    ]

def test_false_flag_suppressed():
    """A false flag is no line of the Narrative State section, and alone writes no section.

    The node's own direction names the flag, so the check is on the section.
    """
    assert section(get_prompt(bruised_by_unit=False), "Narrative State") is None
    prompt = get_prompt(bruised_by_unit=False, destroyed_the_unit=True)
    assert section(prompt, "Narrative State") == ["- destroyed_the_unit: True"]

def test_no_flags_no_narrative_state_section():
    prompt = get_prompt()
    assert "## Narrative State" not in prompt

def test_multiple_flags():
    prompt = get_prompt(bruised_by_unit=True, destroyed_the_unit=True)
    assert section(prompt, "Narrative State") == [
        "- bruised_by_unit: True", "- destroyed_the_unit: True",
    ]

def test_conflicting_flags_both_visible():
    """If both destroyed and shut_down are somehow set, the model sees both."""
    prompt = get_prompt(destroyed_the_unit=True, shut_down_the_unit=True)
    assert section(prompt, "Narrative State") == [
        "- destroyed_the_unit: True", "- shut_down_the_unit: True",
    ]

def test_string_flag_value_appears():
    prompt = get_prompt(player_choice="aggressive")
    assert section(prompt, "Narrative State") == ["- player_choice: aggressive"]


# --- Pressure directives ---

@pytest.mark.parametrize(("pressure", "directive"), [
    (0, None),
    (3, None),
    (4, PRESSURE_4_6),
    (6, PRESSURE_4_6),
    (7, PRESSURE_7_9),
    (9, PRESSURE_7_9),
    (10, PRESSURE_10),
])
def test_the_pressure_directive_starts_and_ends_at_its_bounds(pressure, directive):
    lines = section(state_prompt(pressure=pressure), "Player Character")
    assert lines is not None
    assert lines[2] == f"Pressure: {pressure}/10"
    assert lines[5:] == [ITEMS_LINE] + ([directive] if directive else [])
    if directive is None:
        assert "PRESSURE" not in state_prompt(pressure=pressure)


# --- Lo trust descriptions ---

@pytest.mark.parametrize(("lo_trust", "line"), [
    (0, "Lo: Lo has left; do not mention Lo"),
    (1, "Lo: Lo is cold, minimal interaction"),
    (2, "Lo: Lo is wary"),
    (3, "Lo: Lo is neutral"),
    (4, "Lo: Lo is warm, watchful"),
    (5, "Lo: Lo fully trusts the player; rare, understated warmth"),
])
def test_lo_trust_is_described_at_each_level(lo_trust, line):
    lines = section(state_prompt("lo_aftermath", lo_trust=lo_trust), "Player Character")
    assert lines is not None and lines[3] == line


# --- Encoding cleanliness ---

def test_no_unicode_arrows_in_output():
    """Unicode arrows must not appear anywhere; they break the Windows console."""
    prompt = get_prompt(bruised_by_unit=True)
    matches = _UNICODE_ARROW.findall(prompt)
    assert not matches, f"Unicode arrow found in prompt: {matches}"


# --- Layer ordering sanity ---

def test_global_identity_is_first():
    prompt = get_prompt()
    # The language rule leads Layer 1; identity follows before any scenario layer.
    identity = prompt.index("You are the narrator of Calloused")
    assert identity < prompt.index("## Scenario")

def test_rules_section_present():
    prompt = get_prompt()
    assert "## Rules" in prompt

def test_english_rule_present():
    prompt = get_prompt()
    # English-only sits at the very top: the end of the prompt was not enough
    # for dense contexts.
    assert prompt.startswith("LANGUAGE: English only")
    assert "ENGLISH ONLY" in prompt
