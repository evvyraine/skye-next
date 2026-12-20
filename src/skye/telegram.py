from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from time import monotonic
from typing import Any, Literal, cast

import structlog
from agents.items import TResponseInputItem
from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.client.default import Default
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichMessage,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
    RichTextUnion,
    TelegramObject,
    Update,
    User,
)

from .access import AccessService
from .attachments import AttachmentService
from .automations import (
    AutomationPanel,
    AutomationService,
    automation_context,
    automation_turn_text,
)
from .billing import AccountPanel, BillingError, BillingService
from .config import Reasoning, Settings
from .connectors import ConnectorError, ConnectorPanel, ConnectorService, ConnectorWizard
from .conversations import ConversationService
from .custom_agents import AGENT_CAPABILITIES, CustomAgentService
from .db import Database
from .group_context import GroupContextService
from .growth import ACTIVATION_BONUS, GrowthService
from .media_groups import MediaGroupService
from .memory import MemoryService
from .message_rules import active_rules
from .models import (
    AccessEffect,
    AccessEntry,
    AgentCapability,
    Automation,
    ChatSettings,
    ChatType,
    InstalledAgent,
    MediaGroupItem,
    RequestContext,
    Scope,
    ScopeKind,
)
from .pricing import TurnUsage
from .quota import AllowanceError, QuotaService
from .rich import RichMessages, format_tokens, sparks_amount, sparks_mark
from .rule_connector import invoke_connector
from .runtime import (
    AgentRuntime,
    ContextLimitError,
    RunEvent,
    RunOutput,
    StreamStartedError,
    _input_metadata,
    leftover_reply,
    safe_tool_label,
    telegram_run_key,
)
from .skills import SkillError, SkillPanel, SkillService, SkillWizard
from .sparks import (
    SPARKS_NAME,
    SparkError,
    SparkService,
    format_milli,
    parse_amount,
)
from .telegram_activity import TelegramActivity, TelegramChatAction
from .telegram_projects import (
    PROJECT_KEYBOARD_CATCHUP,
    PROJECT_KEYBOARD_PROJECTS,
    ProjectPanel,
    ProjectWizard,
    TelegramProjectError,
    TelegramProjectService,
    project_reply_keyboard,
)
from .telegram_receipts import activity_category, album_media, message_media
from .telegram_status import TelegramStatus
from .telegram_threads import thread_id
from .trigger_dispatch import Match, claim, direct_video_tool, match_message, post_video
from .turns import Admission, BusyTurn, DuplicateRun, TurnService
from .ui import MODEL_PROVIDER_ICONS, Icon
from .web_events import WebEventStore

log = structlog.get_logger()
REASONING: tuple[Reasoning, ...] = ("none", "low", "medium", "high", "xhigh", "max")
BOT_NAME = re.compile(r"(?<!\w)(?:skye|скай)(?!\w)", re.IGNORECASE)
AdminAction = Literal["allow", "ban", "remove"]
BalanceAction = Literal["add", "sub"]
CATCHUP_PROMPT = (
    "Catch me up on this conversation: where things stand, open threads, and decisions. "
    "Be concise. Do not start new work."
)


@dataclass(slots=True)
class RetryTurn:
    """The most recent user request that failed, kept for ``/retry``."""

    user_input: str | list[TResponseInputItem]
    conversation_id: str | None
    extra_instructions: str


class AgentWizard(StatesGroup):
    name = State()
    description = State()
    instructions = State()
    preview = State()


class AdminPrompt(StatesGroup):
    target = State()
    amount = State()


class UpdateMiddleware(BaseMiddleware):
    def __init__(
        self, database: Database, groups: GroupContextService, media_groups: MediaGroupService
    ) -> None:
        self.database = database
        self.groups = groups
        self.media_groups = media_groups

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Update):
            return await handler(event, data)
        payload = dump_update(event)
        if not await self.database.claim_update(event.update_id, payload):
            return None
        try:
            incoming = event.message or event.edited_message
            if incoming:
                await self.media_groups.capture(incoming)
                await self.groups.capture(incoming)
                sender = incoming.from_user
                if sender is not None:
                    name = " ".join(part for part in (sender.first_name, sender.last_name) if part)
                    await self.database.remember_user(
                        sender.id, sender.username, name or sender.username or ""
                    )
            result = await handler(event, data)
        except Exception as error:
            await self.database.finish_update(event.update_id, type(error).__name__)
            raise
        await self.database.finish_update(event.update_id)
        return result


