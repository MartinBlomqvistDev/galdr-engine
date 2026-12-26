"""GALDR Engine — voice-first async AI orchestration for interactive storytelling."""

__version__ = "0.1.0"

from galdr.core.engine import GaldrEngine
from galdr.core.nodes import NarrativeNode, NodeAction, Scenario
from galdr.core.state import Character, GameState
from galdr.rules.checks import CheckResult, resolve_check

__all__ = [
    "GaldrEngine",
    "Scenario",
    "NarrativeNode",
    "NodeAction",
    "GameState",
    "Character",
    "resolve_check",
    "CheckResult",
]
