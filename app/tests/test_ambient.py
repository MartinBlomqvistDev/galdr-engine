"""The ambient line: off by default, words from the language, phases as data, cached and never waited for."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, tzinfo

import pytest
from galdr.ambient import daylight
from galdr.ambient.context import AmbientSources
from galdr.ambient.daylight import SunTimes, phase_from_sun
from galdr.ambient.weather import WeatherData
from galdr.core.engine import GaldrEngine
from galdr.core.nodes import Scenario
from galdr.core.turn import InputEvent
from galdr.pkg.lang import load_lang
from galdr.pkg.schemas import DaylightPhases, Sources
from galdr.services.mock_service import MockAIService
from pydantic import ValidationError


def _clock_at(hour: int) -> type[datetime]:
    """A ``datetime`` whose ``now`` is a fixed local time at the hour."""
    frozen = datetime(2026, 6, 21, hour, 0, 0)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return frozen if tz is None else frozen.replace(tzinfo=tz)

    return Frozen


class Fetcher:
    """A fetch that counts its calls and answers, fails or hangs."""

    def __init__(self, answer=None, error: Exception | None = None, delay: float = 0.0) -> None:
        self.answer = answer
        self.error = error
        self.delay = delay
        self.calls: list[tuple[float, float]] = []

    async def __call__(self, lat: float, lon: float):
        self.calls.append((lat, lon))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.answer


def _sources(**fields) -> Sources:
    return Sources.model_validate(fields)


@pytest.mark.parametrize(("locale", "line"), [
    ("en-GB", "[Ambient: the sun is high]"),
    ("sv-SE", "[Omgivning: solen står högt]"),
])
def test_the_daylight_line_is_in_the_game_language(monkeypatch, locale, line):
    monkeypatch.setattr(daylight, "datetime", _clock_at(13))
    ambient = AmbientSources(_sources(daylight=True), load_lang(locale))
    assert asyncio.run(_line(ambient, None, None)) == line


def test_nothing_is_said_or_fetched_when_the_sources_are_off():
    weather, sun = Fetcher(), Fetcher()
    ambient = AmbientSources(Sources(), load_lang("sv-SE"), weather, sun)
    assert asyncio.run(_line(ambient, 55.6, 13.0)) == ""
    assert weather.calls == [] and sun.calls == []


def test_the_phase_boundaries_are_game_data(monkeypatch):
    """A Swedish June evening: at 19 the default clock says dusk; a game can say afternoon."""
    monkeypatch.setattr(daylight, "datetime", _clock_at(19))
    lang = load_lang("sv-SE")
    default = AmbientSources(_sources(daylight=True), lang)
    assert asyncio.run(_line(default, None, None)) == "[Omgivning: skymningen faller]"
    summer = _sources(daylight=True, phases={"clock": {"dusk": 21, "night": 23}})
    assert asyncio.run(_line(AmbientSources(summer, lang), None, None)) == (
        "[Omgivning: eftermiddagen är ljus]"
    )


def test_the_sun_phases_follow_the_game_data():
    sun = SunTimes(
        sunrise=datetime(2026, 6, 21, 2, 30, tzinfo=UTC),
        sunset=datetime(2026, 6, 21, 19, 30, tzinfo=UTC),
    )
    at_six_pm = datetime(2026, 6, 21, 18, 0, tzinfo=UTC)
    assert phase_from_sun(at_six_pm, sun, DaylightPhases()) == "afternoon"
    assert phase_from_sun(at_six_pm, sun, DaylightPhases(afternoon_hours=1)) == "midday"
    assert phase_from_sun(at_six_pm, sun, DaylightPhases(twilight_minutes=120)) == "dusk"


def test_the_clock_phases_must_be_in_order():
    with pytest.raises(ValidationError, match="in the order"):
        _sources(phases={"clock": {"dusk": 22, "night": 21}})


def test_the_weather_is_in_the_game_language():
    weather = Fetcher(WeatherData(weather_code=61, temperature_c=12.4, wind_ms=11.2))
    ambient = AmbientSources(_sources(weather=True), load_lang("sv-SE"), weather, Fetcher())

    async def run() -> str:
        ambient.line(55.6, 13.0)
        await ambient.settle()
        return ambient.line(55.6, 13.0)

    assert asyncio.run(run()) == "[Omgivning: lätt regn, 12 °C, hård vind (11 m/s)]"


def test_answers_are_cached_per_position_rounded_to_two_decimals():
    weather = Fetcher(WeatherData(weather_code=0, temperature_c=3.0, wind_ms=0.0))
    now = [0.0]
    ambient = AmbientSources(
        _sources(weather=True), load_lang("en-GB"), weather, Fetcher(),
        cache_seconds=600, clock=lambda: now[0],
    )

    async def run() -> list[str]:
        lines = [ambient.line(55.6059, 13.0007)]
        await ambient.settle()
        lines.append(ambient.line(55.6061, 13.0012))
        now[0] = 599.0
        lines.append(ambient.line(55.6059, 13.0007))
        await ambient.settle()
        now[0] = 600.0
        lines.append(ambient.line(55.6059, 13.0007))
        await ambient.settle()
        return lines

    lines = asyncio.run(run())
    assert lines == ["", "[Ambient: clear sky, 3°C]", "[Ambient: clear sky, 3°C]", "[Ambient: clear sky, 3°C]"]
    assert weather.calls == [(55.61, 13.0), (55.61, 13.0)]


def test_a_weather_error_gives_a_warning_and_no_wait(caplog):
    scenario = Scenario.model_validate({
        "id": "s", "title": "S", "description": "", "language": "sv-SE",
        "narrator_input": "outcome", "start_node": "a", "sources": {"weather": True},
        "nodes": {"a": {"id": "a", "title": "A", "description": ""}},
    })
    hanging = Fetcher(delay=30.0)
    ai = MockAIService()
    engine = GaldrEngine(
        scenario, ai, ai,
        ambient=AmbientSources(scenario.sources, load_lang("sv-SE"), hanging, Fetcher()),
    )
    state = engine.create_session(rng_seed=1)
    t0 = time.perf_counter()
    result = asyncio.run(engine.process_turn(state.session_id, InputEvent.say("Hmm.", 55.6, 13.0)))
    assert time.perf_counter() - t0 < 5.0
    assert not result.error and hanging.calls == [(55.6, 13.0)]
    assert "[Omgivning" not in ai.last_messages[-1]["content"]

    failing = Fetcher(error=OSError("network down"))
    ambient = AmbientSources(scenario.sources, load_lang("sv-SE"), failing, Fetcher())

    async def run() -> list[str]:
        first = ambient.line(55.6, 13.0)
        await ambient.settle()
        return [first, ambient.line(55.6, 13.0)]

    with caplog.at_level("WARNING", logger="galdr.ambient.context"):
        assert asyncio.run(run()) == ["", ""]
    assert "Ambient weather at 55.6,13.0 failed: network down" in caplog.text
    assert len(failing.calls) == 1


async def _line(ambient: AmbientSources, lat: float | None, lon: float | None) -> str:
    return ambient.line(lat, lon)


def test_an_outcome_request_states_one_time_of_day(monkeypatch):
    """Daylight is the only time in the request, even after the game sets its own time."""
    monkeypatch.setattr(daylight, "datetime", _clock_at(13))
    scenario = Scenario.model_validate({
        "id": "s", "title": "S", "description": "", "language": "sv-SE",
        "narrator_input": "outcome", "start_node": "a", "sources": {"daylight": True},
        "nodes": {"a": {
            "id": "a", "title": "A", "description": "",
            "actions": [{
                "id": "vanta", "label": "Vänta till natten",
                "consequences": [{"type": "set_time", "value": "natt"}],
            }],
        }},
    })
    ai = MockAIService()
    engine = GaldrEngine(scenario, ai, ai)
    state = engine.create_session(rng_seed=1)
    asyncio.run(engine.process_turn(state.session_id, InputEvent.choose("vanta")))
    assert state.world.time_of_day == "natt"
    request = "\n".join(m["content"] for m in ai.last_messages)
    assert request.count("[Omgivning: solen står högt]") == 1
    assert "natt" not in request.replace("Vänta till natten", "")
    assert "Tiden är nu" not in request and "Time:" not in request
