"""The runtime profile: which provider and model plays each role on this machine.

A runtime profile is a YAML file under ``config/runtime/`` in the
repository; the engine ships ``mock``, ``azure``, ``azure_lean``, ``eu`` and
``local``, and ``luna``, ``terra``, ``haiku`` and ``sonnet`` for comparing
candidate models with ``galdr eval``. It names the provider and model for
each model role (``narrate`` and ``intent``), the speech services, the
sampling, the time limits, the narration and ambient values that depend on the machine rather
than on the game, and a price table with the date it was read. Keys are never
in a profile: they stay in ``app/.env`` (``galdr.config``).

``build_services`` in ``galdr.runtime.providers`` turns a profile into the
services the engine runs on. A profile is loaded with the same safe YAML
loader as a game package, so an unknown or misspelt key stops the load with
the file, the line and the closest valid key.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, model_validator

from galdr.pkg.loader import PackageError, PackageIssue, load_yaml_file, validate_doc
from galdr.pkg.schemas import StrictModel

PROFILE_ROOT = Path(__file__).resolve().parents[3] / "config" / "runtime"

# Providers a model role can name. ``mock`` makes no network call.
ModelProvider = Literal["mock", "azure_openai", "openai", "anthropic"]
# Providers the speech roles can name. ``console`` prints what would be said
# and reads typed lines: it makes no network call and costs nothing.
SynthesisProvider = Literal["azure_speech", "elevenlabs", "console"]
RecognitionProvider = Literal["azure_speech", "console"]

# Hosts a server on this machine answers on; such a server keeps data local.
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Providers that can keep data in the EU (decision 26). ``azure_openai`` only
# with Data Zone EU deployments, which the profile cannot check;
# ``anthropic`` only on Vertex AI in the region ``eu`` (appendix D.2).
_EU_MODEL_PROVIDERS = frozenset({"mock", "azure_openai", "anthropic"})
# Vertex AI regions Claude runs in: the multi-regions and the global endpoint.
VERTEX_REGIONS = frozenset({"eu", "us", "global"})
_EU_SPEECH_PROVIDERS = frozenset({"azure_speech"})
# Azure regions in EU member states. Under residency eu an Azure Speech
# region must be one of them, since the region is where the speech is handled.
EU_AZURE_REGIONS = frozenset({
    "swedencentral", "swedensouth", "northeurope", "westeurope", "francecentral",
    "francesouth", "germanywestcentral", "germanynorth", "italynorth", "polandcentral",
    "spaincentral",
})

Seconds = Annotated[float, Field(gt=0)]


class Sampling(StrictModel):
    """How a model samples its answer.

    Attributes:
        temperature: The sampling temperature; 0 for a fixed choice. Required
            for ``azure_openai`` and ``openai`` unless ``reasoning_effort``
            is given; refused for ``anthropic``, whose models take no
            sampling parameters.
        max_tokens: The most tokens an answer may have when the engine does
            not set a limit itself. The narrator's limit follows the scene's
            word cap. The intent answer uses this one, and in an encounter
            what its longest answer there can take, when that is more.
        reasoning_effort: For ``azure_openai`` and ``openai``, a reasoning
            model's effort, such as ``none`` or ``low``. A reasoning model
            takes its token limit as ``max_completion_tokens``, so the
            adapter sends that instead of ``max_tokens``. Refused for
            ``anthropic``.
    """

    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int = Field(gt=0)
    reasoning_effort: str | None = Field(default=None, min_length=1)


class FightConfidence(StrictModel):
    """How sure the intent model must be of a line in an encounter.

    A turn in an encounter is spent once it is played, so a match that is not
    sure enough can be asked about there: "Hit the guard, is that right?"

    Attributes:
        take: A match from this confidence up is taken.
        ask: A match from this confidence up to ``take`` is asked about, and
            the player's yes runs it. A lower one is no action. Left out
            asks about nothing.
    """

    take: float = Field(ge=0, le=1)
    ask: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _asks_below_what_it_takes(self) -> FightConfidence:
        if self.ask is not None and self.ask >= self.take:
            raise ValueError("fight_confidence.ask must be below fight_confidence.take")
        return self


class ModelRole(StrictModel):
    """The provider, model and limits for one model role.

    Attributes:
        provider: ``mock`` (no network), ``azure_openai``, ``openai`` or
            ``anthropic``. The ``openai`` provider also reaches a server with
            the same API, such as Ollama or llama-server, through
            ``base_url``.
        model: The model, or for ``azure_openai`` the deployment name.
            Required except for ``mock``.
        base_url: The API address for ``openai``; empty means OpenAI itself.
            The Azure endpoint stays in ``app/.env`` because it names the
            resource.
        api_version: The Azure OpenAI API version. Required for
            ``azure_openai`` and refused for the others.
        region: For ``anthropic``, the Vertex AI region (``eu``, ``us`` or
            ``global``) to run Claude in; left out means Anthropic's own
            API. Refused for the others.
        sampling: Temperature and default token limit. Required except for
            ``mock``.
        timeout_seconds: Seconds before a call is given up. Required except
            for ``mock``.
        max_retries: Retries after a failed call. Required except for ``mock``.
        min_confidence: For the intent role only: a match the model gives a
            lower confidence than this, from 0 to 1, is no action. Left out
            takes every match. A forced match starts an action the player did
            not mean, which cannot be taken back; a missed one only asks the
            player to say it again.
        fight_confidence: For the intent role only: the limits in an
            encounter, in place of ``min_confidence``. Left out,
            ``min_confidence`` holds there too.
    """

    provider: ModelProvider
    model: str | None = Field(default=None, min_length=1)
    base_url: str | None = Field(default=None, min_length=1)
    api_version: str | None = Field(default=None, min_length=1)
    region: str | None = Field(default=None, min_length=1)
    sampling: Sampling | None = None
    timeout_seconds: Seconds | None = None
    max_retries: int | None = Field(default=None, ge=0)
    min_confidence: float | None = Field(default=None, ge=0, le=1)
    fight_confidence: FightConfidence | None = None

    @model_validator(mode="after")
    def _fields_fit_the_provider(self) -> ModelRole:
        if self.provider == "mock":
            given = [
                name for name in ("model", "base_url", "api_version", "region",
                                  "sampling", "timeout_seconds", "max_retries",
                                  "min_confidence", "fight_confidence")
                if getattr(self, name) is not None
            ]
            if given:
                raise ValueError(
                    f"the mock makes no call, so it takes no {', '.join(given)}"
                )
            return self
        missing = [
            name for name in ("model", "sampling", "timeout_seconds", "max_retries")
            if getattr(self, name) is None
        ]
        if self.provider == "azure_openai" and self.api_version is None:
            missing.append("api_version")
        if missing:
            raise ValueError(f"{self.provider} needs {', '.join(missing)}")
        if self.provider != "azure_openai" and self.api_version is not None:
            raise ValueError("only azure_openai takes api_version")
        if self.provider != "openai" and self.base_url is not None:
            raise ValueError(
                "only openai takes base_url; the Azure endpoint is AZURE_OPENAI_ENDPOINT in app/.env"
            )
        if self.provider != "anthropic" and self.region is not None:
            raise ValueError("only anthropic takes region, the Vertex AI region")
        if self.region is not None and self.region not in VERTEX_REGIONS:
            raise ValueError(
                f"the Vertex AI region '{self.region}' is not one Claude runs in; "
                f"use {', '.join(sorted(VERTEX_REGIONS))}"
            )
        assert self.sampling is not None
        if self.provider == "anthropic":
            if self.sampling.temperature is not None:
                raise ValueError(
                    "Claude's models take no sampling parameters, so anthropic takes no "
                    "sampling.temperature"
                )
            if self.sampling.reasoning_effort is not None:
                raise ValueError(
                    "anthropic takes no sampling.reasoning_effort; thinking is set by model"
                )
        elif self.sampling.temperature is None and self.sampling.reasoning_effort is None:
            raise ValueError(
                f"{self.provider} needs sampling.temperature, or sampling.reasoning_effort "
                "for a reasoning model"
            )
        return self

    @property
    def is_local(self) -> bool:
        """Whether the role runs without data leaving this machine."""
        if self.provider == "mock":
            return True
        if self.base_url is None:
            return False
        return (urlsplit(self.base_url).hostname or "") in _LOCAL_HOSTS


class ModelRoles(StrictModel):
    """The model for each role.

    Attributes:
        narrate: The narrator.
        intent: The model that matches a player's free line to an action.
            ``null`` lets the engine's offline word matcher alone decide.
    """

    narrate: ModelRole
    intent: ModelRole | None

    @model_validator(mode="after")
    def _only_the_intent_role_has_a_confidence_floor(self) -> ModelRoles:
        for name in ("min_confidence", "fight_confidence"):
            if getattr(self.narrate, name) is not None:
                raise ValueError(f"{name} is for roles.intent; the narrator gives no confidence")
        return self


class Synthesis(StrictModel):
    """The speech synthesizer.

    Attributes:
        provider: ``azure_speech``, ``elevenlabs`` or ``console``, which
            prints each text instead of speaking it.
        region: The Azure Speech region. Required for ``azure_speech``.
        model: The ElevenLabs model. Required for ``elevenlabs``.
        voice: The ElevenLabs voice id. Required for ``elevenlabs``.
        output_format: The ElevenLabs output format, one of its PCM formats,
            such as ``pcm_16000``. Required for ``elevenlabs``.
    """

    provider: SynthesisProvider
    region: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)
    voice: str | None = Field(default=None, min_length=1)
    output_format: str | None = Field(default=None, pattern=r"^pcm_\d+$")

    @model_validator(mode="after")
    def _fields_fit_the_provider(self) -> Synthesis:
        own = {
            "azure_speech": ("region",),
            "elevenlabs": ("model", "voice", "output_format"),
            "console": (),
        }
        needed = own[self.provider]
        missing = [name for name in needed if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{self.provider} needs {', '.join(missing)}")
        foreign = [
            name for names in own.values() for name in names
            if name not in needed and getattr(self, name) is not None
        ]
        if foreign:
            raise ValueError(f"{self.provider} takes no {', '.join(foreign)}")
        return self

    @property
    def binding(self) -> str | None:
        """The provider's key under ``bind`` in ``voices.yaml``; None for one without voices."""
        return {"azure_speech": "azure", "elevenlabs": "elevenlabs"}.get(self.provider)


