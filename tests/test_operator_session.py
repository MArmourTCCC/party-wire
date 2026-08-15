from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace

from aiohttp import WSMsgType

from partywire.operator.config import load_operator_config
from partywire.operator.session import OperatorSessionManager, operator_greeting


class FakeWebSocket:
    def __init__(self, events) -> None:
        self.events = list(events)
        self.sent = []
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.events:
            raise StopAsyncIteration
        event = self.events.pop(0)
        return SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps(event))

    async def send_json(self, payload) -> None:
        self.sent.append(payload)

    async def close(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self, websocket=None) -> None:
        self.websocket = websocket or FakeWebSocket([])
        self.accepts = []
        self.rejects = []
        self.connected = []
        self.refers = []
        self.hangups = []

    async def accept_call(self, call_id, payload):
        self.accepts.append((call_id, payload))

    async def reject_call(self, call_id, status_code):
        self.rejects.append((call_id, status_code))

    async def connect_call_events(self, call_id):
        self.connected.append(call_id)
        return self.websocket

    async def refer_call(self, call_id, target_uri):
        self.refers.append((call_id, target_uri))

    async def hangup_call(self, call_id):
        self.hangups.append(call_id)


def _configured(app_config, monkeypatch):
    services = {name: dict(settings) for name, settings in app_config.services.items()}
    services["weather"]["extension"] = 610
    services["jokes"]["extension"] = 611
    services["podcasts"]["extension"] = 613
    services["operator"] = {
        "enabled": False,
        "name": "Ethel",
        "refer_uri_template": "sip:{extension}@pbx.example.test",
        "directory": [{"name": "Thomas", "aliases": ["Tom"], "extension": 201}],
    }
    monkeypatch.setenv("PARTYWIRE_OPERATOR_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "key")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj_test")
    monkeypatch.setenv("OPENAI_WEBHOOK_SECRET", "whsec_test")
    monkeypatch.setenv("PARTYWIRE_OPERATOR_SIP_SECRET", "s" * 64)
    config = replace(app_config, services=services)
    return config, load_operator_config(config)


def test_unauthorized_sip_call_is_rejected(app_config, monkeypatch) -> None:
    config, operator = _configured(app_config, monkeypatch)
    client = FakeClient()
    manager = OperatorSessionManager(config, operator, client, logging.getLogger("test"))

    asyncio.run(
        manager.handle_incoming(
            {"data": {"call_id": "rtc_bad", "sip_headers": [{"name": "From", "value": "x"}]}}
        )
    )

    assert client.rejects == [("rtc_bad", 403)]
    assert client.accepts == []


def test_authorized_call_accepts_expected_session_and_connects_websocket(
    app_config, monkeypatch
) -> None:
    async def exercise():
        config, operator = _configured(app_config, monkeypatch)
        websocket = FakeWebSocket([{"type": "session.created"}])
        client = FakeClient(websocket)
        manager = OperatorSessionManager(config, operator, client, logging.getLogger("test"))
        await manager.handle_incoming(
            {
                "data": {
                    "call_id": "rtc_good",
                    "sip_headers": [
                        {"name": "X-PartyWire-Operator-Secret", "value": "s" * 64}
                    ],
                }
            }
        )
        await asyncio.gather(*list(manager._tasks.values()))
        return client, websocket

    client, websocket = asyncio.run(exercise())
    call_id, payload = client.accepts[0]
    assert call_id == "rtc_good"
    assert payload["model"] == "gpt-realtime-2.1-mini"
    assert payload["audio"]["input"]["turn_detection"]["interrupt_response"] is True
    assert "You are Ethel" in payload["instructions"]
    assert "Mabel" not in payload["instructions"]
    assert {tool["name"] for tool in payload["tools"]} == {
        "list_directory",
        "connect_person",
        "list_services",
        "connect_service",
        "get_weather",
        "hangup",
    }
    assert client.connected == ["rtc_good"]
    assert websocket.sent[0]["type"] == "response.create"
    assert operator_greeting("Ethel") in websocket.sent[0]["response"]["instructions"]


def test_tool_call_result_is_returned_and_session_cleans_up(app_config, monkeypatch) -> None:
    async def exercise():
        config, operator = _configured(app_config, monkeypatch)
        websocket = FakeWebSocket(
            [
                {"type": "session.created"},
                {
                    "type": "response.done",
                    "response": {
                        "output": [
                            {
                                "type": "function_call",
                                "call_id": "tool_1",
                                "name": "list_directory",
                                "arguments": "{}",
                            }
                        ]
                    },
                },
            ]
        )
        client = FakeClient(websocket)
        manager = OperatorSessionManager(config, operator, client, logging.getLogger("test"))
        await manager.handle_incoming(
            {
                "data": {
                    "call_id": "rtc_tools",
                    "sip_headers": [
                        {"name": "x-partywire-operator-secret", "value": "s" * 64}
                    ],
                }
            }
        )
        await asyncio.gather(*list(manager._tasks.values()))
        return manager, websocket

    manager, websocket = asyncio.run(exercise())
    outputs = [item for item in websocket.sent if item["type"] == "conversation.item.create"]
    assert json.loads(outputs[0]["item"]["output"])["people"][0]["name"] == "Thomas"
    assert any(item["type"] == "response.create" for item in websocket.sent[2:])
    assert manager.sessions == {}
