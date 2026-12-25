"""The voice loop in voice_play.py, run on mock services with playback stubbed out."""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar, Self

import pytest

import voice_play
from galdr.core import saves
from galdr.pkg.lang import load_lang
from galdr.runtime.journal import read_journal
from galdr.services.console_service import ConsoleSTT, ConsoleTTS
from galdr.services.interfaces import VoiceParams
from galdr.services.mock_service import MockAIService


BROKEN_SAVE_QUESTION = load_lang("en-GB").text("engine_lines.broken_save_question")
CHECKPOINT_LINE = "Biometrics stabilizing. Neural backup synchronized."
APP = Path(voice_play.__file__).resolve().parent


class ScriptedSTT:
    """Speech recognizer that returns scripted lines, then a quit word."""

    def __init__(self, lines: list[str], end: str = "quit") -> None:
        self.lines = list(lines)
        self.end = end

    async def listen_from_mic(self) -> str:
        return self.lines.pop(0) if self.lines else self.end


@pytest.fixture
def spoken(monkeypatch) -> list[str]:
    """Replace audio playback with a list of everything the loop says."""
    said: list[str] = []

    async def fake_speak(tts: Any, text: str, voice: Any) -> None:
        said.append(text)

    async def fake_narrate_sentences(tts: Any, text: str, voice: Any, **kwargs: Any) -> str:
        said.append(text)
        return ""

    async def fake_narrate_stream(tts: Any, token_stream: Any, voice: Any, **kwargs: Any) -> str:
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
        "checkpoint_line": CHECKPOINT_LINE,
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


def _play(path: Path, lines: list[str], end: str = "quit") -> None:
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(path, ai, ScriptedSTT(lines, end), ai))


def test_voice_loop_plays_to_the_end_node_on_mocks(tmp_path, spoken, saves_dir):
    _play(_write_scenario(tmp_path), ["go"])
    assert spoken[0] == "You stand at the start."
    assert "The end." in spoken


def test_the_listen_line_is_said_once_after_unmatched_input(tmp_path, spoken, saves_dir):
    path = _write_scenario(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["nodes"]["start"]["unmatched_input"] = "listen"
    path.write_text(json.dumps(data), encoding="utf-8")
    _play(path, ["Hmm.", "quit"])
    assert spoken == ["You stand at the start.", "What do you do?", "What do you do?"]


def test_voice_loop_writes_a_journal_when_asked(tmp_path, spoken, saves_dir):
    journal = tmp_path / "evening.jsonl"
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(
        _write_scenario(tmp_path), ai, ScriptedSTT(["go"]), ai, journal_path=journal
    ))
    records = read_journal(journal)
    assert [(r.kind, r.text, r.matched, r.to_node) for r in records] == [
        ("signal", "", "", "start"),
        ("say", "go", "go", "end"),
    ]


def _evening(tmp_path: Path, name: str, lines: list[str], scenario: Path | None = None) -> Path:
    """A journal of one evening on mocks, played with the given lines."""
    journal = tmp_path / name
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(
        scenario or _write_scenario(tmp_path), ai, ScriptedSTT(lines), ai, journal_path=journal
    ))
    return journal


def test_journal_lines_are_the_seed_and_the_said_lines_in_order(tmp_path, spoken, saves_dir):
    journal = _evening(tmp_path, "evening.jsonl", ["Hmm.", "go"])
    seed = read_journal(journal)[0].seed
    assert voice_play.journal_lines(journal) == (seed, ["Hmm.", "go"])


def test_journal_lines_refuse_a_journal_of_two_sessions(tmp_path, spoken, saves_dir):
    scenario = _write_scenario(tmp_path)
    journal = _evening(tmp_path, "evening.jsonl", ["go"], scenario)
    _evening(tmp_path, "evening.jsonl", ["go"], scenario)
    with pytest.raises(ValueError, match="2 sessions"):
        voice_play.journal_lines(journal)


