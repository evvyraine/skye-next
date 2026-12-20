FROM python:3.14-slim AS gateway
WORKDIR /app
COPY video-worker/gateway.py .
USER 10001:10001
CMD ["python", "-B", "gateway.py"]

FROM python:3.14-slim AS worker
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir 'yt-dlp[default,curl-cffi]==2026.12.12' httpx==0.29.0
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY src/skye/video.py video-worker/job.py video-worker/server.py ./
USER 10001:10001
CMD ["python", "server.py"]
