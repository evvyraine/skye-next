from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BeforeValidator, Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .model_catalog import IMAGE_MODELS, TEXT_MODELS, PickerModel

ModelId = str
Reasoning = Literal["none", "low", "medium", "high", "xhigh", "max"]

HOSTED_MODEL: ModelId = "deepseek/deepseek-v4.1-flash-1214"
MODELS: dict[ModelId, str] = {model.id: model.name for model in TEXT_MODELS}


def clamp_model(model: str | None) -> ModelId:
    return model if model in MODELS else HOSTED_MODEL


def _ids(value: object) -> frozenset[int]:
    if isinstance(value, int):
        return frozenset({value})
    if isinstance(value, str):
        return frozenset(int(item.strip()) for item in value.split(",") if item.strip())
    if isinstance(value, (set, frozenset, list, tuple)):
        return frozenset(int(item) for item in value)
    return frozenset()


SANDBOX_DOMAINS: tuple[str, ...] = (
    "api.github.com",
    "codeload.github.com",
    "crates.io",
    "files.pythonhosted.org",
    "github.com",
    "gitlab.com",
    "index.crates.io",
    "npmjs.com",
    "objects.githubusercontent.com",
    "pkg.go.dev",
    "proxy.golang.org",
    "pypi.org",
    "pypi.python.org",
    "raw.githubusercontent.com",
    "registry.npmjs.org",
    "rubygems.org",
    "static.crates.io",
    "sum.golang.org",
)