def test_journal_stt_hears_each_line_once_and_then_ends():
    stt = voice_play.JournalSTT(["one", "two"])

    async def hear_all() -> list[str]:
        return [await stt.listen_from_mic(), await stt.listen_from_mic()]

    assert asyncio.run(hear_all()) == ["one", "two"]
    with pytest.raises(EOFError):
        asyncio.run(stt.listen_from_mic())


def test_an_evening_heard_from_a_journal_keeps_the_seed_and_leaves_the_save(
    tmp_path, spoken, saves_dir
):
    saves_dir.mkdir(parents=True)
    save = saves_dir / "loop_test.json"
    save.write_text("the player's own save", encoding="utf-8")
    again = tmp_path / "again.jsonl"
    ai = MockAIService()
    asyncio.run(voice_play.voice_loop(
        _write_scenario(tmp_path), ai, voice_play.JournalSTT(["go"]), ai,
        journal_path=again, rng_seed=1234, saves=False,
    ))
    assert save.read_text(encoding="utf-8") == "the player's own save"
    assert BROKEN_SAVE_QUESTION not in spoken
    assert CHECKPOINT_LINE in spoken
    assert [(r.seed, r.text, r.to_node) for r in read_journal(again)] == [
        (1234, "", "start"),
        (1234, "go", "end"),
    ]


def test_lines_from_a_journal_reach_the_run_with_its_seed(tmp_path, monkeypatch, spoken, saves_dir):
    journal = _evening(tmp_path, "evening.jsonl", ["go"])
    seed = read_journal(journal)[0].seed
    started: list[Any] = []

    async def fake_run(path: Path, journal_path: Path | None, profile: Any, name: str,
                       heard: Any = None, group: str = "", buttons: bool = False,
                       away: Any = ()) -> None:
        started.append(heard)

    monkeypatch.setattr(voice_play, "_run", fake_run)
    voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "mock_voice",
                     "--lines-from", str(journal)])
    assert started == [(seed, ["go"])]


def test_lines_from_refuses_the_journal_it_would_write(tmp_path, capsys, spoken, saves_dir):
    journal = _evening(tmp_path, "evening.jsonl", ["go"])
    with pytest.raises(SystemExit):
        voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "mock_voice",
                         "--lines-from", str(journal), "--journal", str(journal)])
    assert "--journal must not be the journal the lines come from" in capsys.readouterr().err


def test_lines_from_a_missing_journal_is_an_error(tmp_path, capsys):
    with pytest.raises(SystemExit):
        voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "mock_voice",
                         "--lines-from", str(tmp_path / "none.jsonl")])
    assert "journal file not found" in capsys.readouterr().err


def _write_broken_save(saves_dir: Path) -> Path:
    saves_dir.mkdir(parents=True, exist_ok=True)
    path = saves_dir / "loop_test.json"
    path.write_text("{ not json", encoding="utf-8")
    return path


def test_broken_save_asks_and_keeps_the_file_on_no(tmp_path, spoken, saves_dir):
    save = _write_broken_save(saves_dir)
    _play(_write_scenario(tmp_path), ["no"])
    assert spoken == [BROKEN_SAVE_QUESTION]
    assert save.read_text(encoding="utf-8") == "{ not json"


def test_broken_save_starts_a_new_game_only_on_yes(tmp_path, spoken, saves_dir):
    save = _write_broken_save(saves_dir)
    _play(_write_scenario(tmp_path), ["yes", "quit"])
    assert spoken[0] == BROKEN_SAVE_QUESTION
    assert spoken[1] == "You stand at the start."
    assert not save.exists()


def test_end_node_checkpoint_saves_the_crystallized_stats(tmp_path, spoken, saves_dir):
    _play(_write_scenario(tmp_path), ["go"])
    save = json.loads((saves_dir / "loop_test.json").read_text(encoding="utf-8"))
    assert save["current_node_id"] == "end"
    assert save["party"]["pc"]["stats"]["wisdom"] == 15
    assert save["party"]["pc"]["stat_accumulator"] == {}
    assert spoken[-1] == CHECKPOINT_LINE


