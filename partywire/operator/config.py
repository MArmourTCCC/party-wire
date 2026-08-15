"""Validated configuration for the Party Wire operator."""

from __future__ import annotations

import os
import re
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from partywire.catalog import TELEPHONE_SERVICES
from partywire.config import ConfigurationError, PartyWireConfig


_EXTENSION_RE = re.compile(r"^[0-9A-Da-d*#]{1,12}$")
_TARGET_URI_RE = re.compile(
    r"^sips?:[0-9A-Da-d*#]+@[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:;[A-Za-z0-9=._-]+)*$"
)


@dataclass(frozen=True)
class DirectoryEntry:
    name: str
    aliases: tuple[str, ...]
    extension: str


@dataclass(frozen=True)
class ServiceDestination:
    key: str
    name: str
    aliases: tuple[str, ...]
    extension: str


@dataclass(frozen=True)
class OperatorConfig:
    enabled: bool
    name: str
    api_key: str
    project_id: str
    webhook_secret: str
    sip_secret: str
    model: str
    voice: str | None
    bind_host: str
    bind_port: int
    webhook_path: str
    refer_uri_template: str
    prompt_path: Path
    max_call_seconds: int
    directory: tuple[DirectoryEntry, ...]
    services: tuple[ServiceDestination, ...]

    def target_uri(self, extension: str) -> str:
        if not _EXTENSION_RE.fullmatch(extension):
            raise ConfigurationError("Operator destination extension is invalid")
        uri = self.refer_uri_template.format(extension=extension)
        if not _TARGET_URI_RE.fullmatch(uri):
            raise ConfigurationError("Operator REFER URI template produced an invalid SIP URI")
        return uri


def _environment_bool(name: str, fallback: Any) -> bool:
    value = os.environ.get(name)
    if value is None:
        if isinstance(fallback, bool):
            return fallback
        value = str(fallback)
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true or false")


def _required_environment(name: str, *, enabled: bool) -> str:
    value = os.environ.get(name, "").strip()
    if enabled and not value:
        raise ConfigurationError(f"{name} is required when the operator is enabled")
    return value


def _validate_extension(value: Any, field: str) -> str:
    extension = str(value).strip()
    if not _EXTENSION_RE.fullmatch(extension):
        raise ConfigurationError(f"{field} must be a 1-12 character internal extension")
    return extension


