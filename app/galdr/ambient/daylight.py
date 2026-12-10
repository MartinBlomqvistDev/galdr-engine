"""The daylight phase, from sunrise and sunset at a position or from the local clock.

Sunrise and sunset come from the Sunrise-Sunset API (https://sunrise-sunset.org/api,
free, no key). Without a position, or before the times have been fetched,
the phase is read from the local clock. Where each phase begins is game
data (``sources.phases``); the phase's words come from the language package
(``prompt.ambient.<phase>``).
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from galdr.pkg.schemas import DaylightPhases

API_URL = "https://api.sunrise-sunset.org/json"

PHASES: tuple[str, ...] = ("night", "dawn", "morning", "midday", "afternoon", "dusk")


@dataclass(frozen=True)
class SunTimes:
    """Sunrise and sunset at a position, in UTC."""

    sunrise: datetime
    sunset: datetime


def utc_now() -> datetime:
    """The current time in UTC."""
    return datetime.now(UTC)


def local_hour() -> int:
    """The hour of the local clock."""
    return datetime.now().hour


async def fetch_sun_times(lat: float, lon: float, timeout: float) -> SunTimes:
    """Fetch today's sunrise and sunset at a position.

    Args:
        lat: Latitude, already rounded by the caller.
        lon: Longitude, already rounded by the caller.
        timeout: Seconds before the request is given up (the runtime
            profile's ``ambient.timeout_seconds``).

    Returns:
        The times in UTC.

    Raises:
        Exception: The request failed or the answer is not usable.
    """
    params = urllib.parse.urlencode({"lat": lat, "lng": lon, "formatted": 0})
    url = f"{API_URL}?{params}"

    def fetch() -> dict:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode())

    data = await asyncio.to_thread(fetch)
    if data.get("status") != "OK":
        raise ValueError(f"the sunrise API answered {data.get('status')!r}")
    results = data["results"]
    return SunTimes(
        sunrise=datetime.fromisoformat(results["sunrise"]),
        sunset=datetime.fromisoformat(results["sunset"]),
    )


def phase_from_sun(now: datetime, sun: SunTimes, phases: DaylightPhases) -> str:
    """The phase at a moment, from sunrise and sunset.

    Args:
        now: The moment, in UTC.
        sun: Sunrise and sunset.
        phases: Where each phase begins.

    Returns:
        One of ``PHASES``.
    """
    twilight = timedelta(minutes=phases.twilight_minutes)
    if now < sun.sunrise - twilight:
        return "night"
    if now < sun.sunrise + twilight:
        return "dawn"
    if now < sun.sunrise + timedelta(hours=phases.morning_hours):
        return "morning"
    if now < sun.sunset - timedelta(hours=phases.afternoon_hours):
        return "midday"
    if now < sun.sunset - twilight:
        return "afternoon"
    if now < sun.sunset + twilight:
        return "dusk"
    return "night"


def phase_from_clock(hour: int, phases: DaylightPhases) -> str:
    """The phase at an hour of the local clock.

    Args:
        hour: The hour, 0 to 23.
        phases: The hour each phase begins at, under ``clock``.

    Returns:
        One of ``PHASES``.
    """
    clock = phases.clock
    if hour < clock.dawn:
        return "night"
    if hour < clock.morning:
        return "dawn"
    if hour < clock.midday:
        return "morning"
    if hour < clock.afternoon:
        return "midday"
    if hour < clock.dusk:
        return "afternoon"
    if hour < clock.night:
        return "dusk"
    return "night"