class Recognition(StrictModel):
    """The speech recognizer.

    Attributes:
        provider: ``azure_speech``, or ``console``, which reads each line
            from the keyboard.
        region: The Azure Speech region. Only and always for ``azure_speech``.
        silence_ms: The silence that ends a line, in milliseconds; None leaves
            it to the recognizer. Only for ``azure_speech``.
        free_line_silence_ms: The same for a line that a scene takes as it is
            (``match: any``), such as a speech with pauses in it.
    """

    provider: RecognitionProvider
    region: str | None = Field(default=None, min_length=1)
    silence_ms: int | None = Field(default=None, ge=100, le=5000)
    free_line_silence_ms: int | None = Field(default=None, ge=100, le=5000)

    @model_validator(mode="after")
    def _region_fits_the_provider(self) -> Recognition:
        if self.provider == "azure_speech" and self.region is None:
            raise ValueError("azure_speech needs region")
        if self.provider == "console" and self.region is not None:
            raise ValueError("console takes no region")
        if self.provider == "console" and (self.silence_ms or self.free_line_silence_ms):
            raise ValueError("console takes no silence: Enter ends a typed line")
        return self


class Speech(StrictModel):
    """The speech services. ``null`` means none: no sound, or no listening.

    Attributes:
        synthesis: The speech synthesizer, or ``null`` for silence. The
            voice loop needs one.
        recognition: The speech recognizer, or ``null``. The voice loop
            needs one.
    """

    synthesis: Synthesis | None
    recognition: Recognition | None


