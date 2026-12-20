import io
import json
import zipfile
from pathlib import Path
from typing import Any

from agents import FunctionTool
from agents.tool_context import ToolContext

from skye.config import Settings
from skye.db import Database
from skye.manage_profiles import profile_tools
from skye.models import RequestContext
from skye.skills import SkillService


async def test_profile_lifecycle(tmp_path: Path) -> None:
    config = Settings.model_validate(
        dict(telegram_bot_token="123:token", openai_api_key="sk-test", skye_owner_ids="1")
    )
    db = Database(tmp_path / "profiles.db", config.skye_default_model, "medium")
    await db.open()
    chat = RequestContext(-10, "group", 1)
    private = RequestContext(2, "private", 2)

    async def invoke(tool_name: str, action: str, ctx: RequestContext = chat, **args: Any) -> str:
        tool = next(
            t
            for t in profile_tools(db, ctx, config)
            if isinstance(t, FunctionTool) and t.name == tool_name
        )
        payload = json.dumps({"action": action, "explicit_request": True, **args})
        call = ToolContext(
            context=None,
            tool_name=tool.name,
            tool_arguments=payload,
            tool_call_id="call_1",
            run_config=None,
        )
        return str(await tool.on_invoke_tool(call, payload))

    try:
        agent = "manage_agent"
        fields: dict[str, Any] = dict(
            name="Editor", description="Edit prose", instructions="Fix spelling"
        )
        await invoke(agent, "create", explicit_request=False, **fields)
        assert not await db.installed_agents(chat.scope)
        await invoke(agent, "create", **fields)
        (installed,) = await db.installed_agents(chat.scope)
        aid = installed.profile.id
        assert aid in await invoke(agent, "list")
        await invoke(agent, "update", agent_id=aid, name="Proofreader")
        assert "Proofreader" in await invoke(agent, "get", agent_id=aid)
        await invoke(agent, "activate", agent_id=aid)
        assert (await db.get_settings(chat.scope)).active_agent_id == aid
        await db.install_agent(private.scope, aid, 2, private.user_id)
        await invoke(agent, "update", private, agent_id=aid, name="Hijacked")
        assert (await db.installed_agents(private.scope))[0].version.name == "Proofreader"
        await invoke(agent, "delete", agent_id=aid)
        assert not await db.installed_agents(chat.scope)
        assert (await db.get_settings(chat.scope)).active_agent_id is None
        assert await db.installed_agents(private.scope)

        skill = "manage_skill"
        service = SkillService(db, config.skye_max_attachment_bytes)
        md = "---\nname: proof\ndescription: Check prose\n---\nFix spelling."
        await invoke(skill, "create", markdown=md)
        (saved,) = await service.mounted(chat.scope)
        sid = saved.id
        await invoke(skill, "deactivate", skill_id=sid)
        assert not await service.mounted(chat.scope)
        assert sid in await invoke(skill, "list")
        await invoke(skill, "update", skill_id=sid, markdown=md.replace("spelling", "grammar"))
        await invoke(skill, "delete", private, skill_id=sid)
        assert "grammar" in await invoke(skill, "get", skill_id=sid)
        await invoke(skill, "activate", skill_id=sid)
        assert (await service.mounted(chat.scope))[0].id == sid
        await invoke(skill, "delete", skill_id=sid)
        assert not await service.list(chat.scope)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("proof/references/SKILL.md", "Example only")
            archive.writestr("proof/SKILL.md", md)
        bundle = await service.upload(chat.scope, 1, "proof.zip", buf.getvalue())
        await invoke(skill, "update", skill_id=bundle.id, markdown=md.replace("proof", "editor"))
        updated = await service.require(chat.scope, bundle.id)
        with zipfile.ZipFile(io.BytesIO(updated.archive)) as archive:
            assert archive.read("editor/references/SKILL.md") == b"Example only"
            assert b"name: editor" in archive.read("editor/SKILL.md")
    finally:
        await db.close()
