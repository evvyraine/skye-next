"""Constrained Docker sandbox runner: the only process that holds the Docker socket.

The bot sends a scope key, command, stdin and timeout over the private Compose
network. Every container argument except the shell command is fixed here.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hmac
import json
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_COMMAND_CHARS = 4_000
MAX_STDIN_BYTES = 256 * 1024
MAX_BODY_BYTES = 512 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
SCOPE_RE = re.compile(r"^[uc]-?\d{1,20}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,127}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{1,255}$")

TOKEN = os.environ.get("SKYE_SANDBOX_RUNNER_TOKEN", "")
IMAGE = os.environ.get("SKYE_SANDBOX_IMAGE", "python:3.14-slim")
NETWORK = os.environ.get("SKYE_SANDBOX_NETWORK", "skye-sandbox-egress")
ALLOW_NETWORK = os.environ.get("SKYE_SANDBOX_ALLOW_NETWORK", "false").lower() == "true"
VOLUME = os.environ.get("SKYE_SANDBOX_VOLUME", "skye-sandbox-work")
WORK_DIR = Path(os.environ.get("SKYE_SANDBOX_WORK_DIR", "/sandbox-work"))
TIMEOUT_SECONDS = float(os.environ.get("SKYE_SANDBOX_TIMEOUT_SECONDS", "120"))
MAX_CONCURRENT = int(os.environ.get("SKYE_SANDBOX_MAX_CONCURRENT", "4"))
PORT = int(os.environ.get("SKYE_SANDBOX_RUNNER_PORT", "8091"))
SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT)
MOUNT_LOCK = threading.Lock()
MOUNTPOINT: str | None = None


def log(event: str, **fields: Any) -> None:
    print(json.dumps({"event": event, **fields}), flush=True)


def docker(*args: str, timeout: float = 10.0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def mountpoint() -> str:
    global MOUNTPOINT
    with MOUNT_LOCK:
        if MOUNTPOINT is not None:
            return MOUNTPOINT
        result = docker("volume", "inspect", VOLUME, "--format", "{{.Mountpoint}}")
        value = result.stdout.decode("utf-8", "replace").strip()
        if result.returncode != 0 or not value.startswith("/"):
            raise RuntimeError("Sandbox volume is unavailable")
        MOUNTPOINT = value
        return value


def _truncate(data: bytes) -> str:
    text = data[:MAX_OUTPUT_BYTES].decode("utf-8", "replace").strip()
    if len(data) > MAX_OUTPUT_BYTES:
        text += "\n[output truncated]"
    return text


def execute(scope: str, command: str, stdin: bytes | None, timeout: float) -> dict[str, Any]:
    if not SCOPE_RE.fullmatch(scope):
        raise ValueError("Invalid scope")
    if not command.strip() or len(command) > MAX_COMMAND_CHARS:
        raise ValueError("Invalid command")
    if stdin is not None and len(stdin) > MAX_STDIN_BYTES:
        raise ValueError("Input is too large")
    if not math.isfinite(timeout) or timeout < 1 or timeout > 600:
        raise ValueError("Invalid timeout")
    seconds = min(timeout, TIMEOUT_SECONDS)
    scopes_dir = WORK_DIR / "scopes"
    scope_dir = scopes_dir / scope
    if not scope_dir.is_dir() or scope_dir.is_symlink():
        raise ValueError("Workspace is unavailable")
    if scope_dir.resolve().parent != scopes_dir.resolve():
        raise ValueError("Workspace is unavailable")
    host = mountpoint()
    source = Path(host) / "scopes" / scope
    name = f"skye-sbx-{uuid.uuid4().hex[:16]}"
    argv = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--pull",
        "never",
        "--network",
        NETWORK if ALLOW_NETWORK else "none",
        "--memory",
        "512m",
        "--cpus",
        "1.0",
        "--pids-limit",
        "128",
        "--ulimit",
        "nofile=1024:1024",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=64m,mode=1777",
        "--user",
        "10001:10001",
        "-e",
        "HOME=/work",
        "-e",
        "PIP_USER=1",
        "-e",
        "PIP_CACHE_DIR=/work/.cache/pip",
        "-e",
        "PATH=/work/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "--mount",
        f"type=bind,src={source},dst=/work",
        "-w",
        "/work",
        IMAGE,
        "sh",
        "-c",
        command,
    ]
    with SLOTS:
        try:
            result = subprocess.run(
                argv,
                input=stdin if stdin is not None else b"",
                capture_output=True,
                timeout=seconds,
                check=False,
            )
            return {
                "stdout": _truncate(result.stdout),
                "stderr": _truncate(result.stderr),
                "timed_out": False,
            }
        except subprocess.TimeoutExpired as error:
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                docker("rm", "-f", name, timeout=10)
            stdout = error.stdout if isinstance(error.stdout, bytes) else b""
            stderr = error.stderr if isinstance(error.stderr, bytes) else b""
            return {
                "stdout": _truncate(stdout),
                "stderr": _truncate(stderr),
                "timed_out": True,
            }


class Handler(BaseHTTPRequestHandler):
    server_version = "skye-sandbox"
    sys_version = ""

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(200, {"ok": True})
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path != "/execute":
            self._json(404, {"error": "not_found"})
            return
        received = self.headers.get("Authorization", "")
        expected = f"Bearer {TOKEN}"
        if not TOKEN or not hmac.compare_digest(received, expected):
            self._json(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "invalid_request"})
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._json(413 if length > MAX_BODY_BYTES else 400, {"error": "invalid_request"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError
            scope = payload.get("scope")
            command = payload.get("command")
            raw_stdin = payload.get("stdin")
            timeout = payload.get("timeout", TIMEOUT_SECONDS)
            if not isinstance(scope, str) or not isinstance(command, str):
                raise ValueError
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ValueError
            stdin: bytes | None = None
            if raw_stdin is not None:
                if not isinstance(raw_stdin, str):
                    raise ValueError
                stdin = base64.b64decode(raw_stdin, validate=True)
            result = execute(scope, command, stdin, float(timeout))
        except (ValueError, TypeError, json.JSONDecodeError, binascii.Error):
            self._json(400, {"error": "invalid_request"})
            return
        except subprocess.TimeoutExpired:
            self._json(503, {"error": "docker_timeout"})
            return
        except RuntimeError:
            self._json(503, {"error": "sandbox_unavailable"})
            return
        log("sandbox_executed", scope_ok=True, timed_out=result["timed_out"])
        self._json(200, result)


def validate_config() -> None:
    if len(TOKEN) < 32:
        raise SystemExit("SKYE_SANDBOX_RUNNER_TOKEN must be at least 32 characters")
    if not shutil.which("docker"):
        raise SystemExit("docker CLI is required")
    if not IMAGE_RE.fullmatch(IMAGE) or not NAME_RE.fullmatch(VOLUME):
        raise SystemExit("Invalid sandbox image or volume name")
    if ALLOW_NETWORK and not NAME_RE.fullmatch(NETWORK):
        raise SystemExit("Invalid sandbox network name")
    if TIMEOUT_SECONDS < 1 or TIMEOUT_SECONDS > 600:
        raise SystemExit("SKYE_SANDBOX_TIMEOUT_SECONDS must be between 1 and 600")
    if MAX_CONCURRENT < 1 or MAX_CONCURRENT > 32:
        raise SystemExit("SKYE_SANDBOX_MAX_CONCURRENT must be between 1 and 32")
    if docker("image", "inspect", IMAGE).returncode != 0:
        raise SystemExit("Sandbox image is not available locally")
    if ALLOW_NETWORK and docker("network", "inspect", NETWORK).returncode != 0:
        raise SystemExit("Sandbox network is not available")
    if docker("volume", "inspect", VOLUME).returncode != 0:
        raise SystemExit("Sandbox volume is not available")


def main() -> None:
    validate_config()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    log("sandbox_runner_started", port=PORT, network=NETWORK if ALLOW_NETWORK else "none")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
