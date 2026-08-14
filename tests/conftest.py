from __future__ import annotations

from pathlib import Path

import pytest

from partywire.config import PartyWireConfig, SystemConfig, TTSConfig


@pytest.fixture
def app_config(tmp_path: Path) -> PartyWireConfig:
    return PartyWireConfig(
        system=SystemConfig(
            timezone="America/New_York",
            temp_dir=tmp_path / "cache",
            audio_dir=tmp_path / "audio" / "generated",
            static_audio_dir=tmp_path / "audio" / "static",
            log_dir=tmp_path / "logs",
            media_dir=tmp_path / "media",
        ),
        tts=TTSConfig(provider="espeak-ng", voice="en-us", rate=150),
        services={
            "weather": {
                "enabled": True,
                "latitude": 0.0,
                "longitude": 0.0,
                "units": "fahrenheit",
                "cache_seconds": 300,
            },
            "jokes": {
                "enabled": True,
                "provider": "jokeapi",
                "minimum_library_size": 50,
                "recent_exclusion_count": 10,
                "intro_text": "Here's your joke.",
                "lead_in_seconds": 0.4,
                "intro_pause_seconds": 0.7,
                "punchline_pause_seconds": 1.5,
                "outro_text": "Thanks for calling Party Wire.",
                "outro_pause_seconds": 0.8,
                "closing_pause_seconds": 0.6,
            },
            "podcasts": {
                "enabled": True,
                "recent_exclusion_count": 2,
                "multi_show_mode": "menu",
                "default_show": "wow-in-the-world",
                "shows": {
                    "wow-in-the-world": {
                        "enabled": True,
                        "name": "Wow in the World",
                        "menu_digit": 1,
                        "direct_extension": 614,
                        "feed_url": "https://rss.art19.com/wow-in-the-world",
                        "cache_episode_count": 3,
                        "keep_source_audio": False,
                        "max_media_bytes": 250000000,
                        "include_title_patterns": [".*"],
                        "exclude_title_patterns": ["^Trailer"],
                    }
                },
            },
        },
        source_path=tmp_path / "config" / "services.yaml",
    )