class Narration(StrictModel):
    """Values around the narrator's answer.

    Attributes:
        token_floor: The narrator's token limit is never below this, however
            short the scene's word cap.
        tokenizer_percent: The narrate model's tokens per word against the
            language package's ``tokens_per_word``, in percent: 100 for the
            tokenizer the packages assume, more for a model that needs more
            tokens for the same words.
        wait_line_after_seconds: Seconds without a first narrated sentence
            before the scenario's ``wait_line`` is said; ``null`` never says it.
        combat: ``written`` for a slow or local model: what the rules decide
            in an encounter is said in written lines and the narrator is not
            asked, in a game whose ``game.yaml`` has ``narration`` and an
            announcer. ``null`` or left out tells it as the game says.
    """

    token_floor: int = Field(gt=0)
    tokenizer_percent: int = Field(gt=0)
    wait_line_after_seconds: Seconds | None
    combat: Literal["written"] | None = None


class Ambient(StrictModel):
    """The outside services behind a game's ``sources`` (daylight and weather).

    Attributes:
        timeout_seconds: Seconds before a request to such a service is given up.
        cache_seconds: How long an answer, or a failure, is kept.
    """

    timeout_seconds: Seconds
    cache_seconds: Seconds


class Audio(StrictModel):
    """Sound on this machine.

    Attributes:
        reverb: Add the voice's reverb to synthesised speech before it plays.
        chunk_min_chars: The voice loop sends the first sentence of a
            generated reply to synthesis alone; every later chunk holds at
            least this many characters, merged from whole sentences.
        keep_written_lines: Keep the audio of written lines on disk, so that
            each is synthesised once. A profile without speech synthesis has
            nothing to keep.
        first_audio_target_ms: The target for the time from the end of the
            player's input to the first audio, which ``parse_benchmark.py``
            reports against.
    """

    reverb: bool
    chunk_min_chars: int = Field(gt=0)
    keep_written_lines: bool
    first_audio_target_ms: int = Field(gt=0)