def test_checkpoint_without_opening_text_is_saved_on_entry(tmp_path, spoken, saves_dir):
    path = _write_scenario(tmp_path, end_opening_text="")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["end_nodes"] = []
    data["nodes"]["end"]["actions"] = [{"id": "wait", "label": "Wait", "target_node": ""}]
    path.write_text(json.dumps(data), encoding="utf-8")
    _play(path, ["go", "quit"])
    save = json.loads((saves_dir / "loop_test.json").read_text(encoding="utf-8"))
    assert save["current_node_id"] == "end"
    assert save["party"]["pc"]["stats"]["wisdom"] == 15
    assert "Mock AI response" in spoken
    assert spoken.count(CHECKPOINT_LINE) == 1


def test_a_checkpoint_without_a_checkpoint_line_saves_in_silence(tmp_path, spoken, saves_dir):
    path = _write_scenario(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["checkpoint_line"]
    path.write_text(json.dumps(data), encoding="utf-8")
    _play(path, ["go"])
    assert (saves_dir / "loop_test.json").exists()
    assert spoken == ["You stand at the start.", "What do you do?", "The end."]


def test_the_voice_loop_speaks_the_scenario_language(tmp_path, spoken, saves_dir):
    path = _write_scenario(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["language"] = "sv-SE"
    path.write_text(json.dumps(data), encoding="utf-8")
    _write_broken_save(saves_dir)
    _play(path, ["nej"])
    assert spoken == [load_lang("sv-SE").text("engine_lines.broken_save_question")]
    (saves_dir / "loop_test.json").unlink()
    spoken.clear()
    _play(path, ["vad är det här", "Avsluta."], end="avsluta")
    assert spoken[:2] == ["You stand at the start.", "Jag lyssnar."]


def test_a_negated_swedish_answer_keeps_a_broken_save(tmp_path, spoken, saves_dir):
    path = _write_scenario(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["language"] = "sv-SE"
    path.write_text(json.dumps(data), encoding="utf-8")
    save = _write_broken_save(saves_dir)
    _play(path, ["absolut inte"])
    assert spoken == [load_lang("sv-SE").text("engine_lines.broken_save_question")]
    assert save.read_text(encoding="utf-8") == "{ not json"


def test_calloused_keeps_its_own_resume_and_checkpoint_lines():
    from galdr.core.engine import GaldrEngine
    from galdr.core.nodes import Scenario

    path = Path(voice_play.__file__).parent / "scenarios" / "calloused_prologue.json"
    scenario = Scenario.load_from_file(path)
    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, ai)
    assert engine.lang.text("engine_lines.resume", name="Traveler") == (
        "Welcome back, Traveler. Biometrics confirmed."
    )
    assert engine.listen_line == "What do you do?"
    assert scenario.checkpoint_line == CHECKPOINT_LINE


def test_a_swedish_yes_resumes_and_a_swedish_quit_ends(tmp_path, spoken, saves_dir):
    path = _write_scenario(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["language"] = "sv-SE"
    path.write_text(json.dumps(data), encoding="utf-8")
    _play(path, ["go"], end="avsluta")
    assert (saves_dir / "loop_test.json").exists()
    spoken.clear()
    _play(path, ["Ja!"], end="Avsluta spelet.")
    sv = load_lang("sv-SE")
    assert spoken[0] == sv.text("engine_lines.resume_question")
    assert spoken[1] == sv.text("engine_lines.resume", name="Traveler")
    assert (saves_dir / "loop_test.json").exists()


def test_a_quit_word_with_punctuation_ends_the_session(tmp_path, spoken, saves_dir):
    _play(_write_scenario(tmp_path), ["Stop."], end="go")
    assert spoken == ["You stand at the start.", "What do you do?"]
    assert not (saves_dir / "loop_test.json").exists()


def test_scenario_argument_is_required(capsys):
    with pytest.raises(SystemExit):
        voice_play.main([])
    assert "--scenario" in capsys.readouterr().err


def test_scenario_argument_resolves_against_the_working_directory(tmp_path, monkeypatch):
    scenario = _write_scenario(tmp_path)
    monkeypatch.chdir(tmp_path)
    started: list[Path] = []

    async def fake_run(path: Path, journal_path: Path | None, profile: Any, name: str,
                       heard: Any = None, group: str = "", buttons: bool = False,
                       away: Any = ()) -> None:
        started.append(path)

    monkeypatch.setattr(voice_play, "_run", fake_run)
    voice_play.main(["--scenario", scenario.name])
    assert started == [scenario.resolve()]


def test_the_voice_loop_takes_the_claude_profile_and_its_fallback(tmp_path, monkeypatch):
    started: list[str] = []

    async def fake_run(path: Path, journal_path: Path | None, profile: Any, name: str,
                       heard: Any = None, group: str = "", buttons: bool = False,
                       away: Any = ()) -> None:
        started.append(name)

    monkeypatch.setattr(voice_play, "_run", fake_run)
    voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "claude"])
    assert started == ["claude"]


def test_missing_scenario_file_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        voice_play.main(["--scenario", "nothing.json"])
    assert "game not found" in capsys.readouterr().err


def test_the_voice_loop_refuses_a_profile_without_speech_recognition(tmp_path, capsys):
    scenario = _write_scenario(tmp_path)
    with pytest.raises(SystemExit):
        voice_play.main(["--scenario", str(scenario), "--profile", "mock"])
    assert "the runtime profile 'mock' has no speech recognition" in capsys.readouterr().err


def test_the_voice_loop_refuses_a_profile_without_speech_synthesis(tmp_path, capsys):
    from galdr.runtime.profiles import PROFILE_ROOT

    silent = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8").replace(
        "  synthesis:\n    provider: azure_speech\n    region: swedencentral\n",
        "  synthesis: null\n",
    )
    profile = tmp_path / "silent.yaml"
    profile.write_text(silent, encoding="utf-8")
    with pytest.raises(SystemExit):
        voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", str(profile)])
    assert "has no speech synthesis" in capsys.readouterr().err


