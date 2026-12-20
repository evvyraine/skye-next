"""Single-flight internal HTTP endpoint. No queue, persistent data or URL logs."""

import asyncio
import contextlib
import os
import signal
import sys
import tempfile
from pathlib import Path

from video import MAX_BYTES, normalize_video_url

slot = asyncio.Semaphore(1)


async def run(url: str, folder: str) -> Path:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("job.py")),
        cwd=folder,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env={
            "PATH": os.environ["PATH"],
            "HOME": folder,
            "TMPDIR": folder,
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    try:
        await asyncio.wait_for(proc.communicate(url.encode()), 85)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
    path = Path(folder) / "result.mp4"
    if proc.returncode or not 32 <= path.stat().st_size <= MAX_BYTES:
        raise ValueError
    return path


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    started = False
    try:
        async with asyncio.timeout(4):
            header = await reader.readuntil(b"\r\n\r\n")
            request, *headers = header.decode("ascii").split("\r\n")
            if request != "POST /download HTTP/1.1":
                raise ValueError
            lengths = [
                int(h.split(":", 1)[1]) for h in headers if h.lower().startswith("content-length:")
            ]
            if len(lengths) != 1 or not 1 <= lengths[0] <= 2048:
                raise ValueError
            url = normalize_video_url((await reader.readexactly(lengths[0])).decode("ascii"))
            if not url:
                raise ValueError
        if slot.locked():
            writer.write(b"HTTP/1.1 503 Busy\r\nConnection: close\r\n\r\n")
            return
        async with slot:
            with tempfile.TemporaryDirectory() as folder:
                path = await run(url, folder)
                size = path.stat().st_size
                started = True
                writer.write(
                    (
                        "HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n"
                        f"Content-Length: {size}\r\nConnection: close\r\n\r\n"
                    ).encode()
                )
                async with asyncio.timeout(10):
                    with path.open("rb") as file:
                        while chunk := file.read(65536):
                            writer.write(chunk)
                            await writer.drain()
    except OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
        if not started:
            writer.write(b"HTTP/1.1 422 Unavailable\r\nConnection: close\r\n\r\n")
    finally:
        writer.close()


async def main() -> None:
    server = await asyncio.start_server(handle, "0.0.0.0", 8080, limit=8192)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
