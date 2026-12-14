#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! orbctl status >/dev/null 2>&1; then
  orbctl start >/dev/null 2>&1 || open -a OrbStack >/dev/null 2>&1 || true
fi
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
if ! docker info >/dev/null 2>&1; then
  echo "Docker is not ready" >&2
  exit 1
fi
docker network inspect skye-sandbox-egress >/dev/null 2>&1 \
  || docker network create skye-sandbox-egress >/dev/null
docker compose --profile logs up -d --wait --wait-timeout 240
