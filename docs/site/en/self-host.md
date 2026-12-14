---
title: "Run it yourself"
description: "Run the Telegram bot or deploy the bot and web chat."
---

# Run it yourself

Skye stores its database and files on your machine. Model requests go to OpenRouter; enabled search and connectors use external services.

## What you need

- A machine that stays on, with Docker, or Python 3.14 and [uv](https://docs.astral.sh/uv/).
- A Telegram bot token from [@BotFather](https://t.me/BotFather).
- An OpenRouter API key with access to the configured models.
- Your Telegram user id for `SKYE_OWNER_IDS`.

The application checks that text, image, and audio endpoints use `https://openrouter.ai/api/v1`. Its startup does not accept other providers, fal.ai, or local audio.

## Configure

Clone [skye-next](https://github.com/evvyraine/skye-next), then copy `.env.example` to `.env`.

```dotenv
TELEGRAM_BOT_TOKEN=your-bot-token
OPENROUTER_API_KEY=your-openrouter-key
SKYE_OWNER_IDS=your-telegram-user-id
SKYE_PROVIDER_BASE_URL=https://openrouter.ai/api/v1
SKYE_IMAGE_PROVIDER=compatible
SKYE_AUDIO_PROVIDER=compatible
```

Keep `.env` private. `SKYE_OWNER_IDS` accepts comma-separated ids. The owner has complimentary access.

## Start only the Telegram bot

The Python defaults leave the web API, canonical threads, and Docker workspace disabled:

```bash
uv sync --locked
uv run skye
```

Alternatively, run a standalone Docker container with a persistent data volume:

```bash
docker build -t skye-local .
docker run -d --name skye-local --restart unless-stopped \
  --env-file .env \
  -e SKYE_DATABASE_PATH=/data/skye.db \
  -e SKYE_FILES_DIR=/data/files \
  -e SKYE_CANONICAL_THREADS=false \
  -e SKYE_WEB_ENABLED=false \
  -e SKYE_SANDBOX_ENABLED=false \
  -v skye-local-data:/data \
  skye-local
docker logs -f skye-local
```

For group context, disable Group Privacy in BotFather or make the bot a group administrator. Otherwise Telegram may not deliver the surrounding messages.

## Models and safety

| Variable | Default |
| --- | --- |
| `SKYE_DEFAULT_MODEL` | `deepseek/deepseek-v4.1-flash-1214` |
| `SKYE_IMAGE_MODEL` | `google/gemini-nano-banana-2.1` |
| `SKYE_TRANSCRIPTION_MODEL` | `mistralai/voxtral-small-transcribe-3-0` |
| `SKYE_SPEECH_MODEL` | `mistralai/voxtral-mini-tts-3-0` |
| `SKYE_SPEECH_VOICE` | `gb_jane_neutral` |
| `SKYE_MODERATION_ENABLED` | `true` |
| `SKYE_MODERATION_MODEL` | `cloudflare/clef` |
| `SKYE_MODERATION_EXTRACTION_MODEL` | `cloudflare/clairic` |

`/models` saves each user's text and image selections, including in groups. Operators control the picker with `SKYE_TEXT_MODELS` and `SKYE_IMAGE_MODELS`, JSON arrays of objects with `id`, `name`, and `tier` (`Lightweight`, `Medium`, or `Premium`). The default models must appear in their catalogs.

`SKYE_NATIVE_MEDIA=false` uses transcription and local document extraction instead of sending raw audio and non-PDF files as native inputs.

## Web chat and Docker Compose

The repository's Compose files deploy the bot, Next.js, and Caddy. They enable canonical threads and the web API, use external named volumes, and contain production domains and health checks. Adapt them before using them on another machine; `docker compose up` alone is not a fresh-instance setup.

Before enabling canonical threads, stop the bot, scheduler, and web service, back up the database and media, and run the offline migration:

```bash
uv run python scripts/migrate_threads.py \
  --database /path/to/skye.db \
  --media /path/to/files \
  --backup /path/to/new-private-backup-directory \
  --confirm-stopped
```

The database and media directory must already exist. For a new instance, initialize them with a bot-only run first. The backup directory must be new and outside the media directory. Rehearse on copies before migrating existing user data.

| Setting | Purpose |
| --- | --- |
| `SKYE_CANONICAL_THREADS=true` | Use the migrated thread store. |
| `SKYE_WEB_ENABLED=true` | Start the account API. |
| `SKYE_WEB_ORIGIN` | Public HTTPS origin. |
| `SKYE_WEB_HOST`, `SKYE_WEB_PORT` | Listener; Python defaults are `127.0.0.1:8090`. |
| `SKYE_OIDC_CLIENT_ID`, `SKYE_OIDC_CLIENT_SECRET` | Telegram OIDC credentials for a direct Python launch. |
| `TELEGRAM_LOGIN_CLIENT_ID`, `TELEGRAM_LOGIN_CLIENT_SECRET` | Compose inputs mapped to the Python OIDC settings. |
| `SKYE_OIDC_CALLBACK_PATH` | Defaults to `/api/v1/auth/callback`; register the exact public callback with Telegram. |
| `SKYE_WEB_INTERNAL_TOKEN` | Shared server-to-server secret, at least 32 characters. Never expose it to the browser. |
| `SKYE_WEB_API_ORIGIN` | Next.js server's private Python API URL, `http://skye:8090` in Compose. |

Route `/api/v1/*` to Python and other chat paths to Next.js through Caddy. Keep backend ports private, strip client-supplied internal-token headers, and do not log callback query strings. First message the bot before signing into web chat.

See the repository's [deployment guide](https://github.com/evvyraine/skye-next/blob/master/docs/production-docker.md) for the supplied Docker deployment.

## Search, connectors, and scheduled tasks

- `SKYE_EXA_API_KEY` enables Exa web search and page fetching.
- `COMPOSIO_API_KEY` enables hosted app connectors.
- `SKYE_CONNECTOR_CALL_RUB` sets the flat connector call price; default `0.50`.
- `SKYE_CONNECTOR_ENCRYPTION_KEY` enables encryption of custom MCP authorization headers. Back up the key with the database.
- Scheduled tasks run inside the bot process. The application has no HTTP receiver for webhook tasks.
- `SKYE_SPARKS_PER_RUB` and `SKYE_USD_TO_RUB` control conversion of provider costs to Sparks. The USD rate is set by the operator, not refreshed automatically.

## Files and code workspace

Shared attachments are stored independently of the optional sandbox.

| Variable | Default |
| --- | --- |
| `SKYE_FILES_DIR` | `data/files` |
| `SKYE_FILES_SCOPE_COUNT` | 50 files in private |
| `SKYE_FILES_GROUP_COUNT` | 20 files per group |
| `SKYE_FILES_TTL_SECONDS` | 2,592,000 seconds, or 30 idle days |
| `SKYE_FILES_SCOPE_BYTES` | 512 MiB |
| `SKYE_FILES_TOTAL_BYTES` | 5 GiB |
| `SKYE_MAX_ATTACHMENT_BYTES` | 25 MiB |

`SKYE_SANDBOX_ENABLED=true` enables shell, Python, and file tools. It needs Docker access and a shared workspace volume. The supplied Compose configuration mounts the Docker socket, which gives the bot process root-equivalent control over the host. The standalone example above does not mount it.

| Variable | Default |
| --- | --- |
| `SKYE_SANDBOX_IMAGE` | `python:3.14-slim` |
| `SKYE_SANDBOX_TIMEOUT_SECONDS` | 120 |
| `SKYE_SANDBOX_ALLOW_NETWORK` | `false` |
| `SKYE_SANDBOX_TTL_SECONDS` | 604,800 seconds, or 7 idle days |
| `SKYE_SANDBOX_SCOPE_BYTES` | 1 GiB |
| `SKYE_SANDBOX_TOTAL_BYTES` | 20 GiB |
| `SKYE_SANDBOX_MAX_CONCURRENT` | 4 |

The domain list setting does not enforce network egress filtering. Keep network access off unless needed.

## Backups and updates

Back up SQLite, shared media, sandbox workspaces, and any connector encryption key together. Stop writes or use SQLite's backup API; do not copy only the database file while WAL writes are active. `/reset` does not erase files or billing records.

For an adapted Compose deployment, rebuild and apply with `docker compose up -d --build --wait`. Do not use `down -v` or prune data volumes. JSON logs go to stdout; Dozzle is optional and needs authentication.