def test_the_voice_loop_builds_its_services_from_the_profile(tmp_path, monkeypatch):
    from galdr.services.azure_service import (
        AzureOpenAIService,
        AzureSpeechSTTService,
        AzureSpeechTTSService,
    )

    for name, value in [("AZURE_OPENAI_API_KEY", "k"), ("AZURE_SPEECH_KEY", "s"),
                        ("AZURE_OPENAI_ENDPOINT", "https://example.invalid")]:
        monkeypatch.setenv(name, value)
    from galdr import config

    monkeypatch.setattr(config, "load_settings", lambda: config.Settings(_env_file=None))
    monkeypatch.setattr(AzureSpeechTTSService, "warmup", lambda self: None)
    played: dict[str, Any] = {}

    async def fake_loop(path, llm, stt, tts, intent_llm=None, journal_path=None,
                        engine_options=None, chunk_min_chars=None, metering=None,
                        rng_seed=None, saves=True, group=None, buttons=None, written=None,
                        sounds=None, away=()):
        played.update(llm=llm, stt=stt, tts=tts, intent=intent_llm, options=engine_options,
                      chunk=chunk_min_chars, metering=metering)

    monkeypatch.setattr(voice_play, "voice_loop", fake_loop)
    voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "eu"])
    llm, intent = played["llm"], played["intent"]
    assert isinstance(llm, AzureOpenAIService) and isinstance(intent, AzureOpenAIService)
    assert llm._client.default_query == {"api-version": "2025-01-01-preview"}
    assert (intent.temperature, intent.max_tokens) == (0, 40)
    assert isinstance(played["stt"], AzureSpeechSTTService)
    assert isinstance(played["tts"], AzureSpeechTTSService)
    assert played["options"] == {
        "wait_after_seconds": 4.0, "token_floor": 80, "tokenizer_percent": 100,
        "intent_min_confidence": None, "intent_fight_confidence": None, "written_fights": False,
        "ambient_timeout_seconds": 3.0, "ambient_cache_seconds": 600,
    }
    assert played["chunk"] == 200
    assert played["metering"].profile_name == "eu"


