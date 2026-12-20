"""HTTPS CONNECT only. Check each tunnel and dial the checked IPv4 literal."""

import asyncio
import contextlib
import ipaddress
import re
import socket

DOMAINS = (
    "youtube.com",
    "googlevideo.com",
    "ytimg.com",
    "youtubei.googleapis.com",
    "tiktok.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokv.com",
    "tiktokv.us",
    "tiktokcdn.com.cdn.cloudflare.net",
    "muscdn.com",
    "byteoversea.com",
    "ibytedtos.com",
    "instagram.com",
    "cdninstagram.com",
    "fbcdn.net",
)
slots = asyncio.Semaphore(12)


def allowed(host: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9.-]{1,253}", host)) and any(
        host == domain or host.endswith("." + domain) for domain in DOMAINS
    )


def public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return (
        ip.version == 4
        and ip.is_global
        and not ip.is_multicast
        and not ip.is_reserved
        and address != "168.63.129.16"
    )


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()
    writer.write_eof()


async def tunnel(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    upstream = None
    try:
        if slots.locked():
            return
        async with slots, asyncio.timeout(90):
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            method, authority, version = head.split(b"\r\n", 1)[0].decode("ascii").split()
            host, port = authority.lower().rsplit(":", 1)
            if method != "CONNECT" or port != "443" or not allowed(host):
                return
            addresses = await asyncio.get_running_loop().getaddrinfo(
                host + ".",
                443,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
            )
            address = addresses[0][4][0]
            if not public(address):
                return
            remote, upstream = await asyncio.open_connection(address, 443, family=socket.AF_INET)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            async with asyncio.TaskGroup() as group:
                group.create_task(pump(reader, upstream))
                group.create_task(pump(remote, writer))
    except (
        OSError,
        ValueError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
        ExceptionGroup,
    ):
        pass
    finally:
        writer.close()
        if upstream:
            upstream.close()


async def main() -> None:
    server = await asyncio.start_server(tunnel, "0.0.0.0", 3128, limit=8192)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
