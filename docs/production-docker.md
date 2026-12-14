# Skye Docker deployment

Compose combines `compose.yaml` and `compose.override.yaml`. These files target an existing installation with external volumes, an operator-managed `.env` and configured domains. For a new instance, start with the [self-host guide](site/en/self-host.md).

- `skye` runs Telegram polling, scheduled jobs and the API. Run one writer per database.
- `sandbox-runner` runs sandbox jobs separately from the bot. It needs access to Docker and the shared workspace volume.
- `web` serves the Next.js chat.
- `caddy` serves `site/` directly and routes web chat and API requests. Keep its certificate volumes across updates.
- The `logs` profile runs Dozzle on loopback. Configure `dozzle/users.yml` before enabling it.

Set `SKYE_SANDBOX_RUNNER_URL=http://sandbox-runner:8091` and a random `SKYE_SANDBOX_RUNNER_TOKEN` of at least 32 characters in `.env`. The runner requires the token to start.

## Update an existing installation

Run from the deployment checkout. Confirm the configured volumes and back up the database, files, sandbox workspaces and configuration before replacing containers. The supplied `scripts/backup.sh` expects the production volume names and an existing `skye-next:prod` image.

```sh
docker compose --profile logs config --quiet
docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile
scripts/backup.sh
docker compose build
docker compose --profile logs up -d --wait --wait-timeout 240
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
docker compose --profile logs ps
```

Check the landing page and chat at the configured domains. The unauthenticated `/api/v1/session` endpoint should return HTTP 401. A full login requires the Telegram account owner.

GitHub Actions publishes the documentation to Pages. Apply service updates from the deployment checkout. Never prune production volumes or run `down -v`.