def test_an_unknown_key_in_app_env_stops_the_voice_loop_without_a_traceback(
    tmp_path, monkeypatch, capsys
):
    from galdr import config

    env = tmp_path / ".env"
    env.write_text("AZURE_OPENAI_KEY=x\n", encoding="utf-8")
    load = config.load_settings
    monkeypatch.setattr(config, "load_settings", lambda: load(env))
    with pytest.raises(SystemExit) as stopped:
        voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "azure"])
    assert stopped.value.code == 2
    assert "unknown key AZURE_OPENAI_KEY" in capsys.readouterr().err


def test_console_speech_prints_each_line_with_its_voice_and_reads_typed_lines():
    out = io.StringIO()
    tts = ConsoleTTS(out)
    assert asyncio.run(tts.synthesize("Hold still.", VoiceParams(character_name="Lo"))) == b""
    asyncio.run(tts.speak("What do you do?", VoiceParams(character_name="Narrator")))
    assert out.getvalue() == "Lo: Hold still.\nNarrator: What do you do?\n"
    typed = iter(["  survey the crater \n"])

    def read() -> str:
        line = next(typed, "")
        if not line:
            raise EOFError("standard input ended")
        return line

    stt = ConsoleSTT(read, out=io.StringIO())
    assert asyncio.run(stt.listen_from_mic()) == "survey the crater"
    with pytest.raises(EOFError):
        asyncio.run(stt.listen_from_mic())


def test_the_voice_loop_plays_on_the_console_without_keys_network_or_sound(tmp_path):
    scenario = _write_scenario(tmp_path)
    script = f"""
import socket, sys
from pathlib import Path

LOCAL = ("127.0.0.1", "::1", "localhost")
connect, getaddrinfo = socket.socket.connect, socket.getaddrinfo

def guarded_connect(self, address):
    # The event loop's own self-pipe connects on loopback; nothing else may connect.
    if isinstance(address, tuple) and address[0] not in LOCAL:
        raise AssertionError(f"a network connection was opened to {{address}}")
    return connect(self, address)

def guarded_getaddrinfo(host, *args, **kwargs):
    if host not in LOCAL:
        raise AssertionError(f"a host was looked up: {{host}}")
    return getaddrinfo(host, *args, **kwargs)

socket.socket.connect = guarded_connect
socket.getaddrinfo = guarded_getaddrinfo
sys.modules["sounddevice"] = None  # any playback would now fail to import it

from galdr.core import saves
saves._SAVES_DIR = Path({str(tmp_path / "saves")!r})
import voice_play

voice_play.main(["--scenario", {str(scenario)!r}, "--profile", "mock_voice"])
loaded = [name for name in sys.modules
          if name.split(".")[0] in ("azure", "openai", "anthropic", "elevenlabs")
          or name in ("galdr.services.azure_service", "galdr.services.openai_service",
                      "galdr.services.anthropic_service", "galdr.services.elevenlabs_service")]
print("LOADED", loaded)
"""
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=APP, input="go\n", capture_output=True, check=False,
        text=True, encoding="utf-8", timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert "Narrator: You stand at the start." in done.stdout
    assert "Narrator: The end." in done.stdout
    assert f"Narrator: {CHECKPOINT_LINE}" in done.stdout
    assert "LOADED []" in done.stdout
    assert (tmp_path / "saves" / "loop_test.json").exists()


