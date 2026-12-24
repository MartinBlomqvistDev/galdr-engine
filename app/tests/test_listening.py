"""What the speech recognizer is told to listen for, and how the speech services are set up."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import voice_play
from galdr.pkg.lang import load_lang
from galdr.runtime.profiles import Recognition, load_profile
from galdr.runtime.providers import build_services
from galdr.services.azure_service import AzureSpeechSTTService, AzureSpeechTTSService
from galdr.services.mock_service import MockAIService

from tests.small_game import Table, package
from tests.test_voice_packages import (  # noqa: F401
    SHIP,
    Microphone,
    Speaker,
    _evening,
    saves_dir,
)

speechsdk = pytest.importorskip("azure.cognitiveservices.speech")

SWEDISH = load_lang("sv-SE")
SCENARIO = Path(__file__).resolve().parents[1] / "scenarios" / "calloused_prologue.json"
ALTAR = """\
title: Altaret
present: [narrator, torga]
opening:
  - narrator: "Alla väntar."
actions:
  - id: lova
    label: Avge löftet
    narration: Någon avger löftet.
    match: any
    do: [{line: {cast: torga, text: Det är hört.}}]
"""


def test_the_recognizer_hears_of_the_games_names_and_the_engines_phrases():
    _, microphone = _evening(SHIP, ["Vi går till däcket"])
    phrases, free_line = microphone.expected[0]
    assert {"Hanna", "Märta Lind", "kajen", "kajkanten", "däcket", "båtshaken"} <= set(phrases)
    for key in ("meta.quit", "meta.retract", "meta.again", "meta.spend_inspiration"):
        assert set(SWEDISH.phrases(key)) <= set(phrases), key
    assert {"ja", "nej"} <= set(phrases)
    assert len(phrases) == len({phrase.casefold() for phrase in phrases}) <= 500
    assert not free_line


def test_in_a_fight_the_names_are_those_of_the_fight():
    table = Table(SHIP, seed=7)
    assert "tullaren Ek" not in table.engine.expects(table.state).phrases
    table.say("Vi går till däcket")
    table.say("Vi ställer oss vid relingen mot tullarna")
    fight = table.engine.expects(table.state, "hanna").phrases
    assert {"tullaren Ek", "tullaren Holm", "Hanna", "båtshaken"} <= set(fight)
    assert "kajkanten" not in fight  # nobody walks away from it


def test_a_line_that_the_scene_takes_as_it_is_may_hold_pauses(tmp_path):
    table = Table(package(tmp_path, {"start": ALTAR}, players=("Ada", "Bo")))
    assert table.engine.expects(table.state, "ada").free_line
    assert table.engine.expects(table.state).free_line
    table.say("i nöd och lust", seat="Ada")
    assert "Torga" in table.engine.expects(table.state).phrases


def test_a_scenario_file_is_heard_as_before():
    microphone = Microphone(["", "quit"])
    asyncio.run(voice_play.voice_loop(
        SCENARIO, MockAIService(), microphone, Speaker(), saves=False))
    assert microphone.expected
    assert set(map(str, microphone.expected)) == {str(((), False))}


class _Recognizer:
    """Stands in for Azure's recognizer and keeps how it was asked to listen."""

    made: list[_Recognizer]

    def __init__(self, speech_config: Any, audio_config: Any) -> None:
        self.phrases: list[str] = []
        self.silences = [speech_config.get_property(name) for name in (
            speechsdk.PropertyId.SpeechServiceConnection_InitialSilenceTimeoutMs,
            speechsdk.PropertyId.Speech_SegmentationSilenceTimeoutMs)]
        _Recognizer.made.append(self)

    def recognize_once(self) -> Any:
        import types

        return types.SimpleNamespace(reason=speechsdk.ResultReason.RecognizedSpeech, text="Ja.")


class _Phrases:
    def __init__(self, recognizer: _Recognizer) -> None:
        self.addPhrase = recognizer.phrases.append

    from_recognizer = classmethod(lambda cls, recognizer: cls(recognizer))


@pytest.fixture
def azure(monkeypatch) -> list[_Recognizer]:
    _Recognizer.made = []
    monkeypatch.setattr(speechsdk, "SpeechRecognizer", _Recognizer)
    monkeypatch.setattr(speechsdk, "PhraseListGrammar", _Phrases)
    monkeypatch.setattr(speechsdk.audio, "AudioConfig", lambda **_: None)
    return _Recognizer.made


def test_azure_is_given_the_phrases_and_the_silences(azure):
    stt = AzureSpeechSTTService("key", "swedencentral", silence_ms=700, free_line_silence_ms=2000)
    plain = AzureSpeechSTTService("key", "swedencentral")

    async def run() -> None:
        await stt.listen_from_mic(within_ms=1200, phrases=["Märta", "landgången"])
        await stt.listen_from_mic(free_line=True)
        await plain.listen_from_mic(free_line=True)

    asyncio.run(run())
    assert [one.phrases for one in azure] == [["Märta", "landgången"], [], []]
    assert [one.silences for one in azure] == [["1200", "700"], ["", "2000"], ["", ""]]


def test_the_warm_up_opens_both_connections(monkeypatch):
    opened: list[tuple[Any, bool]] = []

    class Connection:
        def __init__(self, synthesizer: Any) -> None:
            self.synthesizer = synthesizer

        from_speech_synthesizer = classmethod(lambda cls, synthesizer: cls(synthesizer))

        def open(self, continuous: bool) -> None:
            opened.append((self.synthesizer, continuous))

    monkeypatch.setattr(speechsdk, "Connection", Connection)
    tts = AzureSpeechTTSService("key", "swedencentral", reverb=False)
    tts._speaker_synth, tts._bytes_synth = "speaker", "bytes"
    tts.warmup()
    assert opened == [("speaker", True), ("bytes", True)]


def test_the_silences_come_from_the_profile():
    from galdr.config import Settings

    keys = Settings(_env_file=None, azure_speech_key="k", azure_openai_api_key="k",
                    azure_openai_endpoint="https://example.invalid")
    stt = build_services(load_profile("eu"), keys).stt
    assert (stt._silence_ms, stt._free_line_silence_ms) == (None, 2000)
    with pytest.raises(ValueError, match="Enter ends a typed line"):
        Recognition(provider="console", silence_ms=700)


def test_stop_with_a_full_stop_is_the_quit_phrase():
    english = load_lang("en-GB")
    assert "stop" in {phrase.casefold() for phrase in english.phrases("meta.quit")}
    assert english.is_phrase("Stop.", "meta.quit") and SWEDISH.is_phrase("Avsluta!", "meta.quit")
