"""Protect against URL confusion, SSRF, unsafe redirects, and invalid worker output."""

import os
import runpy
from pathlib import Path

import pytest
from aiohttp import web
from pytest_aiohttp import AiohttpServer

from skye.video import VideoError, download_video, normalize_video_url

SHORT = "https://www.youtube.com/shorts/abcdefghijk"


@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com@localhost/shorts/abcdefghijk",
        "https://www.youtube.com.evil.org/shorts/abcdefghijk",
        "https://youtube.com:443/shorts/abcdefghijk",
        "https://youtube.com/watch?v=abcdefghijk",
        "https://vm.tiktok.com/../../etc/passwd",
        "https://vm.tiktok.com/Z12345%2fother",
        "https://www.tiktok.com/@user/playlist/1234567890123456789",
        "https://www.instagram.com.evil.org/reel/DhFy45yo0Kn/",
        "https://www.instagram.com:443/reel/DhFy45yo0Kn/",
        "https://www.instagram.com/p/DhFy45yo0Kn/",
        "https://www.instagram.com/reel/DhFy45yo0Kn/extra",
        "https://evilinstagram.com/reel/DhFy45yo0Kn/",
        "file:///etc/passwd",
        "https://vt.tiktok.com/Z123456\r\n",
    ],
)
def test_reject_unsafe(url: str) -> None:
    assert normalize_video_url(url) is None


def test_discard_playlist_and_tracking() -> None:
    assert normalize_video_url(SHORT + "?list=PL123#x") == SHORT
    for host in ("vm", "vt"):
        url = f"https://{host}.tiktok.com/Z123456/"
        assert normalize_video_url(url + "?share=1") == url
    reel = "https://www.instagram.com/reel/DhFy45yo0Kn/"
    assert normalize_video_url(reel + "?lqvp=eWs4enVsN3dhanRz") == reel
    assert normalize_video_url("https://instagram.com/reels/DhIfyUnRIer/?dmpr=x") == (
        "https://www.instagram.com/reel/DhIfyUnRIer/"
    )
    assert normalize_video_url("https://m.instagram.com/reel/DhFy45yo0Kn") == reel


def test_egress_policy() -> None:
    gateway = runpy.run_path(str(Path(__file__).parents[1] / "video-worker/gateway.py"))
    for host in (
        "localhost",
        "youtube.com.example.org",
        "evil.com",
        "127.0.0.1",
        "youtube.com:443@evil.org",
        "youtube.com:80",
    ):
        assert not gateway["allowed"](host)
    assert gateway["allowed"]("www.youtube.com")
    assert gateway["allowed"]("www.instagram.com")
    assert gateway["allowed"]("scontent-fra9-1.cdninstagram.com")
    assert gateway["allowed"]("video.xx.fbcdn.net")
    for ip in (
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "224.1.1.1",
        "192.168.1.1",
        "::ffff:127.0.0.1",
        "168.63.129.16",
    ):
        assert not gateway["public"](ip)


@pytest.mark.parametrize("status", [200, 302, 503])
async def test_bad_response(
    aiohttp_server: AiohttpServer,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    async def bad(request: web.Request) -> web.Response:
        return web.Response(status=status, body=b"not video", headers={"Location": SHORT})

    app = web.Application()
    app.router.add_post("/download", bad)
    server = await aiohttp_server(app)
    monkeypatch.setenv("SKYE_VIDEO_URL", str(server.make_url("/")))
    with pytest.raises(VideoError):
        await download_video(SHORT)


@pytest.mark.skipif(not os.getenv("VIDEO_SAMPLE"), reason="requires isolated worker and public URL")
async def test_public_download() -> None:
    video = await download_video(os.environ["VIDEO_SAMPLE"])
    assert video[4:8] == b"ftyp" and len(video) <= 45_000_000