def _aliases(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ConfigurationError(f"{field} must be a list of non-empty strings")
    return tuple(item.strip() for item in value)


def _directory(settings: Mapping[str, Any]) -> tuple[DirectoryEntry, ...]:
    raw_entries = settings.get("directory", [])
    if not isinstance(raw_entries, list):
        raise ConfigurationError("services.operator.directory must be a list")
    entries: list[DirectoryEntry] = []
    lookup_names: set[str] = set()
    for index, raw in enumerate(raw_entries):
        field = f"services.operator.directory[{index}]"
        if not isinstance(raw, dict):
            raise ConfigurationError(f"{field} must be a mapping")
        name = str(raw.get("name", "")).strip()
        if not name:
            raise ConfigurationError(f"{field}.name is required")
        aliases = _aliases(raw.get("aliases"), f"{field}.aliases")
        extension = _validate_extension(raw.get("extension", ""), f"{field}.extension")
        for label in (name, *aliases):
            key = label.casefold()
            if key in lookup_names:
                raise ConfigurationError(f"Duplicate operator directory name or alias: {label}")
            lookup_names.add(key)
        entries.append(DirectoryEntry(name=name, aliases=aliases, extension=extension))
    return tuple(entries)


def _services(config: PartyWireConfig) -> tuple[ServiceDestination, ...]:
    destinations: list[ServiceDestination] = []
    lookup_names: set[str] = set()
    for definition in TELEPHONE_SERVICES:
        settings = config.services.get(definition.key)
        if not settings or not settings.get("enabled", False):
            continue
        extension = settings.get("extension")
        if extension is None:
            continue
        name = str(settings.get("operator_name", definition.name)).strip()
        if not name:
            raise ConfigurationError(f"services.{definition.key}.operator_name cannot be empty")
        destination = ServiceDestination(
            key=definition.key,
            name=name,
            aliases=definition.aliases,
            extension=_validate_extension(extension, f"services.{definition.key}.extension"),
        )
        labels = {
            label.casefold(): label
            for label in (destination.key, destination.name, *destination.aliases)
        }
        for lookup, label in labels.items():
            if lookup in lookup_names:
                raise ConfigurationError(f"Duplicate operator service name or alias: {label}")
            lookup_names.add(lookup)
        destinations.append(destination)
    return tuple(destinations)


def _validate_refer_template(value: Any) -> str:
    template = str(value or "").strip()
    fields = [field for _, field, _, _ in string.Formatter().parse(template) if field]
    if fields != ["extension"]:
        raise ConfigurationError(
            "services.operator.refer_uri_template must contain exactly one {extension} field"
        )
    try:
        candidate = template.format(extension="610")
    except (KeyError, ValueError) as exc:
        raise ConfigurationError("Invalid services.operator.refer_uri_template") from exc
    if not _TARGET_URI_RE.fullmatch(candidate):
        raise ConfigurationError(
            "services.operator.refer_uri_template must produce a restricted sip: or sips: URI"
        )
    return template


def load_operator_config(config: PartyWireConfig) -> OperatorConfig:
    settings = config.services.get("operator", {})
    if not isinstance(settings, dict):
        raise ConfigurationError("services.operator must be a mapping")
    enabled = _environment_bool(
        "PARTYWIRE_OPERATOR_ENABLED", settings.get("enabled", False)
    )
    name = str(settings.get("name", "Mabel")).strip()
    if (
        not name
        or len(name) > 40
        or not all(character.isalnum() or character in " .'-" for character in name)
    ):
        raise ConfigurationError(
            "services.operator.name must be 1-40 letters, numbers, spaces, periods, apostrophes, or hyphens"
        )
    model = os.environ.get(
        "OPENAI_REALTIME_MODEL", str(settings.get("model", "gpt-realtime-2.1-mini"))
    ).strip()
    if not model:
        raise ConfigurationError("OPENAI_REALTIME_MODEL cannot be empty")
    voice = os.environ.get(
        "OPENAI_REALTIME_VOICE", str(settings.get("voice", ""))
    ).strip()
    try:
        bind_port = int(settings.get("bind_port", 8080))
        max_call_seconds = int(settings.get("max_call_seconds", 900))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("Operator port and timeout settings must be integers") from exc
    if not 1 <= bind_port <= 65535:
        raise ConfigurationError("services.operator.bind_port must be from 1 through 65535")
    if not 30 <= max_call_seconds <= 3600:
        raise ConfigurationError("services.operator.max_call_seconds must be from 30 through 3600")
    webhook_path = str(settings.get("webhook_path", "/api/openai/realtime/webhook"))
    if not webhook_path.startswith("/") or "?" in webhook_path or "#" in webhook_path:
        raise ConfigurationError("services.operator.webhook_path must be an absolute URL path")
    prompt_setting = settings.get(
        "prompt_path", Path(__file__).with_name("prompts") / "operator.txt"
    )
    prompt_path = Path(str(prompt_setting)).expanduser()
    if not prompt_path.is_absolute():
        prompt_path = (config.source_path.parent.parent / prompt_path).resolve()
    api_key = _required_environment("OPENAI_API_KEY", enabled=enabled)
    project_id = _required_environment("OPENAI_PROJECT_ID", enabled=enabled)
    webhook_secret = _required_environment("OPENAI_WEBHOOK_SECRET", enabled=enabled)
    sip_secret = _required_environment("PARTYWIRE_OPERATOR_SIP_SECRET", enabled=enabled)
    if enabled and not project_id.startswith("proj_"):
        raise ConfigurationError("OPENAI_PROJECT_ID must start with proj_")
    if enabled and len(sip_secret) < 32:
        raise ConfigurationError("PARTYWIRE_OPERATOR_SIP_SECRET must be at least 32 characters")
    bind_host = str(settings.get("bind_host", "127.0.0.1")).strip()
    if not bind_host:
        raise ConfigurationError("services.operator.bind_host cannot be empty")
    refer_uri_template = _validate_refer_template(
        settings.get("refer_uri_template", "sip:{extension}@pbx.example.invalid")
    )
    if enabled and "example.invalid" in refer_uri_template.casefold():
        raise ConfigurationError(
            "services.operator.refer_uri_template still contains the deployment placeholder"
        )
    return OperatorConfig(
        enabled=enabled,
        name=name,
        api_key=api_key,
        project_id=project_id,
        webhook_secret=webhook_secret,
        sip_secret=sip_secret,
        model=model,
        voice=voice or None,
        bind_host=bind_host,
        bind_port=bind_port,
        webhook_path=webhook_path,
        refer_uri_template=refer_uri_template,
        prompt_path=prompt_path,
        max_call_seconds=max_call_seconds,
        directory=_directory(settings),
        services=_services(config),
    )
