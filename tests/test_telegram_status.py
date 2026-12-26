"""Exercise interactive turns through Telegram's rich-message transport boundary."""

import asyncio
import re
from datetime import UTC, datetime
from time import monotonic
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import EditMessageText
from aiogram.types import Chat, Message

from skye.models import ChatSettings, RequestContext
from skye.pricing import PricingService, TurnUsage
from skye.rich import RichMessages
from skye.runtime import RunEvent, describe_tool_event
from skye.sparks import SparkService
from skye.telegram import TelegramApp
from skye.telegram_status import TelegramStatus


async def test_fast_turn_never_publishes_or_waits_for_status() -> None:
    bot = AsyncMock()
    request = Message(message_id=1, date=datetime.now(UTC), chat=Chat(id=7, type="private"))
    async with asyncio.timeout(1):
        status = TelegramStatus(RichMessages(bot), request, 7, "key", monotonic(), "model", None)
        await asyncio.sleep(0)
        await status.close()
    bot.send_rich_message.assert_not_awaited()
    bot.delete_message.assert_not_awaited()


async def test_early_reply_does_not_flash_status_during_model_wrapup() -> None:
    bot = AsyncMock()
    request = Message(message_id=1, date=datetime.now(UTC), chat=Chat(id=7, type="private"))
    status = TelegramStatus(RichMessages(bot), request, 7, "key", monotonic() - 4.95, "m", None)
    status.reply_delivered()
    await asyncio.sleep(0.15)
    await status.close()
    bot.send_rich_message.assert_not_awaited()


async def test_slow_turn_keeps_early_tool_activity_and_original_clock() -> None:
    bot = AsyncMock()
    request = Message(message_id=1, date=datetime.now(UTC), chat=Chat(id=7, type="private"))
    published = asyncio.Event()

    async def send(**kwargs: Any) -> Message:
        published.set()
        return request.model_copy(update={"message_id": 2})

    bot.send_rich_message.side_effect = send
    status = TelegramStatus(RichMessages(bot), request, 7, "key", monotonic() - 4.8, "m", None)
    status.update(RunEvent("tool", tool_name="python", tool_status="running"))
    try:
        async with asyncio.timeout(1):
            await published.wait()
        html = bot.send_rich_message.await_args.kwargs["rich_message"].html
        assert html.startswith("<p>5s") and "Python" in html
    finally:
        await status.close()
    bot.delete_message.assert_awaited_once_with(chat_id=7, message_id=2)


@pytest.mark.parametrize("private", [True, False])
async def test_tool_details_survive_completion_without_exposing_secrets(private: bool) -> None:
    bot = AsyncMock()
    chat = Chat(id=7, type="private" if private else "supergroup")
    request = Message(message_id=1, date=datetime.now(UTC), chat=chat)
    bot.send_rich_message.return_value = request.model_copy(update={"message_id": 2})
    status = TelegramStatus(RichMessages(bot), request, 7, "key", monotonic() - 6, "m", None)
    names: dict[str, str] = {}

    def emit(kind: str, call_id: str, **fields: Any) -> None:
        item = SimpleNamespace(raw_item={"call_id": call_id, **fields})
        event = describe_tool_event(SimpleNamespace(name=kind, item=item), names)
        assert event is not None
        status.update(event)

    try:
        emit("tool_called", "a", name="web_search", arguments={"query": "tea & <coffee>"})
        emit(
            "tool_called",
            "b",
            name="web_fetch",
            arguments={"url": "https://user:SECRET@example.org/page?q=tea&token=SECRET"},
        )
        emit("tool_output", "a", output="SECRET result")
        emit(
            "tool_called",
            "c",
            name="cmp_123__search",
            arguments={"filters": {"limit": 3, "apiKey": "SECRET"}, "query": "personal"},
        )
        await asyncio.sleep(0)
        html = bot.send_rich_message.await_args.kwargs["rich_message"].html
        assert "SECRET" not in html and "cmp_123" not in html
        assert "personal" in html
        assert "limit" in html
        assert "tea &amp; &lt;coffee&gt;" in html
        assert "https://example.org/page?q=tea" in html
        assert "Done · Searched the web" in html and "Running · Read web page" in html
    finally:
        await status.close()


