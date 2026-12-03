"""The voice loop in voice_play.py, run on mock services with playback stubbed out."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

import voice_play
from galdr.core import saves
from galdr.services.mock_service import MockAIService


class ScriptedSTT:
    """Speech recognizer that returns scripted lines, then 'quit'."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = list(lines)

    async def listen_from_mic(self) -> str:
        return self.lines.pop(0) if self.lines else "quit"


@pytest.fixture
def spoken(monkeypatch) -> list[str]:
    """Replace audio playback with a list of everything the loop says."""
    said: list[str] = []

    async def fake_speak(tts: Any, text: str, voice: Any) -> None:
        said.append(text)

    async def fake_narrate_sentences(tts: Any, text: str, voice: Any) -> str:
        said.append(text)
        return ""

    async def fake_narrate_stream(tts: Any, token_stream: Any, voice: Any) -> str:
        said.append("".join([chunk async for chunk in token_stream]))
        return ""

    monkeypatch.setattr(voice_play, "speak", fake_speak)
    monkeypatch.setattr(voice_play, "narrate_sentences", fake_narrate_sentences)
    monkeypatch.setattr(voice_play, "narrate_stream", fake_narrate_stream)
    return said


@pytest.fixture
def saves_dir(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "saves"
    monkeypatch.setattr(saves, "_SAVES_DIR", folder)
    return folder


def _write_scenario(tmp_path: Path, end_opening_text: str = "The end.") -> Path:
    """Two scenes: an action with a stat weight leads to a checkpoint end node."""
    data = {
        "id": "loop_test",
        "title": "Loop test",
        "description": "Start, one action, an end node that is a checkpoint.",
        "start_node": "start",
        "end_nodes": ["end"],
        "nodes": {
            "start": {
                "id": "start",
                "title": "Start",
                "description": "d",
                "opening_text": "You stand at the start.",
                "actions": [
                    {
                        "id": "go",
                        "label": "Go on",
                        "target_node": "end",
                        "stat_weights": {"wisdom": 2.0},
                    }
                ],
            },
            "end": {
                "id": "end",
                "title": "End",
                "description": "d",
                "opening_text": end_opening_text,
                "is_checkpoint": True,
                "on_enter": [{"type": "crystallize_stats"}],
            },
        },
    }
    path = tmp_path / "loop_test.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _play(path: Path, lines: list[str]) -> None:
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(path, ai, ScriptedSTT(lines), ai))


def test_voice_loop_plays_to_the_end_node_on_mocks(tmp_path, spoken, saves_dir):
    _play(_write_scenario(tmp_path), ["go"])
    assert spoken[0] == "You stand at the start."
    assert "The end." in spoken


def _write_broken_save(saves_dir: Path) -> Path:
    saves_dir.mkdir(parents=True, exist_ok=True)
    path = saves_dir / "loop_test.json"
    path.write_text("{ not json", encoding="utf-8")
    return path


def test_broken_save_asks_and_keeps_the_file_on_no(tmp_path, spoken, saves_dir):
    save = _write_broken_save(saves_dir)
    _play(_write_scenario(tmp_path), ["no"])
    assert spoken == [voice_play._BROKEN_SAVE_QUESTION]
    assert save.read_text(encoding="utf-8") == "{ not json"


def test_broken_save_starts_a_new_game_only_on_yes(tmp_path, spoken, saves_dir):
    save = _write_broken_save(saves_dir)
    _play(_write_scenario(tmp_path), ["yes", "quit"])
    assert spoken[0] == voice_play._BROKEN_SAVE_QUESTION
    assert spoken[1] == "You stand at the start."
    assert not save.exists()