def _domains(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        items = tuple(
            item.strip().lower().lstrip(".")
            for item in value.replace(";", ",").split(",")
            if item.strip()
        )
        return items or SANDBOX_DOMAINS
    if isinstance(value, (list, tuple, set, frozenset)):
        items = tuple(str(item).strip().lower() for item in value if str(item).strip())
        return items or SANDBOX_DOMAINS
    return SANDBOX_DOMAINS


OwnerIds = Annotated[frozenset[int], NoDecode, BeforeValidator(_ids)]
SandboxDomains = Annotated[tuple[str, ...], NoDecode, BeforeValidator(_domains)]


class Settings(BaseSettings):
    skye_connector_encryption_key: str | None = None
    skye_composio_verifier_enabled: bool = False
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    telegram_bot_token: str = Field(min_length=1)
    openai_api_key: str | None = None
    openrouter_api_key: str | None = None
    skye_provider_api_key: str | None = None
    skye_provider_base_url: str | None = None
    skye_exa_api_key: str | None = None
    skye_sandbox_enabled: bool = False
    skye_sandbox_image: str = "python:3.14-slim"
    skye_sandbox_timeout_seconds: int = Field(default=120, ge=5, le=600)
    skye_sandbox_allow_network: bool = False
    skye_sandbox_volume: str = "skye-sandbox-work"
    skye_sandbox_work_dir: Path = Path("/sandbox-work")
    skye_sandbox_ttl_seconds: int = Field(default=7 * 86_400, ge=0)
    skye_sandbox_scope_bytes: int = Field(default=1_073_741_824, ge=1)
    skye_sandbox_total_bytes: int = Field(default=21_474_836_480, ge=1)
    skye_sandbox_max_concurrent: int = Field(default=4, ge=1, le=32)
    skye_sandbox_network: str = "skye-sandbox-egress"
    skye_sandbox_runner_url: str | None = None
    skye_sandbox_runner_token: str | None = None
    composio_api_key: str | None = None
    # Connector tool calls are billed at a flat ruble rate (Composio charges per
    # call and reports no cost); the bridge timeout bounds one MCP call.
    skye_connector_call_rub: float = Field(default=0.50, ge=0)
    skye_connector_timeout_seconds: float = Field(default=30.0, ge=5, le=300)
    skye_owner_ids: OwnerIds = Field(min_length=1)
    skye_database_path: Path = Path("data/skye.db")
    # Opt-in only after the offline backup/migration command succeeds.
    skye_canonical_threads: bool = False
    skye_web_enabled: bool = False
    skye_web_host: Literal["127.0.0.1", "0.0.0.0"] = "127.0.0.1"
    skye_web_port: int = Field(default=8090, ge=1024, le=65535)
    skye_oidc_client_id: str | None = None
    skye_oidc_client_secret: str | None = None
    skye_oidc_callback_path: Literal["/api/v1/auth/callback", "/auth/callback"] = (
        "/api/v1/auth/callback"
    )
    skye_web_internal_token: str | None = Field(default=None, min_length=32)
    # Shared pictures and files are kept per scope so any later message and any
    # tool can reuse them. One directory per user or chat, bounded by an idle
    # TTL and a byte cap.
    skye_files_dir: Path = Path("data/files")
    skye_files_ttl_seconds: int = Field(default=30 * 86_400, ge=0)
    skye_files_scope_bytes: int = Field(default=512 * 1_048_576, ge=1)
    skye_files_total_bytes: int = Field(default=5 * 1_073_741_824, ge=1)
    # Keep only the newest files per scope; groups retain fewer because the
    # library is shared by everyone in the chat.
    skye_files_scope_count: int = Field(default=50, ge=1)
    skye_files_group_count: int = Field(default=20, ge=1)
    skye_base_prompt_path: Path = Path("BASE_PROMPT.md")
    skye_default_model: ModelId = HOSTED_MODEL
    skye_text_models: list[PickerModel] = Field(
        default_factory=lambda: list(TEXT_MODELS), min_length=1
    )
    skye_image_models: list[PickerModel] = Field(
        default_factory=lambda: list(IMAGE_MODELS), min_length=1
    )
    skye_moderation_enabled: bool = True
    skye_moderation_model: str = "cloudflare/clef"
    skye_moderation_extraction_model: str = "cloudflare/clairic"
    skye_moderation_threshold: float = Field(default=0.5, gt=0, lt=1)
    skye_default_reasoning: Reasoning = "medium"
    skye_max_turns: int = Field(default=20, ge=2, le=100)
    skye_run_timeout_seconds: int = Field(default=300, ge=10, le=1800)
    skye_compaction_threshold_tokens: int = Field(default=80_000, ge=1)
    skye_max_context_tokens: int = Field(default=120_000, ge=1)
    skye_max_output_tokens: int = Field(default=4_000, ge=1)
    skye_tpm_budget: int = Field(default=1_800_000, ge=1)
    skye_max_concurrent_runs: int = Field(default=8, ge=1, le=64)
    skye_max_attachment_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    # Advertise the tools' JSON schemas as strict, which OpenAI enforces.
    # Some OpenAI-compatible providers (Beget answers 400 for
    # ``tools[0].function.strict``) reject the parameter; turn it off there.
    skye_tool_strict: bool = True
    skye_transcription_model: str = "mistralai/voxtral-small-transcribe-3-0"
    skye_speech_model: str = "mistralai/voxtral-mini-tts-3-0"
    skye_speech_voice: str = "gb_jane_neutral"
    skye_image_model: str = "google/gemini-nano-banana-2.1"
    # Send raw audio and non-PDF documents as native model inputs. Off by
    # default: transcription and local text extraction work with text+image
    # models (for example DeepSeek V4) whose providers reject audio/files.
    skye_native_media: bool = False
    skye_image_api_key: str | None = None
    skye_image_base_url: str | None = None
    skye_audio_api_key: str | None = None
    skye_audio_base_url: str | None = None
    # Pictures and speech are picked separately. ``auto`` uses fal whenever a
    # FAL key is present, else the compatible endpoint. Set ``compatible`` to
    # keep a capability on the chat provider (for example images on Selectel)
    # while the other runs on fal.
    skye_fal_key: str | None = None
    skye_image_provider: Literal["auto", "compatible", "fal"] = "compatible"
    skye_audio_provider: Literal["auto", "compatible", "fal", "local"] = "compatible"
    skye_fal_image_model: str = "openai/gpt-image-2.5/flare/text-to-image"
    skye_fal_image_edit_model: str = "openai/gpt-image-2.5/flare/edit"
    skye_fal_speech_model: str = "google/gemini-3.8-flash-lite-tts"
    skye_fal_transcription_model: str = "fal-ai/elevenlabs/speech-to-text/scribe-v2"
    # Local speech (SKYE_AUDIO_PROVIDER=local): Whisper large-v3-turbo on
    # CTranslate2 for voice notes and Supertonic 3 on ONNX Runtime for replies.
    # Both are CPU models; their files are downloaded once into SKYE_MODELS_DIR.
    skye_local_transcription_model: str = "large-v3-turbo"
    skye_local_speech_voice: str = "F1"
    skye_local_speech_lang: str = "na"
    skye_local_speech_steps: int = Field(default=8, ge=5, le=12)
    skye_local_speech_speed: float = Field(default=1.0, ge=0.7, le=2.0)
    skye_local_cpu_threads: int = Field(default=2, ge=1, le=32)
    skye_models_dir: Path = Path("data/models")
    skye_media_group_settle_seconds: float = Field(default=0.75, ge=0.1, le=5.0)
    skye_group_context_messages: int = Field(default=20, ge=1, le=100)
    skye_group_context_message_chars: int = Field(default=1_500, ge=100, le=4_096)
    skye_group_context_total_chars: int = Field(default=16_000, ge=500, le=50_000)
    skye_sandbox_allowed_domains: SandboxDomains = Field(default=SANDBOX_DOMAINS, min_length=1)
    skye_proxy_url: str | None = None
    skye_tracing: bool = False
    # Public origin used to build webhook automation URLs.
    skye_web_origin: str | None = None
    # Retail Sparks charged per 1 ₽ of provider-reported cost. The fallback
    # catalog in ``pricing.py`` is used when a provider reports no cost.
    skye_sparks_per_rub: float = Field(default=1.0, gt=0)
    skye_usd_to_rub: float = Field(default=100.0, gt=0)

    def require_openrouter(self) -> None:
        """Production uses OpenRouter only; never silently fall back to another backend."""
        for endpoint in (self.provider_base_url, self.image_base_url, self.audio_base_url):
            parsed = urlsplit(endpoint or "")
            if (
                parsed.scheme != "https"
                or parsed.hostname != "openrouter.ai"
                or parsed.path.rstrip("/") != "/api/v1"
            ):
                raise ValueError("All model endpoints must be https://openrouter.ai/api/v1")
        if self.images_on_fal or self.audio_on_fal or self.audio_on_local:
            raise ValueError("Set SKYE_IMAGE_PROVIDER and SKYE_AUDIO_PROVIDER to compatible")
        if self.skye_default_model not in {model.id for model in self.skye_text_models}:
            raise ValueError("SKYE_DEFAULT_MODEL must appear in SKYE_TEXT_MODELS")
        if self.skye_image_model not in {model.id for model in self.skye_image_models}:
            raise ValueError("SKYE_IMAGE_MODEL must appear in SKYE_IMAGE_MODELS")

    @field_validator("skye_group_context_total_chars")
    @classmethod
    def _group_total_covers_one_message(cls, value: int, info: ValidationInfo) -> int:
        message_chars = info.data.get("skye_group_context_message_chars", 1_500)
        if value <= message_chars:
            raise ValueError("must be greater than skye_group_context_message_chars")
        return value

    @field_validator("skye_max_context_tokens")
    @classmethod
    def _context_above_compaction(cls, value: int, info: ValidationInfo) -> int:
        threshold = info.data.get("skye_compaction_threshold_tokens", 80_000)
        if value <= threshold:
            raise ValueError("must be greater than skye_compaction_threshold_tokens")
        return value

    @field_validator("skye_tpm_budget")
    @classmethod
    def _tpm_covers_one_request(cls, value: int, info: ValidationInfo) -> int:
        context = info.data.get("skye_max_context_tokens", 120_000)
        output = info.data.get("skye_max_output_tokens", 4_000)
        if value < context + output:
            raise ValueError("must cover one maximum-size request")
        return value

    @field_validator("skye_provider_base_url", "skye_image_base_url", "skye_audio_base_url")
    @classmethod
    def _base_url_has_no_route(cls, value: str | None) -> str | None:
        """Accept a full endpoint and keep only the API root.

        Operators often paste ``.../v1/chat/completions``; the OpenAI client
        appends its own routes, so the trailing route must be dropped.
        """
        if value is None:
            return None
        trimmed = value.rstrip("/")
        for suffix in ("/chat/completions", "/responses"):
            if trimmed.endswith(suffix):
                trimmed = trimmed[: -len(suffix)].rstrip("/")
                break
        return trimmed or None

    @field_validator("composio_api_key", mode="before")
    @classmethod
    def _empty_key(cls, value: object) -> object:
        return _clean_secret(value)

    @field_validator(
        "openai_api_key",
        "openrouter_api_key",
        "skye_provider_api_key",
        "skye_exa_api_key",
        "skye_fal_key",
        "skye_image_api_key",
        "skye_image_base_url",
        "skye_audio_api_key",
        "skye_audio_base_url",
        "skye_proxy_url",
        "skye_sandbox_runner_url",
        "skye_sandbox_runner_token",
        "skye_provider_base_url",
        mode="before",
    )
    @classmethod
    def _empty_provider_key(cls, value: object) -> object:
        return _clean_secret(value)

    @model_validator(mode="after")
    def _provider_key_is_required(self) -> Settings:
        has_key = bool(self.skye_provider_api_key or self.openai_api_key or self.openrouter_api_key)
        if not has_key:
            msg = "SKYE_PROVIDER_API_KEY, OPENAI_API_KEY or OPENROUTER_API_KEY is required"
            raise ValueError(msg)
        if not self.skye_default_model.strip():
            raise ValueError("SKYE_DEFAULT_MODEL must not be empty")
        for entries in (self.skye_text_models, self.skye_image_models):
            if len({entry.id for entry in entries}) != len(entries):
                raise ValueError("Picker model IDs must be unique")
        if self.skye_image_provider == "fal" and not self.skye_fal_key:
            raise ValueError("SKYE_FAL_KEY is required when SKYE_IMAGE_PROVIDER is fal")
        if self.skye_audio_provider == "fal" and not self.skye_fal_key:
            raise ValueError("SKYE_FAL_KEY is required when SKYE_AUDIO_PROVIDER is fal")
        return self

    @property
    def provider_api_key(self) -> str:
        key = self.skye_provider_api_key or self.openrouter_api_key or self.openai_api_key
        if key is None:  # guarded by validation; keeps this property precisely typed
            raise RuntimeError("No model provider API key is configured")
        return key

    @property
    def provider_base_url(self) -> str | None:
        if self.skye_provider_base_url:
            return self.skye_provider_base_url
        if self.openrouter_api_key and not self.skye_provider_api_key:
            return "https://openrouter.ai/api/v1"
        return "https://openrouter.ai/api/v1"

    @property
    def image_api_key(self) -> str:
        return self.skye_image_api_key or self.provider_api_key

    @property
    def image_base_url(self) -> str | None:
        return self.skye_image_base_url or self.provider_base_url

    @property
    def image_endpoint_overridden(self) -> bool:
        return bool(self.skye_image_api_key or self.skye_image_base_url)

    @property
    def audio_api_key(self) -> str:
        return self.skye_audio_api_key or self.provider_api_key

    @property
    def audio_base_url(self) -> str | None:
        return self.skye_audio_base_url or self.provider_base_url

    @property
    def audio_endpoint_overridden(self) -> bool:
        return bool(self.skye_audio_api_key or self.skye_audio_base_url)

    @property
    def images_on_fal(self) -> bool:
        return self._picks_fal(self.skye_image_provider)

    @property
    def audio_on_fal(self) -> bool:
        if self.skye_audio_provider == "local":
            return False
        return self._picks_fal(self.skye_audio_provider)

    @property
    def audio_on_local(self) -> bool:
        return self.skye_audio_provider == "local"

    def _picks_fal(self, provider: str) -> bool:
        if provider == "fal":
            return True
        if provider == "compatible":
            return False
        return bool(self.skye_fal_key)

    @property
    def fal_key(self) -> str:
        key = self.skye_fal_key
        if key is None:  # guarded by validation; keeps this property precisely typed
            raise RuntimeError("No fal.ai API key is configured")
        return key

    @field_validator("skye_web_origin", mode="before")
    @classmethod
    def _empty_web_origin(cls, value: object) -> object:
        return _clean_secret(value)


def _clean_secret(value: object) -> object:
    if not isinstance(value, str):
        return value
    text = value.strip().strip("\ufeff")
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1].strip()
    lowered = text.lower()
    if lowered.startswith("bearer "):
        text = text[7:].strip()
    if lowered.startswith("x-api-key:"):
        text = text.split(":", 1)[1].strip()
    return text or None
