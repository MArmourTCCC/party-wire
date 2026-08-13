from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from partywire.services.weather import (
    JsonCache,
    WeatherService,
    format_weather_announcement,
    weather_code_phrase,
)


SAMPLE_WEATHER = {
    "current": {"temperature_2m": 83.6, "weather_code": 2},
    "daily": {
        "weather_code": [61],
        "temperature_2m_max": [88.2],
        "temperature_2m_min": [70.6],
        "precipitation_probability_max": [30],
    },
}


@pytest.mark.parametrize(
    ("code", "phrase"),
    [
        (0, "clear skies"),
        (2, "partly cloudy skies"),
        (45, "fog"),
        (63, "rain"),
        (75, "heavy snow"),
        (95, "thunderstorms"),
        (999, "unsettled weather"),
        (None, "unsettled weather"),
    ],
)
def test_weather_code_translation(code, phrase) -> None:
    assert weather_code_phrase(code) == phrase


def test_weather_announcement_is_concise_and_natural() -> None:
    now = datetime(2026, 8, 12, 14, 37, tzinfo=ZoneInfo("America/New_York"))

    announcement = format_weather_announcement(SAMPLE_WEATHER, now)

    assert announcement == (
        "Good afternoon. The current temperature is 84 degrees with partly cloudy skies. "
        "Today's high is 88 degrees and the low is 71. "
        "There is a 30 percent chance of precipitation. "
        "Expect light rain for the rest of today. The current time is"
    )
    assert len(announcement.split()) < 60


def test_weather_announcement_uses_correct_article_for_eight_percent() -> None:
    data = {
        **SAMPLE_WEATHER,
        "daily": {
            **SAMPLE_WEATHER["daily"],
            "precipitation_probability_max": [8],
        },
    }
    now = datetime(2026, 8, 12, 10, 13, tzinfo=ZoneInfo("America/New_York"))

    announcement = format_weather_announcement(data, now)

    assert "There is an 8 percent chance of precipitation." in announcement


def test_cache_freshness_logic(tmp_path: Path) -> None:
    cache = JsonCache(tmp_path / "weather.json", clock=lambda: 1_000.0)
    fresh = {"fetched_at": 800.1, "data": SAMPLE_WEATHER}
    stale = {"fetched_at": 700.0, "data": SAMPLE_WEATHER}

    assert cache.is_fresh(fresh, 300)
    assert not cache.is_fresh(stale, 300)
    assert not cache.is_fresh(None, 300)


class FailingClient:
    def fetch(self, **kwargs):
        raise RuntimeError("simulated network outage")


class RecordingClient:
    def __init__(self):
        self.calls = 0

    def fetch(self, **kwargs):
        self.calls += 1
        return SAMPLE_WEATHER


def test_stale_cache_is_used_when_api_fails(app_config, caplog) -> None:
    app_config.system.temp_dir.mkdir(parents=True)
    cache = JsonCache(app_config.system.temp_dir / "weather.json", clock=lambda: 1_000.0)
    cache.write(SAMPLE_WEATHER)
    service = WeatherService(
        app_config,
        publisher=None,
        logger=logging.getLogger("test.weather.stale"),
        client=FailingClient(),
        clock=lambda: 2_000.0,
        now_factory=lambda timezone: datetime(2026, 8, 12, 14, 37, tzinfo=timezone),
    )

    with caplog.at_level(logging.WARNING):
        text = service.generate_text()

    assert "current temperature is 84 degrees" in text
    assert "using stale cache" in caplog.text


def test_fresh_cache_avoids_http_request(app_config) -> None:
    client = RecordingClient()
    app_config.system.temp_dir.mkdir(parents=True)
    JsonCache(app_config.system.temp_dir / "weather.json", clock=lambda: 1_000.0).write(
        SAMPLE_WEATHER
    )
    service = WeatherService(
        app_config,
        publisher=None,
        logger=logging.getLogger("test.weather.fresh"),
        client=client,
        clock=lambda: 1_100.0,
        now_factory=lambda timezone: datetime(2026, 8, 12, 14, 37, tzinfo=timezone),
    )

    assert "current temperature is 84 degrees" in service.generate_text()
    assert client.calls == 0


def test_first_run_outage_returns_failure_announcement(app_config) -> None:
    service = WeatherService(
        app_config,
        publisher=None,
        logger=logging.getLogger("test.weather.first-run-outage"),
        client=FailingClient(),
        clock=lambda: 2_000.0,
    )

    result = service.run(text_only=True)

    assert not result.success
    assert result.text == WeatherService.failure_text


def test_total_outage_preserves_existing_audio(app_config) -> None:
    output_path = app_config.system.audio_dir / "weather.ulaw"
    output_path.parent.mkdir(parents=True)
    output_path.write_bytes(b"known-good-weather")
    service = WeatherService(
        app_config,
        publisher=None,
        logger=logging.getLogger("test.weather.preserve"),
        client=FailingClient(),
        clock=lambda: 2_000.0,
    )

    result = service.run()

    assert not result.success
    assert result.preserved_existing_audio
    assert output_path.read_bytes() == b"known-good-weather"
