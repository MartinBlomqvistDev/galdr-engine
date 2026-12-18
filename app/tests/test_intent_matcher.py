"""Stress test the offline intent matcher against the_dark node actions.

Tests adversarial, creative, and edge-case inputs to find where matching
breaks down. The offline matcher is the fallback when the LLM fails --
these tests define its actual coverage boundary.

the_dark actions:
  slip_through  -- DEX DC 14 -- "Slip through while it passes"
  go_still      -- WIS DC 12 -- "Go completely still"
  charge_at_it  -- STR DC 12 -- "Charge at it"
  find_the_panel -- INT DC 13 -- "Find the maintenance panel"
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "calloused_prologue.json"


def load_dark_actions():
    data = json.loads(SCENARIO_PATH.read_text(encoding="utf-8-sig"))
    node = data["nodes"]["the_dark"]
    # Minimal NodeAction-like objects for the offline matcher
    class _Action:
        def __init__(self, d):
            self.id = d["id"]
            self.label = d.get("label", "")
            self.description = d.get("description", "")
            self.examples = d.get("examples", [])
    return [_Action(a) for a in node["actions"]]


from galdr.core.engine import GaldrEngine
from galdr.pkg.lang import load_lang

# CALLOUSED is played with the British English language package.
MATCHER = load_lang("en-GB").pack.matcher

def _match(text: str):
    actions = load_dark_actions()
    return GaldrEngine._match_action_offline(text, actions, MATCHER)


def _id(text: str) -> str | None:
    result = _match(text)
    return result.id if result else None


# --- Exact matches ---

def test_exact_id_slip():
    assert _id("slip_through") == "slip_through"

def test_exact_id_charge():
    assert _id("charge_at_it") == "charge_at_it"

def test_exact_id_panel():
    assert _id("find_the_panel") == "find_the_panel"

def test_exact_id_still():
    assert _id("go_still") == "go_still"

# --- Digit index ---

def test_digit_1():
    assert _id("1") == load_dark_actions()[0].id

def test_digit_4():
    assert _id("4") == load_dark_actions()[3].id

def test_digit_out_of_range():
    assert _id("9") is None

# --- Keyword matches (should hit) ---

def test_slip_keyword():
    assert _id("I slip past it") == "slip_through"

def test_still_keyword():
    """'go still' is hold_position's label ("Hold still, don't move yet").
    go_still's label is "Stop. Listen until the pattern makes sense."; only its
    id holds the word 'still', and an id counts as one word.
    """
    assert _id("go still") == "hold_position"

def test_listen_keyword():
    assert _id("listen") == "go_still"

def test_charge_keyword():
    assert _id("charge") == "charge_at_it"

def test_panel_keyword():
    """'find' shares a prefix with the id find_the_panel; no other action has it."""
    assert _id("find the panel") == "find_the_panel"

def test_label_spoken_verbatim():
    """hold_position's description says "not searching the wall", so the
    description words tie; the label words decide."""
    assert _id("search the wall") == "find_the_panel"
    assert _id("make a sound") == "probe_with_sound"

def test_panel_partial():
    """'panel' alone matches nothing: find_the_panel's label is
    'Search the wall, there must be a shutoff' (no word 'panel'), and the
    action id is one word, not split at underscores. Needs the intent model.
    """
    assert _id("panel") is None

# --- Creative / adversarial: the offline coverage boundary ---

def test_headbutt_offline():
    """Headbutt = charge. Only the intent model can know that."""
    assert _id("headbutt it") is None

def test_freeze_offline():
    """'completely' is in no action text; 'freeze' hits hold_position's
    description ("hesitates, freezes")."""
    assert _id("I freeze completely") == "hold_position"

def test_tackle_offline():
    assert _id("tackle the thing") is None

def test_rush_offline():
    """'rush' is a short content word that no action text starts with."""
    assert _id("I rush it") is None

def test_maintenance_offline():
    """'maintenance' hits find_the_panel's description ("Maintenance workers")."""
    assert _id("look for a maintenance access") == "find_the_panel"

def test_completely_offscript():
    """Scream at it: no match, and any match would be a false positive."""
    assert _id("I scream at the top of my lungs") is None

def test_empty_input():
    assert _id("") is None

def test_whitespace_only():
    assert _id("   ") is None

def test_yes_heuristic():
    """No yes heuristic: a bare yes picks no action."""
    assert _id("yes") is None

def test_no_heuristic():
    """No no heuristic: a bare no picks no action."""
    assert _id("no") is None

def test_ambiguous_multi_word():
    """'find slip': 'find' hits find_the_panel's id and 'slip' hits
    slip_through's label. Equal scores pick nothing."""
    assert _id("find slip") is None

# --- Free speech that must not become an action with a roll ---

@pytest.mark.parametrize("text", ["where am I", "what is this place", "I", "no", "Where am I?"])
def test_free_questions_match_nothing(text):
    assert _id(text) is None

@pytest.mark.parametrize(
    "text",
    ["what was that", "what should I do", "what do you want", "is there anyone there"],
)
def test_function_words_never_count(text):
    """'what' is a prefix of 'whatever' and 'that' is in charge_at_it's text;
    neither may turn a question into a charge with a strength roll."""
    assert _id(text) is None

def test_wait_holds_position_without_a_roll():
    """'wait' hits 'waiting' in hold_position's description, which has no roll."""
    assert _id("wait") == "hold_position"

# --- Punctuation ---

@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("charge?", "charge_at_it"),
        ("Charge!", "charge_at_it"),
        ("charge_at_it.", "charge_at_it"),
        ("2.", "go_still"),
        ("I slip past it?", "slip_through"),
    ],
)
def test_punctuation_does_not_change_the_match(text, expected):
    assert _id(text) == expected

def test_short_words_never_count():
    """'it' is in charge_at_it's label but is too short to count."""
    assert _id("it") is None

def test_no_available_actions_matches_nothing():
    assert GaldrEngine._match_action_offline("charge at it", [], MATCHER) is None
