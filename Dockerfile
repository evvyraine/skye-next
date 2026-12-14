FROM ghcr.io/astral-sh/uv:0.11.32 AS uv

FROM docker:28-cli AS docker-cli

FROM python:3.14-slim AS sandbox-runner
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY src/skye/sandbox_runner.py /app/sandbox_runner.py
RUN groupadd --system --gid 10001 skye \
    && useradd --system --uid 10001 --gid skye --home-dir /nonexistent skye \
    && mkdir /sandbox-work \
    && chown skye:skye /sandbox-work
USER skye
EXPOSE 8091
CMD ["python", "/app/sandbox_runner.py"]

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/data/huggingface \
    PATH="/app/.venv/bin:$PATH"

COPY --from=uv /uv /uvx /bin/

RUN groupadd --system --gid 10001 skye \
    && useradd --system --uid 10001 --gid skye --home-dir /nonexistent skye

WORKDIR /app

# Install third-party dependencies separately so source changes reuse this layer.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY scripts ./scripts
COPY BASE_PROMPT.md ./BASE_PROMPT.md
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable \
    && mkdir /data /sandbox-work \
    && chown -R skye:skye /data /sandbox-work

USER skye

CMD ["skye"]
