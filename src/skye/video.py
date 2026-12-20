"""Public short-video URLs and the internal, optional download service."""

import asyncio
import os
import re
from urllib.parse import urlsplit

import httpx

MAX_BYTES = 45_000_000


class VideoError(Exception):
    """The video could not be safely delivered."""


def normalize_video_url(url: str) -> str | None:
    if len(url) > 2048 or not re.fullmatch(r"[!-~]+", url) or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("https", "http"):
        return None
    host = parts.netloc.lower()
    path = parts.path.removesuffix("/")
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com") and re.fullmatch(
        r"/shorts/[A-Za-z0-9_-]{11}", path
    ):
        return "https://www.youtube.com" + path
    if host in ("tiktok.com", "www.tiktok.com", "m.tiktok.com"):
        if re.fullmatch(r"/@[\w.]{1,32}/video/[0-9]{15,20}", path):
            return "https://www.tiktok.com" + path
        if re.fullmatch(r"/t/[A-Za-z0-9_-]{5,32}", path):
            return "https://www.tiktok.com" + path + "/"
    if host in ("vm.tiktok.com", "vt.tiktok.com") and re.fullmatch(r"/[\w-]{5,32}", path):
        return f"https://{host}{path}/"
    if host in ("instagram.com", "www.instagram.com", "m.instagram.com"):
        match = re.fullmatch(r"/(?:reel|reels)/([A-Za-z0-9_-]{6,32})", path)
        if match:
            return f"https://www.instagram.com/reel/{match.group(1)}/"
    return None


def video_available() -> bool:
    return bool(os.getenv("SKYE_VIDEO_URL", "").strip())


async def download_video(url: str) -> bytes:
    canonical = normalize_video_url(url)
    endpoint = os.getenv("SKYE_VIDEO_URL", "").strip().rstrip("/")
    if not canonical or not endpoint:
        raise VideoError("Unsupported URL or video service disabled")
    try:
        async with (
            asyncio.timeout(105),
            httpx.AsyncClient(trust_env=False, timeout=100) as client,
            client.stream("POST", endpoint + "/download", content=canonical) as response,
        ):
            if response.status_code != 200:
                raise VideoError("Video unavailable")
            data = bytearray()
            async for chunk in response.aiter_raw(65536):
                if len(data) + len(chunk) > MAX_BYTES:
                    raise VideoError("Video too large")
                data.extend(chunk)
            if len(data) < 32 or data[4:8] != b"ftyp":
                raise VideoError("Invalid MP4")
            return bytes(data)
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL) as exc:
        raise VideoError("Video service unavailable") from exc
