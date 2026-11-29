from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable

import structlog
from aiohttp import web

from .access import AccessService
from .automations import (
    WEBHOOK_BODY_LIMIT,
    authorization_matches,
    automation_context,
    sanitize_webhook_body,
)
from .db import Database
from .models import Automation

ROUTE_NAME = "automation-hook"
COOLDOWN_SECONDS = 15
MAX_ACTIVE = 16
WebhookFire = Callable[[Automation, str], Awaitable[None]]
log = structlog.get_logger()


async def _read_body(request: web.Request) -> str:
    if request.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise web.HTTPUnsupportedMediaType()
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.content.iter_chunked(WEBHOOK_BODY_LIMIT + 1):
                body.extend(chunk)
                if len(body) > WEBHOOK_BODY_LIMIT:
                    raise web.HTTPRequestEntityTooLarge(
                        max_size=WEBHOOK_BODY_LIMIT, actual_size=len(body)
                    )
    except TimeoutError:
        raise web.HTTPRequestTimeout() from None
    return sanitize_webhook_body(bytes(body))


class AutomationWebhook:
    def __init__(self, database: Database, access: AccessService, fire: WebhookFire) -> None:
        self.database = database
        self.access = access
        self.fire = fire
        self.active: set[tuple[int, int]] = set()
        self.tasks: set[asyncio.Task[None]] = set()

    async def receive(self, request: web.Request) -> web.Response:
        received = request.headers.getall("Authorization", ())
        automation_id = request.match_info["automation_id"]
        if (
            len(received) != 1
            or not received[0].startswith("Bearer ")
            or not re.fullmatch(r"[0-9a-f]{32}", automation_id)
        ):
            raise web.HTTPNotFound()
        item = await self.database.automation(automation_id)
        if (
            item is None
            or item.kind != "webhook"
            or not item.enabled
            or not item.webhook_authorization
            or not authorization_matches(item.webhook_authorization, received[0])
            or not await self.access.allowed(automation_context(item))
        ):
            raise web.HTTPNotFound()
        key = (item.chat_id, item.thread_id)
        if key in self.active or len(self.active) >= MAX_ACTIVE:
            raise web.HTTPTooManyRequests(headers={"Retry-After": str(COOLDOWN_SECONDS)})
        self.active.add(key)
        dispatched = False
        try:
            body = await _read_body(request)
            if not await self.database.claim_webhook_automation(
                item.id, int(time.time()), COOLDOWN_SECONDS
            ):
                raise web.HTTPTooManyRequests(headers={"Retry-After": str(COOLDOWN_SECONDS)})
            task = asyncio.create_task(self.run(item, key, body))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            dispatched = True
            return web.Response(status=202)
        finally:
            if not dispatched:
                self.active.discard(key)

    async def run(self, item: Automation, key: tuple[int, int], body: str) -> None:
        try:
            await self.fire(item, body)
        except Exception as error:
            log.error("automation_fire_failed", automation_id=item.id, error=type(error).__name__)
        finally:
            self.active.discard(key)

    async def close(self, _app: web.Application) -> None:
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
