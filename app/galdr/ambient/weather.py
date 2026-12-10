"""Weather from Open-Meteo: free, no API key, EU servers.

The answer's WMO weather code, temperature and wind are put into words by the
language package (``weather.codes``, ``prompt.ambient.weather`` and the wind
lines with their thresholds).
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

API_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass(frozen=True)
class WeatherData:
    """The current weather at a position.

    Attributes:
        weather_code: The WMO weather code (https://open-meteo.com/en/docs).
        temperature_c: The temperature in degrees Celsius.
        wind_ms: The wind speed in metres per second.
    """

    weather_code: int
    temperature_c: float
    wind_ms: float


async def fetch_weather(lat: float, lon: float, timeout: float) -> WeatherData:
    """Fetch the current weather at a position.

    Args:
        lat: Latitude, already rounded by the caller.
        lon: Longitude, already rounded by the caller.
        timeout: Seconds before the request is given up (the runtime
            profile's ``ambient.timeout_seconds``).

    Returns:
        The weather.

    Raises:
        Exception: The request failed or the answer is not usable.
    """
    params = urllib.parse.urlencode({
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,weather_code,wind_speed_10m",
        "wind_speed_unit": "ms",
        "timezone": "auto",
    })
    url = f"{API_URL}?{params}"

    def fetch() -> dict:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode())

    data = await asyncio.to_thread(fetch)
    current = data["current"]
    return WeatherData(
        weather_code=int(current["weather_code"]),
        temperature_c=float(current["temperature_2m"]),
        wind_ms=float(current["wind_speed_10m"]),
    )
