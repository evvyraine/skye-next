"""Exercise wrong scopes, revoked shares, router escapes, schema failures and false success."""

import json
from pathlib import Path
from typing import Any, Self
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolResult, TextContent, Tool

from skye import rule_connector
from skye.connectors import ComposioAPI, ConnectorService
from skye.db import Database
from skye.models import AppConnector, ConnectorShare, CustomConnector, RequestContext


async def test_shared_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database(tmp_path / "rules.db", "gpt-5.6-luna", "medium")
    await db.open()
    service = ConnectorService(db, None)
    group = RequestContext(-10, "supergroup", 1)
    calls: list[dict[str, Any]] = []
    schema = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "team": {"const": 42}},
        "required": ["title", "team"],
        "additionalProperties": False,
    }
    names = ["create", "COMPOSIO_MULTI_EXECUTE_TOOL", "COMPOSIO_REMOTE_WORKBENCH"]
    result = CallToolResult(content=[], structuredContent={"success": True})

    class Server:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def list_tools(self) -> list[Tool]:
            return [Tool(name=name, inputSchema=schema) for name in names]

        async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
            calls.append(arguments)
            return result

    monkeypatch.setattr(rule_connector, "MCPServerStreamableHttp", Server)
    text = '{"team":0,"title":"{text}"}'
    task = json.dumps({"tool": "mcp_abc__create", "arguments": {"title": "{text}", "team": 42}})

    async def invoke(rule: str = task, ctx: RequestContext = group) -> bool:
        return await rule_connector.invoke_connector(service, ctx, rule, text)

    try:
        await db.save_custom_connector(
            CustomConnector("abc", 9, "App", "https://example.org", {}, True, "", "")
        )
        assert not await invoke()
        await db.save_connector_share(
            ConnectorShare("s", -10, "", 9, "Owner", "custom", "abc", "", True, "")
        )
        assert not await invoke(ctx=RequestContext(9, "private", 9))
        assert not await invoke(ctx=RequestContext(-11, "group", 1))
        for name in [*names[1:], "unknown", "{text}"]:
            assert not await invoke(task.replace("create", name))
        assert not await invoke(task.replace("42", "17"))
        assert not await invoke(task.replace("title", "{text}"))
        assert not calls
        assert await invoke()
        assert calls == [{"title": text, "team": 42}]
        result = CallToolResult(content=[TextContent(type="text", text="Issue created")])
        assert await invoke()
        result = CallToolResult(
            content=[TextContent(type="text", text=json.dumps({"id": "LIN-123", "title": text}))]
        )
        assert await invoke()
        result.isError = True
        assert not await invoke()
        result = CallToolResult(content=[], structuredContent={"success": False})
        assert not await invoke()
        result = CallToolResult(content=[])
        assert not await invoke()
        await db.delete_connector_share("s")
        assert not await invoke()
        assert len(calls) == 6

        client = AsyncMock(spec=ComposioAPI)
        service.client = client
        client.create_session.return_value = ("session", "https://example.org", {})
        account = AppConnector("linear", "Linear", "connected", "pin")
        client.list_accounts.return_value = [account]
        await db.save_connector_share(
            ConnectorShare("app", -10, "", 9, "Owner", "app", "linear", "", True, "")
        )
        names = ["LINEAR_CREATE_ISSUE", "COMPOSIO_MULTI_EXECUTE_TOOL", "GMAIL_SEND_EMAIL"]
        result = CallToolResult(content=[], structuredContent={"successful": True})
        direct = task.replace("mcp_abc__create", "cmp_9__LINEAR_CREATE_ISSUE")
        for name in names[1:]:
            assert not await invoke(direct.replace(names[0], name))
        assert await invoke(direct)
        assert client.create_session.call_args.args[1:] == (["linear"], {"linear": "pin"})
        client.list_accounts.return_value = [account, account]
        assert not await invoke(direct)
        assert len(calls) == 7
    finally:
        await db.close()