class TokenPrice(StrictModel):
    """A model's list price per million tokens, in the table's currency.

    Attributes:
        input: Input tokens.
        cached_input: Input tokens read from the prompt cache.
        output: Output tokens.
        cache_write: Input tokens written to the prompt cache, where the
            provider bills them above ``input``; left out means ``input``.
    """

    input: float = Field(ge=0)
    cached_input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_write: float | None = Field(default=None, ge=0)


class SpeechPrice(StrictModel):
    """A speech provider's list prices, in the table's currency.

    Attributes:
        synthesis_per_million_chars: Synthesis per million characters.
        recognition_per_hour: Recognition per hour of audio.
    """

    synthesis_per_million_chars: float | None = Field(default=None, ge=0)
    recognition_per_hour: float | None = Field(default=None, ge=0)


class Prices(StrictModel):
    """The price table, with the day it was read.

    Attributes:
        as_of: The day the prices were read, ``YYYY-MM-DD``.
        currency: The currency of every price, such as ``USD``.
        sek_per_unit: Swedish kronor per unit of the currency on ``as_of``.
        vat_rate: The VAT added to the list prices, 0.25 for Swedish VAT on
            an evening paid privately; costs and the budget count it.
        models: Token prices per model name, as the roles name the model.
        speech: Prices per speech provider.
    """

    as_of: Annotated[date, Field(strict=False)]
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    sek_per_unit: float = Field(gt=0)
    vat_rate: float = Field(default=0.25, ge=0, le=1)
    models: dict[str, TokenPrice]
    speech: dict[str, SpeechPrice]


class Budget(StrictModel):
    """The budget guard (decision 27): a forecast of the evening's cost and a fallback.

    After every turn the guard forecasts what the evening will cost in all,
    from what it has cost so far, and switches to the fallback profile once
    when the forecast reaches ``switch_at`` of the ceiling.

    Attributes:
        max_sek_per_evening: The ceiling in kronor, VAT included. A game's
            own ``budget.max_sek_per_evening`` takes its place.
        switch_at: The share of the ceiling the forecast may reach before
            the guard switches, such as 0.8.
        evening_hours: How long an evening is planned to last; the forecast
            spreads the cost so far over it.
        warmup_minutes: The forecast never counts less time than this as
            gone, so the first turns cannot swing it.
        fallback: The profile to switch to, by name in ``config/runtime``
            or as a path; it is loaded when the run starts.
    """

    max_sek_per_evening: float = Field(gt=0)
    switch_at: float = Field(gt=0, le=1)
    evening_hours: Seconds
    warmup_minutes: float = Field(ge=0)
    fallback: str = Field(min_length=1)


