"""Open-Meteo weather and local time telephone service."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from partywire import __version__
from partywire.audio import AudioPublisher
from partywire.config import ConfigurationError, PartyWireConfig
from partywire.service import Service, ServiceUnavailableError


OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
MAX_RESPONSE_BYTES = 1_000_000


WEATHER_CODE_PHRASES = {
    0: "clear skies",
    1: "mostly clear skies",
    2: "partly cloudy skies",
    3: "overcast skies",
    45: "fog",
    48: "freezing fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "light freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light rain showers",
    81: "rain showers",
    82: "heavy rain showers",
    85: "light snow showers",
    86: "snow showers",
    95: "thunderstorms",
    96: "thunderstorms with hail",
    99: "strong thunderstorms with hail",
}


def weather_code_phrase(code: Any) -> str:
    try:
        numeric_code = int(code)
    except (TypeError, ValueError):
        return "unsettled weather"
    return WEATHER_CODE_PHRASES.get(numeric_code, "unsettled weather")


class JsonCache:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock

    def read(self) -> dict[str, Any] | None:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError):
            return None
        if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
            return None
        try:
            float(value["fetched_at"])
        except (KeyError, TypeError, ValueError):
            return None
        return value

    def is_fresh(self, cached: dict[str, Any] | None, max_age_seconds: int) -> bool:
        if not cached:
            return False
        try:
            age = self.clock() - float(cached["fetched_at"])
        except (KeyError, TypeError, ValueError):
            return False
        return 0 <= age < max_age_seconds

    def write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"fetched_at": self.clock(), "data": data}
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary_path, 0o640)
            os.replace(temporary_path, self.path)
        finally:
            temporary_path.unlink(missing_ok=True)


class OpenMeteoClient:
    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()

    def fetch(self, *, latitude: float, longitude: float, units: str, timezone: str) -> dict[str, Any]:
        params = {
            "latitude": latitude,
            "longitude": longitude,
            "temperature_unit": units,
            "timezone": timezone,
            "forecast_days": 1,
            "current": "temperature_2m,weather_code",
            "daily": (
                "weather_code,temperature_2m_max,temperature_2m_min,"
                "precipitation_probability_max"
            ),
        }
        headers = {
            "User-Agent": f"PartyWire/{__version__} (+local telephone weather service)"
        }
        response = self.session.get(
            OPEN_METEO_URL,
            params=params,
            headers=headers,
            timeout=(3.05, 8),
            stream=True,
        )
        try:
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_RESPONSE_BYTES:
                raise ValueError("Open-Meteo response exceeds size limit")

            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=16_384):
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise ValueError("Open-Meteo response exceeds size limit")
                chunks.append(chunk)
            data = json.loads(b"".join(chunks))
        finally:
            response.close()
        if not isinstance(data, dict) or not isinstance(data.get("current"), dict):
            raise ValueError("Open-Meteo response is missing current weather")
        if not isinstance(data.get("daily"), dict):
            raise ValueError("Open-Meteo response is missing daily forecast")
        return data


def _first(daily: dict[str, Any], key: str) -> Any:
    value = daily.get(key)
    if not isinstance(value, list) or not value:
        return None
    return value[0]


def _whole_degrees(value: Any) -> int:
    if value is None:
        raise ValueError("Weather response is missing a temperature")
    return int(round(float(value)))


def _greeting(now: datetime) -> str:
    if 5 <= now.hour < 12:
        return "Good morning."
    if 12 <= now.hour < 17:
        return "Good afternoon."
    if 17 <= now.hour < 22:
        return "Good evening."
    return "Hello."


def format_weather_summary(data: dict[str, Any], now: datetime) -> str:
    """Format cached weather data without the dialplan's live-time lead-in."""
    current = data.get("current", {})
    daily = data.get("daily", {})
    if not isinstance(current, dict) or not isinstance(daily, dict):
        raise ValueError("Weather data has an invalid shape")

    temperature = _whole_degrees(current.get("temperature_2m"))
    high = _whole_degrees(_first(daily, "temperature_2m_max"))
    low = _whole_degrees(_first(daily, "temperature_2m_min"))
    current_condition = weather_code_phrase(current.get("weather_code"))
    forecast_condition = weather_code_phrase(_first(daily, "weather_code"))
    precipitation = _first(daily, "precipitation_probability_max")

    parts = [
        _greeting(now),
        f"The current temperature is {temperature} degrees with {current_condition}.",
        f"Today's high is {high} degrees and the low is {low}.",
    ]
    if precipitation is not None:
        chance = max(0, min(100, int(round(float(precipitation)))))
        uses_an = chance in {8, 11, 18} or 80 <= chance <= 89
        article = "an" if uses_an else "a"
        parts.append(f"There is {article} {chance} percent chance of precipitation.")
    if forecast_condition != current_condition:
        parts.append(f"Expect {forecast_condition} for the rest of today.")
    return " ".join(parts)


