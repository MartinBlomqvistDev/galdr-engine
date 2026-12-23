"""A line's voice from voices.yaml to the speech provider's request."""

import asyncio
from pathlib import Path

import pytest

from galdr.cli import main
from galdr.core.nodes import Scenario
from galdr.core.nodes import VoiceParams as ScenarioVoice
from galdr.core.turn import InputEvent, SegmentKind
from galdr.runtime.profiles import load_profile
from galdr.runtime.providers import build_services
from galdr.services.azure_service import AzureSpeechTTSService
from galdr.services.interfaces import VoiceParams
from tests.small_game import Table, package

ROOT = Path(__file__).resolve().parents[2]
GAMES = ROOT / "packages" / "games"

VOICES = """\
schema: galdr/voices@2
voices:
  narrator: {tempo: 0.95, bind: {azure: {voice: sv-SE-MattiasNeural}}}
  olle: {}
"""


def test_each_segment_carries_the_voice_it_is_spoken_in():
    table = Table(GAMES / "fixture_ship")
    voices = {segment.speaker: segment.voice for segment in table.opening.segments}
    table.say("Vi går till däcket", seat="Hanna")
    begun = table.say("Vi ställer oss vid relingen mot tullarna", seat="Hanna")
    voices |= {segment.speaker: segment.voice for segment in begun.segments}
    announcer = next(s for s in begun.segments if s.kind == SegmentKind.ANNOUNCER)
    assert announcer.voice.tempo == 1.1 and announcer.voice.bind == {"mock": "announcer"}
    assert len({voice.bind["mock"] for voice in voices.values()}) > 1
    assert all(name == voice.character_name for name, voice in voices.items())
    assert "voice" not in begun.segments[0].model_dump()


def test_a_scenario_file_is_spoken_in_its_nodes_own_voice():
    path = ROOT / "app" / "scenarios" / "calloused_prologue.json"
    scenario = Scenario.load_from_file(path)
    table = Table(path)
    for segment in table.opening.segments:
        assert segment.voice == scenario.get_node(segment.node_id).voice
        assert segment.voice.bind == {}
    assert ScenarioVoice is VoiceParams


def _azure(language: str = "sv-SE") -> AzureSpeechTTSService:
    return AzureSpeechTTSService("key", "swedencentral", reverb=False, language=language)


def test_azure_is_asked_for_the_bound_voice_in_the_games_language():
    ssml = _azure()._ssml("Vem där? <Svara> & kom.", VoiceParams(
        character_name="Märta", pitch_shift=-0.2, tempo=1.05,
        bind={"azure": "sv-SE-SofieNeural", "elevenlabs": "abc"}))
    assert 'xml:lang="sv-SE"' in ssml and '<voice name="sv-SE-SofieNeural">' in ssml
    assert '<prosody rate="1.05" pitch="-10%">Vem där? &lt;Svara&gt; &amp; kom.</prosody>' in ssml


def test_azure_reads_a_scenario_file_as_before():
    ssml = _azure("en-GB")._ssml("Hold still.", VoiceParams(
        character_name="Narrator", pitch_shift=-0.1, tempo=0.85, emotion="nostalgic"))
    assert ssml == (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        'xmlns:mstts="http://www.w3.org/2001/mstts" xml:lang="en-GB">'
        '<voice name="en-GB-Ollie:DragonHDLatestNeural">'
        '<mstts:express-as style="narration-professional">'
        '<prosody rate="0.85">Hold still.</prosody></mstts:express-as></voice></speak>')


def test_elevenlabs_is_asked_for_the_bound_voice(monkeypatch):
    from galdr.services.elevenlabs_service import ElevenLabsTTSService

    service = ElevenLabsTTSService(
        "key", voice_id="profile", model="m", output_format="pcm_22050", reverb=False)
    asked: list[str] = []
    monkeypatch.setattr(
        service, "_generate_pcm", lambda text, voice: asked.append(voice) or b"\0\0")
    asyncio.run(service.synthesize("Ja.", VoiceParams(bind={"elevenlabs": "marta"})))
    asyncio.run(service.synthesize("Ja.", VoiceParams(bind={"azure": "sv-SE-SofieNeural"})))
    assert asked == ["marta", "profile"] and service.sample_rate == 22050


def test_the_services_speak_and_listen_in_the_languages_they_are_given():
    from galdr.config import Settings

    keyed = Settings(_env_file=None, azure_speech_key="k", azure_openai_api_key="k",
                     azure_openai_endpoint="https://example.invalid")
    services = build_services(load_profile("eu"), keyed, stt_language="sv-SE",
                              tts_language="sv-SE")
    assert services.tts.language == "sv-SE" and services.stt._language == "sv-SE"
    assert build_services(load_profile("eu"), keyed).tts.language == "en-GB"


@pytest.mark.parametrize(("profile", "code"), [("eu", 1), ("mock", 0), ("mock_voice", 0)])
def test_validate_stops_a_voice_without_a_name_at_the_profiles_provider(
        tmp_path, capsys, profile, code):
    path = package(tmp_path, {})
    assert main(["validate", str(path), "--profile", profile]) == code
    err = capsys.readouterr().err
    assert ("voices.narrator has no voice at azure, which the runtime profile 'eu' speaks with; "
            "add voices.narrator.bind.azure." in err) == bool(code)


def test_validate_reads_the_voices_the_game_speaks_in(tmp_path, capsys):
    path = package(tmp_path, {})
    (path / "voices.yaml").write_text(VOICES, encoding="utf-8")  # nobody speaks as olle
    assert main(["validate", str(path), "--profile", "eu"]) == 0


def test_the_games_with_bindings_can_be_spoken_with_azure(capsys):
    assert main(["validate", str(GAMES / "fyrstationen"), "--profile", "eu"]) == 0
    assert "OK: fyrstationen" in capsys.readouterr().out
