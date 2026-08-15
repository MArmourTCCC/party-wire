"""Signed OpenAI webhook endpoint for incoming Realtime SIP calls."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any, Mapping

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web

from partywire.config import PartyWireConfig
from partywire.operator.client import OpenAIRealtimeClient
from partywire.operator.config import OperatorConfig
from partywire.operator.session import OperatorSessionManager


BACKGROUND_TASKS = web.AppKey("background_tasks", set)
DEDUPLICATOR = web.AppKey("deduplicator", object)
VERIFIER = web.AppKey("verifier", object)
MANAGER = web.AppKey("manager", object)
HTTP_SESSION = web.AppKey("http_session", ClientSession)


class InvalidWebhookSignature(ValueError):
    pass


class OfficialWebhookVerifier:
    def __init__(self, api_key: str, webhook_secret: str) -> None:
        from openai import OpenAI

        self._secret = webhook_secret
        self._client = OpenAI(api_key=api_key)

    def unwrap(self, body: bytes, headers: Mapping[str, str]) -> dict[str, Any]:
        from openai import InvalidWebhookSignatureError

        try:
            event = self._client.webhooks.unwrap(body, headers, secret=self._secret)
        except InvalidWebhookSignatureError as exc:
            raise InvalidWebhookSignature from exc
        if isinstance(event, dict):
            return event
        return event.model_dump(mode="json")


class EventDeduplicator:
    def __init__(self, *, maximum: int = 2048, ttl_seconds: int = 86_400) -> None:
        self.maximum = maximum
        self.ttl_seconds = ttl_seconds
        self._events: OrderedDict[str, float] = OrderedDict()
        self._lock = asyncio.Lock()

    async def first_delivery(self, event_id: str) -> bool:
        now = time.monotonic()
        async with self._lock:
            while self._events:
                _, seen_at = next(iter(self._events.items()))
                if now - seen_at <= self.ttl_seconds:
                    break
                self._events.popitem(last=False)
            if event_id in self._events:
                return False
            self._events[event_id] = now
            while len(self._events) > self.maximum:
                self._events.popitem(last=False)
            return True


def create_app(
    *,
    config: PartyWireConfig,
    operator: OperatorConfig,
    logger: logging.Logger,
    verifier: Any | None = None,
    manager: Any | None = None,
) -> web.Application:
    app = web.Application(client_max_size=256 * 1024)
    app[BACKGROUND_TASKS] = set()
    app[DEDUPLICATOR] = EventDeduplicator()
    app[VERIFIER] = verifier or OfficialWebhookVerifier(
        operator.api_key, operator.webhook_secret
    )

    async def startup(application: web.Application) -> None:
        if manager is not None:
            application[MANAGER] = manager
            return
        http_session = ClientSession(
            connector=TCPConnector(limit=64),
            timeout=ClientTimeout(total=None, connect=10, sock_connect=10),
        )
        application[HTTP_SESSION] = http_session
        client = OpenAIRealtimeClient(operator.api_key, http_session)
        application[MANAGER] = OperatorSessionManager(config, operator, client, logger)

    async def cleanup(application: web.Application) -> None:
        tasks = list(application[BACKGROUND_TASKS])
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await application[MANAGER].shutdown()
        http_session = application.get(HTTP_SESSION)
        if http_session is not None:
            await http_session.close()

    async def webhook(request: web.Request) -> web.Response:
        body = await request.read()
        try:
            event = request.app[VERIFIER].unwrap(body, request.headers)
        except InvalidWebhookSignature:
            logger.warning("OpenAI webhook signature verification failed")
            return web.Response(status=400, text="Invalid signature")
        except Exception as exc:
            logger.warning("OpenAI webhook could not be verified: %s", exc)
            return web.Response(status=400, text="Invalid webhook")
        event_type = event.get("type")
        if event_type != "realtime.call.incoming":
            logger.info("Ignoring OpenAI webhook type=%s", event_type)
            return web.Response(status=200)
        event_id = request.headers.get("webhook-id") or str(event.get("id", ""))
        if not event_id:
            logger.warning("Verified OpenAI webhook had no event ID")
            return web.Response(status=400, text="Missing event ID")
        if not await request.app[DEDUPLICATOR].first_delivery(event_id):
            logger.info("Ignoring duplicate OpenAI webhook event_id=%s", event_id)
            return web.Response(status=200)
        logger.info("OpenAI webhook verified event_id=%s", event_id)
        task = asyncio.create_task(
            request.app[MANAGER].handle_incoming(event), name=f"webhook-{event_id}"
        )
        request.app[BACKGROUND_TASKS].add(task)

        def task_finished(completed: asyncio.Task[None]) -> None:
            request.app[BACKGROUND_TASKS].discard(completed)
            if not completed.cancelled() and completed.exception() is not None:
                logger.error("Incoming call task failed: %s", completed.exception())

        task.add_done_callback(task_finished)
        return web.Response(status=202)

    app.router.add_post(operator.webhook_path, webhook)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    return app
