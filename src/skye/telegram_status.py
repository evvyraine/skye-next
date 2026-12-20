"""A short-lived Telegram rich message for one registered interactive run."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from html import escape
from time import monotonic
from uuid import uuid4

import structlog
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InputRichMessage, Message

from .rich import RichMessages
from .runtime import RunEvent, safe_tool_label
from .sparks import SparkService, format_milli

log = structlog.get_logger()
STATUS_DELAY = 5.0


@dataclass(slots=True)
class _Call:
    label: str
    started: int
    action: str = ""
    ended: int | None = None
    failed: bool = False

    def details(self, number: int, elapsed: int) -> str:
        state = "Running" if self.ended is None else "Failed" if self.failed else "Done"
        duration = (elapsed if self.ended is None else self.ended) - self.started
        action = f"<p>{escape(self.action)}</p>" if self.action else ""
        return (
            f"<details><summary>{state} · {escape(self.label)}</summary>{action}"
            f"<p>Call {number} · Started at {self.started}s · Duration {duration}s</p></details>"
        )


class TelegramStatus:
    def __init__(
        self,
        rich: RichMessages,
        request: Message,
        requester: int,
        key: str,
        started: float,
        model: str,
        pricing: SparkService | None,
    ) -> None:
        self.token = f"stop:{uuid4().hex}"
        self.requester = requester
        self.key = key
        self.cancel_task: asyncio.Task[object] | None = None
        self.message: Message | None = None
        self._rich = rich
        self._request = request
        self._started = started
        self._show_at = started + STATUS_DELAY
        self._model = model
        self._pricing = pricing
        self._estimate = 0
        self._calls: dict[str, _Call] = {}
        self._closed = asyncio.Event()
        self._worker = asyncio.create_task(self._publish())

    def reply_delivered(self) -> None:
        # A plain reply may be followed by a final, invisible model round trip.
        # Allow that to finish without hiding progress for ongoing tool work.
        if self.message is None and not self._calls:
            self._show_at = monotonic() + STATUS_DELAY

    def update(self, event: RunEvent) -> None:
        if event.kind == "usage" and self._pricing is not None:
            usage = event.usage_snapshot
            if usage is not None:
                try:
                    self._estimate = self._pricing.cost_milli(
                        usage, provider_cost_rub=usage.provider_cost_rub
                    )
                except Exception:
                    self._pricing = None
                    log.warning("status_estimate_failed")
        elif event.kind in {"tool", "activity"}:
            # Never render identifiers, raw names, arguments, results or provider errors.
            elapsed = int(monotonic() - self._started)
            key = event.tool_id or event.tool_name
            if event.tool_status == "running" or key not in self._calls:
                self._calls[key] = _Call(safe_tool_label(event.tool_name), elapsed)
            call = self._calls[key]
            if event.public_action:
                call.action = event.public_action[:256]
            if event.tool_status != "running":
                call.ended = elapsed
                call.failed = event.tool_status in {"error", "failed"}

    def _render(self) -> InputRichMessage:
        elapsed = int(monotonic() - self._started)
        header = f"{elapsed}s · {escape(self._model[:128])}"
        if self._pricing is not None:
            header += f" · ≈{format_milli(self._estimate)} Sparks"
        calls = list(enumerate(self._calls.values(), 1))
        # Keep active calls visible even after a long sequence of completed calls.
        calls.reverse()
        calls.sort(key=lambda pair: pair[1].ended is not None)
        details = "".join(call.details(i, elapsed) for i, call in calls[:32])
        return InputRichMessage(
            html=(
                f"<p>{header}</p>{details}"
                '<tg-button-row><tg-button type="callback_data" style="danger" '
                f'data="{self.token}">Stop</tg-button></tg-button-row>'
            ),
            skip_entity_detection=True,
        )

    async def _publish(self) -> None:
        try:
            while not self._closed.is_set() and (remaining := self._show_at - monotonic()) > 0:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._closed.wait(), timeout=remaining)
            while not self._closed.is_set():
                # Leave room for actual replies in the group's message budget.
                delay = 2 if self._request.chat.type == "private" else 4
                try:
                    async with asyncio.timeout(4):
                        if self.message is None:
                            self.message = await self._rich.send(self._request, self._render())
                        else:
                            await self._rich.edit(self.message, self._render())
                except TelegramRetryAfter as error:
                    delay = max(delay, error.retry_after)
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._closed.wait(), timeout=delay)
        except Exception as error:
            log.warning(
                "status_update_failed",
                error=type(error).__name__,
                operation="send" if self.message is None else "edit",
            )

    async def close(self) -> None:
        # Let any in-flight send return its id before deleting the message.
        self._closed.set()
        await self._worker
        if self.message is not None:
            try:
                async with asyncio.timeout(4):
                    await self._rich.delete(self.message)
            except Exception as error:
                log.warning("status_delete_failed", error=type(error).__name__)
