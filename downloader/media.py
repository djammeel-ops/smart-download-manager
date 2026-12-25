"""Video/audio site support (YouTube, Facebook, TikTok, ...) powered by yt-dlp."""

from __future__ import annotations

from dataclasses import dataclass
import functools
from urllib.parse import urlparse

MEDIA_FORMATS: dict[str, str] = {
    "best": "أفضل جودة (MP4)",
    "1080": "فيديو 1080p",
    "720": "فيديو 720p",
    "480": "فيديو 480p",
    "audio": "صوت فقط (MP3)",
}

_KNOWN_MEDIA_HOSTS = (
    "youtube.com", "youtu.be", "facebook.com", "fb.watch", "instagram.com",
    "tiktok.com", "twitter.com", "x.com", "vimeo.com", "dailymotion.com",
    "soundcloud.com", "twitch.tv", "reddit.com",
)


@dataclass
class MediaInfo:
    title: str
    filename: str
    estimated_size: int


@functools.lru_cache(maxsize=1)
def _extractors():
    from yt_dlp.extractor import gen_extractor_classes

    return [ie for ie in gen_extractor_classes() if ie.IE_NAME != "generic"]


def is_media_url(url: str) -> bool:
    """Return True if URL belongs to a site supported by yt-dlp (excluding generic)."""
    host = (urlparse(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in _KNOWN_MEDIA_HOSTS):
        return True
    try:
        return any(ie.suitable(url) for ie in _extractors())
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def ffmpeg_path() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def build_ydl_options(save_dir: str, media_format: str) -> dict:
    import os

    ffmpeg = ffmpeg_path()
    opts: dict = {
        "outtmpl": os.path.join(save_dir, "%(title).150B.%(ext)s"),
        "noplaylist": True,
        "continuedl": True,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 5 * 1024 * 1024,  # 5 MB chunks bypass YouTube per-stream throttling
        "buffersize": 1024 * 1024,
        "socket_timeout": 20,
        "retries": 10,
        "fragment_retries": 10,
    }
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg

    if media_format == "audio":
        opts["format"] = "bestaudio/best"
        if ffmpeg:
            opts["postprocessors"] = [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
            ]
    elif ffmpeg:
        height = {"1080": 1080, "720": 720, "480": 480}.get(media_format)
        limit = f"[height<={height}]" if height else ""
        # Prefer H.264 (avc1) + AAC (m4a) so the resulting MP4 plays in all Windows/mobile players
        opts["format"] = (
            f"bv*[vcodec^=avc1]{limit}+ba[ext=m4a]/"
            f"bv*[vcodec^=avc1]{limit}+ba/"
            f"b[ext=mp4]{limit}/"
            f"bv*{limit}+ba/b{limit}/b"
        )
        opts["merge_output_format"] = "mp4"
    else:
        # Without ffmpeg we can only download single-file (progressive) formats
        opts["format"] = "b[ext=mp4]/b"
    return opts


def probe_media(url: str, media_format: str = "best") -> MediaInfo:
    """Fetch video title and size estimate without downloading."""
    import yt_dlp

    opts = build_ydl_options(".", media_format)
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        title = info.get("title") or "video"
        filename = ydl.prepare_filename(info)
        size = 0
        for f in info.get("requested_formats") or [info]:
            size += int(f.get("filesize") or f.get("filesize_approx") or 0)
    import os

    name = os.path.basename(filename)
    if media_format == "audio" and ffmpeg_path():
        name = os.path.splitext(name)[0] + ".mp3"
    elif media_format != "audio" and ffmpeg_path():
        name = os.path.splitext(name)[0] + ".mp4"
    return MediaInfo(title=title, filename=name, estimated_size=size)
