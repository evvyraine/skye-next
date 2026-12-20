"""Replay Telegram messages against persisted rules and a temporary SQLite database.

Guard against silent duplicates, wrong topics, unsafe links, users spending as admins,
unintended voice processing, loss of reply context, and model access to unrelated tools.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from aiogram.types import Message
from openai import AsyncOpenAI

from skye.access import AccessService
from skye.config import Settings
from skye.conversations import ConversationService
from skye.db import Database
from skye.memory import MemoryService
from skye.pricing import PricingService
from skye.quota import QuotaService
from skye.rich import RichMessages
from skye.runtime import AgentRuntime
from skye.sparks import SparkService
from skye.telegram import TelegramApp
from skye.telegram_projects import TelegramProjectService
from skye.threads import ThreadStore
from skye.turns import TurnService


def incoming(mid: int = 1, **fields: object) -> Message:
    return Message.model_validate(
        {
            "message_id": mid,
            "date": 1234,
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": 8, "is_bot": False, "first_name": "A"},
            "is_topic_message": True,
            "message_thread_id": 7,
            **fields,
        }
    )


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[TelegramApp]:
    db = Database(tmp_path / "trigger.db", "test", "medium")
    await db.open()
    instance = object.__new__(TelegramApp)
    instance.database = db
    instance.automations = Mock()
    instance.access = AccessService(db, frozenset({9}))
    instance.bot = AsyncMock()
    instance.bot.me.return_value.username = "test_bot"
    instance.bot.id = 11
    instance.rich = RichMessages(instance.bot)
    instance.attachments = AsyncMock()
    instance.runtime = Mock()
    instance.runtime.run = AsyncMock()
    try:
        yield instance
    finally:
        await db.close()


async def setup(app: TelegramApp, trigger: str, pattern: str, action: str, task: str = "") -> None:
    await app.database.execute_write(
        """INSERT INTO message_rules
        (id,chat_id,thread_id,created_by,enabled,name,trigger,pattern,min_seconds,action,task)
        VALUES ('test',-100,7,9,1,'Test',?,?,10,?,?)""",
        (trigger, pattern, action, task),
    )


async def test_exact_tag_and_dedup(app: TelegramApp) -> None:
    await setup(app, "word", "#баг", "reply", "Noted")
    await app.chat(incoming(1, text="не#баг #баги"))
    await app.chat(incoming(2, text="#баг", message_thread_id=8))
    await app.chat(
        incoming(3, text="#баг", **{"from": {"id": 2, "is_bot": True, "first_name": "Bot"}})
    )
    await asyncio.gather(*(app.chat(incoming(4, text="#БАГ: экран")) for _ in range(2)))
    app.bot.send_rich_message.assert_awaited_once()
    assert app.bot.send_rich_message.await_args.kwargs["reply_parameters"].message_id == 4
    app.runtime.run.assert_not_awaited()


async def test_voice_threshold_and_reply(app: TelegramApp) -> None:
    await setup(app, "voice", "", "transcribe")
    voice = {"file_id": "f", "file_unique_id": "u", "duration": 4}
    app.attachments.transcribe_voice.return_value = "Meet at six."
    await app.chat(incoming(1, voice=voice))
    app.attachments.transcribe_voice.assert_not_awaited()
    await app.chat(incoming(2, voice={**voice, "duration": 62}))
    app.attachments.transcribe_voice.assert_awaited_once()
    assert "Meet at six." in str(app.bot.send_rich_message.await_args)
    app.runtime.run.assert_not_awaited()


async def test_video_trigger_and_cache(app: TelegramApp, monkeypatch: pytest.MonkeyPatch) -> None:
    await setup(app, "link", "short_video", "video")
    monkeypatch.setenv("SKYE_VIDEO_URL", "http://worker")
    download = AsyncMock(return_value=b"video")
    monkeypatch.setattr("skye.trigger_dispatch.download_video", download)
    url = "https://youtube.com/shorts/123456789ab"
    await app.chat(incoming(1, text="https://youtube.com.evil.test/shorts/123456789ab"))
    await app.chat(incoming(2, text="https://youtube.com/watch?v=123456789ab"))
    app.bot.send_video.return_value = incoming(
        90,
        video={
            "file_id": "sent",
            "file_unique_id": "u",
            "duration": 12,
            "width": 200,
            "height": 300,
        },
    )
    await app.chat(
        incoming(
            3, text="Watch", entities=[{"type": "text_link", "url": url, "offset": 0, "length": 5}]
        )
    )
    await app.chat(incoming(4, text=url + "?feature=share"))
    download.assert_awaited_once()
    assert app.bot.send_video.await_count == 2
    sent = app.bot.send_video.await_args.kwargs
    assert sent["video"] == "sent" and sent["message_thread_id"] == 7
    assert sent["reply_parameters"].message_id == 4
    app.runtime.run.assert_not_awaited()


async def test_disabled_or_banned_never_dispatch(app: TelegramApp) -> None:
    from skye.models import Scope

    await setup(app, "phrase", "please help", "reply", "OK")
    await app.database.set_access(Scope("user", 8), "ban", 9)
    await app.chat(incoming(text="PLEASE    help"))
    await app.database.execute_write("UPDATE message_rules SET enabled=0")
    await app.chat(
        incoming(2, text="please help", **{"from": {"id": 5, "is_bot": False, "first_name": "B"}})
    )
    app.bot.send_rich_message.assert_not_awaited()


@pytest.mark.parametrize("action", ["summarize", "connector"])
async def test_scoped_billed_rule(
    app: TelegramApp, action: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = app.database
    store = ThreadStore(db)
    await store.migrate()
    app.telegram_projects = TelegramProjectService(db, store)
    app.conversations = ConversationService(db, store)
    app.quota = QuotaService(db, app.access)
    app.sparks = SparkService(db, PricingService())
    app.turns = TurnService(db, app.access, app.quota, app.sparks)
    app.bot.send_rich_message.return_value = incoming(77, text="Delivered")
    app.attachments.transcribe_voice.return_value = "Meeting at six"
    app.connector_service = Mock()
    invoke = AsyncMock(return_value=True)
    monkeypatch.setattr("skye.telegram.invoke_connector", invoke)
    transcript = []

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        transcript.append(body)
        assert not body.get("tools") and "Meeting at six" in str(body["messages"])
        assert "unrelated" not in str(body["messages"])
        chunk = {
            "id": "test",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "gpt-4o",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "Six."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 42},
        }
        return httpx.Response(
            200,
            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
            headers={"content-type": "text/event-stream"},
        )

    config = Settings(
        telegram_bot_token="123:test", openai_api_key="test", skye_owner_ids="9", _env_file=None
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        client = AsyncOpenAI(api_key="test", http_client=http, max_retries=0)
        app.runtime = AgentRuntime(
            config, app.conversations, MemoryService(db), "unrelated", client=client
        )
        if action == "summarize":
            await setup(app, "voice", "", action)
            source = incoming(24, voice={"file_id": "f", "file_unique_id": "u", "duration": 36})
        else:
            await setup(app, "word", "#баг", action, '{"tool":"example","arguments":{}}')
            source = incoming(24, text="#баг: broken")
        await app.chat(source)
        await app.chat(source)
    (tmp_path / "automation.json").write_text(json.dumps(transcript, indent=2))
    assert len(transcript) == int(action == "summarize")
    assert invoke.await_count == int(action == "connector")
    assert app.bot.send_rich_message.await_count == 1
    assert app.bot.send_rich_message.await_args.kwargs["reply_parameters"].message_id == 24
    row = await db.fetch_one("SELECT payer_id,tokens FROM run_settlements")
    assert row and tuple(row) == (9, 42 if action == "summarize" else 0)
    assert not await db.fetch_one("SELECT id FROM agent_messages")
    assert (await db.fetch_one("SELECT status FROM message_rule_runs"))[0] == "delivered"
