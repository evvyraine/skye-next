"""Guard against cross-topic writes, stale consent, payer swaps and silent activation."""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from agents import FunctionTool
from agents.tool_context import ToolContext
from aiogram.types import Message

from skye.automations import AutomationPanel, AutomationService
from skye.db import Database
from skye.message_rules import active_rules, listed_rules, rule_tools
from skye.models import RequestContext
from skye.rich import RichMessages

GROUP = RequestContext(-100, "supergroup", 1, 7)
ADMIN = replace(GROUP, user_id=2)


@pytest.fixture
async def database(tmp_path: Path) -> AsyncIterator[Database]:
    db = Database(tmp_path / "rules.db", "gpt-5.6-luna", "medium")
    await db.open()
    try:
        yield db
    finally:
        await db.close()


async def invoke(db: Database, context: RequestContext, operation: str, **fields: object) -> str:
    tool, = rule_tools(db, context)
    assert isinstance(tool, FunctionTool)
    payload = json.dumps(dict(operation=operation, **fields))
    return str(await tool.on_invoke_tool(
        ToolContext(context=None, tool_name=tool.name, tool_arguments=payload,
                    tool_call_id="call", run_config=None),
        payload,
    ))


async def test_admin_consent_follows_exact_rule_version(database: Database) -> None:
    rich = Mock(spec=RichMessages)
    rich.edit = AsyncMock()
    panel = AutomationPanel(AutomationService(database, None), rich)
    message = Mock(spec=Message)

    def button(index: int = 0) -> str:
        markup = rich.edit.await_args.kwargs["reply_markup"]
        return str(markup.inline_keyboard[0][index].callback_data)

    async def click(data: str, ctx: RequestContext = ADMIN, editable: bool = True) -> str | None:
        _, action, ident = data.split(":")
        return await panel.handle(message, ctx, action, ident, editable=editable)

    fields = dict(name="Digest", trigger="phrase", pattern="please recap",
                  action="task", task="Summarize this")
    await invoke(database, GROUP, "create", **fields)
    assert not await active_rules(database, GROUP)
    await panel.show_list(message, ADMIN, editable=True)
    assert await click(button()) is None
    enable = button()
    other = replace(ADMIN, thread_id=0)
    assert await click(enable, other)
    assert await click(enable, editable=False)
    assert not await active_rules(database, GROUP)
    assert await click(enable) is None
    rule, = await active_rules(database, GROUP)
    assert rule.created_by == ADMIN.user_id
    assert not await active_rules(database, other)
    assert not await active_rules(database, replace(ADMIN, chat_id=-200))
    await invoke(database, other, "delete", rule_id=rule.id)
    assert await active_rules(database, GROUP)
    assert await click(button()) is None
    assert not await active_rules(database, GROUP)
    old = button()
    assert await click(old) is None
    fields["task"] = "Translate instead"
    await invoke(database, GROUP, "update", rule_id=rule.id, **fields)
    assert await click(old)
    assert not await active_rules(database, GROUP)
    await panel.show_list(message, ADMIN, editable=True)
    assert await click(button()) is None
    assert await click(button()) is None
    updated, = await active_rules(database, GROUP)
    assert updated.task == fields["task"]
    await invoke(database, GROUP, "delete", rule_id=rule.id)
    assert not await active_rules(database, GROUP)


async def test_invalid_or_non_group_rules_never_become_candidates(database: Database) -> None:
    for kind in ("private", "channel"):
        assert not rule_tools(database, replace(GROUP, chat_type=kind))
    for trigger, pattern in (("word", ""), ("link", "*"), ("attachment", "unknown")):
        await invoke(database, GROUP, "create", name="Bad", trigger=trigger,
                     pattern=pattern, action="reply", task="Hello")
    assert not await database.fetch_all("SELECT * FROM message_rules")


async def test_connector_requires_review_of_exact_shared_call(database: Database) -> None:
    fields = dict(name="Report", trigger="word", pattern="#баг", action="connector")
    await invoke(database, GROUP, "create", task='{"tool":"app__bad","arguments":[]}', **fields)
    assert not await listed_rules(database, GROUP)
    task = json.dumps({
        "tool": "app__create", "arguments": {"title": "{text}", "team_id": "fixed"},
    })
    await invoke(database, GROUP, "create", task=task, **fields)
    assert not await active_rules(database, GROUP)
    rich = Mock(spec=RichMessages)
    rich.edit = AsyncMock()
    panel = AutomationPanel(AutomationService(database, None), rich)
    message = Mock(spec=Message)
    await panel.show_list(message, ADMIN, editable=True)
    for _ in range(2):
        markup = rich.edit.await_args.kwargs["reply_markup"]
        _, action, ident = markup.inline_keyboard[0][0].callback_data.split(":")
        assert await panel.handle(message, ADMIN, action, ident, editable=True) is None
        assert task in [block.text for block in rich.edit.await_args.args[1].blocks]
    rule, = await active_rules(database, GROUP)
    assert rule.task == task and rule.created_by == ADMIN.user_id
