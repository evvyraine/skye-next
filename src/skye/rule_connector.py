"""One admin-approved group action. The caller authorizes, deduplicates and bills."""

import asyncio
import json
import re
from contextlib import AsyncExitStack, suppress
from typing import Any

from agents.mcp import MCPServerStreamableHttp
from agents.mcp.server import MCPServerStreamableHttpParams
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from mcp.types import CallToolResult, TextContent
from referencing import Registry

from .connectors import (
    ConnectorService,
    composio_user_key,
    mcp_label,
    public_mcp_client,
    public_tool_name,
)
from .models import ConnectorShare, RequestContext


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate key")
    return obj


def _render(value: Any, text: str, field: str = "") -> Any:
    if isinstance(value, str):
        if "{text}" in value and field.casefold() not in {
            "text",
            "title",
            "summary",
            "description",
            "message",
            "body",
            "content",
            "subject",
            "comment",
            "notes",
        }:
            raise ValueError("Only content fields may use message text")
        return value.replace("{text}", text)
    if isinstance(value, list):
        return [_render(item, text, field) for item in value]
    if isinstance(value, dict):
        if any("{text}" in key for key in value):
            raise ValueError("Dynamic key")
        return {key: _render(item, text, key) for key, item in value.items()}
    return value


def validate_arguments(arguments: dict[str, Any]) -> None:
    _render(arguments, "")


def _matches(share: ConnectorShare, label: str, action: str) -> bool:
    if share.kind == "custom":
        return label == mcp_label("mcp", share.ref)
    # Only direct toolkit actions; never route via Composio's meta-tools.
    return (
        label == mcp_label("cmp", str(share.owner_id))
        and bool(re.fullmatch("[a-z0-9]+", share.ref))
        and action.startswith(share.ref.upper() + "_")
    )


def _confirmed(result: CallToolResult) -> bool:
    if result.isError:
        return False
    data: Any = result.structuredContent
    if data is None:
        texts = [item.text for item in result.content if isinstance(item, TextContent)]
        if not texts or len(texts) != len(result.content):
            return False
        if len(texts) == 1:
            try:
                data = json.loads(texts[0], object_pairs_hook=_unique)
            except ValueError:
                # MCP tools commonly report a successful create with plain text.
                return bool(texts[0].strip())
    if isinstance(data, dict):
        if data.get("error") or data.get("errors"):
            return False
        flags = [data[key] for key in ("success", "successful", "ok") if key in data]
        return all(flag is True for flag in flags) if flags else True
    return bool(data) if data is not None else True


async def _endpoint(
    service: ConnectorService, share: ConnectorShare, stack: AsyncExitStack
) -> MCPServerStreamableHttpParams:
    if share.kind == "custom":
        custom = await service.database.get_custom_connector(share.owner_id, share.ref)
        if not custom or not custom.enabled:
            raise ValueError("Disabled connector")
        return MCPServerStreamableHttpParams(
            url=custom.url,
            headers=custom.headers,
            httpx_client_factory=public_mcp_client,
            timeout=service.timeout_seconds,
        )

    # The normal bridge caches by owner and toolkit list, not account. Isolate
    # this invocation to one currently shared toolkit and one active account.
    client = service.client
    if client is None:
        raise ValueError("Missing client")
    key = composio_user_key(share.owner_id)
    accounts = [
        app.account_id
        for app in await client.list_accounts(key)
        if app.slug == share.ref and app.status == "connected"
    ]
    if len(accounts) != 1 or not accounts[0]:
        raise ValueError("Missing or ambiguous account")
    session, url, headers = await client.create_session(key, [share.ref], {share.ref: accounts[0]})
    stack.push_async_callback(client.delete_session, session)
    return MCPServerStreamableHttpParams(url=url, headers=headers, timeout=service.timeout_seconds)


async def invoke_connector(
    service: ConnectorService, context: RequestContext, task: str, text: str
) -> bool:
    """Return true only for explicit success; false includes unknown outcomes, never retry."""
    if context.chat_type not in {"group", "supergroup"}:
        return False
    stack = AsyncExitStack()
    try:
        rule = json.loads(task, object_pairs_hook=_unique)
        if not isinstance(rule, dict) or rule.keys() != {"tool", "arguments"}:
            return False
        name = rule["tool"]
        if not isinstance(name, str) or not isinstance(rule["arguments"], dict):
            return False
        label, _, action = name.partition("__")
        if (
            not re.fullmatch("[A-Za-z0-9_-]+", action)
            or name != public_tool_name(label, action)
            or action.upper().startswith("COMPOSIO")
            or re.search(
                r"(?i)(?:^|[_-])(proxy|workbench|code|shell|execute|exec)(?:[_-]|$)", action
            )
        ):
            return False
        args = _render(rule["arguments"], text)
        json.dumps(args, allow_nan=False)
        async with asyncio.timeout(service.timeout_seconds):
            shares = await service.database.list_connector_shares(chat_id=context.chat_id)
            matches = [s for s in shares if _matches(s, label, action)]
            if len(matches) != 1:
                return False
            share = matches[0]
            params = await _endpoint(service, share, stack)
            # Inspect raw names and isError before the SDK flattens them.
            server = await stack.enter_async_context(
                MCPServerStreamableHttp(
                    params=params,
                    name=label,
                    client_session_timeout_seconds=service.timeout_seconds,
                )
            )
            tools = [
                t for t in await server.list_tools() if public_tool_name(label, t.name) == name
            ]
            if len(tools) != 1 or tools[0].name != action:
                return False
            schema = tools[0].inputSchema
            if (
                schema.get("type") != "object"
                or not args.keys() <= schema.get("properties", {}).keys()
                or schema.get("$schema", "https://json-schema.org/draft/2020-12/schema")
                != "https://json-schema.org/draft/2020-12/schema"
            ):
                return False
            Draft202012Validator.check_schema(schema)
            Draft202012Validator(schema, registry=Registry()).validate(args)
            if await service.database.connector_share(share.id) != share:
                return False
            if share.kind == "custom" and await _endpoint(service, share, stack) != params:
                return False
            return _confirmed(await server.call_tool(action, args))
    except Exception:
        # Connector errors can include credentials, user data or remote content.
        return False
    finally:
        with suppress(Exception):
            await stack.aclose()