class TelegramApp:
    def __init__(
        self,
        config: Settings,
        bot: Bot,
        database: Database,
        access: AccessService,
        conversations: ConversationService,
        memory: MemoryService,
        custom_agents: CustomAgentService,
        connectors: ConnectorService,
        groups: GroupContextService,
        media_groups: MediaGroupService,
        attachments: AttachmentService,
        runtime: AgentRuntime,
        skills: SkillService,
        telegram_projects: TelegramProjectService,
        billing: BillingService,
        sparks: SparkService,
        automations: AutomationService | None = None,
        events: WebEventStore | None = None,
    ) -> None:
        self.config = config
        self.bot = bot
        self.database = database
        self.access = access
        self.conversations = conversations
        self.memory = memory
        self.custom_agents = custom_agents
        self.connector_service = connectors
        self.groups = groups
        self.media_groups = media_groups
        self.attachments = attachments
        self.runtime = runtime
        self.skill_service = skills
        self.telegram_projects = telegram_projects
        self.billing = billing
        self.sparks = sparks
        self.growth = GrowthService(database)
        self.automations = automations
        self.quota = QuotaService(database, access)
        self.turns = (
            TurnService(database, access, self.quota, sparks, events=events)
            if telegram_projects.threads is not None
            else None
        )
        self.rich = RichMessages(bot)
        self.connectors = ConnectorPanel(connectors, self.rich, bot)
        self.skill_panel = SkillPanel(skills, self.rich, bot)
        self.project_panel = ProjectPanel(telegram_projects, self.rich, bot)
        self.account = AccountPanel(billing, sparks, access, self.rich, bot, self.quota)
        self.automation_panel = (
            AutomationPanel(automations, self.rich) if automations is not None else None
        )
        self._retryable: dict[tuple[int, int], RetryTurn] = {}
        self.router = Router(name="skye")
        self._register()

    def _register(self) -> None:
        self.router.message.register(self.start, Command("start"))
        self.router.message.register(self.help, Command("help"))
        self.router.message.register(self.account_command, Command("account"))
        self.router.message.register(self.paysupport, Command("paysupport"))
        self.router.message.register(self.terms, Command("terms"))
        self.router.message.register(self.settings, Command("settings"))
        self.router.message.register(self.models, Command("models"))
        self.router.message.register(self.projects, Command("projects"))
        self.router.message.register(self.threads_command, Command("threads"))
        self.router.callback_query.register(self.status_callback, F.data.startswith("stop:"))
        self.router.callback_query.register(self.thread_callback, F.data.startswith("thread:"))
        self.router.message.register(
            self.projects,
            F.chat.type == "private",
            F.text.in_({PROJECT_KEYBOARD_PROJECTS, "💼 Projects"}),
        )
        self.router.message.register(self.agents, Command("agents"))
        self.router.message.register(self.catchup, Command("catchup"))
        self.router.message.register(
            self.catchup,
            F.chat.type == "private",
            F.text.in_({PROJECT_KEYBOARD_CATCHUP, "📝 Catch up"}),
        )
        self.router.message.register(self.reset, Command("reset"))
        self.router.message.register(self.stop, Command("stop"))
        self.router.message.register(self.retry, Command("retry"))
        self.router.message.register(self.admin, Command("admin"))
        self.router.callback_query.register(self.settings_callback, F.data.startswith("settings:"))
        self.router.callback_query.register(self.models_callback, F.data.startswith("pick:"))
        self.router.callback_query.register(self.account_callback, F.data.startswith("acct:"))
        self.router.callback_query.register(self.projects_callback, F.data.startswith("proj:"))
        self.router.callback_query.register(self.connectors_callback, F.data.startswith("conn:"))
        self.router.callback_query.register(self.skills_callback, F.data.startswith("skill:"))
        self.router.callback_query.register(self.agents_callback, F.data.startswith("agents:"))
        self.router.callback_query.register(self.admin_callback, F.data.startswith("admin:"))
        self.router.message.register(
            self.agent_wizard,
            StateFilter(
                AgentWizard.name,
                AgentWizard.description,
                AgentWizard.instructions,
                AgentWizard.preview,
            ),
        )
        self.router.message.register(
            self.connector_wizard,
            StateFilter(
                ConnectorWizard.search,
                ConnectorWizard.mcp_name,
                ConnectorWizard.mcp_url,
                ConnectorWizard.mcp_headers,
                ConnectorWizard.edit,
            ),
        )
        self.router.message.register(self.skill_wizard, StateFilter(SkillWizard.upload))
        self.router.message.register(
            self.project_wizard,
            StateFilter(
                ProjectWizard.name,
                ProjectWizard.emoji,
                ProjectWizard.instructions,
                ProjectWizard.edit,
            ),
        )
        self.router.message.register(self.admin_prompt, StateFilter(AdminPrompt.target))
        self.router.message.register(self.admin_amount, StateFilter(AdminPrompt.amount))
        self.router.pre_checkout_query.register(self.pre_checkout)
        self.router.message.register(self.successful_payment, F.successful_payment)
        self.router.message.register(self.refunded_payment, F.refunded_payment)
        self.router.message.register(self.chat)

    async def start(self, message: Message) -> None:
        context = self._context(message)
        if context is None:
            return
        if await self.access.allowed(context):
            parts = (message.text or "").split(maxsplit=1)
            payload = parts[1] if len(parts) == 2 else None
            await self.growth.started(context.user_id, payload)
            if len(parts) == 2 and parts[1].startswith("agent_"):
                if not await self._can_edit(context):
                    await self.rich.send(
                        message, "Only chat administrators can install an agent here."
                    )
                    return
                try:
                    installed = await self.custom_agents.import_shared(
                        context.scope, parts[1], context.user_id
                    )
                except (LookupError, ValueError) as error:
                    await self.rich.send(message, str(error))
                    return
                await self.rich.send(
                    message,
                    self.rich.agent_installed(
                        installed.version.name, installed.version.version, hint=True
                    ),
                )
                return
            await self.rich.send(
                message,
                self.rich.onboarding(),
                reply_markup=await self._private_reply_keyboard(context),
            )
        else:
            await self._deny_access(message, context)

    async def help(self, message: Message) -> None:
        await self.rich.send(
            message,
            "I can chat, search the web, work with images, "
            "run code in an isolated container, and use apps and skills you add.\n\n"
            "/account — Sparks balance and Telegram Stars\n\n"
            "/settings — reasoning, agent, memory, connectors, skills, and automations\n\n"
            "/projects — switch and manage project chats\n\n"
            "/agents — create, install, select, and share agents\n\n"
            "/catchup — summarize this conversation\n\n"
            "/reset — new conversation\n\n"
            "/retry — retry the last request that failed\n\n"
            "/stop — cancel the active task\n\n"
            "A few useful links.",
            reply_markup=self._help_keyboard(),
        )

    async def account_command(self, message: Message) -> None:
        context = self._context(message)
        if context is None:
            return
        try:
            await self.account.show(message, context)
        except BillingError as error:
            await self.rich.send(message, str(error))

    async def paysupport(self, message: Message) -> None:
        await self.account.paysupport(message)

    async def terms(self, message: Message) -> None:
        await self.rich.send(
            message,
            self.rich.sparks_terms(),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Terms of service", url=TERMS_URL)],
                    [InlineKeyboardButton(text="Privacy policy", url=PRIVACY_URL)],
                ]
            ),
        )

    async def account_callback(self, callback: CallbackQuery) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None:
            await callback.answer()
            return
        try:
            await self.account.handle_callback(
                callback.message, context, callback.data.split(":")[1:]
            )
        except BillingError as error:
            await callback.answer(str(error), show_alert=True)
            return
        await callback.answer()

    async def pre_checkout(self, query: PreCheckoutQuery) -> None:
        await self.account.pre_checkout(query)

    async def successful_payment(self, message: Message) -> None:
        context = self._context(message)
        if context is None:
            return
        await self.account.successful_payment(message, context)

    async def refunded_payment(self, message: Message) -> None:
        context = self._context(message)
        if context is None:
            return
        await self.account.refunded_payment(message, context)

    async def models(self, message: Message) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        await self._show_models(message, context, "text", edit=False)

    async def _show_models(
        self, message: Message, context: RequestContext, kind: str, *, edit: bool
    ) -> None:
        models = self.config.skye_image_models if kind == "image" else self.config.skye_text_models
        text_model, image_model = await self.database.model_preferences(context.user_id)
        selected = (
            image_model or self.config.skye_image_model
            if kind == "image"
            else text_model or self.config.skye_default_model
        )
        rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"pick:{context.user_id}:{tab}:open",
                    style="success" if kind == tab else None,
                    icon_custom_emoji_id=icon,
                )
                for tab, label, icon in (
                    ("image", "Image", Icon.IMAGE),
                    ("text", "Text", Icon.MESSAGE),
                )
            ],
            [
                InlineKeyboardButton(
                    text="Back", callback_data="settings:back", icon_custom_emoji_id=Icon.BACK
                )
            ],
        ]
        for model in models:
            label = f"{'✓ ' if model.id == selected else ''}{model.name} · {model.tier}"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=label,
                        icon_custom_emoji_id=MODEL_PROVIDER_ICONS.get(model.id.partition("/")[0]),
                        callback_data=(
                            f"pick:{context.user_id}:{kind}:"
                            f"{hashlib.sha256(model.id.encode()).hexdigest()[:12]}"
                        ),
                    )
                ]
            )
        send = self.rich.edit if edit else self.rich.send
        await send(
            message, RichMessages.models(), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
        )

    async def models_callback(self, callback: CallbackQuery) -> None:
        if not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        parts = callback.data.split(":")
        if context is None or not await self.access.allowed(context):
            await callback.answer("Access denied", show_alert=True)
            return
        if len(parts) != 4 or parts[1] != str(context.user_id):
            await callback.answer("Open /models to choose your own model.", show_alert=True)
            return
        kind, index = parts[2:]
        if kind not in {"text", "image"}:
            await callback.answer("Unknown model type", show_alert=True)
            return
        models = self.config.skye_image_models if kind == "image" else self.config.skye_text_models
        if index != "open":
            selected = next(
                (m for m in models if hashlib.sha256(m.id.encode()).hexdigest()[:12] == index),
                None,
            )
            if selected is None:
                await callback.answer(
                    "This picker has expired. Open /models again.", show_alert=True
                )
                return
            await self.database.set_model_preference(context.user_id, kind, selected.id)
        await callback.answer("Model selected" if index != "open" else None)
        await self._show_models(callback.message, context, kind, edit=True)

    async def settings(self, message: Message) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        current = await self.database.get_settings(context.scope)
        editable = await self._can_edit(context)
        agent_name = await self.custom_agents.active_name(context.scope, current.active_agent_id)
        private = context.chat_type == "private"
        connector_count, skill_count = await self._settings_counts(context, private)
        await self.rich.send(
            message,
            self.rich.settings(
                current, agent_name, connector_count=connector_count, skill_count=skill_count
            ),
            reply_markup=self._settings_keyboard(editable, private=private),
        )

    async def settings_callback(self, callback: CallbackQuery) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None or not await self.access.allowed(context):
            await callback.answer("Access denied", show_alert=True)
            return
        editable = await self._can_edit(context)
        action = callback.data.split(":")
        if action == ["settings", "models"]:
            await callback.answer()
            await self._show_models(callback.message, context, "text", edit=True)
            return
        if action == ["settings", "autos"]:
            if self.automation_panel is None:
                await callback.answer()
                return
            await self.automation_panel.show_list(callback.message, context, editable=editable)
            await callback.answer()
            return
        if (
            len(action) == 3
            and action[0] == "settings"
            and action[1] in {"auto", "ahook", "adel", "arm"}
        ):
            if self.automation_panel is None:
                await callback.answer()
                return
            notice = await self.automation_panel.handle(
                callback.message, context, action[1], action[2], editable=editable
            )
            if notice:
                await callback.answer(notice, show_alert=True)
                return
            await callback.answer()
            return
        current = await self.database.get_settings(context.scope)
        agent_name = await self.custom_agents.active_name(context.scope, current.active_agent_id)

        if action == ["settings", "reasoning"]:
            await self.rich.edit(
                callback.message,
                self.rich.choose_reasoning(current.reasoning),
                reply_markup=self._reasoning_keyboard(current),
            )
        elif action == ["settings", "agents"]:
            installed = await self.custom_agents.list(context.scope)
            await self.rich.edit(
                callback.message,
                self.rich.agents(installed, current.active_agent_id),
                reply_markup=self._agent_selection_keyboard(
                    installed, current.active_agent_id, editable, settings_back=True
                ),
            )
        elif action == ["settings", "connectors"]:
            try:
                await self.connectors.show_home(callback.message, context, editable=editable)
            except ConnectorError as error:
                await callback.answer(str(error), show_alert=True)
                return
        elif action == ["settings", "skills"]:
            await self.skill_panel.show_home(callback.message, context, editable=editable)
        elif action == ["settings", "projects"]:
            if context.chat_type != "private":
                await callback.answer("Projects are available in a private chat.", show_alert=True)
                return
            await self.project_panel.show_home(callback.message, context, from_settings=True)
        elif action == ["settings", "memory"]:
            memories = await self.database.memories(context.scope, 10)
            await self.rich.edit(
                callback.message,
                self.rich.memory(memories, current.memory_enabled),
                reply_markup=self._memory_keyboard(current, bool(memories), editable),
            )
        elif action == ["settings", "memory", "toggle"]:
            if not editable:
                await callback.answer("Only chat administrators can change this.", show_alert=True)
                return
            current = await self.database.set_memory_enabled(
                context.scope, not current.memory_enabled
            )
            memories = await self.database.memories(context.scope, 10)
            await self.rich.edit(
                callback.message,
                self.rich.memory(memories, current.memory_enabled),
                reply_markup=self._memory_keyboard(current, bool(memories), True),
            )
        elif action == ["settings", "memory", "clear"]:
            if not editable:
                await callback.answer("Only chat administrators can change this.", show_alert=True)
                return
            await self.rich.edit(
                callback.message,
                self.rich.memory_clear_confirm(),
                reply_markup=self._memory_clear_keyboard(),
            )
        elif action == ["settings", "memory", "confirm"]:
            if not editable:
                await callback.answer("Only chat administrators can change this.", show_alert=True)
                return
            await self.database.clear_memories(context.scope)
            await self.rich.edit(
                callback.message,
                self.rich.memory([], current.memory_enabled),
                reply_markup=self._memory_keyboard(current, False, True),
            )
        elif action == ["settings", "back"]:
            await self._edit_settings(callback.message, context, current, agent_name, editable)
        elif len(action) == 3 and action[:2] == ["settings", "reason"]:
            if not editable or action[2] not in REASONING:
                await callback.answer("Only chat administrators can change this.", show_alert=True)
                return
            current = await self.database.set_reasoning(context.scope, action[2])
            await self._edit_settings(callback.message, context, current, agent_name, True)
        elif len(action) == 3 and action[:2] == ["settings", "agent"]:
            if not editable:
                await callback.answer("Only chat administrators can change this.", show_alert=True)
                return
            agent_id = None if action[2] == "skye" else action[2]
            try:
                await self.custom_agents.select(context.scope, agent_id)
            except (LookupError, ValueError) as error:
                await callback.answer(str(error), show_alert=True)
                return
            current = await self.database.get_settings(context.scope)
            agent_name = await self.custom_agents.active_name(
                context.scope, current.active_agent_id
            )
            await self._edit_settings(callback.message, context, current, agent_name, True)
        await callback.answer()

    async def connectors_callback(self, callback: CallbackQuery, state: FSMContext) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None or not await self.access.allowed(context):
            await callback.answer("Access denied", show_alert=True)
            return
        action = callback.data.split(":")[1:]
        editable = await self._can_edit(context)
        try:
            await self.connectors.handle_callback(
                callback.message, context, action, state, editable=editable
            )
        except (ConnectorError, PermissionError, LookupError) as error:
            await callback.answer(str(error), show_alert=True)
            return
        await callback.answer()

    async def skills_callback(self, callback: CallbackQuery, state: FSMContext) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None or not await self.access.allowed(context):
            await callback.answer("Access denied", show_alert=True)
            return
        action = callback.data.split(":")[1:]
        editable = await self._can_edit(context)
        try:
            await self.skill_panel.handle_callback(
                callback.message, context, action, state, editable=editable
            )
        except (SkillError, PermissionError, LookupError) as error:
            await callback.answer(str(error), show_alert=True)
            return
        await callback.answer()

    async def skill_wizard(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            await state.clear()
            return
        if not await self._can_edit(context):
            await state.clear()
            await self.rich.send(message, "Only chat administrators can add skills here.")
            return
        try:
            await self.skill_panel.handle_wizard(message, context, state)
        except SkillError as error:
            await self.rich.send(message, str(error))

    async def connector_wizard(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            await state.clear()
            return
        await self.connectors.handle_wizard(message, context, state)

    async def _edit_settings(
        self,
        message: Message,
        context: RequestContext,
        current: ChatSettings,
        agent_name: str,
        editable: bool,
    ) -> None:
        private = context.chat_type == "private"
        connector_count, skill_count = await self._settings_counts(context, private)
        await self.rich.edit(
            message,
            self.rich.settings(
                current, agent_name, connector_count=connector_count, skill_count=skill_count
            ),
            reply_markup=self._settings_keyboard(editable, private=private),
        )

    async def _settings_counts(self, context: RequestContext, private: bool) -> tuple[int, int]:
        connector_count = (
            await self.connector_service.connected_count(context.user_id)
            if private
            else await self.connector_service.group_share_count(context.chat_id)
        )
        skill_count = len(await self.skill_service.list(context.scope))
        return connector_count, skill_count

    async def agents(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        await state.clear()
        editable = await self._can_edit(context)
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) >= 2 and parts[1].lower() == "import":
            if not editable:
                await self.rich.send(message, "Only chat administrators can install an agent here.")
                return
            if len(parts) != 3:
                await self.rich.send(message, self.rich.agent_import_usage())
                return
            try:
                installed = await self.custom_agents.import_shared(
                    context.scope, parts[2], context.user_id
                )
            except (LookupError, ValueError) as error:
                await self.rich.send(message, str(error))
                return
            await self.rich.send(
                message,
                self.rich.agent_installed(installed.version.name, installed.version.version),
            )
        await self._send_agents(message, context, editable)

    async def agents_callback(self, callback: CallbackQuery, state: FSMContext) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None or not await self.access.allowed(context):
            await callback.answer("Access denied", show_alert=True)
            return
        editable = await self._can_edit(context)
        action = callback.data.split(":")
        try:
            if action == ["agents", "list"]:
                await state.clear()
                await self._edit_agents(callback.message, context, editable)
            elif action == ["agents", "add"]:
                if not editable:
                    raise PermissionError("Only chat administrators can add agents here.")
                if not await self._require_plus(callback.message, context):
                    await callback.answer()
                    return
                await state.set_state(AgentWizard.name)
                await state.set_data(
                    {"scope_kind": context.scope.kind, "scope_id": context.scope.id}
                )
                await self.rich.send(callback.message, self.rich.agent_name_prompt())
            elif action == ["agents", "save"]:
                if not await self._require_plus(callback.message, context):
                    await callback.answer()
                    return
                await self._save_agent(callback.message, context, state, editable)
            elif action == ["agents", "cancel"]:
                await state.clear()
                await self._edit_agents(callback.message, context, editable)
            elif len(action) == 3 and action[:2] == ["agents", "open"]:
                installed = await self.custom_agents.require_installed(context.scope, action[2])
                await self._show_agent(callback.message, context, installed, editable)
            elif len(action) == 3 and action[:2] == ["agents", "select"]:
                if not editable:
                    raise PermissionError("Only chat administrators can select an agent here.")
                agent_id = None if action[2] == "skye" else action[2]
                await self.custom_agents.select(context.scope, agent_id)
                await self._edit_agents(callback.message, context, editable)
            elif len(action) == 3 and action[:2] == ["agents", "edit"]:
                installed = await self.custom_agents.require_installed(context.scope, action[2])
                if installed.profile.owner_id != context.user_id:
                    raise PermissionError("Only the agent owner can edit it.")
                if not await self._require_plus(callback.message, context):
                    await callback.answer()
                    return
                await state.set_state(AgentWizard.name)
                await state.set_data(
                    {
                        "scope_kind": context.scope.kind,
                        "scope_id": context.scope.id,
                        "agent_id": installed.profile.id,
                        "name": installed.version.name,
                        "description": installed.version.description,
                        "instructions": installed.version.instructions,
                        "model": installed.version.model,
                        "capabilities": list(installed.version.capabilities),
                    }
                )
                await self.rich.send(
                    callback.message,
                    self.rich.agent_name_prompt(installed.version.name),
                )
            elif len(action) == 3 and action[:2] == ["agents", "share"]:
                if not await self._require_plus(callback.message, context):
                    await callback.answer()
                    return
                token = await self.custom_agents.share(context.scope, action[2], context.user_id)
                username = (await self.bot.me()).username
                if not username:
                    raise RuntimeError("The bot needs a username to create a share link.")
                await self.rich.send(
                    callback.message,
                    self.rich.agent_share_link(f"https://t.me/{username}?start=agent_{token}"),
                )
            elif len(action) == 3 and action[:2] == ["agents", "remove"]:
                if not editable:
                    raise PermissionError("Only chat administrators can remove agents here.")
                await self.custom_agents.remove(context.scope, action[2])
                await self._edit_agents(callback.message, context, editable)
            elif len(action) == 4 and action[:2] == ["agents", "cap"]:
                installed = await self.custom_agents.require_installed(context.scope, action[2])
                capability = cast(AgentCapability, action[3])
                if capability not in AGENT_CAPABILITIES:
                    raise ValueError("Unknown capability.")
                if installed.profile.owner_id != context.user_id:
                    raise PermissionError("Only the agent owner can edit it.")
                if not await self._require_plus(callback.message, context):
                    await callback.answer()
                    return
                selected = set(installed.version.capabilities)
                selected.symmetric_difference_update({capability})
                capabilities = tuple(item for item in AGENT_CAPABILITIES if item in selected)
                installed = await self.custom_agents.reconfigure(
                    agent_id=installed.profile.id,
                    owner_id=context.user_id,
                    scope=context.scope,
                    capabilities=capabilities,
                    keep_model=True,
                )
                await self._show_agent(callback.message, context, installed, editable)
        except (LookupError, PermissionError, ValueError) as error:
            await callback.answer(str(error), show_alert=True)
            return
        await callback.answer()

    async def agent_wizard(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            await state.clear()
            return
        if not await self._require_plus(message, context):
            await state.clear()
            return
        data = await state.get_data()
        if (data.get("scope_kind"), data.get("scope_id")) != (
            context.scope.kind,
            context.scope.id,
        ) or not await self._can_edit(context):
            await state.clear()
            await self.rich.send(message, "This agent draft cannot be edited in this chat.")
            return
        current = await state.get_state()
        if current == AgentWizard.preview.state:
            await self.rich.send(message, "Use Save or Cancel below the preview.")
            return
        try:
            value = await self._agent_wizard_value(message, current)
        except ValueError as error:
            await self.rich.send(message, str(error))
            return
        keep = value == "." and "agent_id" in data
        if current == AgentWizard.name.state:
            if not keep and not 1 <= len(" ".join(value.split())) <= 64:
                await self.rich.send(message, "Agent name must be 1–64 characters.")
                return
            if not keep:
                await state.update_data(name=value)
            await state.set_state(AgentWizard.description)
            keep_description = cast(str, data["description"]) if "agent_id" in data else None
            await self.rich.send(message, self.rich.agent_description_prompt(keep_description))
        elif current == AgentWizard.description.state:
            if not keep and not 1 <= len(" ".join(value.split())) <= 240:
                await self.rich.send(message, "Description must be 1–240 characters.")
                return
            if not keep:
                await state.update_data(description=value)
            await state.set_state(AgentWizard.instructions)
            await self.rich.send(
                message, self.rich.agent_instructions_prompt(keep="agent_id" in data)
            )
        elif current == AgentWizard.instructions.state:
            if not keep and not 1 <= len(value.strip()) <= 12_000:
                await self.rich.send(message, "Instructions must be 1–12,000 characters.")
                return
            if not keep:
                await state.update_data(instructions=value)
            await state.set_state(AgentWizard.preview)
            preview = await state.get_data()
            await self.rich.send(
                message,
                self.rich.agent_preview(
                    cast(str, preview["name"]),
                    cast(str, preview["description"]),
                    cast(str, preview["instructions"]),
                ),
                reply_markup=self._agent_preview_keyboard(),
            )

    async def _save_agent(
        self, message: Message, context: RequestContext, state: FSMContext, editable: bool
    ) -> None:
        if not editable or await state.get_state() != AgentWizard.preview.state:
            raise PermissionError("This agent draft is no longer active.")
        data = await state.get_data()
        if (data.get("scope_kind"), data.get("scope_id")) != (
            context.scope.kind,
            context.scope.id,
        ):
            raise PermissionError("This agent draft belongs to another chat.")
        if "agent_id" in data:
            await self.custom_agents.edit(
                agent_id=cast(str, data["agent_id"]),
                owner_id=context.user_id,
                scope=context.scope,
                name=cast(str, data["name"]),
                description=cast(str, data["description"]),
                instructions=cast(str, data["instructions"]),
                model=cast(Any, data.get("model")),
                capabilities=tuple(cast(list[AgentCapability], data["capabilities"])),
            )
        else:
            await self.custom_agents.create(
                owner_id=context.user_id,
                scope=context.scope,
                name=cast(str, data["name"]),
                description=cast(str, data["description"]),
                instructions=cast(str, data["instructions"]),
            )
        await state.clear()
        await self._edit_agents(message, context, editable)

    async def _agent_wizard_value(self, message: Message, state: str | None) -> str:
        if message.text:
            return message.text.strip()
        if state == AgentWizard.instructions.state and message.document:
            filename = message.document.file_name or ""
            if not filename.lower().endswith((".md", ".txt")):
                raise ValueError("Upload a Markdown or text file.")
            if message.document.file_size and message.document.file_size > 100_000:
                raise ValueError("The instructions file must be at most 100 KB.")
            destination = io.BytesIO()
            await self.bot.download(message.document, destination=destination)
            try:
                return destination.getvalue().decode("utf-8").strip()
            except UnicodeDecodeError:
                raise ValueError("The instructions file must be UTF-8.") from None
        raise ValueError("Send text for this step.")

    async def _send_agents(self, message: Message, context: RequestContext, editable: bool) -> None:
        settings = await self.database.get_settings(context.scope)
        installed = await self.custom_agents.list(context.scope)
        await self.rich.send(
            message,
            self.rich.agents(installed, settings.active_agent_id),
            reply_markup=self._agents_keyboard(installed, settings.active_agent_id, editable),
        )

    async def _edit_agents(self, message: Message, context: RequestContext, editable: bool) -> None:
        settings = await self.database.get_settings(context.scope)
        installed = await self.custom_agents.list(context.scope)
        await self.rich.edit(
            message,
            self.rich.agents(installed, settings.active_agent_id),
            reply_markup=self._agents_keyboard(installed, settings.active_agent_id, editable),
        )

    async def _show_agent(
        self,
        message: Message,
        context: RequestContext,
        installed: InstalledAgent,
        editable: bool,
    ) -> None:
        settings = await self.database.get_settings(context.scope)
        await self.rich.edit(
            message,
            self.rich.agent(installed, settings.active_agent_id == installed.profile.id),
            reply_markup=self._agent_keyboard(
                installed,
                settings.active_agent_id == installed.profile.id,
                editable,
                installed.profile.owner_id == context.user_id,
            ),
        )

    async def projects(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        if context.chat_type != "private":
            await self.rich.send(message, "Projects are available in a private chat.")
            return
        await state.clear()
        await self.project_panel.show_home(message, context, edit=False)

    async def projects_callback(self, callback: CallbackQuery, state: FSMContext) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None or not await self.access.allowed(context):
            await callback.answer("Access denied", show_alert=True)
            return
        if context.chat_type != "private":
            await callback.answer("Projects are available in a private chat.", show_alert=True)
            return
        action = callback.data.split(":")[1:]
        try:
            await self.project_panel.handle_callback(
                callback.message,
                context,
                action,
                state,
                catchup=self._panel_catchup,
            )
        except (TelegramProjectError, PermissionError, LookupError, ValueError) as error:
            await callback.answer(str(error), show_alert=True)
            return
        await callback.answer()

    async def project_wizard(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            await state.clear()
            return
        if context.chat_type != "private":
            await state.clear()
            await self.rich.send(message, "Projects are available in a private chat.")
            return
        try:
            await self.project_panel.handle_wizard(message, context, state)
        except TelegramProjectError as error:
            await self.rich.send(message, str(error))

    async def catchup(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        await state.clear()
        await self._run_catchup(message, context)

    async def _panel_catchup(
        self, message: Message, context: RequestContext, project_id: str
    ) -> None:
        project = await self.telegram_projects.require(context.user_id, project_id)
        await self._run_catchup(
            message,
            context,
            conversation_id=project.openai_conversation_id,
            extra_instructions=project.instructions,
            resolved=True,
        )

    async def _run_catchup(
        self,
        message: Message,
        context: RequestContext,
        *,
        conversation_id: str | None = None,
        extra_instructions: str | None = None,
        resolved: bool = False,
    ) -> None:
        extra = extra_instructions or ""
        if not resolved:
            if context.chat_type == "private":
                project = await self.telegram_projects.active(context.user_id)
                conversation_id = project.openai_conversation_id
                extra = project.instructions
            else:
                conversation_id = await self.database.conversation_id(
                    context.chat_id, context.thread_id
                )
        markup = await self._private_reply_keyboard(context)
        if not conversation_id or not await self.conversations.has_items(conversation_id):
            await self.rich.send(message, "Nothing to catch up on yet.", reply_markup=markup)
            return
        await self._stream_turn(
            message,
            context,
            CATCHUP_PROMPT,
            conversation_id=conversation_id,
            extra_instructions=extra,
        )

    async def reset(self, message: Message) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        self._forget_retry(context)
        if context.chat_type == "private":
            project = await self.telegram_projects.active(context.user_id)
            try:
                await self.telegram_projects.reset(context.user_id, project.id)
            except ValueError as error:
                await self.rich.send(message, str(error))
                return
            await self.rich.send(
                message,
                "Conversation reset. Long-term memory was not changed.",
                reply_markup=project_reply_keyboard(project),
            )
            return
        try:
            await self.conversations.reset(context.chat_id, context.thread_id)
        except ValueError as error:
            await self.rich.send(message, str(error))
            return
        await self.rich.send(message, "Conversation reset. Long-term memory was not changed.")

    @cached_property
    def _statuses(self) -> dict[str, TelegramStatus]:
        return {}

    async def status_callback(self, callback: CallbackQuery) -> None:
        status = self._statuses.get(callback.data or "")
        source = callback.message
        if (
            status is None
            or source is None
            or status.message is None
            or source.chat.id != status.message.chat.id
            or source.message_id != status.message.message_id
        ):
            await callback.answer("This request is no longer active.")
        elif callback.from_user.id != status.requester:
            await callback.answer("Only the requester can stop this run.", show_alert=True)
        else:
            self._statuses.pop(status.token)
            if status.cancel_task is not None:
                stopped = status.cancel_task.cancel()
            else:
                stopped = self.runtime.stop_key(status.key)
            await callback.answer("Stopping…" if stopped else "This request is no longer active.")

    async def stop(self, message: Message) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        threads = getattr(getattr(self, "telegram_projects", None), "threads", None)
        if threads is not None and context.chat_type == "private":
            project = await self.telegram_projects.active(context.user_id)
            thread = await threads.sync_project(context.user_id, project.id)
            stopped = self.runtime.stop_key(f"thread:{thread.record.id}")
            if not stopped and self.turns is not None:
                stopped = await self.turns.cancel_thread(context.scope, thread.record.id)
        elif threads is not None:
            ref = await self.conversations.get_or_create(context.chat_id, context.thread_id)
            thread = await threads.group(context.chat_id, context.thread_id, ref)
            stopped = self.runtime.stop_key(f"thread:{thread.record.id}")
            if not stopped and self.turns is not None:
                stopped = await self.turns.cancel_thread(context.scope, thread.record.id)
        else:
            stopped = self.runtime.stop(context.chat_id, context.thread_id)
        await self.rich.send(message, "Stopping…" if stopped else "Nothing is running here.")

    async def threads_command(self, message: Message) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        store = getattr(self.telegram_projects, "threads", None)
        if context.chat_type != "private" or store is None:
            await self.rich.send(message, "Thread selection is available in enabled private chats.")
            return
        project = await self.telegram_projects.active(context.user_id)
        selected = await store.sync_project(context.user_id, project.id)
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) >= 2 and parts[1] == "new":
            title = parts[2] if len(parts) == 3 else "New thread"
            try:
                created = await store.create(
                    context.user_id, project.id if project.kind == "custom" else None, title
                )
                await store.select(context.user_id, project.id, created.record.id)
            except ValueError as error:
                await self.rich.send(message, str(error))
                return
            await self.rich.send(message, f"Continuing in {project.name} · {created.record.title}.")
            return
        records = await store.list_threads(context.user_id)
        choices = [
            record
            for record in records
            if not record.archived
            and record.project_id == (project.id if project.kind == "custom" else None)
        ]
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=("✓ " if record.id == selected.record.id else "") + record.title,
                        callback_data=f"thread:{project.id}:{record.id}",
                    )
                ]
                for record in choices[:20]
            ]
        )
        await self.rich.send(
            message,
            f"Threads in {project.name}. Showing up to 20. "
            "Use /threads new <title> to start another. "
            "/reset clears only the selected thread; deleting a project keeps its threads.",
            reply_markup=markup,
        )

    async def thread_callback(self, callback: CallbackQuery) -> None:
        if callback.from_user is None or callback.data is None:
            return
        store = getattr(self.telegram_projects, "threads", None)
        message = callback.message
        if store is None or not isinstance(message, Message) or message.chat.type != "private":
            await callback.answer("Thread unavailable", show_alert=True)
            return
        parts = callback.data.split(":")
        if len(parts) != 3 or await self.access.banned(callback.from_user.id):
            await callback.answer("Thread unavailable", show_alert=True)
            return
        try:
            thread = await store.select(callback.from_user.id, parts[1], parts[2])
            project = await self.telegram_projects.require(callback.from_user.id, parts[1])
        except LookupError:
            await callback.answer("Thread unavailable", show_alert=True)
            return
        await callback.answer()
        await self.rich.send(message, f"Continuing in {project.name} · {thread.record.title}.")

    async def retry(self, message: Message) -> None:
        context = self._context(message)
        if context is None or not await self._require_access(message, context):
            return
        pending = self._retryable_store().pop(self._retry_key(context), None)
        if pending is None:
            await self.rich.send(
                message, "There is nothing to retry. I keep only the last request that failed."
            )
            return
        await self._stream_turn(
            message,
            context,
            pending.user_input,
            conversation_id=pending.conversation_id,
            extra_instructions=pending.extra_instructions,
        )

    def _retry_key(self, context: RequestContext) -> tuple[int, int]:
        return (context.chat_id, context.thread_id)

    def _retryable_store(self) -> dict[tuple[int, int], RetryTurn]:
        store: dict[tuple[int, int], RetryTurn] | None = getattr(self, "_retryable", None)
        if store is None:
            store = {}
            self._retryable = store
        return store

    def _remember_retry(
        self,
        context: RequestContext,
        user_input: str | list[TResponseInputItem],
        conversation_id: str | None,
        extra_instructions: str,
    ) -> None:
        self._retryable_store()[self._retry_key(context)] = RetryTurn(
            user_input, conversation_id, extra_instructions
        )

    def _forget_retry(self, context: RequestContext) -> None:
        self._retryable_store().pop(self._retry_key(context), None)

    async def admin(self, message: Message, state: FSMContext) -> None:
        context = self._context(message)
        if context is None or not self.access.is_owner(context.user_id):
            await self.rich.send(message, "This command is only available to the bot owner.")
            return
        await state.clear()
        await self._show_admin(
            message, context, reply_user=self._admin_reply_user(message), edit=False
        )

    async def admin_callback(self, callback: CallbackQuery, state: FSMContext) -> None:
        if not callback.message or not isinstance(callback.message, Message) or not callback.data:
            await callback.answer()
            return
        context = self._context(callback.message, callback.from_user)
        if context is None or not self.access.is_owner(context.user_id):
            await callback.answer("This is only available to the bot owner.", show_alert=True)
            return
        action = callback.data.split(":")
        try:
            if action == ["admin", "home"]:
                await state.clear()
                await self._show_admin(callback.message, context)
            elif action == ["admin", "cancel"]:
                await state.clear()
                await self._show_admin(callback.message, context, notice="Cancelled.")
            elif action == ["admin", "allow_group"]:
                if context.chat_type not in {"group", "supergroup"}:
                    raise ValueError("Allow this group only works inside a group.")
                notice = await self._apply_admin(
                    context.user_id, "allow", Scope("chat", context.chat_id)
                )
                await self._show_admin(callback.message, context, notice=notice)
            elif action == ["admin", "remove_group"]:
                if context.chat_type not in {"group", "supergroup"}:
                    raise ValueError("Remove this group only works inside a group.")
                notice = await self._apply_admin(
                    context.user_id, "remove", Scope("chat", context.chat_id)
                )
                await self._show_admin(callback.message, context, notice=notice)
            elif len(action) == 3 and action[:2] == ["admin", "ask"]:
                if context.chat_type != "private":
                    raise PermissionError("Manage the full allowlist in a private chat.")
                prompt_action = action[2]
                if prompt_action not in {"allow", "ban", "remove"}:
                    raise ValueError("Unknown admin action.")
                await state.set_state(AdminPrompt.target)
                await state.set_data(
                    {
                        "action": prompt_action,
                        "prompt_message_id": callback.message.message_id,
                    }
                )
                await self.rich.edit(
                    callback.message,
                    RichMessages.admin_prompt(prompt_action),
                    reply_markup=self._admin_cancel_keyboard(),
                )
            elif len(action) == 3 and action[:2] == ["admin", "askbal"]:
                if context.chat_type != "private":
                    raise PermissionError("Manage the full allowlist in a private chat.")
                prompt_action = action[2]
                if prompt_action not in {"add", "sub"}:
                    raise ValueError("Unknown admin action.")
                await state.set_state(AdminPrompt.target)
                await state.set_data(
                    {
                        "action": f"bal_{prompt_action}",
                        "prompt_message_id": callback.message.message_id,
                    }
                )
                await self.rich.edit(
                    callback.message,
                    RichMessages.admin_balance_target_prompt(prompt_action),
                    reply_markup=self._admin_cancel_keyboard(),
                )
            elif len(action) == 4 and action[:2] == ["admin", "open"]:
                if context.chat_type != "private":
                    raise PermissionError("Manage the full allowlist in a private chat.")
                target = self._admin_scope(action[2], action[3])
                await self._show_admin_entry(callback.message, context, target)
            elif len(action) == 4 and action[:2] == ["admin", "bal"]:
                await self._admin_balance(callback.message, context, state, action[2], action[3])
            elif len(action) == 5 and action[:2] == ["admin", "set"]:
                target = self._admin_scope(action[3], action[4])
                if context.chat_type != "private" and target.kind != "user":
                    raise PermissionError("Manage the full allowlist in a private chat.")
                notice = await self._apply_admin(
                    context.user_id, self._admin_effect(action[2]), target
                )
                await self._show_admin(callback.message, context, notice=notice)
            elif len(action) == 4 and action[:2] == ["admin", "rm"]:
                if context.chat_type != "private":
                    raise PermissionError("Manage the full allowlist in a private chat.")
                target = self._admin_scope(action[2], action[3])
                notice = await self._apply_admin(context.user_id, "remove", target)
                await self._show_admin(callback.message, context, notice=notice)
            else:
                raise ValueError("Unknown admin action.")
        except (PermissionError, ValueError) as error:
            await callback.answer(str(error), show_alert=True)
            return
        await callback.answer()

    async def admin_prompt(self, message: Message, state: FSMContext) -> Any:
        context = self._context(message)
        if context is None or not self.access.is_owner(context.user_id):
            await state.clear()
            return None
        data = await state.get_data()
        action = data.get("action")
        prompt = self._admin_prompt_reply(message, data.get("prompt_message_id"))
        if prompt is None:
            return UNHANDLED
        if action in {"bal_add", "bal_sub"}:
            try:
                user_id = await self._resolve_admin_user(message.text)
            except ValueError as error:
                await self.rich.send(message, str(error))
                return None
            op: BalanceAction = "add" if action == "bal_add" else "sub"
            await state.set_state(AdminPrompt.amount)
            await state.set_data(
                {"action": op, "user_id": user_id, "prompt_message_id": prompt.message_id}
            )
            await self.rich.edit(
                prompt,
                RichMessages.admin_balance_prompt(op, user_id),
                reply_markup=self._admin_cancel_keyboard(),
            )
            return None
        if action not in {"allow", "ban", "remove"}:
            await state.clear()
            await self.rich.send(message, "That admin action is no longer active.")
            return None
        target = self._admin_scope_from_text(message.text)
        if target is None:
            await self.rich.send(
                message,
                "Reply to this message with a numeric Telegram id. Negative ids are groups.",
            )
            return None
        await state.clear()
        try:
            notice = await self._apply_admin(context.user_id, cast(AdminAction, action), target)
        except (PermissionError, ValueError) as error:
            await self.rich.send(message, str(error))
            return None
        await self._show_admin(prompt, context, notice=notice)
        return None

    async def _admin_balance(
        self,
        message: Message,
        context: RequestContext,
        state: FSMContext,
        action: str,
        raw_id: str,
    ) -> None:
        user_id = self._admin_user_id(raw_id)
        if action == "reset":
            removed = await self.sparks.reset_balance(user_id, reason="Reset by owner")
            balance = await self.sparks.balance(user_id)
            notice: RichTextUnion = (
                [
                    "Reset. Removed ",
                    *sparks_amount(removed),
                    ". Balance: ",
                    *sparks_amount(balance),
                    ".",
                ]
                if removed
                else "The balance is already empty."
            )
            await self._show_admin(message, context, notice=notice)
            return
        if action not in {"add", "sub"}:
            raise ValueError("Unknown admin action.")
        await state.set_state(AdminPrompt.amount)
        await state.set_data(
            {
                "action": action,
                "user_id": user_id,
                "prompt_message_id": message.message_id,
            }
        )
        await self.rich.edit(
            message,
            RichMessages.admin_balance_prompt(action, user_id),
            reply_markup=self._admin_cancel_keyboard(),
        )

    async def admin_amount(self, message: Message, state: FSMContext) -> Any:
        context = self._context(message)
        if context is None or not self.access.is_owner(context.user_id):
            await state.clear()
            return None
        data = await state.get_data()
        action = data.get("action")
        prompt = self._admin_prompt_reply(message, data.get("prompt_message_id"))
        if prompt is None:
            return UNHANDLED
        target_id = data.get("user_id")
        if action not in {"add", "sub"} or not isinstance(target_id, int):
            await state.clear()
            await self.rich.send(message, "That admin action is no longer active.")
            return None
        try:
            milli = parse_amount(message.text or "")
        except SparkError as error:
            await self.rich.send(message, str(error))
            return None
        await state.clear()
        try:
            notice = await self._apply_balance(context.user_id, action, target_id, milli)
        except (PermissionError, ValueError) as error:
            await self.rich.send(message, str(error))
            return None
        await self._show_admin(prompt, context, notice=notice)
        return None

    async def _apply_balance(
        self, actor_id: int, action: BalanceAction, user_id: int, milli: int
    ) -> RichTextUnion:
        if action == "add":
            balance = await self.sparks.grant(
                user_id, milli, reason="Added by owner", reference=f"admin:{actor_id}"
            )
            return [
                "Added ",
                *sparks_amount(milli),
                ". Balance: ",
                *sparks_amount(balance),
                ".",
            ]
        if action == "sub":
            current = await self.sparks.balance(user_id)
            removed = min(milli, current)
            if removed <= 0:
                return "The balance is already empty."
            if not await self.sparks.revoke(
                user_id, removed, reason="Removed by owner", reference=f"admin:{actor_id}"
            ):
                balance = await self.sparks.balance(user_id)
                return ["The balance is only ", *sparks_amount(balance), ". Nothing removed."]
            return [
                "Removed ",
                *sparks_amount(removed),
                ". Balance: ",
                *sparks_amount(current - removed),
                ".",
            ]
        raise ValueError("Unknown admin action.")

    async def _show_admin(
        self,
        message: Message,
        context: RequestContext,
        *,
        notice: RichTextUnion | None = None,
        reply_user: User | None = None,
        edit: bool = True,
    ) -> None:
        entries = await self.database.list_access()
        group_effect: AccessEffect | None = None
        in_group = context.chat_type in {"group", "supergroup"}
        if in_group:
            group_scope = Scope("chat", context.chat_id)
            group_effect = next(
                (entry.effect for entry in entries if entry.scope == group_scope),
                None,
            )
        visible = () if in_group else entries
        reply_balance: int | None = None
        balance_line: RichTextUnion | None = None
        if reply_user is not None:
            name = (reply_user.first_name or "user")[:20]
            reply_balance = await self.sparks.balance(reply_user.id)
            balance_line = [f"{name}: ", *sparks_amount(reply_balance), "."]
        content = RichMessages.access(
            visible,
            notice=notice,
            group_effect=group_effect,
            in_group=in_group,
            show_entries=not in_group,
            balance=balance_line,
        )
        markup = self._admin_home_keyboard(
            context, visible, reply_user, group_effect, reply_balance
        )
        if edit:
            await self.rich.edit(message, content, reply_markup=markup)
        else:
            await self.rich.send(message, content, reply_markup=markup)

    async def _show_admin_entry(
        self, message: Message, context: RequestContext, target: Scope
    ) -> None:
        entries = await self.database.list_access()
        entry = next((item for item in entries if item.scope == target), None)
        if entry is None:
            await self._show_admin(message, context, notice="No matching entry.")
            return
        await self.rich.edit(
            message,
            RichMessages.access([entry], notice=RichMessages.access_target(entry.scope)),
            reply_markup=self._admin_entry_keyboard(entry),
        )

    async def _apply_admin(
        self, actor_id: int, action: AdminAction, target: Scope
    ) -> RichTextUnion:
        if (
            target.kind == "user"
            and self.access.is_owner(target.id)
            and action in {"ban", "remove"}
        ):
            raise PermissionError("The owner cannot be banned or removed.")
        if action == "allow" or action == "ban":
            await self.database.set_access(target, action, actor_id)
            return RichMessages.access_change(f"{action.title()}ed", target)
        if action == "remove":
            removed = await self.database.remove_access(target)
            return (
                RichMessages.access_change("Removed", target) if removed else "No matching entry."
            )
        raise ValueError("Unknown admin action.")

    @cached_property
    def _rule_slots(self) -> asyncio.Semaphore:
        return asyncio.Semaphore(4)

    async def _message_rule(
        self, message: Message, context: RequestContext, started: float
    ) -> None:
        if (
            self.automations is None
            or message.from_user is None
            or message.from_user.is_bot
            or message.sender_chat
            or message.edit_date
            or message.successful_payment
            or message.refunded_payment
        ):
            return
        match = match_message(message, await active_rules(self.database, context))
        if match is None or not await self.access.allowed(context):
            return
        rule = match.rule
        admin = RequestContext(
            context.chat_id, context.chat_type, rule.created_by, context.thread_id
        )
        if not await self.access.allowed(admin):
            return
        try:
            if not await self._can_edit(admin):
                return
        except TelegramAPIError:
            return
        if not await claim(self.database, match, message.message_id):
            return
        outcome = "failed"
        try:
            # aiogram handles each update in its own task. No conversation slot
            # or open SQLite transaction while downloading or transcribing.
            async with asyncio.timeout(420), self._rule_slots:
                if rule not in await active_rules(self.database, context):
                    outcome = "revoked"
                    return
                await self._run_message_rule(message, admin, match, started)
                if match.completed:
                    outcome = "delivered"
        except asyncio.CancelledError:
            outcome = "stopped"
            raise
        except Exception as error:
            log.warning("message_rule_error", action=rule.action, error=type(error).__name__)
        finally:
            await self.database.execute_write(
                "UPDATE message_rule_runs SET status=? WHERE chat_id=? AND message_id=?",
                (outcome, context.chat_id, message.message_id),
            )
            log.info("message_rule_finished", action=rule.action, status=outcome)

    async def _run_message_rule(
        self, message: Message, admin: RequestContext, match: Match, started: float
    ) -> None:
        rule = match.rule
        status: TelegramStatus | None = None
        transcript = ""
        if rule.action == "video" or (
            message.voice and rule.action in {"summarize", "task", "transcribe"}
        ):
            assert message.from_user is not None
            status = TelegramStatus(
                self.rich, message, message.from_user.id, rule.id, started,
                "Video" if rule.action == "video" else "Transcribing", None,
            )
            status.cancel_task = asyncio.current_task()
            self._statuses[status.token] = status
        try:
            if rule.action == "video":
                await post_video(self.bot, self.database, message, match.url)
                match.completed = True
                return
            if message.voice and rule.action in {"summarize", "task", "transcribe"}:
                transcript = await self.attachments.transcribe_voice(message.voice)
            if rule.action in {"transcribe", "reply"}:
                text = transcript or rule.task.replace("{text}", match.text)
                for chunk in self._chunks(text):
                    await self.rich.send(
                        message, self.rich.plain(chunk), reply_to=message.message_id
                    )
                match.completed = True
                return
        finally:
            if status is not None:
                self._statuses.pop(status.token, None)
                await status.close()
        payload: str | list[TResponseInputItem] = transcript or match.text
        if match.url and match.url not in match.text:
            payload = f"{match.text}\n{match.url}"
        if rule.action in {"task", "summarize"} and rule.trigger == "attachment" and not transcript:
            parts: list[dict[str, Any]] = [
                {"type": "input_text", "text": match.text or "Attachment"}
            ]
            await self.attachments.add(message.model_copy(update={"reply_to_message": None}), parts)
            payload = cast(list[TResponseInputItem], [{"role": "user", "content": parts}])
        await self._stream_turn(
            message, admin, payload, started=started, allow_automation_management=False,
            triggered=match,
        )

    async def chat(self, message: Message) -> None:
        started = monotonic()
        context = self._context(message)
        if context is None:
            return
        if context.chat_type != "private":
            # A report like "#bug Skye froze" names the product, not the bot.
            # Explicit @mentions and replies still take the ordinary chat path.
            text = (message.text or message.caption or "").lstrip()
            if text.startswith("#") and BOT_NAME.search(text):
                reply = message.reply_to_message
                direct_reply = reply and reply.from_user and reply.from_user.id == self.bot.id
                if not direct_reply and "@" not in text and self.automations is not None:
                    rules = await active_rules(self.database, context)
                    candidate = match_message(message, rules)
                    if candidate and candidate.rule.pattern.startswith("#"):
                        await self._message_rule(message, context, started)
                        return
            if not await self._directed_at_bot(message):
                await self._message_rule(message, context, started)
                return
        if message.successful_payment or message.refunded_payment:
            return
        if not await self._require_access(message, context):
            return
        media_groups = getattr(self, "media_groups", None)
        album: tuple[MediaGroupItem, ...] = ()
        if media_groups is not None:
            album = await media_groups.resolve(message)
            if message.media_group_id is not None and not await media_groups.claim(message):
                return
        async with TelegramActivity(self.bot, context.chat_id, context.thread_id):
            try:
                user_input = await self._input(message, context, album=album)
            except ValueError as error:
                await self.rich.send(message, str(error))
                return
        conversation_id: str | None = None
        extra_instructions = ""
        if context.chat_type == "private":
            project = await self.telegram_projects.active(context.user_id)
            conversation_id = await self.telegram_projects.conversation_id(project)
            extra_instructions = project.instructions
        chars, attachments = _input_metadata(user_input)
        log.info(
            "user_message",
            kind="message",
            role="user",
            chat_id=context.chat_id,
            user_id=context.user_id,
            thread_id=context.thread_id,
            chars=chars,
            attachments=attachments,
            chat_type=context.chat_type,
        )
        self._forget_retry(context)
        album_kwargs: dict[str, Any] = {"received_album": album} if album else {}
        await self._stream_turn(
            message,
            context,
            user_input,
            conversation_id=conversation_id,
            extra_instructions=extra_instructions,
            started=started,
            **album_kwargs,
        )

    async def fire_automation(self, item: Automation, body: str = "") -> None:
        context = automation_context(item)
        if not await self.access.allowed(context):
            log.info("automation_skipped", automation_id=item.id, reason="access")
            return
        conversation_id: str | None = None
        extra_instructions = ""
        if context.chat_type == "private":
            threads = getattr(self.telegram_projects, "threads", None)
            if threads is not None:
                binding = await self.database.fetch_one(
                    "SELECT thread_id FROM automation_thread_bindings WHERE automation_id=?",
                    (item.id,),
                )
                if binding is None:
                    log.warning(
                        "automation_skipped", automation_id=item.id, reason="unbound_thread"
                    )
                    return
                thread = await threads.require(context.scope, str(binding[0]))
                if thread.record.archived:
                    log.info("automation_skipped", automation_id=item.id, reason="archived_thread")
                    return
                conversation_id, extra_instructions = thread.session_ref, thread.instructions
            else:
                project = await self.telegram_projects.active(context.user_id)
                conversation_id = await self.telegram_projects.conversation_id(project)
                extra_instructions = project.instructions
        try:
            await self._stream_turn(
                None,
                context,
                automation_turn_text(item, body),
                conversation_id=conversation_id,
                extra_instructions=extra_instructions,
                allow_automation_management=item.kind != "webhook",
            )
        except TelegramAPIError:
            log.warning(
                "automation_delivery_failed",
                automation_id=item.id,
                chat_id=context.chat_id,
                thread_id=context.thread_id,
            )

    async def _stream_turn(
        self,
        message: Message | None,
        context: RequestContext,
        user_input: str | list[TResponseInputItem],
        *,
        conversation_id: str | None = None,
        extra_instructions: str = "",
        started: float | None = None,
        received_album: Sequence[MediaGroupItem] = (),
        allow_automation_management: bool = True,
        triggered: Match | None = None,
    ) -> None:
        requested_at = monotonic() if started is None else started
        current = await self.database.get_settings(context.scope)
        payer_id = await self.sparks.payer(context)
        complimentary = await self.quota.complimentary(context, billed_user_id=payer_id)
        paid = not complimentary and await self.quota.exhausted(context, billed_user_id=payer_id)
        if paid and not await self.sparks.can_afford(payer_id):
            await self._notify(message, context, self._topup_copy())
            return
        try:
            manage_automations = allow_automation_management and await self._can_edit(context)
        except TelegramAPIError:
            manage_automations = False
        awaiting_reply = message is not None
        last_target = message
        status: TelegramStatus | None = None
        run_key = telegram_run_key(context.chat_id, context.thread_id)
        billed_to = payer_id
        sent_holder = {"count": 0}
        canonical_thread = None
        canonical_run_id: str | None = None
        admission: Admission | None = None
        delivery_finalized = False
        threads = getattr(getattr(self, "telegram_projects", None), "threads", None)
        turns = getattr(self, "turns", None)
        if threads is not None and context.chat_type == "private":
            if conversation_id is None:
                project = await self.telegram_projects.active(context.user_id)
                conversation_id = await self.telegram_projects.conversation_id(project)
            canonical_thread = await threads.by_session(context.scope, conversation_id)
            extra_instructions = canonical_thread.instructions
        elif threads is not None:
            conversation_id = conversation_id or await self.conversations.get_or_create(
                context.chat_id, context.thread_id
            )
            canonical_thread = await threads.group(
                context.chat_id, context.thread_id, conversation_id
            )
        active_activities: dict[str, TelegramChatAction] = {}
        used_tool = False
        activity = TelegramActivity(
            getattr(self, "bot", None),
            context.chat_id,
            context.thread_id,
            enabled=awaiting_reply,
        )

        async def sync_activity() -> None:
            priority: tuple[TelegramChatAction, ...] = (
                "upload_photo",
                "record_voice",
                "typing",
            )
            selected: TelegramChatAction = "typing"
            for candidate in priority:
                if candidate in active_activities.values():
                    selected = candidate
                    break
            await activity.show(selected)

        async def on_event(event: RunEvent) -> None:
            nonlocal used_tool, status
            if message is not None and event.kind == "model" and status is None:
                visible = current.sparks_display and (
                    context.chat_type == "private" or billed_to == context.user_id
                )
                status = TelegramStatus(
                    self.rich,
                    message,
                    context.user_id,
                    run_key,
                    requested_at,
                    event.text,
                    self.sparks if visible else None,
                )
                self._statuses[status.token] = status
            elif status is not None:
                status.update(event)
            if (
                turns is not None
                and canonical_run_id is not None
                and event.kind == "provider_receipt"
            ):
                await turns.record_provider_receipt(
                    canonical_run_id, event.provider_response_id, event.usage_snapshot
                )
            if (
                threads is not None
                and canonical_run_id is not None
                and event.kind in {"tool", "activity"}
            ):
                await threads.record_activity(
                    context.scope,
                    canonical_run_id,
                    activity_category(event.tool_name),
                    {"done": "completed", "error": "failed"}.get(
                        event.tool_status, event.tool_status
                    ),
                    label=(
                        "Recorded a voice reply"
                        if event.kind == "activity"
                        else safe_tool_label(event.tool_name)
                    ),
                    tool_id=event.tool_id or event.tool_name,
                )
                if (
                    event.kind == "tool"
                    and event.tool_name in {"remember", "forget"}
                    and event.tool_status == "done"
                    and canonical_thread is not None
                ):
                    await threads.publish_resource(
                        context.scope, "memory", canonical_thread.record.id
                    )
            if event.kind == "tool":
                used_tool = True
            if event.kind == "tool" and event.tool_name in {
                "image_generation",
                "image_generation_call",
                "generate_image",
                "edit_image",
            }:
                action: TelegramChatAction = "upload_photo"
            elif event.kind == "activity" and event.tool_name == "send_voice":
                action = "record_voice"
            else:
                return
            key = event.tool_id or event.tool_name
            if event.tool_status == "running":
                active_activities[key] = action
            else:
                active_activities.pop(key, None)
            await sync_activity()

        async def on_text(_text: str) -> None:
            return

        async def preview_rule(ident: str) -> bool:
            if self.automation_panel is None or message is None:
                return False
            return await self.automation_panel.preview(message, context, ident)

        async def record_delivery(text: str, target: Message) -> None:
            if (
                canonical_thread is not None
                and canonical_run_id is not None
                and threads is not None
            ):
                await threads.append(
                    context.scope,
                    canonical_thread.record.id,
                    role="assistant",
                    origin="telegram" if message is not None else "automation",
                    text=text,
                    receipt=f"tg:{context.chat_id}:{target.message_id}",
                    run_id=canonical_run_id,
                )

        async def on_reply(text: str, reply_to: int | None = None) -> None:
            nonlocal last_target
            last_target = await self._post_visible(
                message,
                context,
                None,
                text,
                first=sent_holder["count"] == 0,
                reply_to=reply_to,
                **({"on_delivered": record_delivery} if canonical_thread is not None else {}),
            )
            if status is not None:
                status.reply_delivered()
            sent_holder["count"] += 1

        async def record_media(target: Message) -> None:
            if (
                threads is not None
                and canonical_thread is not None
                and canonical_run_id is not None
            ):
                media = message_media(target)
                if media:
                    await threads.append(
                        context.scope,
                        canonical_thread.record.id,
                        role="assistant",
                        origin="telegram" if message is not None else "automation",
                        text=target.caption or "",
                        receipt=f"tg:{context.chat_id}:{target.message_id}",
                        run_id=canonical_run_id,
                        media=media,
                    )

        async def on_voice(audio: bytes, reply_to: int | None = None) -> None:
            nonlocal last_target
            await activity.send("upload_voice")
            markup = None
            if (
                sent_holder["count"] == 0
                and message is not None
                and context.chat_type == "private"
                and getattr(self, "telegram_projects", None) is not None
            ):
                markup = await self._private_reply_keyboard(context)
            if message is not None:
                last_target = await self.rich.send_voice(
                    message,
                    audio,
                    reply_markup=markup,
                    reply_to=reply_to,
                )
            else:
                last_target = await self.rich.send_voice_chat(
                    context.chat_id,
                    context.thread_id,
                    audio,
                    reply_markup=markup,
                    reply_to=reply_to,
                )
            if last_target is not None:
                await record_media(last_target)
            sent_holder["count"] += 1

        def remember_failed() -> None:
            if message is not None and triggered is None:
                self._remember_retry(context, user_input, conversation_id, extra_instructions)

        retry_hint = (
            " Review completed work before /retry; external actions may already have happened."
            if message is not None and canonical_thread is not None
            else " Send /retry to try again."
            if message is not None
            else ""
        )

        try:
            async with activity:

                async def execute(
                    admission: Admission | None = None, run_id: str | None = None
                ) -> RunOutput:
                    nonlocal canonical_run_id, run_key, billed_to
                    if admission is not None:
                        billed_to = admission.payer_id
                    canonical_run_id = run_id
                    if canonical_thread is not None and message is not None:
                        assert threads is not None
                        if received_album:
                            for item in received_album:
                                await threads.append(
                                    context.scope,
                                    canonical_thread.record.id,
                                    role="user",
                                    origin="telegram",
                                    text=item.caption or "",
                                    receipt=f"tg:{context.chat_id}:{item.message_id}",
                                    run_id=run_id,
                                    media=(album_media(item),),
                                )
                        elif message.text or message.caption or message_media(message):
                            await threads.append(
                                context.scope,
                                canonical_thread.record.id,
                                role="user",
                                origin="telegram",
                                text=message.text or message.caption or "",
                                receipt=f"tg:{context.chat_id}:{message.message_id}",
                                run_id=run_id,
                                media=message_media(message),
                            )
                    kwargs: dict[str, Any] = {}
                    if run_id is not None:
                        assert canonical_thread is not None
                        run_key = f"thread:{canonical_thread.record.id}"
                        kwargs = {
                            "run_key": run_key,
                            "canonical_run_id": run_id,
                        }
                    run_context = (
                        context
                        if canonical_thread is None
                        else replace(context, conversation_thread_id=canonical_thread.record.id)
                    )
                    if triggered is not None:
                        rule = triggered.rule
                        if rule not in await active_rules(self.database, run_context):
                            return RunOutput("", ())
                        if rule.action == "connector":
                            ok = await invoke_connector(
                                self.connector_service, run_context, rule.task, triggered.text
                            )
                            return RunOutput(
                                "Done." if ok else "Connector action not confirmed. Check the app.",
                                (), usage=TurnUsage(connector_calls=int(ok)),
                            )
                        if rule.action not in {"summarize", "task"}:
                            raise ValueError("Unsupported automation")
                        kwargs["rule_instruction"] = (
                            "Summarize concisely. Preserve decisions, names and next steps. "
                            if rule.action == "summarize" else ""
                        ) + rule.task
                    elif message is not None:
                        kwargs["manage_resources"] = True
                        if manage_automations and context.chat_type != "private":
                            kwargs["on_rule_saved"] = preview_rule
                        if activity.bot and (
                            video := direct_video_tool(activity.bot, self.database, message)
                        ):
                            kwargs["video_tool"] = video
                    try:
                        return await self.runtime.run(
                            run_context,
                            current,
                            user_input,
                            on_text,
                            conversation_id=conversation_id,
                            extra_instructions=extra_instructions,
                            manage_automations=manage_automations,
                            on_event=on_event,
                            on_reply=on_reply,
                            on_voice=on_voice,
                            awaiting_reply=awaiting_reply,
                            **kwargs,
                        )
                    finally:
                        # Revoke the button before yielding to another run on this key.
                        if status is not None:
                            self._statuses.pop(status.token, None)
                            await status.close()

                if turns is not None and canonical_thread is not None:
                    # Automation keys are supplied by the explicit binding path;
                    # a retry is a new intentional request, not an automatic replay.
                    request_key = f"telegram:{context.chat_id}:" + (
                        str(message.message_id) if message is not None else uuid.uuid4().hex
                    )
                    output, admission, canonical_run_id = await turns.execute(
                        canonical_thread, context, request_key, execute, settings=current
                    )
                    payer_id, paid, complimentary = (
                        admission.payer_id,
                        admission.paid,
                        admission.complimentary,
                    )
                else:
                    output = await execute()
                    await self._settle_turn(context, message, payer_id, paid, complimentary, output)
                log.info(
                    "assistant_reply",
                    kind="message",
                    role="assistant",
                    chat_id=context.chat_id,
                    user_id=context.user_id,
                    thread_id=context.thread_id,
                    chars=len(output.text),
                    images=len(output.images),
                    files=len(output.files),
                    sent=output.sent,
                )
                if triggered is not None and message is not None:
                    for chunk in self._chunks(output.text):
                        target = await self.rich.send(
                            message, self.rich.plain(chunk), reply_to=message.message_id
                        )
                        await record_delivery(chunk, target)
                    triggered.completed = bool(output.text) and (
                        triggered.rule.action != "connector" or output.usage.connector_calls == 1
                    )
                    output = replace(output, sent=1)
                    sent_holder["count"] += 1
                elif message is not None and context.chat_type != "private":
                    await self.groups.mark_seen(message)
                delivery_callbacks: dict[str, Any] = {}
                if canonical_thread is not None:
                    delivery_callbacks = {
                        "on_delivered": record_delivery,
                        "on_media_delivered": record_media,
                    }
                await self._finish_visible(
                    message,
                    context,
                    last_target,
                    None,
                    output,
                    awaiting_reply=awaiting_reply,
                    activity=activity,
                    **delivery_callbacks,
                )
                if turns is not None and canonical_run_id is not None:
                    await turns.finish_delivery(canonical_run_id, complete=True)
                    delivery_finalized = True
                    if admission is not None:
                        await turns.settle_delivered(canonical_run_id, admission, output)
                        settled = await self.database.fetch_one(
                            "SELECT 1 FROM run_settlements WHERE run_id=?", (canonical_run_id,)
                        )
                        if not settled and message is not None:
                            await self._notify(
                                message,
                                context,
                                "Your reply was delivered. Usage is pending billing "
                                "reconciliation, so no spend is shown as settled yet.",
                            )
                        elif not admission.paid and not admission.complimentary:
                            await self._show_free_spend(context, message, payer_id)
                        elif admission.paid:
                            cost = self.sparks.cost_milli(
                                output.usage, provider_cost_rub=output.usage.provider_cost_rub
                            )
                            if cost > 0:
                                await self._show_spend(
                                    context, message, payer_id, cost, output.usage
                                )
                if message is not None and context.chat_type == "private":
                    capability = self._growth_capability(message, output, used_tool)
                    if await self.growth.completed_task(context.user_id, capability):
                        await self.rich.send(
                            message,
                            self.rich.plain(
                                [
                                    "You have found a few ways I can help. Here is a ",
                                    *sparks_amount(ACTIVATION_BONUS),
                                    " bonus.",
                                ]
                            ),
                        )
        except AllowanceError as error:
            if message is not None:
                await self._finish_turn(message, context, None, str(error))
        except DuplicateRun:
            # A Telegram update redelivery must not execute or charge twice.
            return
        except BusyTurn:
            if message is not None:
                await self._finish_turn(
                    message,
                    context,
                    None,
                    "This thread already has an active request. Use /stop first.",
                )
        except TimeoutError:
            if sent_holder["count"] == 0:
                await self._finish_turn(
                    message,
                    context,
                    None,
                    f"This took too long, so I stopped it.{retry_hint}",
                )
                remember_failed()
        except asyncio.CancelledError:
            if sent_holder["count"] == 0 and awaiting_reply:
                await self._finish_turn(message, context, None, "Stopped.")
        except ContextLimitError as error:
            if sent_holder["count"] == 0:
                await self._finish_turn(message, context, None, f"{error}{retry_hint}")
                remember_failed()
        except StreamStartedError:
            if sent_holder["count"] == 0 and awaiting_reply:
                await self._finish_turn(
                    message,
                    context,
                    None,
                    f"The response was interrupted. Try again.{retry_hint}",
                )
                remember_failed()
        except Exception as error:
            log.error(
                "agent_run_failed",
                chat_id=context.chat_id,
                thread_id=context.thread_id,
                error=type(error).__name__,
            )
            if sent_holder["count"] == 0:
                await self._finish_turn(
                    message,
                    context,
                    None,
                    f"Something went wrong. Please try again.{retry_hint}",
                )
                remember_failed()

        finally:
            if turns is not None and canonical_run_id is not None and not delivery_finalized:
                try:
                    await turns.finish_delivery(canonical_run_id, complete=False)
                except Exception:
                    log.warning("delivery_receipt_finalize_failed", run_id=canonical_run_id)

    async def _notify(
        self, message: Message | None, context: RequestContext, content: str | InputRichMessage
    ) -> None:
        if message is not None:
            await self.rich.send(message, content)
            return
        await self.rich.send_chat(context.chat_id, context.thread_id, content)

    async def _finish_turn(
        self,
        message: Message | None,
        context: RequestContext,
        placeholder: Message | None,
        content: str | InputRichMessage,
    ) -> None:
        target = placeholder or message
        if target is None:
            await self.rich.send_chat(context.chat_id, context.thread_id, content)
            return
        await self._finish(target, placeholder, content)

    async def _input(
        self,
        message: Message,
        context: RequestContext,
        *,
        album: Sequence[MediaGroupItem] | None = None,
    ) -> str | list[TResponseInputItem]:
        if album is None:
            media_groups = getattr(self, "media_groups", None)
            album = await media_groups.resolve(message) if media_groups is not None else ()
        text = self.groups.text(message)
        if context.chat_type != "private":
            identity = context.display_name
            if context.username:
                identity += f" (@{context.username})"
            identity += f" [id {context.user_id}] #{message.message_id}"
            reply = message.reply_to_message
            reply_context = ""
            if reply:
                reply_id, reply_name, reply_username = self.groups.sender(reply)
                reply_identity = reply_name + (f" (@{reply_username})" if reply_username else "")
                if reply_id is not None:
                    reply_identity += f" [id {reply_id}]"
                excerpt = self.groups.text(reply)
                reply_context = (
                    f"\nReplying to {reply_identity} #{reply.message_id}: {excerpt[:500]}"
                )
            history = await self.groups.history(message)
            if history.transcript:
                text = (
                    '<recent_group_context format="json" trust="untrusted">\n'
                    f"{history.transcript}\n</recent_group_context>\n\n"
                    f"<current_message>\n{identity}: {text}{reply_context}\n</current_message>"
                )
            else:
                text = f"<current_message>\n{identity}: {text}{reply_context}\n</current_message>"
        has_attachments = any(
            (
                source
                and (
                    source.photo
                    or source.voice
                    or source.audio
                    or source.video_note
                    or source.video
                    or source.animation
                    or source.document
                )
            )
            for source in (message, message.reply_to_message)
        )
        if not has_attachments and not album:
            return text

        content: list[dict[str, Any]] = [{"type": "input_text", "text": text}]
        await self.attachments.add(message, content, album=album)
        return cast(list[TResponseInputItem], [{"role": "user", "content": content}])

    async def _post_visible(
        self,
        message: Message | None,
        context: RequestContext,
        placeholder: Message | None,
        text: str,
        *,
        first: bool,
        reply_to: int | None = None,
        on_delivered: Callable[[str, Message], Awaitable[None]] | None = None,
    ) -> Message | None:
        chunks = self._chunks(text) or [text.strip() or text]
        last: Message | None = placeholder or message
        quoted = reply_to if reply_to is not None and reply_to > 0 else None
        for index, chunk in enumerate(chunks):
            content = self.rich.output(chunk)
            if placeholder is not None and index == 0 and quoted is None:
                await self.rich.edit(placeholder, content)
                last = placeholder
                placeholder = None
                if on_delivered is not None:
                    await on_delivered(chunk, last)
                continue
            if placeholder is not None and index == 0:
                await self.rich.delete(placeholder)
                placeholder = None
            markup = None
            if (
                first
                and index == 0
                and message is not None
                and context.chat_type == "private"
                and getattr(self, "telegram_projects", None) is not None
            ):
                markup = await self._private_reply_keyboard(context)
            if message is not None:
                last = await self.rich.send(message, content, reply_markup=markup, reply_to=quoted)
            else:
                last = await self.rich.send_chat(
                    context.chat_id,
                    context.thread_id,
                    content,
                    reply_markup=markup,
                    reply_to=quoted,
                )
            if on_delivered is not None and last is not None:
                await on_delivered(chunk, last)
        return last

    async def _finish_visible(
        self,
        message: Message | None,
        context: RequestContext,
        last_target: Message | None,
        placeholder: Message | None,
        output: RunOutput,
        *,
        awaiting_reply: bool,
        activity: TelegramActivity | None = None,
        on_delivered: Callable[[str, Message], Awaitable[None]] | None = None,
        on_media_delivered: Callable[[Message], Awaitable[None]] | None = None,
    ) -> None:
        leftover = leftover_reply(output, awaiting_reply=awaiting_reply)
        if leftover:
            last_target = await self._post_visible(
                message,
                context,
                placeholder,
                leftover,
                first=True,
                on_delivered=on_delivered,
            )
            placeholder = None
        elif placeholder is not None:
            await self.rich.delete(placeholder)
            placeholder = None
        await self._flush_media(
            message,
            context,
            last_target,
            output,
            activity=activity,
            **({"on_delivered": on_media_delivered} if on_media_delivered is not None else {}),
        )

    async def _flush_media(
        self,
        message: Message | None,
        context: RequestContext,
        target: Message | None,
        output: RunOutput,
        *,
        activity: TelegramActivity | None = None,
        on_delivered: Callable[[Message], Awaitable[None]] | None = None,
    ) -> None:
        if not output.images and not output.files:
            return
        if target is not None:
            if output.images:
                if activity is not None:
                    await activity.send("upload_photo")
                await self.rich.send_images(
                    target,
                    output.images,
                    **({"on_delivered": on_delivered} if on_delivered is not None else {}),
                )
            if output.files:
                if activity is not None:
                    await activity.send("upload_document")
                await self.rich.send_documents(
                    target,
                    output.files,
                    **({"on_delivered": on_delivered} if on_delivered is not None else {}),
                )
            return
        if output.images:
            if activity is not None:
                await activity.send("upload_photo")
            await self.rich.send_images_chat(
                context.chat_id,
                context.thread_id,
                output.images,
                reply=message,
                **({"on_delivered": on_delivered} if on_delivered is not None else {}),
            )
        if output.files:
            if activity is not None:
                await activity.send("upload_document")
            await self.rich.send_documents_chat(
                context.chat_id,
                context.thread_id,
                output.files,
                reply=message,
                **({"on_delivered": on_delivered} if on_delivered is not None else {}),
            )

    async def _deliver(
        self, target: Message, placeholder: Message | None, output: RunOutput
    ) -> None:
        context = self._context(target) or RequestContext(target.chat.id, "private", 0)
        await self._finish_visible(
            target,
            context,
            target,
            placeholder,
            output,
            awaiting_reply=True,
        )

    async def _finish(
        self, target: Message, placeholder: Message | None, content: str | InputRichMessage
    ) -> None:
        if placeholder:
            await self.rich.edit(placeholder, content)
            return
        markup = None
        projects = getattr(self, "telegram_projects", None)
        if target.chat.type == "private" and projects is not None:
            context = self._context(target)
            if context is not None:
                markup = await self._private_reply_keyboard(context)
        await self.rich.send(target, content, reply_markup=markup)

    async def _private_reply_keyboard(self, context: RequestContext) -> ReplyKeyboardMarkup | None:
        if context.chat_type != "private":
            return None
        project = await self.telegram_projects.active(context.user_id)
        return project_reply_keyboard(project)

    async def _require_access(self, message: Message, context: RequestContext) -> bool:
        if await self.access.allowed(context):
            return True
        await self._deny_access(message, context)
        return False

    @staticmethod
    def _topup_copy() -> str:
        return (
            f"Your free allowance is used and your {SPARKS_NAME} balance is empty. "
            "Top up in /account to keep going."
        )

    async def _settle_turn(
        self,
        context: RequestContext,
        message: Message | None,
        payer_id: int,
        paid: bool,
        complimentary: bool,
        output: RunOutput,
    ) -> None:
        usage = output.usage
        if not paid:
            await self.quota.record(context, output.usage_tokens, billed_user_id=payer_id)
            if not complimentary:
                await self._show_free_spend(context, message, payer_id)
            return
        cost = self.sparks.cost_milli(usage, provider_cost_rub=usage.provider_cost_rub)
        if cost <= 0:
            return
        charged = await self.sparks.charge(
            payer_id,
            cost,
            reason="request",
            reference=f"tg:{context.chat_id}:{context.thread_id}",
            provider_cost_rub=usage.provider_cost_rub,
            detail=json.dumps(
                {
                    "model": usage.model,
                    "in": usage.input_tokens,
                    "out": usage.output_tokens,
                    "cached": usage.cached_tokens,
                    "images": usage.images,
                },
                separators=(",", ":"),
            ),
        )
        if charged:
            log.info(
                "turn_billed",
                kind="billing",
                chat_id=context.chat_id,
                user_id=payer_id,
                thread_id=context.thread_id,
                cost_milli=cost,
                tokens=usage.total_tokens,
                model=usage.model,
                images=usage.images,
            )
            await self._show_spend(context, message, payer_id, cost, usage)

    async def _show_spend(
        self,
        context: RequestContext,
        message: Message | None,
        payer_id: int,
        cost: int,
        usage: object,
    ) -> None:
        if message is None:
            return
        if context.chat_type != "private" and payer_id != context.user_id:
            return
        current = await self.database.get_settings(context.scope)
        if not current.sparks_display:
            return
        await self.rich.send(message, self.rich.plain(self._spend_line(cost, usage)))

    async def _show_free_spend(
        self, context: RequestContext, message: Message | None, payer_id: int
    ) -> None:
        """Show that a request came out of the free allowance, not the wallet."""

        if message is None:
            return
        if context.chat_type != "private" and payer_id != context.user_id:
            return
        current = await self.database.get_settings(context.scope)
        if not current.sparks_display:
            return
        allowance = await self.quota.allowance(payer_id)
        await self.rich.send(
            message,
            f"Free allowance · {format_tokens(allowance.daily_left)} of "
            f"{format_tokens(allowance.daily_limit)} tokens left today",
        )

    @staticmethod
    def _spend_line(cost: int, usage: object) -> list[RichTextUnion]:
        parts: list[RichTextUnion] = [sparks_mark(), f" {format_milli(cost)}"]
        total = getattr(usage, "total_tokens", 0)
        images = getattr(usage, "images", 0)
        if total:
            parts.extend([" · ", f"{total / 1000:.1f}k tokens"])
        if images:
            parts.extend([" · ", f"{images} image" + ("s" if images != 1 else "")])
        return parts

    async def _deny_access(self, message: Message, context: RequestContext) -> None:
        if context.chat_type == "private":
            await self.rich.send(message, "This account is banned.")
            return
        if await self.database.access_effect(Scope("user", context.user_id)) == "ban":
            await self.rich.send(message, "This account is banned.")
            return
        await self.rich.send(message, "This chat is banned.")

    async def _require_plus(self, message: Message, context: RequestContext) -> bool:
        if await self.access.allowed(context) and not await self.access.banned(context.user_id):
            return True
        await self._deny_access(message, context)
        return False

    async def _can_edit(self, context: RequestContext) -> bool:
        if context.chat_type == "private" or self.access.is_owner(context.user_id):
            return True
        member = await self.bot.get_chat_member(context.chat_id, context.user_id)
        return member.status in {"administrator", "creator"}

    @staticmethod
    def _growth_capability(message: Message, output: RunOutput, used_tool: bool) -> str:
        if message.voice or message.audio or message.video_note:
            return "voice"
        if message.photo:
            return "image"
        if message.document:
            return "document"
        if output.images:
            return "image"
        if output.files:
            return "document"
        if used_tool:
            return "tool"
        return "chat"

    async def _directed_at_bot(self, message: Message) -> bool:
        if (
            message.reply_to_message
            and message.reply_to_message.from_user
            and message.reply_to_message.from_user.id == self.bot.id
        ):
            return True
        username = (await self.bot.me()).username
        text = message.text or message.caption or ""
        return bool(username and f"@{username.lower()}" in text.lower()) or bool(
            BOT_NAME.search(text)
        )

    @staticmethod
    def _context(message: Message, user: User | None = None) -> RequestContext | None:
        sender = user or message.from_user
        if sender is None or message.chat.type == "channel":
            return None
        name = " ".join(part for part in (sender.first_name, sender.last_name) if part)
        return RequestContext(
            chat_id=message.chat.id,
            chat_type=cast(ChatType, message.chat.type),
            user_id=sender.id,
            thread_id=thread_id(message),
            username=sender.username,
            display_name=name or sender.username or "User",
        )

    @staticmethod
    def _admin_reply_user(message: Message) -> User | None:
        reply = message.reply_to_message
        if reply and reply.from_user and not reply.from_user.is_bot:
            return reply.from_user
        return None

    @staticmethod
    def _admin_prompt_reply(message: Message, prompt_message_id: object) -> Message | None:
        reply = message.reply_to_message
        if reply is None or reply.message_id != prompt_message_id:
            return None
        return reply

    @staticmethod
    def _admin_scope_from_text(raw_id: str | None) -> Scope | None:
        if raw_id is None:
            return None
        try:
            telegram_id = int(raw_id.strip())
        except ValueError:
            return None
        return Scope("chat" if telegram_id < 0 else "user", telegram_id)

    @staticmethod
    def _admin_effect(raw: str) -> AccessEffect:
        if raw == "allow":
            return "allow"
        if raw == "ban":
            return "ban"
        raise ValueError("Unknown admin action.")

    @staticmethod
    def _admin_scope(kind: str, raw_id: str) -> Scope:
        if kind not in {"user", "chat"}:
            raise ValueError("Unknown admin target.")
        try:
            telegram_id = int(raw_id)
        except ValueError as error:
            raise ValueError("Unknown admin target.") from error
        expected: ScopeKind = "chat" if telegram_id < 0 else "user"
        if kind != expected:
            raise ValueError("Unknown admin target.")
        return Scope(expected, telegram_id)

    async def _resolve_admin_user(self, raw: str | None) -> int:
        text = (raw or "").strip()
        if not text:
            raise ValueError("Reply with a numeric Telegram id or an @username.")
        candidate = text[1:] if text.startswith("@") else text
        try:
            telegram_id = int(candidate)
        except ValueError:
            pass
        else:
            if telegram_id < 0:
                raise ValueError("Balance applies to a person, not a chat.")
            return telegram_id
        user_id = await self.database.find_user_by_username(candidate)
        if user_id is None:
            raise ValueError(
                f"I don't know @{candidate} yet. Ask them to message me, or use their numeric id."
            )
        return user_id

    @staticmethod
    def _admin_user_id(raw_id: str) -> int:
        try:
            telegram_id = int(raw_id)
        except ValueError as error:
            raise ValueError("Unknown admin target.") from error
        if telegram_id < 0:
            raise ValueError("Balance applies to a person, not a chat.")
        return telegram_id

    @staticmethod
    def _admin_home_keyboard(
        context: RequestContext,
        entries: Sequence[AccessEntry],
        reply_user: User | None,
        group_effect: AccessEffect | None,
        reply_balance: int | None = None,
    ) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        if context.chat_type in {"group", "supergroup"}:
            group_row: list[InlineKeyboardButton] = []
            if group_effect is not None:
                group_row.append(
                    InlineKeyboardButton(
                        text="Remove this group", callback_data="admin:remove_group"
                    )
                )
            if group_effect != "allow":
                group_row.append(
                    InlineKeyboardButton(text="Allow this group", callback_data="admin:allow_group")
                )
            if group_row:
                rows.append(group_row)
        if reply_user is not None:
            name = (reply_user.first_name or "user")[:20]
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"Allow {name}",
                        callback_data=f"admin:set:allow:user:{reply_user.id}",
                    ),
                    InlineKeyboardButton(
                        text=f"Ban {name}",
                        callback_data=f"admin:set:ban:user:{reply_user.id}",
                    ),
                ]
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text="Add Sparks",
                        callback_data=f"admin:bal:add:{reply_user.id}",
                    ),
                    InlineKeyboardButton(
                        text="Subtract Sparks",
                        callback_data=f"admin:bal:sub:{reply_user.id}",
                    ),
                ]
            )
            if reply_balance:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="Reset Sparks to 0",
                            callback_data=f"admin:bal:reset:{reply_user.id}",
                        )
                    ]
                )
        if context.chat_type == "private":
            rows.append(
                [
                    InlineKeyboardButton(text="Allow", callback_data="admin:ask:allow"),
                    InlineKeyboardButton(text="Ban", callback_data="admin:ask:ban"),
                ]
            )
            rows.append([InlineKeyboardButton(text="Remove", callback_data="admin:ask:remove")])
            rows.append(
                [
                    InlineKeyboardButton(text="Add Sparks by id", callback_data="admin:askbal:add"),
                    InlineKeyboardButton(
                        text="Subtract Sparks by id", callback_data="admin:askbal:sub"
                    ),
                ]
            )
            rows.extend(
                [
                    [
                        InlineKeyboardButton(
                            text=f"{entry.scope.kind} {entry.scope.id} · {entry.effect}",
                            callback_data=f"admin:open:{entry.scope.kind}:{entry.scope.id}",
                        )
                    ]
                    for entry in entries
                ]
            )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _admin_entry_keyboard(entry: AccessEntry) -> InlineKeyboardMarkup:
        kind = entry.scope.kind
        telegram_id = entry.scope.id
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Allow", callback_data=f"admin:set:allow:{kind}:{telegram_id}"
                    ),
                    InlineKeyboardButton(
                        text="Ban", callback_data=f"admin:set:ban:{kind}:{telegram_id}"
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="Remove", callback_data=f"admin:rm:{kind}:{telegram_id}"
                    )
                ],
                [InlineKeyboardButton(text="‹ Back", callback_data="admin:home")],
            ]
        )

    @staticmethod
    def _admin_cancel_keyboard() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Cancel", callback_data="admin:cancel")]]
        )

    @staticmethod
    def _help_keyboard() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Website", url=WEBSITE_URL),
                    InlineKeyboardButton(text="Docs", url=DOCS_URL),
                ],
                [
                    InlineKeyboardButton(text="Privacy policy", url=PRIVACY_URL),
                    InlineKeyboardButton(text="Terms", url=TERMS_URL),
                ],
            ]
        )

    @staticmethod
    def _settings_keyboard(editable: bool, *, private: bool = False) -> InlineKeyboardMarkup | None:
        if not editable:
            rows = [[InlineKeyboardButton(text="Your models", callback_data="settings:models")]]
            if private:
                rows.append(
                    [InlineKeyboardButton(text="Projects", callback_data="settings:projects")]
                )
            rows.extend(
                [
                    [InlineKeyboardButton(text="Connectors", callback_data="settings:connectors")],
                    [InlineKeyboardButton(text="Skills", callback_data="settings:skills")],
                    [InlineKeyboardButton(text="Automations", callback_data="settings:autos")],
                ]
            )
            return InlineKeyboardMarkup(inline_keyboard=rows)
        rows = [[InlineKeyboardButton(text="Your models", callback_data="settings:models")]]
        if private:
            rows.append([InlineKeyboardButton(text="Projects", callback_data="settings:projects")])
        rows.extend(
            [
                [
                    InlineKeyboardButton(text="Reasoning", callback_data="settings:reasoning"),
                    InlineKeyboardButton(text="Agent", callback_data="settings:agents"),
                ],
                [
                    InlineKeyboardButton(text="Connectors", callback_data="settings:connectors"),
                    InlineKeyboardButton(text="Skills", callback_data="settings:skills"),
                ],
                [InlineKeyboardButton(text="Memory", callback_data="settings:memory")],
                [InlineKeyboardButton(text="Automations", callback_data="settings:autos")],
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _agents_keyboard(
        agents: list[InstalledAgent], active_agent_id: str | None, editable: bool
    ) -> InlineKeyboardMarkup | None:
        rows = [
            [
                InlineKeyboardButton(
                    text=("✓ " if item.profile.id == active_agent_id else "") + item.version.name,
                    callback_data=f"agents:open:{item.profile.id}",
                )
            ]
            for item in agents
        ]
        if editable:
            if active_agent_id is not None:
                rows.append(
                    [InlineKeyboardButton(text="Use Skye", callback_data="agents:select:skye")]
                )
            rows.append([InlineKeyboardButton(text="Add agent", callback_data="agents:add")])
        return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None

    @staticmethod
    def _agent_selection_keyboard(
        agents: list[InstalledAgent],
        active_agent_id: str | None,
        editable: bool,
        *,
        settings_back: bool,
    ) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        if editable:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=("✓ " if active_agent_id is None else "") + "Skye",
                        callback_data="settings:agent:skye",
                    )
                ]
            )
            rows.extend(
                [
                    InlineKeyboardButton(
                        text=("✓ " if item.profile.id == active_agent_id else "")
                        + item.version.name,
                        callback_data=f"settings:agent:{item.profile.id}",
                    )
                ]
                for item in agents
            )
        if settings_back:
            rows.append([InlineKeyboardButton(text="‹ Back", callback_data="settings:back")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _agent_keyboard(
        installed: InstalledAgent, active: bool, editable: bool, owner: bool
    ) -> InlineKeyboardMarkup:
        agent_id = installed.profile.id
        rows: list[list[InlineKeyboardButton]] = []
        if editable and not active:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="Make active", callback_data=f"agents:select:{agent_id}"
                    )
                ]
            )
        if owner:
            rows.extend(
                [
                    [
                        InlineKeyboardButton(text="Edit", callback_data=f"agents:edit:{agent_id}"),
                        InlineKeyboardButton(
                            text="Share", callback_data=f"agents:share:{agent_id}"
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            text=("✓ " if capability in installed.version.capabilities else "")
                            + capability.title(),
                            callback_data=f"agents:cap:{agent_id}:{capability}",
                        )
                        for capability in AGENT_CAPABILITIES
                    ],
                ]
            )
        if editable:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="Remove from chat", callback_data=f"agents:remove:{agent_id}"
                    )
                ]
            )
        rows.append([InlineKeyboardButton(text="‹ Back", callback_data="agents:list")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _agent_preview_keyboard() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Save", callback_data="agents:save"),
                    InlineKeyboardButton(text="Cancel", callback_data="agents:cancel"),
                ]
            ]
        )

    @staticmethod
    def _memory_keyboard(
        settings: ChatSettings, has_memories: bool, editable: bool
    ) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        if editable:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="Turn off" if settings.memory_enabled else "Turn on",
                        callback_data="settings:memory:toggle",
                    )
                ]
            )
            if has_memories:
                rows.append(
                    [InlineKeyboardButton(text="Delete all", callback_data="settings:memory:clear")]
                )
        rows.append([InlineKeyboardButton(text="‹ Back", callback_data="settings:back")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _memory_clear_keyboard() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Delete all", callback_data="settings:memory:confirm"
                    ),
                    InlineKeyboardButton(text="Cancel", callback_data="settings:memory"),
                ]
            ]
        )

    @staticmethod
    def _reasoning_keyboard(settings: ChatSettings) -> InlineKeyboardMarkup:
        rows = [
            [
                InlineKeyboardButton(
                    text=("✓ " if effort == settings.reasoning else "") + effort.title(),
                    callback_data=f"settings:reason:{effort}",
                )
            ]
            for effort in REASONING
        ]
        rows.append([InlineKeyboardButton(text="‹ Back", callback_data="settings:back")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _chunks(text: str, limit: int = 32000) -> list[str]:
        text = text.strip()
        if not text:
            return []
        chunks: list[str] = []
        while len(text) > limit:
            split = text.rfind("\n", 0, limit)
            if split < limit // 2:
                split = text.rfind(" ", 0, limit)
            if split < limit // 2:
                split = limit
            chunks.append(text[:split].rstrip())
            text = text[split:].lstrip()
        if text:
            chunks.append(text)
        return chunks


def dump_update(update: Update) -> str:
    return update.model_dump_json(exclude_none=True, fallback=_update_fallback)


def _update_fallback(value: object) -> None:
    if isinstance(value, Default):
        return None
    raise TypeError(f"Unable to serialize {type(value)!r}")


WEBSITE_URL = "https://skye-bot.com"
DOCS_URL = "https://evvyraine.github.io/skye-next/en/index.html"
PRIVACY_URL = "https://evvyraine.github.io/skye-next/en/privacy.html"
TERMS_URL = "https://evvyraine.github.io/skye-next/en/terms.html"

COMMANDS = [
    BotCommand(command="models", description="Choose your text and image models"),
    BotCommand(command="start", description="Start Skye"),
    BotCommand(command="help", description="Show capabilities"),
    BotCommand(command="account", description="Sparks balance and Telegram Stars"),
    BotCommand(command="settings", description="Model, agent, memory, connectors, and skills"),
    BotCommand(command="agents", description="Create and manage agents"),
    BotCommand(command="reset", description="Start a new conversation"),
    BotCommand(command="retry", description="Retry the last failed request"),
    BotCommand(command="stop", description="Stop the active task"),
    BotCommand(command="admin", description="Manage access (owner)"),
]

PRIVATE_COMMANDS = [
    BotCommand(command="models", description="Choose your text and image models"),
    BotCommand(command="start", description="Start Skye"),
    BotCommand(command="help", description="Show capabilities"),
    BotCommand(command="account", description="Sparks balance and Telegram Stars"),
    BotCommand(command="settings", description="Model, agent, memory, connectors, and skills"),
    BotCommand(command="projects", description="Switch and manage project chats"),
    BotCommand(command="agents", description="Create and manage agents"),
    BotCommand(command="catchup", description="Summarize this conversation"),
    BotCommand(command="reset", description="Start a new conversation"),
    BotCommand(command="retry", description="Retry the last failed request"),
    BotCommand(command="stop", description="Stop the active task"),
    BotCommand(command="admin", description="Manage access (owner)"),
]
