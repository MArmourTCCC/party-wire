"""Configuration loading and validation for Party Wire."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml


class ConfigurationError(ValueError):
    """Raised when Party Wire configuration is missing or invalid."""


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True)
class SystemConfig:
    timezone: str
    temp_dir: Path
    audio_dir: Path
    static_audio_dir: Path
    log_dir: Path
    media_dir: Path | None = None


@dataclass(frozen=True)
class TTSConfig:
    provider: str
    voice: str
    rate: int = 150
    model_dir: Path | None = None
    length_scale: float = 1.0
    fallback_voice: str | None = None


@dataclass(frozen=True)
class PartyWireConfig:
    system: SystemConfig
    tts: TTSConfig
    services: dict[str, dict[str, Any]]
    source_path: Path

    def service(self, name: str) -> dict[str, Any]:
        try:
            return self.services[name]
        except KeyError as exc:
            raise ConfigurationError(f"No configuration found for service: {name}") from exc


def _expand_environment(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _expand_environment(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_environment(item) for item in value]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        variable = match.group(1)
        if variable not in os.environ:
            raise ConfigurationError(
                f"Configuration references unset environment variable: {variable}"
            )
        return os.environ[variable]

    return _ENV_PATTERN.sub(replace, value)


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            document = yaml.safe_load(handle) or {}
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Configuration file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid YAML in {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise ConfigurationError(f"Configuration root must be a mapping: {path}")
    return document


def _absolute_path(value: Any, field_name: str) -> Path:
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        raise ConfigurationError(f"{field_name} must be an absolute path")
    return path


def load_config(path: Path | str | None = None) -> PartyWireConfig:
    """Load the main YAML file and an optional secrets overlay."""
    source = Path(path or os.environ.get("PARTYWIRE_CONFIG", "/opt/partywire/config/services.yaml"))
    data = _read_yaml(source)

    secrets_setting = os.environ.get("PARTYWIRE_SECRETS_FILE")
    secrets_path = Path(secrets_setting) if secrets_setting else source.with_name("secrets.yaml")
    if secrets_path.exists():
        data = _deep_merge(data, _read_yaml(secrets_path))
    data = _expand_environment(data)

    system = data.get("system")
    tts = data.get("tts")
    services = data.get("services")
    if not isinstance(system, dict):
        raise ConfigurationError("Missing or invalid 'system' configuration")
    if not isinstance(tts, dict):
        raise ConfigurationError("Missing or invalid 'tts' configuration")
    if not isinstance(services, dict):
        raise ConfigurationError("Missing or invalid 'services' configuration")

    required_system = ("timezone", "temp_dir", "audio_dir", "log_dir")
    missing = [name for name in required_system if not system.get(name)]
    if missing:
        raise ConfigurationError(f"Missing system setting(s): {', '.join(missing)}")

    provider = str(tts.get("provider", "piper")).lower()
    if provider not in {"espeak", "espeak-ng", "piper"}:
        raise ConfigurationError(
            f"Unsupported TTS provider '{provider}'. Supported providers: piper, espeak-ng"
        )
    try:
        rate = int(tts.get("rate", 150))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("tts.rate must be an integer") from exc
    if not 80 <= rate <= 450:
        raise ConfigurationError("tts.rate must be between 80 and 450 words per minute")
    try:
        length_scale = float(tts.get("length_scale", 1.0))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("tts.length_scale must be numeric") from exc
    if not 0.5 <= length_scale <= 2.0:
        raise ConfigurationError("tts.length_scale must be between 0.5 and 2.0")
    model_dir: Path | None = None
    fallback_voice: str | None = None
    if provider == "piper":
        model_dir = _absolute_path(
            tts.get("model_dir", "/opt/partywire/voices"), "tts.model_dir"
        )
        fallback_setting = tts.get("fallback_voice", "en_US-lessac-medium")
        fallback_voice = str(fallback_setting) if fallback_setting else None
    timezone_name = str(system["timezone"])
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigurationError(f"Unknown system timezone: {timezone_name}") from exc

    normalized_services: dict[str, dict[str, Any]] = {}
    for name, settings in services.items():
        if not isinstance(settings, dict):
            raise ConfigurationError(f"services.{name} must be a mapping")
        normalized_services[str(name)] = dict(settings)

    return PartyWireConfig(
        system=SystemConfig(
            timezone=timezone_name,
            temp_dir=_absolute_path(system["temp_dir"], "system.temp_dir"),
            audio_dir=_absolute_path(system["audio_dir"], "system.audio_dir"),
            static_audio_dir=_absolute_path(
                system.get("static_audio_dir", source.parent.parent / "audio" / "static"),
                "system.static_audio_dir",
            ),
            log_dir=_absolute_path(system["log_dir"], "system.log_dir"),
            media_dir=_absolute_path(
                system.get("media_dir", source.parent.parent / "media"),
                "system.media_dir",
            ),
        ),
        tts=TTSConfig(
            provider=provider,
            voice=str(
                tts.get(
                    "voice",
                    "en_US-lessac-medium" if provider == "piper" else "en-us",
                )
            ),
            rate=rate,
            model_dir=model_dir,
            length_scale=length_scale,
            fallback_voice=fallback_voice,
        ),
        services=normalized_services,
        source_path=source,
    )
