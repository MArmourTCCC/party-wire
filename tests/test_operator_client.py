from __future__ import annotations

import asyncio

from partywire.operator.client import OpenAIRealtimeClient, OpenAIRealtimeError


class FakeResponse:
    def __init__(self, status=200, body="") -> None:
        self.status = status
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def text(self):
        return self.body


class FakeSession:
    def __init__(self) -> None:
        self.posts = []
        self.websockets = []
        self.response = FakeResponse()
        self.websocket = object()

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return self.response

    async def ws_connect(self, url, **kwargs):
        self.websockets.append((url, kwargs))
        return self.websocket


def test_call_control_uses_documented_endpoints_and_active_call_id() -> None:
    async def exercise():
        session = FakeSession()
        client = OpenAIRealtimeClient("secret-key", session)
        await client.accept_call("rtc/unsafe", {"type": "realtime"})
        await client.reject_call("rtc_2", 403)
        await client.refer_call("rtc_3", "sip:201@pbx.example.test")
        await client.hangup_call("rtc_4")
        websocket = await client.connect_call_events("rtc with spaces")
        return session, websocket

    session, websocket = asyncio.run(exercise())

    assert session.posts[0][0].endswith("/realtime/calls/rtc%2Funsafe/accept")
    assert session.posts[0][1]["json"] == {"type": "realtime"}
    assert session.posts[1][0].endswith("/realtime/calls/rtc_2/reject")
    assert session.posts[1][1]["json"] == {"status_code": 403}
    assert session.posts[2][0].endswith("/realtime/calls/rtc_3/refer")
    assert session.posts[2][1]["json"] == {"target_uri": "sip:201@pbx.example.test"}
    assert session.posts[3][0].endswith("/realtime/calls/rtc_4/hangup")
    assert session.posts[3][1]["json"] is None
    assert session.websockets[0][0].endswith("?call_id=rtc%20with%20spaces")
    assert session.websockets[0][1]["headers"]["Authorization"] == "Bearer secret-key"
    assert websocket is session.websocket


def test_call_control_failure_is_surfaced_without_authorization_header() -> None:
    async def exercise():
        session = FakeSession()
        session.response = FakeResponse(500, "upstream failed")
        client = OpenAIRealtimeClient("secret-key", session)
        try:
            await client.refer_call("rtc_3", "sip:201@pbx.example.test")
        except OpenAIRealtimeError as exc:
            return str(exc)
        raise AssertionError("expected OpenAIRealtimeError")

    error = asyncio.run(exercise())

    assert "HTTP 500" in error
    assert "secret-key" not in error

