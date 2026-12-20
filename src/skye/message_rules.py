"""Group message rules. Only panel callbacks can activate a reviewed revision."""

import json
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Literal

from agents import Tool, function_tool

from .db import Database
from .models import RequestContext
from .rule_connector import validate_arguments

Trigger = Literal["word", "phrase", "link", "voice", "attachment"]
Action = Literal["video", "transcribe", "summarize", "connector", "reply", "task"]


@dataclass(frozen=True, slots=True)
class MessageRule:
    id: str
    chat_id: int
    thread_id: int
    created_by: int
    enabled: bool
    name: str
    trigger: str
    pattern: str
    min_seconds: int
    action: str
    task: str


async def listed_rules(
    database: Database, context: RequestContext, *, active_only: bool = False
) -> list[MessageRule]:
    """Specific matches first, then longer patterns, with stable id tie-breaking."""
    if context.chat_type not in {"group", "supergroup"}:
        return []
    rows = await database.fetch_all(
        """SELECT id, chat_id, thread_id, created_by, enabled, name, trigger, pattern,
                  min_seconds, action, task
           FROM message_rules WHERE chat_id=? AND thread_id=? AND (NOT ? OR enabled=1)
           ORDER BY CASE trigger WHEN 'phrase' THEN 0 WHEN 'word' THEN 1
                    WHEN 'link' THEN 2 WHEN 'voice' THEN 3 ELSE 4 END,
                    (pattern='any'), length(pattern) DESC, min_seconds DESC, id""",
        (context.chat_id, context.thread_id, active_only),
    )
    return [MessageRule(**{**dict(row), "enabled": bool(row["enabled"])}) for row in rows]


async def active_rules(database: Database, context: RequestContext) -> list[MessageRule]:
    return await listed_rules(database, context, active_only=True)


async def review_rule(
    database: Database, context: RequestContext, rule_id: str
) -> tuple[MessageRule, int] | None:
    if context.chat_type not in {"group", "supergroup"}:
        return None
    row = await database.fetch_one(
        "SELECT * FROM message_rules WHERE chat_id=? AND thread_id=? AND id=?",
        (context.chat_id, context.thread_id, rule_id),
    )
    if not row:
        return None
    values = dict(row)
    revision = int(values.pop("revision"))
    values["enabled"] = bool(values["enabled"])
    return MessageRule(**values), revision


async def change_rule(
    database: Database, context: RequestContext, rule: MessageRule, revision: int, operation: str
) -> bool:
    """Compare and swap so old buttons cannot authorize edits or switch the payer."""
    if context.chat_type not in {"group", "supergroup"}:
        return False
    scope = (context.chat_id, context.thread_id, rule.id, revision)
    if operation == "delete":
        cursor = await database.execute_write(
            "DELETE FROM message_rules WHERE chat_id=? AND thread_id=? AND id=? AND revision=?",
            scope,
        )
    elif operation in {"enable", "pause"}:
        enable = operation == "enable"
        cursor = await database.execute_write(
            """UPDATE message_rules SET enabled=?, revision=revision+1,
               created_by=CASE WHEN ? THEN ? ELSE created_by END
               WHERE chat_id=? AND thread_id=? AND id=? AND revision=? AND enabled<>?""",
            (enable, enable, context.user_id, *scope, enable),
        )
    else:
        return False
    return cursor.rowcount == 1


def _connector_preview(task: str) -> str:
    try:
        call = json.loads(task)
        if (
            isinstance(call, dict)
            and set(call) == {"tool", "arguments"}
            and isinstance(call["tool"], str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", call["tool"])
            and isinstance(call["arguments"], dict)
        ):
            validate_arguments(call["arguments"])
            return json.dumps(call, allow_nan=False, ensure_ascii=False)
    except ValueError, RecursionError:
        pass
    raise ValueError("Provide JSON with an exact public tool name and an arguments object.")


def _pattern(trigger: str, pattern: str, seconds: int) -> str:
    if not 0 <= seconds <= 86400 or (seconds and trigger != "voice"):
        raise ValueError("Only voice supports min_seconds (0–86400).")
    if trigger == "voice":
        if pattern:
            raise ValueError("Leave pattern empty for voice.")
        return ""
    if trigger == "attachment":
        pattern = pattern.lower() or "any"
        if pattern not in {
            "any",
            "photo",
            "video",
            "audio",
            "document",
            "voice",
            "sticker",
            "animation",
            "video_note",
        }:
            raise ValueError("Use an attachment type or any.")
    if not pattern or len(pattern) > 200 or not pattern.isprintable():
        raise ValueError("Provide a printable pattern of 1–200 characters.")
    if trigger == "word" and len(pattern.split()) != 1:
        raise ValueError("Use phrase for multiple words.")
    if trigger == "link":
        pattern = pattern.lower()
        if pattern != "short_video" and not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", pattern
        ):
            raise ValueError("Use a domain without protocol or path, or short_video.")
    return pattern