class RuntimeProfile(StrictModel):
    """One runtime profile: ``config/runtime/<name>.yaml``.

    Attributes:
        schema_: Always ``galdr/runtime@1``.
        residency: ``eu`` keeps every provider to those that can hold data
            in the EU (decision 26); ``any`` allows every provider.
        roles: The model for each role.
        speech: The speech services.
        narration: Values around the narrator's answer.
        ambient: The outside services' time limit and cache time.
        audio: Sound on this machine.
        prices: The price table.
        budget: The budget guard, or None for no guard. Costs are counted
            either way.
    """

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    schema_: Literal["galdr/runtime@1"] = Field(alias="schema")
    residency: Literal["eu", "any"]
    roles: ModelRoles
    speech: Speech
    narration: Narration
    ambient: Ambient
    audio: Audio
    prices: Prices
    budget: Budget | None = None

    @model_validator(mode="after")
    def _prices_and_residency(self) -> RuntimeProfile:
        roles = [("narrate", self.roles.narrate), ("intent", self.roles.intent)]
        for name, role in roles:
            if role is None or role.provider == "mock":
                continue
            if role.model not in self.prices.models:
                raise ValueError(f"roles.{name}: the price table has no model '{role.model}'")
        synthesis, recognition = self.speech.synthesis, self.speech.recognition
        if synthesis is not None and synthesis.provider != "console":
            price = self.prices.speech.get(synthesis.provider)
            if price is None or price.synthesis_per_million_chars is None:
                raise ValueError(
                    f"speech.synthesis: the price table has no synthesis price for "
                    f"'{synthesis.provider}'"
                )
        if recognition is not None and recognition.provider != "console":
            price = self.prices.speech.get(recognition.provider)
            if price is None or price.recognition_per_hour is None:
                raise ValueError(
                    f"speech.recognition: the price table has no recognition price for "
                    f"'{recognition.provider}'"
                )
        if self.residency == "eu":
            for name, role in roles:
                if role is None or role.is_local:
                    continue
                if role.provider not in _EU_MODEL_PROVIDERS:
                    raise ValueError(
                        f"roles.{name}: {role.provider} cannot keep data in the EU; "
                        "residency eu allows azure_openai, anthropic on Vertex AI in eu, "
                        "mock and a server on this machine"
                    )
                if role.provider == "anthropic" and role.region != "eu":
                    raise ValueError(
                        f"roles.{name}: Anthropic's own API keeps no data in the EU; "
                        "residency eu needs region: eu, which runs Claude on Vertex AI"
                    )
            for name, service in (("synthesis", synthesis), ("recognition", recognition)):
                if service is None or service.provider == "console":
                    continue
                if service.provider not in _EU_SPEECH_PROVIDERS:
                    raise ValueError(
                        f"speech.{name}: {service.provider} has no documented EU residency; "
                        "residency eu allows azure_speech and console"
                    )
                if service.region not in EU_AZURE_REGIONS:
                    raise ValueError(
                        f"speech.{name}: the region '{service.region}' is outside the EU; "
                        f"residency eu allows {', '.join(sorted(EU_AZURE_REGIONS))}"
                    )
        return self


def profile_names() -> list[str]:
    """The profiles that ship with the engine, by name."""
    return sorted(path.stem for path in PROFILE_ROOT.glob("*.yaml"))


def profile_path(profile: str | Path) -> Path:
    """The file of a profile given by name or by path.

    Args:
        profile: A shipped profile's name, such as ``azure``, or the path to
            a profile file. A value that ends in ``.yaml`` is a path.

    Returns:
        The profile file, which may not exist.
    """
    text = str(profile)
    if isinstance(profile, Path) or text.endswith((".yaml", ".yml")):
        return Path(profile).expanduser().resolve()
    return PROFILE_ROOT / f"{text}.yaml"


def load_profile(profile: str | Path) -> RuntimeProfile:
    """Load and validate a runtime profile.

    Args:
        profile: A shipped profile's name, such as ``mock``, or the path to
            a profile file.

    Returns:
        The validated profile.

    Raises:
        PackageError: The profile does not exist, is not valid YAML for the
            loader or does not fit the schema. Every issue names the file
            and, where it can, the line.
    """
    path = profile_path(profile)
    shown = path.name if path.parent == PROFILE_ROOT else str(path)
    if not path.is_file():
        raise PackageError([
            PackageIssue(
                code="err.no_profile",
                file=shown,
                message=(
                    f"no runtime profile '{profile}'; the shipped profiles are "
                    f"{', '.join(profile_names())}, or give the path to a .yaml file."
                ),
            )
        ])
    return validate_doc(load_yaml_file(path, shown), RuntimeProfile)
