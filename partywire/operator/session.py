"""Per-call Realtime WebSocket orchestration and session management."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType

from partywire.config import PartyWireConfig
from partywire.operator.config import OperatorConfig
from partywire.operator.tools import CallActions, ToolRegistry, build_tool_registry


TERMINAL_STATES = {"transferred", "hung_up", "terminated", "timed_out"}


def operator_greeting(name: str) -> str:
    return f"Party Wire, this is {name}. How may I connect your call?"


@dataclass
class OperatorSession:
    call_id: str
    caller: str | None
    client: Any
    registry: ToolRegistry
    actions: CallActions
    logger: logging.Logger
    max_call_seconds: int
    greeting: str
    started_at: float = field(default_factory=time.monotonic)
    state: str = "accepted"
    websocket: Any | None = None
    pending_tool_calls: dict[str, str] = field(default_factory=dict)
    completed_tool_calls: set[str] = field(default_factory=set)

    async def run(self) -> None:
        try:
            self.websocket = await self.client.connect_call_events(self.call_id)
            self.state = "connected"
            self.logger.info("Realtime WebSocket connected call_id=%s", self.call_id)
            async with asyncio.timeout(self.max_call_seconds):
                async for message in self.websocket:
                    if getattr(message, "type", WSMsgType.TEXT) == WSMsgType.TEXT:
                        try:
                            event = json.loads(message.data)
                        except (json.JSONDecodeError, TypeError):
                            self.logger.warning(
                                "Ignoring invalid Realtime event call_id=%s", self.call_id
                            )
                            continue
                        await self.handle_event(event)
                        if self.actions.state in TERMINAL_STATES:
                            self.state = self.actions.state
                            return
                        if self.state in TERMINAL_STATES:
                            return
                    elif getattr(message, "type", None) in {
                        WSMsgType.CLOSE,
                        WSMsgType.CLOSED,
                        WSMsgType.ERROR,
                    }:
                        return
        except TimeoutError:
            self.state = "timed_out"
            self.logger.warning("Operator call timed out call_id=%s", self.call_id)
            try:
                await self.client.hangup_call(self.call_id)
            except Exception as exc:
                self.logger.warning(
                    "Timed-out call hangup failed call_id=%s error=%s", self.call_id, exc
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self.actions.state in TERMINAL_STATES:
                self.state = self.actions.state
                self.logger.info(
                    "Realtime WebSocket closed after call action call_id=%s state=%s",
                    self.call_id,
                    self.state,
                )
            else:
                self.state = "failed"
                self.logger.exception(
                    "Realtime WebSocket failed call_id=%s error=%s", self.call_id, exc
                )
        finally:
            if self.state == "connected":
                self.state = "disconnected"
            if self.websocket is not None and not self.websocket.closed:
                await self.websocket.close()
            duration = time.monotonic() - self.started_at
            self.logger.info(
                "Operator call ended call_id=%s state=%s duration_seconds=%.2f",
                self.call_id,
                self.state,
                duration,
            )

    async def handle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "session.created":
            await self.websocket.send_json(
                {
                    "type": "response.create",
                    "response": {
                        "instructions": f'Say exactly: "{self.greeting}"',
                    },
                }
            )
            return
        if event_type == "response.function_call_arguments.done":
            await self._execute_tool_call(
                call_id=event.get("call_id"),
                name=event.get("name"),
                arguments=event.get("arguments", "{}"),
            )
            return
        if event_type == "response.done":
            response = event.get("response", {})
            for item in response.get("output", []) if isinstance(response, dict) else []:
                if isinstance(item, dict) and item.get("type") == "function_call":
                    await self._execute_tool_call(
                        call_id=item.get("call_id"),
                        name=item.get("name"),
                        arguments=item.get("arguments", "{}"),
                    )
            return
        if event_type == "error":
            error = event.get("error", {})
            self.logger.warning(
                "Realtime error call_id=%s code=%s type=%s",
                self.call_id,
                error.get("code") if isinstance(error, dict) else None,
                error.get("type") if isinstance(error, dict) else None,
            )
            return
        if event_type in {"session.closed", "call.ended", "realtime.call.ended"}:
            self.state = "terminated"

    async def _execute_tool_call(self, *, call_id: Any, name: Any, arguments: Any) -> None:
        if not isinstance(call_id, str) or not call_id or call_id in self.completed_tool_calls:
            return
        if not isinstance(name, str) or not name:
            return
        self.pending_tool_calls[call_id] = name
        argument_keys: list[str] = []
        try:
            parsed = json.loads(arguments or "{}") if isinstance(arguments, str) else arguments
            if isinstance(parsed, dict):
                argument_keys = sorted(str(key) for key in parsed)
        except (json.JSONDecodeError, TypeError):
            pass
        self.logger.info(
            "Operator tool requested call_id=%s tool=%s argument_keys=%s",
            self.call_id,
            name,
            argument_keys,
        )
        result = await self.registry.execute(name, arguments)
        self.completed_tool_calls.add(call_id)
        self.pending_tool_calls.pop(call_id, None)
        await self.websocket.send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(result.as_dict(), separators=(",", ":")),
                },
            }
        )
        self.logger.info(
            "Operator tool finished call_id=%s tool=%s success=%s",
            self.call_id,
            name,
            result.success,
        )
        if not result.terminal:
            await self.websocket.send_json({"type": "response.create"})


class OperatorSessionManager:
    def __init__(
        self,
        config: PartyWireConfig,
        operator: OperatorConfig,
        client: Any,
        logger: logging.Logger,
    ) -> None:
        self.config = config
        self.operator = operator
        self.client = client
        self.logger = logger
        self.sessions: dict[str, OperatorSession] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
        try:
            prompt = operator.prompt_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"Could not read operator prompt: {operator.prompt_path}") from exc
        if not prompt:
            raise RuntimeError("Operator prompt file cannot be empty")
        self.instructions = prompt.replace("{operator_name}", operator.name)

    def _authorized(self, sip_headers: list[dict[str, Any]]) -> bool:
        supplied = ""
        for header in sip_headers:
            if str(header.get("name", "")).casefold() == "x-partywire-operator-secret":
                supplied = str(header.get("value", ""))
                break
        return bool(supplied) and hmac.compare_digest(supplied, self.operator.sip_secret)

    @staticmethod
    def _caller(sip_headers: list[dict[str, Any]]) -> str | None:
        for header in sip_headers:
            if str(header.get("name", "")).casefold() == "from":
                return str(header.get("value", ""))[:200]
        return None

    def _accept_config(self, registry: ToolRegistry) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "realtime",
            "model": self.operator.model,
            "output_modalities": ["audio"],
            "instructions": self.instructions,
            "tools": registry.definitions,
            "tool_choice": "auto",
            "audio": {
                "input": {
                    "turn_detection": {
                        "type": "server_vad",
                        "create_response": True,
                        "interrupt_response": True,
                    }
                }
            },
        }
        if self.operator.voice:
            payload["audio"]["output"] = {"voice": self.operator.voice}
        return payload

    async def handle_incoming(self, event: dict[str, Any]) -> None:
        data = event.get("data", {})
        call_id = data.get("call_id") if isinstance(data, dict) else None
        sip_headers = data.get("sip_headers", []) if isinstance(data, dict) else []
        if not isinstance(call_id, str) or not call_id:
            self.logger.warning("Incoming Realtime event had no call_id")
            return
        if not isinstance(sip_headers, list):
            sip_headers = []
        self.logger.info("Incoming operator call call_id=%s", call_id)
        if not self.operator.enabled or not self._authorized(sip_headers):
            self.logger.warning("Rejecting unauthorized operator call call_id=%s", call_id)
            try:
                await self.client.reject_call(call_id, 403)
            except Exception as exc:
                self.logger.warning("Call rejection failed call_id=%s error=%s", call_id, exc)
            return
        actions = CallActions(call_id, self.operator, self.client)
        registry = build_tool_registry(
            config=self.config,
            operator=self.operator,
            actions=actions,
            logger=self.logger,
        )
        session = OperatorSession(
            call_id=call_id,
            caller=self._caller(sip_headers),
            client=self.client,
            registry=registry,
            actions=actions,
            logger=self.logger,
            max_call_seconds=self.operator.max_call_seconds,
            greeting=operator_greeting(self.operator.name),
        )
        async with self._lock:
            if call_id in self.sessions:
                self.logger.info("Ignoring duplicate active call call_id=%s", call_id)
                return
            self.sessions[call_id] = session
        try:
            await self.client.accept_call(call_id, self._accept_config(registry))
        except Exception as exc:
            self.logger.exception("Call acceptance failed call_id=%s error=%s", call_id, exc)
            async with self._lock:
                self.sessions.pop(call_id, None)
            try:
                await self.client.reject_call(call_id, 480)
            except Exception as reject_exc:
                self.logger.warning(
                    "Failed call could not be rejected call_id=%s error=%s",
                    call_id,
                    reject_exc,
                )
            return
        self.logger.info("Operator call accepted call_id=%s", call_id)
        async with self._lock:
            task = asyncio.create_task(self._run_session(session), name=f"operator-{call_id}")
            self._tasks[call_id] = task

    async def _run_session(self, session: OperatorSession) -> None:
        try:
            await session.run()
        finally:
            async with self._lock:
                self.sessions.pop(session.call_id, None)
                self._tasks.pop(session.call_id, None)

    async def shutdown(self) -> None:
        async with self._lock:
            sessions = list(self.sessions.values())
            tasks = list(self._tasks.values())
        for session in sessions:
            try:
                await self.client.hangup_call(session.call_id)
            except Exception as exc:
                self.logger.warning(
                    "Shutdown hangup failed call_id=%s error=%s", session.call_id, exc
                )
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
