"""The ambient line: daylight and weather for the narrator, cached and never waited for.

A game turns each source on under ``sources`` (``daylight``, ``weather``);
both are off by default. The line's words come from the language package
(``prompt.ambient``, ``weather``), and where each daylight phase begins
comes from ``sources.phases``.

The two outside services are asked in the background. A turn never waits
for them: it takes what is cached, and a missing or stale answer starts a
fetch whose result the next turn reads. The position sent is rounded to two
decimals (about a kilometre), and so is the cache key. A failed fetch is
logged as a warning and cached as nothing until the cache time has passed,
so a broken service is not asked every turn.

Without a position the daylight phase comes from the local clock and there
is no weather. The string is atmospheric background for the prompt, not facts
the player can ask about.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from galdr.ambient.daylight import (
    SunTimes,
    fetch_sun_times,
    local_hour,
    phase_from_clock,
    phase_from_sun,
    utc_now,
)
from galdr.ambient.weather import WeatherData, fetch_weather
from galdr.pkg.lang import Lang
from galdr.pkg.schemas import Sources

logger = logging.getLogger(__name__)

# Decimals the position is rounded to before it leaves the engine.
POSITION_DECIMALS = 2

# How long an answer, or a failure, is kept, and seconds before a request is
# given up, when no runtime profile gives them (``ambient`` in the profile).
DEFAULT_CACHE_SECONDS = 600.0
DEFAULT_TIMEOUT_SECONDS = 3.0

Position = tuple[float, float]


def rounded(lat: float, lon: float) -> Position:
    """A position rounded to ``POSITION_DECIMALS`` decimals."""
    return round(lat, POSITION_DECIMALS), round(lon, POSITION_DECIMALS)


class AmbientSources:
    """Daylight and weather for one game, with a cache shared by its sessions.

    Args:
        sources: The game's ``sources``.
        lang: The game's language package.
        fetch_weather_at: Fetches the weather at a rounded position; raises
            on failure. None asks Open-Meteo with ``timeout_seconds``.
        fetch_sun_at: Fetches sunrise and sunset at a rounded position;
            raises on failure. None asks the Sunrise-Sunset API with
            ``timeout_seconds``.
        cache_seconds: How long an answer or a failure is kept.
        timeout_seconds: Seconds before a request of the default fetchers
            is given up.
        clock: Seconds for the cache, ``time.monotonic`` by default.
    """

    def __init__(
        self,
        sources: Sources,
        lang: Lang,
        fetch_weather_at: Callable[[float, float], Awaitable[WeatherData]] | None = None,
        fetch_sun_at: Callable[[float, float], Awaitable[SunTimes]] | None = None,
        cache_seconds: float = DEFAULT_CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.sources = sources
        self.lang = lang
        self._fetchers: dict[str, Callable[[float, float], Awaitable[Any]]] = {
            "weather": fetch_weather_at or partial(fetch_weather, timeout=timeout_seconds),
            "sun": fetch_sun_at or partial(fetch_sun_times, timeout=timeout_seconds),
        }
        self.cache_seconds = cache_seconds
        self._clock = clock
        self._cache: dict[tuple[str, Position], tuple[float, Any]] = {}
        self._pending: dict[tuple[str, Position], asyncio.Task[None]] = {}

    @property
    def enabled(self) -> bool:
        """Whether the game turns on daylight or weather."""
        return self.sources.daylight or self.sources.weather

    def line(self, lat: float | None, lon: float | None) -> str:
        """The ambient line now, from what is cached; starts any fetch that is due.

        Args:
            lat: The players' latitude, or None.
            lon: The players' longitude, or None.

        Returns:
            The language package's ``prompt.ambient.line`` with the daylight
            phase and the weather that are on and known, or an empty string.
        """
        if not self.enabled:
            return ""
        position = rounded(lat, lon) if lat is not None and lon is not None else None
        parts: list[str] = []
        if self.sources.daylight:
            sun = self._cached("sun", position) if position is not None else None
            parts.append(self.lang.text(f"prompt.ambient.{self._phase(sun)}"))
        if self.sources.weather and position is not None:
            weather = self._cached("weather", position)
            if weather is not None:
                parts.append(self._describe(weather))
        if not parts:
            return ""
        return self.lang.text("prompt.ambient.line", parts=self.lang.pack.list_join.sep.join(parts))

    async def settle(self) -> None:
        """Wait for every fetch that has been started; for tests and shutdown."""
        while self._pending:
            await asyncio.gather(*self._pending.values(), return_exceptions=True)

    def _phase(self, sun: SunTimes | None) -> str:
        """The daylight phase: from sun times when known, else from the local clock."""
        phases = self.sources.phases
        if sun is not None:
            return phase_from_sun(utc_now(), sun, phases)
        return phase_from_clock(local_hour(), phases)

    def _describe(self, weather: WeatherData) -> str:
        """The weather in the language's words."""
        words = self.lang.pack.weather
        condition = words.codes.get(weather.weather_code)
        if condition is None:
            condition = self.lang.text("prompt.ambient.unknown_weather")
        speed = round(weather.wind_ms)
        if weather.wind_ms >= words.strong_wind_ms:
            wind = self.lang.text("prompt.ambient.wind_strong", speed=speed)
        elif weather.wind_ms >= words.light_wind_ms:
            wind = self.lang.text("prompt.ambient.wind_light")
        else:
            wind = ""
        return self.lang.text(
            "prompt.ambient.weather",
            condition=condition, temperature=f"{weather.temperature_c:.0f}", wind=wind,
        )

    def _cached(self, kind: str, position: Position) -> Any:
        """The cached answer, or None; a missing or stale one starts a fetch."""
        key = (kind, position)
        entry = self._cache.get(key)
        if entry is None or self._clock() - entry[0] >= self.cache_seconds:
            self._start(key)
        return entry[1] if entry is not None else None

    def _start(self, key: tuple[str, Position]) -> None:
        """Start a background fetch unless one is already running for the key."""
        if key in self._pending:
            return
        task = asyncio.get_running_loop().create_task(self._fetch(key))
        self._pending[key] = task
        task.add_done_callback(lambda _: self._pending.pop(key, None))

    async def _fetch(self, key: tuple[str, Position]) -> None:
        """Fetch one answer into the cache; a failure is a warning and caches nothing."""
        kind, (lat, lon) = key
        try:
            value = await self._fetchers[kind](lat, lon)
        except Exception as exc:  # noqa: BLE001, any failure of an outside service is a warning
            logger.warning("Ambient %s at %s,%s failed: %s", kind, lat, lon, exc)
            value = None
        self._cache[key] = (self._clock(), value)
