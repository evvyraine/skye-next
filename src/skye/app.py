from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from importlib.resources import files
from pathlib import Path
from typing import Any

import httpx
import structlog
from agents import set_default_openai_client, set_tracing_disabled
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import (
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
)
from aiohttp import web
from openai import AsyncOpenAI
from pydantic import ValidationError
from structlog.types import Processor

from .access import AccessService
from .attachments import AttachmentService
from .audio import AudioService
from .automations import AutomationService
from .billing import BillingService
from .config import Settings
from .connectors import ComposioClient, ConnectorService
from .conversations import ConversationService
from .custom_agents import CustomAgentService
from .db import Database
from .exa import ExaService
from .fal import FalClient
from .group_context import GroupContextService
from .images import FalImageService, ImageProvider, ImageService
from .library import MediaLibrary
from .local_audio import LocalAudio
from .media_groups import MediaGroupService
from .memory import MemoryService
from .model_catalog import TEXT_USD
from .model_traffic import ModelCallTransport
from .moderation import ModerationService
from .ops_config import describe_fields
from .pricing import ModelPrice, PricingService
from .runtime import OPENAI_MAX_RETRIES, AgentRuntime
from .sandbox import SandboxService
from .skills import SkillService
from .sparks import SparkService
from .telegram import COMMANDS, PRIVATE_COMMANDS, TelegramApp, UpdateMiddleware
from .telegram_projects import TelegramProjectService
from .threads import ThreadStore
from .web_api import create_app as create_web_app
from .web_events import WebEventStore

log = structlog.get_logger()


class _JsonStreamHandler(logging.StreamHandler[Any]):
    """Marks the one handler the logging pipeline installs, for idempotent setup."""

    is_json_handler = True


