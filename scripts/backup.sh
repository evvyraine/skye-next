#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_ROOT="${SKYE_BACKUP_DIR:-$HOME/Backups/skye-next}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$BACKUP_ROOT/$STAMP"
KEEP="${SKYE_BACKUP_KEEP:-14}"

mkdir -p "$BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT"
mkdir -m 700 "$DEST"

cleanup() {
  if [ ! -f "$DEST/manifest.json" ]; then
    rm -rf "$DEST"
  fi
}
trap cleanup EXIT

docker run --rm --user 0:0 \
  -v "skye-next_skye-data:/data:ro" \
  -v "skye-sandbox-work:/sandbox:ro" \
  -v "$DEST:/backup" \
  --entrypoint python skye-next:prod \
  /app/scripts/backup.py --data /data --sandbox /sandbox --dest /backup

cp -p "$ROOT/.env" "$DEST/.env"
chmod 600 "$DEST/.env"
if [ -f "$ROOT/dozzle/users.yml" ]; then
  cp -p "$ROOT/dozzle/users.yml" "$DEST/dozzle-users.yml"
  chmod 600 "$DEST/dozzle-users.yml"
fi

retention_dirs="$(ls -1dt "$BACKUP_ROOT"/[0-9]*T[0-9]*Z/ 2>/dev/null || true)"
if [ -n "$retention_dirs" ]; then
  printf '%s\n' "$retention_dirs" | tail -n +"$((KEEP + 1))" | while IFS= read -r old; do
    [ -n "$old" ] && rm -rf "$old"
  done
fi
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup ok: $DEST"
