"""Deterministic matching and delivery for topic-bound message automations."""

import asyncio
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from agents import FunctionTool, function_tool
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, Message

from .db import Database
from .group_context import GroupContextService
from .message_rules import MessageRule
from .telegram_threads import api_thread_id, reply_parameters
from .video import VideoError, download_video, normalize_video_url, video_available

_MEDIA = ("animation", "photo", "audio", "video", "voice", "video_note", "document", "sticker")
_LIMITS = {"video": 30, "transcribe": 60, "connector": 20, "reply": 100}


@dataclass(slots=True)
class Match:
    rule: MessageRule
    text: str
    url: str = ""
    completed: bool = False


def links(message: Message) -> Iterator[str]:
    text = message.text or message.caption or ""
    entities = message.entities or message.caption_entities or ()
    for entity in entities:
        if entity.type == "text_link" and entity.url:
            yield entity.url
        elif entity.type == "url":
            raw = entity.extract_from(text)
            yield raw if "://" in raw else "https://" + raw
    if not any(item.type in {"url", "text_link"} for item in entities):
        for raw in re.findall(r"https?://[^\s<>]+", text, re.I):
            yield raw.rstrip(".,;:!?)]}")


def _domain(url: str, pattern: str) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (
            parts.scheme in {"http", "https"}
            and parts.username is None
            and (host == pattern or host.endswith("." + pattern))
        )
    except ValueError:
        return False


def match_message(message: Message, rules: list[MessageRule]) -> Match | None:
    text = message.text or message.caption or ""
    if not text and message.rich_message:
        text = GroupContextService.text(message)
    if text.lstrip().startswith("/"):
        return None
    normalized = " ".join(text.casefold().split())
    for rule in rules:
        pattern = rule.pattern
        if rule.trigger in {"word", "phrase"}:
            needle = re.escape(" ".join(pattern.casefold().split()))
            if re.search(r"(?<!\w)" + needle + r"(?!\w)", normalized):
                return Match(rule, text)
        elif rule.trigger == "voice":
            if message.voice and message.voice.duration >= rule.min_seconds:
                return Match(rule, text)
        elif rule.trigger == "attachment":
            kind = next((name for name in _MEDIA if getattr(message, name, None)), None)
            if kind and pattern in {"any", kind}:
                return Match(rule, text)
        elif rule.trigger == "link":
            for url in links(message):
                video = normalize_video_url(url)
                if pattern == "short_video":
                    if not video:
                        continue
                elif not _domain(url, pattern):
                    continue
                if rule.action != "video" or video:
                    return Match(rule, text, video or url)
    return None


async def claim(database: Database, match: Match, mid: int) -> bool:
    """One external effect per source message, even across update retries and restarts."""
    rule = match.rule
    now = int(time.time())
    day = now - now % 86400
    async with database.transaction() as conn:
        await conn.execute("DELETE FROM message_rule_runs WHERE created<?", (now - 7 * 86400,))
        await conn.execute("DELETE FROM video_cache WHERE created<?", (now - 86400,))
        cursor = await conn.execute(
            """INSERT OR IGNORE INTO message_rule_runs
            (chat_id,message_id,rule_id,created,action,status)
            SELECT chat_id,?,id,?,action,'running' FROM message_rules
            WHERE chat_id=? AND thread_id=? AND id=? AND enabled=1 AND created_by=?
            AND action=? AND task=? AND trigger=? AND pattern=? AND min_seconds=?
            AND (SELECT count(*) FROM message_rule_runs WHERE chat_id=? AND created>=?
                 AND (action=? OR (? IN ('task','summarize') AND action IN ('task','summarize'))))<?
            AND (SELECT count(*) FROM message_rule_runs WHERE chat_id=? AND created>?)<8""",
            (
                mid,
                now,
                rule.chat_id,
                rule.thread_id,
                rule.id,
                rule.created_by,
                rule.action,
                rule.task,
                rule.trigger,
                rule.pattern,
                rule.min_seconds,
                rule.chat_id,
                day,
                rule.action,
                rule.action,
                _LIMITS.get(rule.action, 20),
                rule.chat_id,
                now - 60,
            ),
        )
        return cursor.rowcount == 1


async def post_video(bot: Bot, database: Database, message: Message, url: str) -> Message:
    """Cache only Telegram identifiers scoped to this chat. Never store download bytes."""
    canonical = normalize_video_url(url)
    if not canonical or not video_available():
        raise VideoError("Video unavailable")
    now = int(time.time())
    chat_id = message.chat.id
    row = await database.fetch_one(
        "SELECT file_id FROM video_cache WHERE chat_id=? AND url=? AND created>?",
        (chat_id, canonical, now - 86400),
    )

    async def send(video: str | BufferedInputFile) -> Message:
        return await bot.send_video(
            chat_id=chat_id,
            video=video,
            supports_streaming=True,
            message_thread_id=api_thread_id(message),
            reply_parameters=reply_parameters(message),
        )

    if row:
        try:
            return await send(str(row["file_id"]))
        except TelegramBadRequest as error:
            if "file" not in error.message.lower():
                raise
    data = await download_video(canonical)
    sent = await send(BufferedInputFile(data, filename="video.mp4"))
    if sent.video:
        await database.execute_write(
            "INSERT OR REPLACE INTO video_cache(chat_id,url,file_id,created) VALUES(?,?,?,?)",
            (chat_id, canonical, sent.video.file_id, now),
        )
    return sent


def direct_video_tool(bot: Bot, database: Database, message: Message) -> FunctionTool | None:
    if not video_available():
        return None
    urls = [
        url
        for item in (message, message.reply_to_message)
        if item
        for raw in links(item)
        if (url := normalize_video_url(raw))
    ]
    if not urls:
        return None
    lock = asyncio.Lock()
    complete = False

    @function_tool
    async def download_video() -> str:
        """Send the first attached TikTok, YouTube Short or Instagram Reel as a Telegram video.

        Only call on a direct request to download or send that clip. Never for a summary.
        Delivery is automatic. Do not retry through other tools.
        """
        nonlocal complete
        async with lock:
            if complete:
                return "Already delivered."
            try:
                await post_video(bot, database, message, urls[0])
            except VideoError:
                return "Video unavailable or too large. Do not retry."
            complete = True
            return "Video delivered."

    return download_video