@pytest.mark.parametrize(
    ("private", "display", "payer"),
    [(True, True, 7), (False, True, 7), (False, True, 8), (False, False, 7)],
)
async def test_live_turn_stop_and_privacy(private: bool, display: bool, payer: int) -> None:
    context = RequestContext(7 if private else -42, "private" if private else "group", 7)
    chat = Chat(id=context.chat_id, type=context.chat_type)
    now = datetime.now(UTC)
    request = Message(message_id=1, date=now, chat=chat, text="hello")
    # Telegram echoes the rendered row. A decoder failure here loses the
    # message ID after delivery, preventing both updates and cleanup.
    live = Message.model_validate(
        {
            "message_id": 2,
            "date": now,
            "chat": chat,
            "rich_message": {
                "blocks": [
                    {"type": "paragraph", "text": "0s"},
                    {
                        "type": "buttons",
                        "buttons": [{"text": "Stop", "style": "danger", "callback_data": "stop:x"}],
                    },
                ]
            },
        }
    )
    app = object.__new__(TelegramApp)
    app.bot = AsyncMock()
    app.bot.send_rich_message.return_value = live
    app.rich = RichMessages(app.bot)
    app.database = AsyncMock()
    app.database.get_settings.return_value = ChatSettings(
        "gpt-5.6-luna", "medium", sparks_display=display
    )
    app.database.chat_sponsor.return_value = payer if payer != 7 else None
    app.sparks = SparkService(app.database, PricingService(sparks_per_rub=2))
    app.quota = AsyncMock()
    app.quota.complimentary.return_value = False
    app.quota.exhausted.return_value = False
    app._can_edit = AsyncMock(return_value=False)  # type: ignore[method-assign]
    stopped = asyncio.Event()
    updated = asyncio.Event()
    retry = private

    async def edit(**kwargs: Any) -> None:
        nonlocal retry
        if retry:
            retry = False
            raise TelegramRetryAfter(EditMessageText(**kwargs), "slow down", retry_after=1)
        if "<details>" in kwargs["rich_message"].html:
            updated.set()

    app.bot.edit_message_text.side_effect = edit

    async def run(*args: Any, **kwargs: Any) -> None:
        assert kwargs["manage_resources"]
        emit = kwargs["on_event"]
        await emit(RunEvent("model", text="model<&>"))
        for cost in (1.0, 3.0):
            await emit(RunEvent("usage", usage_snapshot=TurnUsage(provider_cost_rub=cost)))
        for key, state in [("a", "running"), ("b", "running"), ("a", "done")]:
            await emit(
                RunEvent(
                    kind="tool",
                    public_action=f"Search <{key}>" if state == "running" else "",
                    tool_id=key,
                    tool_status=state,
                    tool_name="mcp_private",
                    tool_args="private",
                    tool_output="private",
                )
            )
        await stopped.wait()
        raise asyncio.CancelledError

    def stop(key: str) -> bool:
        assert key == f"tg:{chat.id}:0"
        stopped.set()
        return True

    app.runtime = Mock(run=run, stop_key=stop)
    async with asyncio.timeout(8), asyncio.TaskGroup() as tasks:
        tasks.create_task(app._stream_turn(request, context, "hello", started=monotonic() - 10))
        await updated.wait()
        html = app.bot.edit_message_text.await_args.kwargs["rich_message"].html
        assert html.count("<details>") == 2 and "private" not in html
        assert "Search &lt;a&gt;" in html and "Search &lt;b&gt;" in html
        assert "model&lt;&amp;&gt;" in html and "Running" in html and "Done" in html
        assert int(html.split("s ·")[0].removeprefix("<p>")) >= 12
        visible = display and payer == 7
        assert ("Sparks" in html) == visible
        if visible:
            assert "6 Sparks" in html
        token = re.search(r'data="(stop:[^"]+)"', html)
        assert token and 'type="callback_data"' in html
        callback = Mock(
            message=live, from_user=SimpleNamespace(id=9), data=token[1], answer=AsyncMock()
        )
        await app.status_callback(callback)
        assert not stopped.is_set()
        callback.from_user.id = 7
        callback.message = request
        await app.status_callback(callback)
        assert not stopped.is_set()
        callback.message = live
        await app.status_callback(callback)
    app.bot.delete_message.assert_awaited_once_with(chat_id=chat.id, message_id=2)
    stopped.clear()
    await app.status_callback(callback)
    assert not stopped.is_set()
