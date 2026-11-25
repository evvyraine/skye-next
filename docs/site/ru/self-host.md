---
title: "Свой сервер"
description: "Запуск Telegram-бота или бота вместе с веб-чатом."
---

# Свой сервер

Skye хранит базу и файлы на вашей машине. Запросы к моделям идут через OpenRouter; включённые поиск и подключения используют внешние сервисы.

## Что нужно

- Постоянно работающая машина с Docker или Python 3.14 и [uv](https://docs.astral.sh/uv/).
- Токен Telegram-бота от [@BotFather](https://t.me/BotFather).
- Ключ OpenRouter с доступом к настроенным моделям.
- Ваш Telegram user id для `SKYE_OWNER_IDS`.

При запуске приложение проверяет, что текстовые, графические и аудиоэндпоинты используют `https://openrouter.ai/api/v1`. Другие провайдеры, fal.ai и локальное аудио при таком запуске не принимаются.

## Настройка

Клонируйте [skye-next](https://github.com/overwaven/skye-next) и скопируйте `.env.example` в `.env`.

```dotenv
TELEGRAM_BOT_TOKEN=your-bot-token
OPENROUTER_API_KEY=your-openrouter-key
SKYE_OWNER_IDS=your-telegram-user-id
SKYE_PROVIDER_BASE_URL=https://openrouter.ai/api/v1
SKYE_IMAGE_PROVIDER=compatible
SKYE_AUDIO_PROVIDER=compatible
```

Держите `.env` в секрете. `SKYE_OWNER_IDS` принимает несколько id через запятую. Владелец пользуется ботом без списаний.

## Запуск только Telegram-бота

В настройках Python веб-API, канонические чаты и Docker-песочница по умолчанию выключены:

```bash
uv sync --locked
uv run skye
```

Другой вариант — отдельный Docker-контейнер с постоянным томом данных:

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

Чтобы бот видел контекст группы, отключите Group Privacy в BotFather или назначьте бота администратором. Иначе Telegram может не передавать соседние сообщения.

## Модели и безопасность

| Переменная | По умолчанию |
| --- | --- |
| `SKYE_DEFAULT_MODEL` | `deepseek/deepseek-v4.1-flash-1017` |
| `SKYE_IMAGE_MODEL` | `google/gemini-nano-banana-2.1` |
| `SKYE_TRANSCRIPTION_MODEL` | `mistralai/voxtral-small-transcribe-3-0` |
| `SKYE_SPEECH_MODEL` | `mistralai/voxtral-mini-tts-3-0` |
| `SKYE_SPEECH_VOICE` | `gb_jane_neutral` |
| `SKYE_MODERATION_ENABLED` | `true` |
| `SKYE_MODERATION_MODEL` | `cloudflare/clef` |
| `SKYE_MODERATION_EXTRACTION_MODEL` | `cloudflare/clairic` |

`/models` сохраняет личный выбор текстовой модели и модели изображений, в том числе в группах. Оператор задаёт каталог через `SKYE_TEXT_MODELS` и `SKYE_IMAGE_MODELS`: JSON-массивы объектов с `id`, `name` и `tier` (`Lightweight`, `Medium` или `Premium`). Модели по умолчанию должны присутствовать в своих каталогах.

`SKYE_NATIVE_MEDIA=false` использует расшифровку аудио и локальное извлечение текста из документов вместо отправки сырого аудио и файлов не-PDF как нативных входов модели.

## Веб-чат и Docker Compose

Compose-файлы репозитория разворачивают бота, Next.js и Caddy. Они включают канонические чаты и веб-API, используют внешние именованные тома, содержат продакшен-домены и проверки здоровья. Адаптируйте их для своей машины: одного `docker compose up` для нового инстанса недостаточно.

Перед включением канонических чатов остановите бота, планировщик и веб-сервис, сохраните базу и медиа и выполните офлайн-миграцию:

```bash
uv run python scripts/migrate_threads.py \
  --database /path/to/skye.db \
  --media /path/to/files \
  --backup /path/to/new-private-backup-directory \
  --confirm-stopped
```

База и папка медиа уже должны существовать. Новый инстанс сначала инициализируйте запуском только бота. Папка резервной копии должна быть новой и находиться вне папки медиа. Перед миграцией пользовательских данных проверьте процедуру на копиях.

| Настройка | Назначение |
| --- | --- |
| `SKYE_CANONICAL_THREADS=true` | Работа с мигрированным хранилищем чатов. |
| `SKYE_WEB_ENABLED=true` | Запуск API аккаунта. |
| `SKYE_WEB_ORIGIN` | Публичный HTTPS-адрес. |
| `SKYE_WEB_HOST`, `SKYE_WEB_PORT` | Адрес API; в Python по умолчанию `127.0.0.1:8090`. |
| `SKYE_OIDC_CLIENT_ID`, `SKYE_OIDC_CLIENT_SECRET` | Данные Telegram OIDC при прямом запуске Python. |
| `TELEGRAM_LOGIN_CLIENT_ID`, `TELEGRAM_LOGIN_CLIENT_SECRET` | Переменные Compose, передаваемые в настройки Python OIDC. |
| `SKYE_OIDC_CALLBACK_PATH` | По умолчанию `/api/v1/auth/callback`; зарегистрируйте точный публичный callback в Telegram. |
| `SKYE_WEB_INTERNAL_TOKEN` | Общий серверный секрет от 32 символов. Не передавайте его браузеру. |
| `SKYE_WEB_API_ORIGIN` | Приватный адрес Python API для сервера Next.js; в Compose — `http://skye:8090`. |

Через Caddy направляйте `/api/v1/*` в Python, остальные пути веб-чата — в Next.js. Не публикуйте порты бэкендов, удаляйте присланные клиентом заголовки внутреннего токена и не логируйте параметры callback-запросов. Перед входом в веб-чат сначала напишите боту.

Поставляемая Docker-конфигурация описана в [руководстве репозитория](https://github.com/overwaven/skye-next/blob/master/docs/production-docker.md).

## Поиск, подключения и расписания

- `SKYE_EXA_API_KEY` включает поиск и чтение страниц через Exa.
- `COMPOSIO_API_KEY` включает подключения внешних приложений.
- `SKYE_CONNECTOR_CALL_RUB` задаёт цену вызова подключения; по умолчанию `0.50` рубля.
- `SKYE_CONNECTOR_ENCRYPTION_KEY` включает шифрование заголовков своих MCP-серверов. Сохраняйте ключ вместе с базой.
- Задачи по расписанию выполняются внутри процесса бота. HTTP-обработчика вебхуков в приложении нет.
- `SKYE_SPARKS_PER_RUB` и `SKYE_USD_TO_RUB` управляют переводом стоимости провайдера в Sparks. Курс доллара задаётся оператором, а не обновляется автоматически.

## Файлы и рабочее пространство

Общие вложения хранятся независимо от необязательной песочницы.

| Переменная | По умолчанию |
| --- | --- |
| `SKYE_FILES_DIR` | `data/files` |
| `SKYE_FILES_SCOPE_COUNT` | 50 файлов в личном чате |
| `SKYE_FILES_GROUP_COUNT` | 20 файлов на группу |
| `SKYE_FILES_TTL_SECONDS` | 2 592 000 секунд, или 30 дней простоя |
| `SKYE_FILES_SCOPE_BYTES` | 512 МиБ |
| `SKYE_FILES_TOTAL_BYTES` | 5 ГиБ |
| `SKYE_MAX_ATTACHMENT_BYTES` | 25 МиБ |

`SKYE_SANDBOX_ENABLED=true` включает shell, Python и файловые инструменты. Для этого нужны Docker и общий том рабочего пространства. Compose-конфигурация монтирует Docker-сокет, давая процессу бота контроль над хостом, эквивалентный root. Отдельный контейнер из примера выше сокет не монтирует.

| Переменная | По умолчанию |
| --- | --- |
| `SKYE_SANDBOX_IMAGE` | `python:3.14-slim` |
| `SKYE_SANDBOX_TIMEOUT_SECONDS` | 120 |
| `SKYE_SANDBOX_ALLOW_NETWORK` | `false` |
| `SKYE_SANDBOX_TTL_SECONDS` | 604 800 секунд, или 7 дней простоя |
| `SKYE_SANDBOX_SCOPE_BYTES` | 1 ГиБ |
| `SKYE_SANDBOX_TOTAL_BYTES` | 20 ГиБ |
| `SKYE_SANDBOX_MAX_CONCURRENT` | 4 |

Настройка списка доменов не обеспечивает фильтрацию исходящего трафика. Оставляйте сеть выключенной, если она не нужна.

## Резервные копии и обновление

Сохраняйте SQLite, общие медиафайлы, рабочие пространства и ключ шифрования подключений вместе. Остановите запись или используйте SQLite backup API; не копируйте только файл базы при активной записи WAL. `/reset` не стирает файлы и платёжные записи.

Для адаптированного Compose-развёртывания пересоберите и примените контейнеры: `docker compose up -d --build --wait`. Не используйте `down -v` и не очищайте тома данных. JSON-логи идут в stdout; необязательный Dozzle требует аутентификации.
