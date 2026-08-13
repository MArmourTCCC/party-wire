from __future__ import annotations

from pathlib import Path

import pytest

from partywire.config import ConfigurationError, load_config


def test_deployment_configuration_is_ignored_but_example_is_tracked() -> None:
    ignores = Path(".gitignore").read_text(encoding="utf-8")

    assert "/config/services.yaml" in ignores
    assert Path("config/services.example.yaml").is_file()


def test_loads_configuration_and_expands_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PARTYWIRE_TEST_LATITUDE", "40.5")
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  timezone: America/New_York
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio/generated
  log_dir: {tmp_path}/logs
tts:
  provider: espeak-ng
  voice: en-us
services:
  weather:
    enabled: true
    latitude: ${{PARTYWIRE_TEST_LATITUDE}}
    longitude: 0.0
""",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.system.timezone == "America/New_York"
    assert config.system.temp_dir == tmp_path / "cache"
    assert config.system.media_dir == config_path.parent.parent / "media"
    assert config.service("weather")["latitude"] == "40.5"


def test_rejects_relative_runtime_path(tmp_path: Path) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        """
system:
  timezone: America/New_York
  temp_dir: relative/cache
  audio_dir: /tmp/audio
  log_dir: /tmp/logs
tts:
  provider: espeak-ng
services: {}
""",
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="absolute path"):
        load_config(config_path)


def test_rejects_invalid_tts_rate(tmp_path: Path) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  timezone: America/New_York
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio
  log_dir: {tmp_path}/logs
tts:
  provider: espeak-ng
  rate: very-fast
services: {{}}
""",
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="tts.rate must be an integer"):
        load_config(config_path)


def test_loads_piper_configuration(tmp_path: Path) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  timezone: America/New_York
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio
  log_dir: {tmp_path}/logs
tts:
  provider: piper
  voice: en_US-lessac-medium
  fallback_voice: en_US-lessac-medium
  model_dir: {tmp_path}/voices
  length_scale: 1.1
services: {{}}
""",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.tts.provider == "piper"
    assert config.tts.model_dir == tmp_path / "voices"
    assert config.tts.length_scale == 1.1
    assert config.tts.fallback_voice == "en_US-lessac-medium"


def test_loads_joke_library_configuration(tmp_path: Path) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  timezone: America/New_York
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio
  log_dir: {tmp_path}/logs
tts:
  provider: espeak-ng
services:
  jokes:
    enabled: true
    provider: jokeapi
    minimum_library_size: 50
    recent_exclusion_count: 10
    intro_text: Here's your joke.
    lead_in_seconds: 0.4
    intro_pause_seconds: 0.7
    punchline_pause_seconds: 1.8
    outro_text: Thanks for calling Party Wire.
    outro_pause_seconds: 0.9
    closing_pause_seconds: 0.6
""",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.service("jokes")["provider"] == "jokeapi"
    assert config.service("jokes")["minimum_library_size"] == 50
    assert config.service("jokes")["punchline_pause_seconds"] == 1.8


def test_loads_explicit_media_directory(tmp_path: Path) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  timezone: America/New_York
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio
  media_dir: {tmp_path}/source-media
  log_dir: {tmp_path}/logs
tts:
  provider: espeak-ng
services: {{}}
""",
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.system.media_dir == tmp_path / "source-media"
