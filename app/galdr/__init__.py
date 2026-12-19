"""GALDR Engine — voice-first async AI orchestration for interactive storytelling."""

__version__ = "0.1.0"

from galdr.core.engine import GaldrEngine, EngineResponse
from galdr.core.nodes import Scenario, NarrativeNode, NodeAction
from galdr.core.state import GameState, Character
from galdr.rules.checks import CheckResult, resolve_check

__all__ = [
    "GaldrEngine",
    "EngineResponse",
    "Scenario",
    "NarrativeNode",
    "NodeAction",
    "GameState",
    "Character",
    "resolve_check",
    "CheckResult",
]
