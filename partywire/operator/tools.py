"""Explicit, schema-validated tools available to the telephone operator."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from partywire.config import PartyWireConfig
from partywire.operator.config import DirectoryEntry, OperatorConfig, ServiceDestination
from partywire.services.weather import JsonCache, format_weather_summary


ToolExecutor = Callable[[dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]]


@dataclass(frozen=True)
class ToolResult:
    success: bool
    data: dict[str, Any] | None = None
    error: str | None = None
    terminal: bool = False

    def as_dict(self) -> dict[str, Any]:
        if self.success:
            return {"success": True, **(self.data or {})}
        return {"success": False, "error": self.error or "The tool failed."}


@dataclass(frozen=True)
class OperatorTool:
    name: str
    description: str
    parameters: dict[str, Any]
    execute: ToolExecutor
    side_effecting: bool = False

    def realtime_definition(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    def __init__(
        self, tools: list[OperatorTool], logger: logging.Logger | None = None
    ) -> None:
        self._tools = {tool.name: tool for tool in tools}
        self._logger = logger or logging.getLogger("partywire.operator.tools")
        if len(self._tools) != len(tools):
            raise ValueError("Operator tool names must be unique")

    @property
    def definitions(self) -> list[dict[str, Any]]:
        return [tool.realtime_definition() for tool in self._tools.values()]

    async def execute(self, name: str, raw_arguments: str | Mapping[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(False, error="That Party Wire tool is not available.")
        try:
            if isinstance(raw_arguments, str):
                arguments = json.loads(raw_arguments or "{}")
            else:
                arguments = dict(raw_arguments)
        except (json.JSONDecodeError, TypeError, ValueError):
            return ToolResult(False, error="The tool arguments were not valid JSON.")
        validation_error = _validate_arguments(tool.parameters, arguments)
        if validation_error:
            return ToolResult(False, error=validation_error)
        try:
            result = tool.execute(arguments)
            if inspect.isawaitable(result):
                result = await result
            if not isinstance(result, dict):
                raise TypeError("Tool executor did not return a mapping")
            terminal = bool(result.pop("_terminal", False))
            return ToolResult(True, data=result, terminal=terminal)
        except ToolFailure as exc:
            return ToolResult(False, error=str(exc))
        except Exception:
            self._logger.exception("Operator tool executor failed tool=%s", name)
            return ToolResult(False, error="The Party Wire action failed unexpectedly.")


class ToolFailure(RuntimeError):
    """A safe, caller-facing tool failure."""


def _validate_arguments(schema: Mapping[str, Any], value: Any) -> str | None:
    if schema.get("type") != "object" or not isinstance(value, dict):
        return "Tool arguments must be an object."
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    missing = [name for name in required if name not in value]
    if missing:
        return f"Missing required argument: {missing[0]}."
    if schema.get("additionalProperties") is False:
        extras = set(value) - set(properties)
        if extras:
            return f"Unexpected argument: {sorted(extras)[0]}."
    for name, item in value.items():
        item_schema = properties.get(name, {})
        if item_schema.get("type") == "string":
            if not isinstance(item, str) or not item.strip():
                return f"Argument {name} must be a non-empty string."
            if "maxLength" in item_schema and len(item) > int(item_schema["maxLength"]):
                return f"Argument {name} is too long."
            if "enum" in item_schema and item not in item_schema["enum"]:
                return f"Argument {name} is not an allowed value."
    return None


def _empty_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "additionalProperties": False}


def _name_schema(field: str, description: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            field: {"type": "string", "description": description, "maxLength": 80}
        },
        "required": [field],
        "additionalProperties": False,
    }


def _resolve_directory(
    entries: tuple[DirectoryEntry, ...], requested: str
) -> DirectoryEntry | None:
    key = requested.strip().casefold()
    for entry in entries:
        if key in {entry.name.casefold(), *(alias.casefold() for alias in entry.aliases)}:
            return entry
    return None


def _resolve_service(
    services: tuple[ServiceDestination, ...], requested: str
) -> ServiceDestination | None:
    key = requested.strip().casefold()
    for service in services:
        if key in {
            service.key.casefold(),
            service.name.casefold(),
            *(alias.casefold() for alias in service.aliases),
        }:
            return service
    return None


class CallActions:
    """Narrow side-effect boundary used by operator tools."""

    def __init__(self, call_id: str, config: OperatorConfig, client: Any) -> None:
        self.call_id = call_id
        self.config = config
        self.client = client
        self.state = "active"

    async def refer(self, extension: str) -> None:
        await self.client.refer_call(self.call_id, self.config.target_uri(extension))
        self.state = "transferred"

    async def hangup(self) -> None:
        await self.client.hangup_call(self.call_id)
        self.state = "hung_up"


def build_tool_registry(
    *,
    config: PartyWireConfig,
    operator: OperatorConfig,
    actions: CallActions,
    logger: logging.Logger,
) -> ToolRegistry:
    async def list_directory(_: dict[str, Any]) -> dict[str, Any]:
        return {
            "people": [
                {"name": entry.name, "aliases": list(entry.aliases)}
                for entry in operator.directory
            ]
        }

    async def connect_person(arguments: dict[str, Any]) -> dict[str, Any]:
        entry = _resolve_directory(operator.directory, arguments["person"])
        if entry is None:
            raise ToolFailure("That person is not in the Party Wire directory.")
        logger.info("Transferring call to person=%s", entry.name)
        try:
            await actions.refer(entry.extension)
        except Exception as exc:
            logger.warning("Person REFER failed person=%s error=%s", entry.name, exc)
            raise ToolFailure("I couldn't put that call through.") from exc
        return {"transferred": True, "person": entry.name, "_terminal": True}

    async def list_services(_: dict[str, Any]) -> dict[str, Any]:
        return {
            "services": [
                {"id": service.key, "name": service.name} for service in operator.services
            ]
        }

    async def connect_service(arguments: dict[str, Any]) -> dict[str, Any]:
        destination = _resolve_service(operator.services, arguments["service"])
        if destination is None:
            raise ToolFailure("That Party Wire service is not available.")
        logger.info("Transferring call to service=%s", destination.key)
        try:
            await actions.refer(destination.extension)
        except Exception as exc:
            logger.warning(
                "Service REFER failed service=%s error=%s", destination.key, exc
            )
            raise ToolFailure("I couldn't connect that Party Wire service.") from exc
        return {"transferred": True, "service": destination.name, "_terminal": True}

    async def get_weather(_: dict[str, Any]) -> dict[str, Any]:
        weather = next((item for item in operator.services if item.key == "weather"), None)
        if weather is None:
            raise ToolFailure("The Party Wire weather service is not available.")
        cached = JsonCache(config.system.temp_dir / "weather.json").read()
        if cached is None:
            raise ToolFailure("The local weather report is not available right now.")
        try:
            text = format_weather_summary(
                cached["data"], datetime.now(ZoneInfo(config.system.timezone))
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolFailure("The local weather report could not be read.") from exc
        return {"summary": text, "source": "Party Wire local weather cache"}

    async def hangup(_: dict[str, Any]) -> dict[str, Any]:
        try:
            await actions.hangup()
        except Exception as exc:
            logger.warning("Call hangup failed error=%s", exc)
            raise ToolFailure("I couldn't end the call cleanly.") from exc
        return {"hung_up": True, "_terminal": True}

    return ToolRegistry(
        [
            OperatorTool(
                "list_directory",
                "List people the operator is allowed to connect callers to. Extensions are intentionally hidden.",
                _empty_schema(),
                list_directory,
            ),
            OperatorTool(
                "connect_person",
                "Transfer the active call to one known person from the Party Wire directory.",
                _name_schema("person", "A name or alias returned by list_directory."),
                connect_person,
                side_effecting=True,
            ),
            OperatorTool(
                "list_services",
                "List currently enabled telephone services that the operator may connect callers to.",
                _empty_schema(),
                list_services,
            ),
            OperatorTool(
                "connect_service",
                "Transfer the active call to one enabled Party Wire telephone service.",
                _name_schema("service", "A service ID or name returned by list_services."),
                connect_service,
                side_effecting=True,
            ),
            OperatorTool(
                "get_weather",
                "Read the existing locally cached Party Wire weather summary without making a new network request.",
                _empty_schema(),
                get_weather,
            ),
            OperatorTool(
                "hangup",
                "End the active operator call after a brief spoken closing.",
                _empty_schema(),
                hangup,
                side_effecting=True,
            ),
        ],
        logger=logger,
    )
