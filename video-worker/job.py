"""One disposable job. yt-dlp downloads and merges local files with FFmpeg."""

import resource

import yt_dlp
from video import MAX_BYTES, normalize_video_url

PROXY = "http://video-gateway:3128"


def download(url: str) -> None:
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_BYTES, MAX_BYTES))
    # Short links carry a redirect code, not the final numeric video id.
    expected = (
        url.rstrip("/").rsplit("/", 1)[1]
        if any(part in url for part in ("/video/", "/shorts/", "/reel/", "/reels/"))
        else ""
    )

    def verify(info: dict[str, object]) -> str | None:
        if (expected and str(info.get("id")) != expected) or info.get("is_live"):
            return "Unexpected video"
        if info.get("availability") not in (None, "public"):
            return "Video not public"
        return None

    options = {
        "proxy": PROXY,
        "cachedir": False,
        "socket_timeout": 15,
        "noplaylist": True,
        "quiet": True,
        "max_filesize": MAX_BYTES,
        "match_filter": verify,
        "paths": {"home": ".", "temp": "."},
        "outtmpl": {"default": "result.%(ext)s"},
        "format": (
            "b[protocol=https][ext=mp4][vcodec^=h264][height<=1920]/"
            "b[protocol=https][ext=mp4][vcodec^=avc][height<=1280]/"
            "bv[protocol=https][vcodec^=avc][height<=1280]+ba[protocol=https][ext=m4a]/"
            "b[protocol=https][ext=mp4][height<=1920]/"
            "b[protocol=https][ext=mp4]"
        ),
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
    if not info or (expected and str(info.get("id")) != expected):
        raise ValueError("Unexpected video")


if __name__ == "__main__":
    canonical = normalize_video_url(input())
    if not canonical:
        raise ValueError
    download(canonical)