def configure_logging() -> None:
    """Route application and dependency logs through one JSON pipeline.

    `structlog.stdlib.ProcessorFormatter` sends both application events and
    standard-library logs from aiogram, httpx and openai through the same
    processors, so every line is one JSON object on stdout with a `level` field.
    Dozzle detects JSON automatically, colour-codes levels and can query the
    stream with SQL. Safe to call more than once: the pipeline is installed once.
    """
    root = logging.getLogger()
    if any(getattr(handler, "is_json_handler", False) for handler in root.handlers):
        return
    pre_chain: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.format_exc_info,
    ]
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=pre_chain,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = _JsonStreamHandler()
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    structlog.configure(
        processors=[*pre_chain, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def load_base_prompt(path: Path) -> str:
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return files("skye").joinpath("BASE_PROMPT.md").read_text(encoding="utf-8")


async def run() -> None:
    configure_logging()
    base = load_settings()
    database = Database(
        base.skye_database_path,
        base.skye_default_model,
        base.skye_default_reasoning,
    )
    await database.open()
    config = await _effective_settings(database, base)
    config.require_openrouter()
    if config.skye_web_enabled and not config.skye_canonical_threads:
        raise ValueError("Web requires SKYE_CANONICAL_THREADS and the offline migration")
    events = WebEventStore(database) if config.skye_canonical_threads else None
    threads = (
        ThreadStore(database, events=events) if config.skye_canonical_threads else None
    )
    if threads is not None:
        await threads.require_schema()
        interrupted = await threads.interrupt_runs()
        if interrupted:
            log.warning("runs_interrupted_on_start", count=interrupted)

    proxy_url = config.skye_proxy_url
    http_client = httpx.AsyncClient(
        transport=ModelCallTransport(
            httpx.AsyncHTTPTransport(proxy=proxy_url) if proxy_url else httpx.AsyncHTTPTransport()
        ),
        timeout=httpx.Timeout(600, connect=10),
        follow_redirects=True,
    )
    client = AsyncOpenAI(
        api_key=config.provider_api_key,
        base_url=config.provider_base_url,
        max_retries=OPENAI_MAX_RETRIES,
        http_client=http_client,
    )
    # Pictures and audio are chosen separately: either on fal.ai directly or on
    # separate OpenAI-compatible endpoints (e.g. a chat gateway). Without
    # overrides the compatible clients reuse the chat client.
    image_client: AsyncOpenAI | None = None
    audio_client: AsyncOpenAI | None = None
    fal_client: FalClient | None = None

    def fal() -> FalClient:
        nonlocal fal_client
        if fal_client is None:
            fal_client = FalClient(
                config.fal_key, timeout_seconds=float(config.skye_run_timeout_seconds)
            )
        return fal_client

    images: ImageProvider
    if config.images_on_fal:
        images = FalImageService(
            fal(),
            config.skye_fal_image_model,
            config.skye_fal_image_edit_model,
            config.skye_max_attachment_bytes,
        )
    else:
        image_client = (
            AsyncOpenAI(
                api_key=config.image_api_key,
                base_url=config.image_base_url,
                max_retries=OPENAI_MAX_RETRIES,
                http_client=http_client,
            )
            if config.image_endpoint_overridden
            else client
        )
        images = ImageService(
            image_client, config.skye_image_model, config.skye_max_attachment_bytes
        )

    audio: AudioService
    if config.audio_on_fal:
        audio = AudioService.from_settings(config, fal=fal())
    elif config.audio_on_local:
        audio = AudioService.from_settings(config, local=LocalAudio(config))
    else:
        audio_client = (
            AsyncOpenAI(
                api_key=config.audio_api_key,
                base_url=config.audio_base_url,
                max_retries=OPENAI_MAX_RETRIES,
                http_client=http_client,
            )
            if config.audio_endpoint_overridden
            else client
        )
        audio = AudioService.from_settings(config, client=audio_client)
    log.info(
        "media_endpoints",
        images="fal" if config.images_on_fal else "compatible",
        audio="fal" if config.audio_on_fal else "local" if config.audio_on_local else "compatible",
        image_override=config.image_endpoint_overridden and not config.images_on_fal,
        audio_override=(
            config.audio_endpoint_overridden
            and not config.audio_on_fal
            and not config.audio_on_local
        ),
    )
    set_default_openai_client(client, use_for_tracing=False)
    set_tracing_disabled(True)

    bot = Bot(
        config.telegram_bot_token,
        session=AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession(),
    )
    dispatcher = Dispatcher()
    conversations = ConversationService(database, threads)
    memory = MemoryService(database)
    await database.configure_connector_encryption(config.skye_connector_encryption_key)
    custom_agents = CustomAgentService(database)
    composio = ComposioClient(config.composio_api_key) if config.composio_api_key else None
    if config.composio_api_key:
        log.info(
            "composio_configured",
            key_prefix=config.composio_api_key.split("_", 1)[0],
            key_length=len(config.composio_api_key),
        )
    connectors = ConnectorService(
        database,
        composio,
        timeout_seconds=config.skye_connector_timeout_seconds,
    )
    groups = GroupContextService(config, database, bot)
    media_groups = MediaGroupService(config, database)
    attachments = AttachmentService(config, bot, audio)

    access = AccessService(database, config.skye_owner_ids)
    sparks = SparkService(
        database,
        PricingService(
            sparks_per_rub=config.skye_sparks_per_rub,
            connector_price_rub=config.skye_connector_call_rub,
            model_prices={
                model: ModelPrice(*(rate * config.skye_usd_to_rub for rate in rates))
                for model, rates in TEXT_USD.items()
            },
        ),
    )
    billing = BillingService(database, sparks, config.telegram_bot_token)
    skills = SkillService(database, config.skye_max_attachment_bytes)
    automations = AutomationService(
        database, config.skye_web_origin if config.skye_web_enabled else None, threads
    )
    exa = ExaService(config.skye_exa_api_key) if config.skye_exa_api_key else None
    sandbox = (
        SandboxService(
            config.skye_sandbox_image,
            config.skye_sandbox_timeout_seconds,
            config.skye_max_attachment_bytes,
            allow_network=config.skye_sandbox_allow_network,
            volume=config.skye_sandbox_volume,
            work_dir=config.skye_sandbox_work_dir,
            ttl_seconds=config.skye_sandbox_ttl_seconds,
            scope_bytes=config.skye_sandbox_scope_bytes,
            total_bytes=config.skye_sandbox_total_bytes,
            max_concurrent=config.skye_sandbox_max_concurrent,
            network=config.skye_sandbox_network,
            runner_url=config.skye_sandbox_runner_url,
            runner_token=config.skye_sandbox_runner_token,
        )
        if config.skye_sandbox_enabled
        else None
    )
    files = MediaLibrary(
        config.skye_files_dir,
        ttl_seconds=config.skye_files_ttl_seconds,
        scope_bytes=config.skye_files_scope_bytes,
        total_bytes=config.skye_files_total_bytes,
        scope_count=config.skye_files_scope_count,
        group_count=config.skye_files_group_count,
    )
    runtime = AgentRuntime(
        config,
        conversations,
        memory,
        load_base_prompt(config.skye_base_prompt_path),
        custom_agents,
        connectors,
        client,
        skills,
        automations,
        images,
        exa,
        sandbox,
        audio=audio,
        files=files,
        moderation=ModerationService(config, http_client)
        if config.skye_moderation_enabled
        else None,
    )
    telegram_projects = TelegramProjectService(database, threads)
    telegram = TelegramApp(
        config,
        bot,
        database,
        access,
        conversations,
        memory,
        custom_agents,
        connectors,
        groups,
        media_groups,
        attachments,
        runtime,
        skills,
        telegram_projects,
        billing,
        sparks,
        automations,
        events=events,
    )
    dispatcher.update.outer_middleware(UpdateMiddleware(database, groups, media_groups))
    dispatcher.include_router(telegram.router)

    web_runner: web.AppRunner | None = None
    try:
        if config.skye_web_enabled:
            assert threads is not None
            web_runner = web.AppRunner(
                create_web_app(
                    config,
                    database,
                    threads,
                    access,
                    turns=telegram.turns,
                    runtime=runtime,
                    files=files,
                    events=events,
                    automation_fire=telegram.fire_automation,
                ),
                access_log=None,
            )
            await web_runner.setup()
            await web.TCPSite(web_runner, config.skye_web_host, config.skye_web_port).start()
            log.info("web_started", port=config.skye_web_port)
        bot_info = await bot.get_me()
        if bot_info.can_join_groups and not bot_info.can_read_all_group_messages:
            structlog.get_logger().warning(
                "group_privacy_enabled",
                hint="Disable Group Privacy in BotFather or make the bot a group administrator.",
            )
        await bot.set_my_commands(COMMANDS)
        await bot.set_my_commands(COMMANDS, scope=BotCommandScopeAllGroupChats())
        await bot.set_my_commands(COMMANDS, scope=BotCommandScopeAllChatAdministrators())
        await bot.set_my_commands(PRIVATE_COMMANDS, scope=BotCommandScopeAllPrivateChats())
        dropped = await database.drop_pending_updates()
        if dropped:
            log.info("pending_updates_dropped", count=dropped)
        await bot.delete_webhook(drop_pending_updates=True)
        scheduler = asyncio.create_task(
            automations.run_loop(telegram.fire_automation, runtime.busy)
        )
        janitor = asyncio.create_task(sandbox.run_janitor()) if sandbox is not None else None
        files_janitor = asyncio.create_task(files.run_janitor())
        activity_janitor = (
            asyncio.create_task(threads.run_janitor()) if threads is not None else None
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        polling = asyncio.create_task(
            dispatcher.start_polling(
                bot,
                allowed_updates=sorted(
                    set(dispatcher.resolve_used_update_types()) | {"message", "edited_message"}
                ),
                handle_signals=False,
            )
        )
        try:
            await stop.wait()
        finally:
            polling.cancel()
            scheduler.cancel()
            if janitor is not None:
                janitor.cancel()
            files_janitor.cancel()
            if activity_janitor is not None:
                activity_janitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await polling
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler
            if janitor is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await janitor
            with contextlib.suppress(asyncio.CancelledError):
                await files_janitor
            if activity_janitor is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await activity_janitor
    finally:
        if web_runner is not None:
            await web_runner.cleanup()
        await connectors.aclose()
        await client.close()
        if image_client is not None and image_client is not client:
            await image_client.close()
        if (
            audio_client is not None
            and audio_client is not client
            and audio_client is not image_client
        ):
            await audio_client.close()
        await bot.session.close()
        await database.close()


def main() -> None:
    asyncio.run(run())


def load_settings(overrides: dict[str, object] | None = None) -> Settings:
    try:
        if overrides:
            return Settings(**overrides)  # type: ignore[arg-type]
        return Settings()  # type: ignore[call-arg]
    except ValidationError as error:
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        raise SystemExit(
            f"Invalid configuration: {fields}. Check .env against .env.example."
        ) from None


async def _effective_settings(database: Database, base: Settings) -> Settings:
    """Layer stored settings overrides on top of the process environment.

    A stored override wins over both the shell and `.env`, which matters inside
    a container where compose injects the original environment. An invalid set
    of overrides is ignored rather than blocking startup.
    """
    overrides = await database.config_overrides()
    if not overrides:
        return base
    env_to_key = {spec.env: spec.key for spec in describe_fields()}
    kwargs: dict[str, object] = {
        env_to_key[env]: value for env, value in overrides.items() if env in env_to_key
    }
    if not kwargs:
        return base
    try:
        return Settings(**kwargs)  # type: ignore[arg-type]
    except ValidationError as error:
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        structlog.get_logger().warning("ops_overrides_ignored", fields=fields)
        return base