def format_weather_announcement(data: dict[str, Any], now: datetime) -> str:
    # The dialplan appends the exact time with SayUnixTime when the call is
    # answered. Keeping only the lead-in here lets weather remain cached
    # without making the spoken clock stale.
    return f"{format_weather_summary(data, now)} The current time is"


class WeatherService(Service):
    name = "weather"
    output_filename = "weather.ulaw"
    failure_text = (
        "The Party Wire weather service is temporarily unavailable. "
        "Please try again later."
    )

    def __init__(
        self,
        config: PartyWireConfig,
        publisher: AudioPublisher | None,
        logger: logging.Logger,
        client: OpenMeteoClient | None = None,
        clock: Callable[[], float] = time.time,
        now_factory: Callable[[ZoneInfo], datetime] | None = None,
    ) -> None:
        super().__init__(config, publisher, logger)
        self.client = client or OpenMeteoClient()
        self.clock = clock
        self.now_factory = now_factory or (lambda timezone: datetime.now(timezone))
        self.cache = JsonCache(config.system.temp_dir / "weather.json", clock=clock)
        self._validate_settings()

    def _validate_settings(self) -> None:
        bounds = {"latitude": (-90.0, 90.0), "longitude": (-180.0, 180.0)}
        for key, (minimum, maximum) in bounds.items():
            if key not in self.settings:
                raise ConfigurationError(f"services.weather.{key} is required")
            try:
                value = float(self.settings[key])
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(f"services.weather.{key} must be numeric") from exc
            if not minimum <= value <= maximum:
                raise ConfigurationError(
                    f"services.weather.{key} must be between {minimum:g} and {maximum:g}"
                )
        if not isinstance(self.settings.get("enabled", False), bool):
            raise ConfigurationError("services.weather.enabled must be true or false")
        units = str(self.settings.get("units", "fahrenheit"))
        if units not in {"fahrenheit", "celsius"}:
            raise ConfigurationError("services.weather.units must be fahrenheit or celsius")
        try:
            cache_seconds = int(self.settings.get("cache_seconds", 300))
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("services.weather.cache_seconds must be an integer") from exc
        if cache_seconds < 0:
            raise ConfigurationError("services.weather.cache_seconds cannot be negative")
        try:
            ZoneInfo(self.config.system.timezone)
        except ZoneInfoNotFoundError as exc:
            raise ConfigurationError(
                f"Unknown system timezone: {self.config.system.timezone}"
            ) from exc

    def _weather_data(self, *, force: bool) -> dict[str, Any]:
        cached = self.cache.read()
        max_age = int(self.settings.get("cache_seconds", 300))
        if not force and self.cache.is_fresh(cached, max_age):
            self.logger.info("Using fresh weather cache")
            return cached["data"]

        self.logger.info("Requesting weather data from Open-Meteo")
        try:
            data = self.client.fetch(
                latitude=float(self.settings["latitude"]),
                longitude=float(self.settings["longitude"]),
                units=str(self.settings.get("units", "fahrenheit")),
                timezone=self.config.system.timezone,
            )
        except Exception as exc:
            if cached:
                age = max(0, int(self.clock() - float(cached["fetched_at"])))
                self.logger.warning(
                    "Open-Meteo request failed; using stale cache (%s seconds old): %s",
                    age,
                    exc,
                )
                return cached["data"]
            raise ServiceUnavailableError(
                f"Open-Meteo request failed and no cache is available: {exc}"
            ) from exc

        self.logger.info("Open-Meteo request succeeded")
        try:
            self.cache.write(data)
            self.logger.info("Weather cache updated")
        except OSError as exc:
            self.logger.warning("Could not update weather cache; using live response: %s", exc)
        return data

    def generate_text(self, *, force: bool = False) -> str:
        data = self._weather_data(force=force)
        timezone = ZoneInfo(self.config.system.timezone)
        try:
            return format_weather_announcement(data, self.now_factory(timezone))
        except (TypeError, ValueError, KeyError) as exc:
            raise ServiceUnavailableError(f"Weather data could not be formatted: {exc}") from exc
