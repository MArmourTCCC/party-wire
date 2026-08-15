from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace

from partywire.operator.config import load_operator_config
from partywire.operator.tools import (
    CallActions,
    OperatorTool,
    ToolRegistry,
    build_tool_registry,
)


class FakeClient:
    def __init__(self) -> None:
        self.refers: list[tuple[str, str]] = []
        self.hangups: list[str] = []
        self.fail_refer = False

    async def refer_call(self, call_id: str, target_uri: str) -> None:
        if self.fail_refer:
            raise RuntimeError("private failure")
        self.refers.append((call_id, target_uri))

    async def hangup_call(self, call_id: str) -> None:
        self.hangups.append(call_id)


def _operator(app_config, monkeypatch):
    services = {name: dict(settings) for name, settings in app_config.services.items()}
    for name, extension in (("weather", 610), ("jokes", 611), ("podcasts", 613)):
        services[name]["extension"] = extension
    services["operator"] = {
        "enabled": False,
        "refer_uri_template": "sip:{extension}@pbx.example.test",
        "directory": [
            {"name": "Thomas", "aliases": ["Tom"], "extension": 201},
        ],
    }
    return replace(app_config, services=services), load_operator_config(
        replace(app_config, services=services)
    )


def test_directory_alias_resolves_to_allowlisted_refer(app_config, monkeypatch) -> None:
    config, operator = _operator(app_config, monkeypatch)
    client = FakeClient()
    actions = CallActions("rtc_123", operator, client)
    registry = build_tool_registry(
        config=config, operator=operator, actions=actions, logger=logging.getLogger("test")
    )

    listed = asyncio.run(registry.execute("list_directory", "{}"))
    result = asyncio.run(registry.execute("connect_person", '{"person":"Tom"}'))

    assert listed.as_dict()["people"] == [{"name": "Thomas", "aliases": ["Tom"]}]
    assert result.success is True
    assert result.terminal is True
    assert client.refers == [("rtc_123", "sip:201@pbx.example.test")]


def test_unknown_person_and_injected_destination_never_refer(app_config, monkeypatch) -> None:
    config, operator = _operator(app_config, monkeypatch)
    client = FakeClient()
    registry = build_tool_registry(
        config=config,
        operator=operator,
        actions=CallActions("rtc_123", operator, client),
        logger=logging.getLogger("test"),
    )

    unknown = asyncio.run(registry.execute("connect_person", '{"person":"Nobody"}'))
    injected = asyncio.run(
        registry.execute("connect_person", '{"person":"sip:911@attacker.example"}')
    )

    assert not unknown.success
    assert not injected.success
    assert client.refers == []


def test_service_transfer_uses_active_call_and_configured_extension(
    app_config, monkeypatch
) -> None:
    config, operator = _operator(app_config, monkeypatch)
    client = FakeClient()
    registry = build_tool_registry(
        config=config,
        operator=operator,
        actions=CallActions("rtc_active", operator, client),
        logger=logging.getLogger("test"),
    )

    result = asyncio.run(registry.execute("connect_service", '{"service":"joke"}'))

    assert result.success is True
    assert client.refers == [("rtc_active", "sip:611@pbx.example.test")]


def test_failed_refer_is_safe_structured_failure(app_config, monkeypatch) -> None:
    config, operator = _operator(app_config, monkeypatch)
    client = FakeClient()
    client.fail_refer = True
    registry = build_tool_registry(
        config=config,
        operator=operator,
        actions=CallActions("rtc_active", operator, client),
        logger=logging.getLogger("test"),
    )

    result = asyncio.run(registry.execute("connect_person", '{"person":"Thomas"}'))

    assert result.as_dict() == {"success": False, "error": "I couldn't put that call through."}
    assert "private failure" not in json.dumps(result.as_dict())


def test_registry_rejects_unknown_invalid_and_exception() -> None:
    async def explode(_):
        raise RuntimeError("secret detail")

    registry = ToolRegistry(
        [
            OperatorTool(
                "explode",
                "test",
                {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                    "additionalProperties": False,
                },
                explode,
            )
        ]
    )

    assert not asyncio.run(registry.execute("missing", "{}")).success
    assert not asyncio.run(registry.execute("explode", "{}")).success
    failure = asyncio.run(registry.execute("explode", '{"name":"ok"}'))
    assert failure.as_dict() == {
        "success": False,
        "error": "The Party Wire action failed unexpectedly.",
    }


def test_get_weather_reuses_local_cache_without_http(app_config, monkeypatch) -> None:
    config, operator = _operator(app_config, monkeypatch)
    cache_path = config.system.temp_dir / "weather.json"
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "fetched_at": 1,
                "data": {
                    "current": {"temperature_2m": 70, "weather_code": 0},
                    "daily": {
                        "weather_code": [1],
                        "temperature_2m_max": [75],
                        "temperature_2m_min": [55],
                        "precipitation_probability_max": [10],
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    registry = build_tool_registry(
        config=config,
        operator=operator,
        actions=CallActions("rtc_active", operator, FakeClient()),
        logger=logging.getLogger("test"),
    )

    result = asyncio.run(registry.execute("get_weather", "{}"))

    assert result.success is True
    assert "70 degrees" in result.as_dict()["summary"]
    assert "current time is" not in result.as_dict()["summary"].lower()

