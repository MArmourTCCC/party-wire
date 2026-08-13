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
        },
        source_path=tmp_path / "config" / "services.yaml",
    )
