"""Exercise SDK dispatch against real Telegram state in SQLite."""

import json
from pathlib import Path

import pytest
from agents import FunctionTool
from agents.tool_context import ToolContext

from skye.config import Settings
from skye.db import Database
from skye.manage_preferences import preference_tools
from skye.models import RequestContext
from skye.telegram_projects import MAX_PROJECTS, TelegramProjectService


@pytest.fixture
async def database(tmp_path: Path):
    db = Database(tmp_path / "skye.db", "test", "medium")
    await db.open()
    try:
        yield db
    finally:
        await db.close()


@pytest.fixture
def config():
    return Settings(
        telegram_bot_token="123:token",
        openai_api_key="sk-test",
        skye_owner_ids="1",
        skye_canonical_threads=False,
        _env_file=None,
    )


def client(db, config, context):
    tools = {
        tool.name: tool
        for tool in preference_tools(db, context, config)
        if isinstance(tool, FunctionTool)
    }

    async def invoke(action, **args):
        payload = json.dumps(args)
        ctx = ToolContext(
            context=None,
            tool_name=action,
            tool_arguments=payload,
            tool_call_id="call_1",
            run_config=None,
        )
        return json.loads(await tools[action].on_invoke_tool(ctx, payload))

    return tools, invoke


async def test_group_changes_only_callers_picker(database, config):
    tools, call = client(database, config, RequestContext(-77, "supergroup", 42))
    assert not any("project" in name for name in tools)
    _, private = client(database, config, RequestContext(42, "private", 42))
    assert await call("get_models") == {
        "text": config.skye_default_model,
        "image": config.skye_image_model,
    }
    for kind in ("image", "text"):
        choices = await call("list_models", kind=kind)
        chosen = choices[-1]["id"]
        assert "error" in await call("set_model", kind=kind, model_id="not-listed")
        await call("set_model", kind=kind, model_id=chosen)
        assert (await private("get_models"))[kind] == chosen
    assert await database.model_preferences(42) == (
        config.skye_text_models[-1].id,
        config.skye_image_models[-1].id,
    )
    assert await database.model_preferences(-77) == (None, None)


async def test_project_lifecycle_and_boundaries(database, config):
    _, call = client(database, config, RequestContext(42, "private", 42))
    _, other = client(database, config, RequestContext(43, "private", 43))
    service = TelegramProjectService(database)
    skye = (await call("list_projects"))[0]
    assert "error" in await call(
        "delete_project", project_id=skye["id"], confirm_name="Skye", confirmed=True
    )
    for invalid in ({"name": " "}, {"emoji": "abc"}, {"instructions": "x" * 12001}):
        assert "error" in await call("create_project", **({"name": "Test"} | invalid))
    created = await call("create_project", name="  My   Work ", instructions="secret")
    pid = created["id"]
    assert (await service.active(42)).id == pid
    assert "error" in await other("get_project", project_id=pid)
    assert "error" in await other("update_project", project_id=pid, name="mine")
    assert "error" in await other("select_project", project_id=pid)
    for action in ("reset_project", "delete_project"):
        assert "error" in await other(
            action, project_id=pid, confirm_name="My Work", confirmed=True
        )
    assert (await call("get_project", project_id=pid))["instructions"] == "secret"
    await call("select_project", project_id=skye["id"])
    assert (await service.active(42)).kind == "skye"
    await call("select_project", project_id=pid)
    await call("update_project", project_id=pid, name="New", emoji="💻", instructions="")
    project = await service.active(42)
    assert (project.name, project.emoji, project.instructions) == ("New", "💻", "")
    session = await service.conversation_id(project)
    await database.add_session_items(session, [{"role": "user", "content": "private"}])
    for action in ("reset_project", "delete_project"):
        assert "error" in await call(action, project_id=pid, confirm_name="New", confirmed=False)
        assert "error" in await call(action, project_id=pid, confirm_name="My Work", confirmed=True)
    assert await database.session_has_items(session)
    await call("reset_project", project_id=pid, confirm_name="New", confirmed=True)
    assert not await database.session_has_items(session)
    assert (await service.active(42)).id == pid
    await call("delete_project", project_id=pid, confirm_name="New", confirmed=True)
    assert (await service.active(42)).kind == "skye"
    assert await database.telegram_project(42, pid) is None
    for i in range(MAX_PROJECTS - 1):
        await service.create(42, name=str(i))
    assert "error" in await call("create_project", name="Overflow")