def test_the_voice_loop_stops_when_typed_input_ends(tmp_path, saves_dir, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    voice_play.main(["--scenario", str(_write_scenario(tmp_path)), "--profile", "mock_voice"])
    out = capsys.readouterr().out
    assert "Narrator: You stand at the start." in out
    assert out.rstrip().endswith("[input ended]")
    assert not (saves_dir / "loop_test.json").exists()


def test_the_budget_switch_gives_the_engine_every_turn_option_of_the_fallback(
    tmp_path, saves_dir, monkeypatch, capsys
):
    from galdr.runtime.metering import Metering
    from galdr.runtime.profiles import PROFILE_ROOT, load_profile

    text = (PROFILE_ROOT / "mock_voice.yaml").read_text(encoding="utf-8")
    for old, new in [("token_floor: 80", "token_floor: 90"),
                     ("tokenizer_percent: 100", "tokenizer_percent: 170"),
                     ("wait_line_after_seconds: 4.0", "wait_line_after_seconds: 2.5")]:
        assert old in text
        text = text.replace(old, new)
    path = tmp_path / "fallback.yaml"
    path.write_text(text, encoding="utf-8")
    fallback = load_profile(path)
    engines: list[Any] = []

    class Recorded(voice_play.GaldrEngine):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            engines.append(self)

    monkeypatch.setattr(voice_play, "GaldrEngine", Recorded)
    metering = Metering("mock_voice", load_profile("mock_voice"))

    class SwitchingSTT:
        async def listen_from_mic(self) -> str:
            metering.on_switch("fallback", fallback)
            return "quit"

    ai = MockAIService()
    options = {"token_floor": 80, "tokenizer_percent": 180, "intent_min_confidence": 0.85,
               "wait_after_seconds": 4.0}
    asyncio.run(voice_play.voice_loop(
        _write_scenario(tmp_path), ai, SwitchingSTT(), ConsoleTTS(io.StringIO()),
        engine_options=options, metering=metering,
    ))
    engine = engines[0]
    assert (engine.token_floor, engine.tokenizer_percent) == (90, 170)
    assert (engine.wait_after_seconds, engine.intent_min_confidence) == (2.5, None)
    assert engine.llm is not ai
    assert "[budget: switched to the profile fallback]" in capsys.readouterr().out


class _Speaker:
    """A stand-in for ``sounddevice.OutputStream`` that keeps what was written."""

    opened: ClassVar[list[int]] = []
    written: ClassVar[list[Any]] = []

    def __init__(self, samplerate: int, channels: int, dtype: str) -> None:
        assert (channels, dtype) == (1, "int16")
        _Speaker.opened.append(samplerate)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def write(self, samples: Any) -> None:
        _Speaker.written.append(samples)


@pytest.fixture
def speaker(monkeypatch):
    import types

    _Speaker.opened, _Speaker.written = [], []
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=_Speaker))
    return _Speaker


@pytest.mark.parametrize(("rate", "expected"), [(24000, 24000), (22050, 22050), (None, 16000)])
def test_playback_runs_at_the_synthesizers_sample_rate(speaker, rate, expected):
    import types

    tts = types.SimpleNamespace(reverb=True)
    if rate is not None:
        tts.sample_rate = rate
    voice = VoiceParams(character_name="Narrator", reverb=0.2)
    voice_play._player(tts, voice)([b"\x00\x01" * 2400])
    assert speaker.opened == [expected]


def test_pieces_play_as_the_whole_chunk_would_with_its_reverb(speaker):
    import types

    pytest.importorskip("scipy.signal")
    import numpy as np
    from galdr.utils.audio import apply_reverb

    pcm = (np.random.default_rng(3).standard_normal(24000) * 5000).astype(np.int16)
    raw = pcm.tobytes()
    # Uneven pieces, one of them cut inside a sample.
    pieces = [raw[:1001], raw[1001:9000], raw[9000:30001], raw[30001:]]
    voice = VoiceParams(character_name="Narrator", reverb=0.45)
    voice_play._player(types.SimpleNamespace(reverb=True, sample_rate=24000), voice)(pieces)
    played = np.concatenate(speaker.written)
    whole = apply_reverb(pcm, 0.45, 24000)
    assert len(played) == len(pcm)
    assert int(np.abs(played.astype(int) - whole.astype(int)).max()) <= 1


def test_a_profile_without_reverb_plays_the_pieces_as_they_are(speaker):
    import types

    import numpy as np

    pcm = np.arange(-500, 500, dtype=np.int16)
    voice = VoiceParams(character_name="Narrator", reverb=0.45)
    play = voice_play._player(types.SimpleNamespace(reverb=False), voice)
    play([pcm[:300].tobytes(), pcm[300:].tobytes()])
    assert np.array_equal(np.concatenate(speaker.written), pcm)
