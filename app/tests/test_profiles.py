"""Runtime profiles: the shipped files load, and a wrong one stops with file and line."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import UnionType
from typing import Union, get_args, get_origin

import pytest
from pydantic import BaseModel

from galdr.pkg.loader import PackageError
from galdr.runtime.profiles import (
    PROFILE_ROOT,
    RuntimeProfile,
    load_profile,
    profile_names,
)

GUIDE = Path(__file__).resolve().parents[2] / "Calloused_game" / "SCENARIO_AUTHORING_GUIDE.md"
AZURE = (PROFILE_ROOT / "azure.yaml").read_text(encoding="utf-8")


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "profile.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _issue(tmp_path: Path, text: str) -> str:
    with pytest.raises(PackageError) as stopped:
        load_profile(_write(tmp_path, text))
    return str(stopped.value)


def test_the_shipped_profiles_load():
    assert profile_names() == [
        "azure", "azure_lean", "claude", "claude_lean", "eu", "haiku", "local", "luna", "mock",
        "mock_voice", "sonnet", "terra",
    ]
    for name in profile_names():
        assert isinstance(load_profile(name), RuntimeProfile)


def test_the_claude_profile_pairs_the_preliminary_models_with_azure_speech():
    profile = load_profile("claude")
    narrate, intent = profile.roles.narrate, profile.roles.intent
    assert (narrate.provider, narrate.model) == ("anthropic", "claude-sonnet-5-5")
    assert (intent.provider, intent.model) == ("anthropic", "claude-haiku-5-5")
    assert intent.min_confidence == 0.8 and narrate.min_confidence is None
    assert (intent.fight_confidence.take, intent.fight_confidence.ask) == (0.85, 0.6)
    assert profile.speech.synthesis.provider == "azure_speech"
    assert profile.speech.recognition.provider == "azure_speech"
    assert profile.narration.tokenizer_percent == load_profile("sonnet").narration.tokenizer_percent
    for model, candidate in (("claude-sonnet-5-5", "sonnet"), ("claude-haiku-5-5", "haiku")):
        assert profile.prices.models[model] == load_profile(candidate).prices.models[model]
    assert profile.prices.speech == load_profile("azure").prices.speech
    azure_budget = load_profile("azure").budget
    assert profile.budget.model_copy(update={"fallback": "azure_lean"}) == azure_budget
    assert profile.budget.fallback == "claude_lean"


def test_the_claude_fallback_lets_haiku_narrate_with_the_same_speech():
    claude, lean = load_profile("claude"), load_profile("claude_lean")
    assert (lean.roles.narrate.provider, lean.roles.narrate.model) == ("anthropic", "claude-haiku-5-5")
    assert lean.roles.intent == claude.roles.intent
    assert lean.roles.narrate.sampling == claude.roles.narrate.sampling
    assert (lean.speech, lean.narration, lean.audio) == (claude.speech, claude.narration, claude.audio)
    assert lean.prices.models == {"claude-haiku-5-5": claude.prices.models["claude-haiku-5-5"]}
    assert lean.prices.speech == claude.prices.speech and lean.budget is None


@pytest.mark.parametrize(("name", "model", "price"), [
    ("luna", "gpt-6-luna", (0.10, 0.01, 0.50, None)),
    ("terra", "gpt-6.1-terra", (1.00, 0.05, 5.00, None)),
    ("haiku", "claude-haiku-5-5", (0.10, 0.01, 0.50, 0.125)),
    ("sonnet", "claude-sonnet-5-5", (2.00, 0.10, 10.00, 2.50)),
])
def test_the_candidate_profiles_name_one_model_with_its_appendix_d_price(name, model, price):
    profile = load_profile(name)
    roles = (profile.roles.narrate, profile.roles.intent)
    assert all(role is not None and role.model == model for role in roles)
    assert str(profile.prices.as_of) == "2026-11-27"
    row = profile.prices.models[model]
    assert (row.input, row.cached_input, row.output, row.cache_write) == price
    assert profile.speech.synthesis is None and profile.budget is None
    if model.startswith("gpt-"):
        assert all(role.sampling.reasoning_effort == "none" for role in roles)


def test_the_azure_budget_switches_to_its_named_fallback():
    budget = load_profile("azure").budget
    assert budget is not None
    assert (budget.max_sek_per_evening, budget.switch_at, budget.fallback) == (62.5, 0.8, "azure_lean")
    lean = load_profile(budget.fallback)
    assert lean.roles.intent is None and lean.budget is None
    assert load_profile("azure").prices.vat_rate == 0.25


def test_the_chunk_size_and_the_latency_target_come_from_the_profile():
    audio = load_profile("azure").audio
    assert (audio.chunk_min_chars, audio.first_audio_target_ms) == (200, 2000)


def test_the_azure_profile_holds_todays_chain():
    profile = load_profile("azure")
    narrate, intent = profile.roles.narrate, profile.roles.intent
    assert intent is not None and narrate.sampling is not None and intent.sampling is not None
    assert (narrate.provider, narrate.model, narrate.api_version) == (
        "azure_openai", "gpt-4o", "2025-01-01-preview"
    )
    assert (narrate.sampling.temperature, narrate.sampling.max_tokens) == (0.8, 250)
    assert (intent.sampling.temperature, intent.sampling.max_tokens) == (0, 40)
    assert (narrate.timeout_seconds, narrate.max_retries) == (30, 1)
    assert profile.speech.synthesis is not None and profile.speech.recognition is not None
    assert profile.speech.synthesis.region == profile.speech.recognition.region == "swedencentral"
    assert profile.narration.token_floor == 80
    assert (profile.ambient.timeout_seconds, profile.ambient.cache_seconds) == (3.0, 600)
    assert profile.prices.as_of == date(2026, 11, 27)


def test_the_mock_profile_has_no_model_call_and_no_speech():
    profile = load_profile("mock")
    assert profile.roles.narrate.provider == "mock"
    assert profile.roles.intent is None
    assert profile.speech.synthesis is None and profile.speech.recognition is None


def test_the_mock_voice_profile_has_no_model_call_and_speaks_on_the_console():
    profile = load_profile("mock_voice")
    assert profile.roles.narrate.provider == "mock" and profile.roles.intent is None
    assert profile.speech.synthesis.provider == "console"
    assert profile.speech.recognition.provider == "console"
    assert profile.prices.speech == {}


def test_console_speech_takes_no_region_and_azure_speech_needs_one(tmp_path):
    console = (PROFILE_ROOT / "mock_voice.yaml").read_text(encoding="utf-8")
    for part in ("synthesis", "recognition"):
        placed = console.replace(
            f"  {part}:\n    provider: console\n",
            f"  {part}:\n    provider: console\n    region: swedencentral\n",
        )
        assert placed != console
        assert "console takes no region" in _issue(tmp_path, placed)
    no_region = AZURE.replace(
        "  recognition:\n    provider: azure_speech\n    region: swedencentral\n",
        "  recognition:\n    provider: azure_speech\n",
    )
    assert no_region != AZURE
    assert "azure_speech needs region" in _issue(tmp_path, no_region)
    eu_console = console.replace("residency: any", "residency: eu")
    assert load_profile(_write(tmp_path, eu_console)).residency == "eu"


def test_an_unknown_key_in_the_profile_stops_the_load(tmp_path):
    text = AZURE.replace("    max_retries: 1\n", "    max_retires: 1\n", 1)
    message = _issue(tmp_path, text)
    assert "profile.yaml:" in message
    assert "unknown field 'max_retires' at roles.narrate" in message
    assert "Did you mean 'max_retries'?" in message


def test_a_misspelt_top_level_key_names_its_line(tmp_path):
    message = _issue(tmp_path, AZURE.replace("narration:\n", "narations:\n"))
    line = AZURE.splitlines().index("narration:") + 1
    assert f"profile.yaml:{line}: unknown field 'narations'" in message


def test_azure_needs_an_api_version_and_the_mock_takes_no_settings(tmp_path):
    no_version = AZURE.replace("    api_version: 2025-01-01-preview\n", "", 1)
    assert "azure_openai needs api_version" in _issue(tmp_path, no_version)
    mock = AZURE.replace("    provider: azure_openai\n    model: gpt-4o            # the deployment name\n",
                         "    provider: mock\n", 1)
    assert "the mock makes no call, so it takes no api_version, sampling" in _issue(tmp_path, mock)


def test_the_azure_endpoint_is_never_a_base_url(tmp_path):
    text = AZURE.replace("    api_version: 2025-01-01-preview\n",
                         "    api_version: 2025-01-01-preview\n    base_url: https://x.invalid\n", 1)
    assert "AZURE_OPENAI_ENDPOINT" in _issue(tmp_path, text)


def test_every_model_needs_a_price(tmp_path):
    text = AZURE.replace("    gpt-4o: {input", "    gpt-4.1: {input")
    assert "the price table has no model 'gpt-4o'" in _issue(tmp_path, text)
    no_speech_price = AZURE.replace(
        "    azure_speech: {synthesis_per_million_chars: 22.0, recognition_per_hour: 1.00}\n",
        "    azure_speech: {synthesis_per_million_chars: 22.0}\n",
    )
    assert "no recognition price for 'azure_speech'" in _issue(tmp_path, no_speech_price)


def test_residency_eu_refuses_a_provider_without_eu_residency(tmp_path):
    eu = AZURE.replace("residency: any", "residency: eu")
    assert isinstance(load_profile(_write(tmp_path, eu)), RuntimeProfile)
    eleven = eu.replace(
        "  synthesis:\n    provider: azure_speech\n    region: swedencentral\n",
        "  synthesis: {provider: elevenlabs, model: eleven_multilingual_v2,"
        " voice: v, output_format: pcm_16000}\n",
    ).replace("recognition_per_hour: 1.00}",
              "recognition_per_hour: 1.00}\n    elevenlabs: {synthesis_per_million_chars: 80.0}")
    assert "speech.synthesis: elevenlabs has no documented EU residency" in _issue(tmp_path, eleven)
    local = (PROFILE_ROOT / "local.yaml").read_text(encoding="utf-8")
    assert load_profile("local").residency == "eu"
    remote = local.replace("http://localhost:11434/v1", "https://api.example.com/v1")
    assert "roles.narrate: openai cannot keep data in the EU" in _issue(tmp_path, remote)


def test_residency_eu_refuses_an_azure_speech_region_outside_the_eu(tmp_path):
    eu = (PROFILE_ROOT / "eu.yaml").read_text(encoding="utf-8")
    for part in ("synthesis", "recognition"):
        moved = eu.replace(
            f"  {part}:\n    provider: azure_speech\n    region: swedencentral\n",
            f"  {part}:\n    provider: azure_speech\n    region: eastus\n",
        )
        assert moved != eu
        assert f"speech.{part}: the region 'eastus' is outside the EU" in _issue(tmp_path, moved)
    anywhere = AZURE.replace("region: swedencentral", "region: eastus")
    assert load_profile(_write(tmp_path, anywhere)).speech.recognition.region == "eastus"


def test_an_unknown_profile_name_lists_the_shipped_ones():
    with pytest.raises(PackageError) as stopped:
        load_profile("azrue")
    assert "no runtime profile 'azrue'; the shipped profiles are azure, azure_lean, claude, claude_lean, eu, haiku, local, luna, mock, mock_voice, sonnet, terra" in str(
        stopped.value
    )


def test_the_intent_role_must_be_written_out(tmp_path):
    text = (PROFILE_ROOT / "mock.yaml").read_text(encoding="utf-8").replace("  intent: null\n", "")
    assert "the field roles.intent is required" in _issue(tmp_path, text)


def _field_paths(model: type[BaseModel], prefix: str = "") -> list[str]:
    """Every field of a model as a dotted path; a mapping's key is written ``<name>``."""
    paths: list[str] = []
    for name, field in model.model_fields.items():
        path = f"{prefix}{field.alias or name}"
        paths.append(path)
        annotation = field.annotation
        union = get_origin(annotation) in (Union, UnionType)
        for arg in get_args(annotation) if union else (annotation,):
            if isinstance(arg, type) and issubclass(arg, BaseModel):
                paths += _field_paths(arg, f"{path}.")
            elif get_origin(arg) is dict:
                value = get_args(arg)[1]
                if isinstance(value, type) and issubclass(value, BaseModel):
                    paths += _field_paths(value, f"{path}.<name>.")
    return paths


def test_every_profile_field_is_documented_in_the_authoring_guide():
    guide = GUIDE.read_text(encoding="utf-8")
    section = guide.split("## Runtime Profiles", 1)[1].split("\n## ", 1)[0]
    paths = {
        path.replace("roles.narrate.", "roles.<role>.").replace("roles.intent.", "roles.<role>.")
        for path in _field_paths(RuntimeProfile)
    }
    missing = sorted(path for path in paths if f"`{path}`" not in section)
    assert missing == []
