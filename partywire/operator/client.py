"""Minimal OpenAI Realtime SIP call-control client."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from aiohttp import (
    ClientError,
    ClientSession,
    ClientTimeout,
    ClientWebSocketResponse,
    ClientWSTimeout,
)


class OpenAIRealtimeError(RuntimeError):
    """Raised when Realtime call control fails."""


class OpenAIRealtimeClient:
    api_base = "https://api.openai.com/v1"
    websocket_base = "wss://api.openai.com/v1/realtime"

    def __init__(self, api_key: str, session: ClientSession) -> None:
        self._session = session
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def _post(
        self, call_id: str, action: str, payload: dict[str, Any] | None = None
    ) -> None:
        url = f"{self.api_base}/realtime/calls/{quote(call_id, safe='')}/{action}"
        try:
            async with self._session.post(
                url,
                headers=self._headers,
                json=payload,
                timeout=ClientTimeout(total=10),
            ) as response:
                if response.status != 200:
                    detail = (await response.text())[:500]
                    raise OpenAIRealtimeError(
                        f"OpenAI {action} returned HTTP {response.status}: {detail}"
                    )
        except (ClientError, TimeoutError) as exc:
            raise OpenAIRealtimeError(f"OpenAI {action} request failed: {exc}") from exc

    async def accept_call(self, call_id: str, session_config: dict[str, Any]) -> None:
        await self._post(call_id, "accept", session_config)

    async def reject_call(self, call_id: str, status_code: int = 603) -> None:
        await self._post(call_id, "reject", {"status_code": status_code})

    async def refer_call(self, call_id: str, target_uri: str) -> None:
        await self._post(call_id, "refer", {"target_uri": target_uri})

    async def hangup_call(self, call_id: str) -> None:
        await self._post(call_id, "hangup")

    async def connect_call_events(self, call_id: str) -> ClientWebSocketResponse:
        url = f"{self.websocket_base}?call_id={quote(call_id, safe='')}"
        try:
            return await self._session.ws_connect(
                url,
                headers=self._headers,
                timeout=ClientWSTimeout(ws_close=10),
                heartbeat=20,
                max_msg_size=1_000_000,
            )
        except (ClientError, TimeoutError) as exc:
            raise OpenAIRealtimeError(f"OpenAI WebSocket connection failed: {exc}") from exc