def rule_tools(
    database: Database,
    context: RequestContext,
    on_saved: Callable[[str], Awaitable[bool]] | None = None,
) -> list[Tool]:
    """The caller registers these only on direct group administrator turns."""
    if context.chat_type not in {"group", "supergroup"}:
        return []

    @function_tool(strict_mode=False)
    async def manage_message_rules(
        operation: Literal["list", "create", "update", "pause", "delete"],
        rule_id: str = "",
        name: str = "",
        trigger: Trigger | None = None,
        pattern: str = "",
        min_seconds: int = 0,
        action: Action | None = None,
        task: str = "",
    ) -> str:
        """Manage rules in this group topic. List for rule_id; update replaces all fields.

        Supply name, trigger, action. Word (including hashtags) or phrase takes a literal;
        link takes a domain or short_video (TikTok, YouTube Shorts, Instagram Reels); voice
        takes optional min_seconds; attachment takes a Telegram media type or any. Video
        requires link, transcribe requires voice. Task is a reply template or fixed AI
        instruction.
        Connector task is JSON text: {"tool":"exact_public_name","arguments":{"title":"{text}"}}.
        Use only known shared group app tools, never guess a name. One billed call per match.
        Only use {text} in title, description, body, text, summary, subject, comment, notes,
        message or content. Never include secrets. Arguments are shown to the whole chat.
        Create/update always pauses. Follow the returned activation instructions.
        Never claim activation. AI runs charge the enabling admin or group sponsor.
        """
        if operation == "list":
            return json.dumps(
                [asdict(r) for r in await listed_rules(database, context)], ensure_ascii=False
            )
        if operation in {"pause", "delete"}:
            current = await review_rule(database, context, rule_id)
            if not current:
                return "Rule not found."
            rule, revision = current
            if operation == "pause" and not rule.enabled:
                return "Already paused."
            if not await change_rule(database, context, rule, revision, operation):
                return "Rule changed. List again."
            return "Deleted." if operation == "delete" else "Paused."

        name = " ".join(name.split())
        if not name or len(name) > 64 or not name.isprintable() or not trigger or not action:
            return "Provide a name (1–64 printable characters), trigger and action."
        if action == "video" and trigger != "link":
            return "Video requires a link trigger."
        if action == "transcribe" and trigger != "voice":
            return "Transcribe requires a voice trigger."
        task = task.strip()
        try:
            pattern = _pattern(trigger, pattern.strip(), min_seconds)
            if action == "connector":
                task = _connector_preview(task)
        except ValueError as error:
            return str(error)
        if action in {"reply", "task"} and not task:
            return "Provide a reply template or AI instruction."
        if len(task) > 2000 or (task and not task.replace("\n", "").isprintable()):
            return "Use at most 2000 printable characters for task."
        fields = (context.user_id, name, trigger, pattern, min_seconds, action, task)
        scope = (context.chat_id, context.thread_id)
        if operation == "create":
            rule_id = secrets.token_hex(8)
            cursor = await database.execute_write(
                """INSERT INTO message_rules
                   (id, chat_id, thread_id, created_by, name, trigger, pattern,
                    min_seconds, action, task)
                   SELECT ?,?,?,?,?,?,?,?,?,? WHERE
                   (SELECT count(*) FROM message_rules WHERE chat_id=? AND thread_id=?) < 20""",
                (rule_id, *scope, *fields, *scope),
            )
            if not cursor.rowcount:
                return "This topic already has 20 message rules."
        else:
            cursor = await database.execute_write(
                """UPDATE message_rules SET created_by=?, name=?, trigger=?, pattern=?,
                   min_seconds=?, action=?, task=?, enabled=0, revision=revision+1
                   WHERE chat_id=? AND thread_id=? AND id=?""",
                (*fields, *scope, rule_id),
            )
            if not cursor.rowcount:
                return "Rule not found."
        if on_saved is not None and await on_saved(rule_id):
            return f"Saved {rule_id}, inactive. An admin must press Enable on the preview."
        return f"Saved {rule_id}, inactive. Admin: /settings → Automations → {name} → Enable."

    return [manage_message_rules]
