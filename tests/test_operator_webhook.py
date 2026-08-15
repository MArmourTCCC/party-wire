from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time

from aiohttp.test_utils import TestClient, TestServer

from partywire.operator.app import (
    InvalidWebhookSignature,
    OfficialWebhookVerifier,
    create_app,
)
from partywire.operator.config import load_operator_config


class FakeVerifier:
    def __init__(self, event=None, invalid=False) -> None:
        self.event = event
        self.invalid = invalid

    def unwrap(self, body, headers):
        if self.invalid:
            raise InvalidWebhookSignature
        return self.event


class FakeManager:
    def __init__(self) -> None:
        self.events = []
        self.shutdown_called = False

    async def handle_incoming(self, event):
        self.events.append(event)

    async def shutdown(self):
        self.shutdown_called = True


def _operator(app_config):
    return load_operator_config(app_config)


def test_official_sdk_verifies_valid_signature_and_rejects_tampering() -> None:
    secret = "test-webhook-secret"
    webhook_id = "wh_test"
    timestamp = str(int(time.time()))
    body = json.dumps(
        {
            "object": "event",
            "id": "evt_test",
            "type": "realtime.call.incoming",
            "created_at": int(timestamp),
            "data": {"call_id": "rtc_test", "sip_headers": []},
        },
        separators=(",", ":"),
    ).encode()
    signed = f"{webhook_id}.{timestamp}.{body.decode()}".encode()
    signature = base64.b64encode(
        hmac.new(secret.encode(), signed, hashlib.sha256).digest()
    ).decode()
    headers = {
        "webhook-id": webhook_id,
        "webhook-timestamp": timestamp,
        "webhook-signature": f"v1,{signature}",
    }
    verifier = OfficialWebhookVerifier("test-api-key", secret)

    event = verifier.unwrap(body, headers)

    assert event["type"] == "realtime.call.incoming"
    assert event["data"]["call_id"] == "rtc_test"
    try:
        verifier.unwrap(body + b" ", headers)
    except InvalidWebhookSignature:
        pass
    else:
        raise AssertionError("tampered webhook should be rejected")


def test_valid_webhook_accepted_and_duplicate_is_idempotent(app_config) -> None:
    async def exercise():
        manager = FakeManager()
        event = {
            "id": "evt_1",
            "type": "realtime.call.incoming",
            "data": {"call_id": "rtc_1", "sip_headers": []},
        }
        app = create_app(
            config=app_config,
            operator=_operator(app_config),
            logger=logging.getLogger("test"),
            verifier=FakeVerifier(event),
            manager=manager,
        )
        client = TestClient(TestServer(app))
        await client.start_server()
        first = await client.post(
            "/api/openai/realtime/webhook", data=b"{}", headers={"webhook-id": "wh_1"}
        )
        duplicate = await client.post(
            "/api/openai/realtime/webhook", data=b"{}", headers={"webhook-id": "wh_1"}
        )
        await asyncio.sleep(0)
        await client.close()
        return first.status, duplicate.status, manager

    first, duplicate, manager = asyncio.run(exercise())
    assert first == 202
    assert duplicate == 200
    assert len(manager.events) == 1
    assert manager.shutdown_called


def test_invalid_signature_rejected(app_config) -> None:
    async def exercise():
        manager = FakeManager()
        app = create_app(
            config=app_config,
            operator=_operator(app_config),
            logger=logging.getLogger("test"),
            verifier=FakeVerifier(invalid=True),
            manager=manager,
        )
        client = TestClient(TestServer(app))
        await client.start_server()
        response = await client.post("/api/openai/realtime/webhook", data=b"{}")
        await client.close()
        return response.status, manager

    status, manager = asyncio.run(exercise())
    assert status == 400
    assert manager.events == []


def test_non_realtime_webhook_is_ignored(app_config) -> None:
    async def exercise():
        manager = FakeManager()
        app = create_app(
            config=app_config,
            operator=_operator(app_config),
            logger=logging.getLogger("test"),
            verifier=FakeVerifier({"id": "evt_other", "type": "response.completed"}),
            manager=manager,
        )
        client = TestClient(TestServer(app))
        await client.start_server()
        response = await client.post("/api/openai/realtime/webhook", data=b"{}")
        await client.close()
        return response.status, manager

    status, manager = asyncio.run(exercise())
    assert status == 200
    assert manager.events == []
