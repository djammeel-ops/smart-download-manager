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


def build_ydl_options(
    save_dir: str,
    media_format: str,
    filename: str | None = None,
) -> dict:
    import os

    from .utils import ensure_hidden_dir, sanitize_filename

    ffmpeg = ffmpeg_path()
    if filename:
        clean_stem = os.path.splitext(sanitize_filename(filename, fallback="video.mp4"))[0] or "video"
        # Escape literal '%' so yt-dlp does not interpret it as an output template field
        outtmpl = f"{clean_stem.replace('%', '%%')}.%(ext)s"
    else:
        outtmpl = "%(title).150B.%(ext)s"

    opts: dict = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "continuedl": True,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 10 * 1024 * 1024,  # 10 MB chunks bypass YouTube throttling with fewer reconnects
        "buffersize": 1024 * 1024,
        "socket_timeout": 30,
        "retries": 10,
        "fragment_retries": 10,
        "extractor_retries": 5,
        "file_access_retries": 10,  # avoid Windows Defender transient file-lock failures on .part rename
    }
    if save_dir and save_dir != ".":
        temp_dir = ensure_hidden_dir(os.path.join(save_dir, ".dm_parts"))
        opts["paths"] = {"home": save_dir, "temp": temp_dir}
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg

    if media_format == "audio":
        opts["format"] = "bestaudio/best"
        if ffmpeg:
            opts["postprocessors"] = [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
            ]
    elif ffmpeg:
        res = {"1080": "1080", "720": "720", "480": "480"}.get(media_format)
        # Prioritize H.264 (avc1) + AAC (m4a) for universal playback in all Windows players,
        # and use format_sort `res:` so both 16:9 and vertical 9:16 Shorts pick true 720p/1080p.
        sort_keys = ["vcodec:h264", "acodec:m4a", "ext:mp4:m4a"]
        if res:
            sort_keys.append(f"res:{res}")
        opts["format"] = "bv*+ba/b"
        opts["format_sort"] = sort_keys
        opts["merge_output_format"] = "mp4"
        opts["postprocessor_args"] = {"merger": ["-movflags", "+faststart"]}
    else:
        # Without ffmpeg we can only download single-file (progressive) formats
        opts["format"] = "b[ext=mp4]/b"
    return opts


def probe_media(url: str, media_format: str = "best") -> MediaInfo:
    """Fetch video title and size estimate without downloading."""
    import os
    import yt_dlp

    from .utils import sanitize_filename

    opts = build_ydl_options(".", media_format)
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        title = info.get("title") or "video"
        filename = ydl.prepare_filename(info)
        size = 0
        for f in info.get("requested_formats") or [info]:
            size += int(f.get("filesize") or f.get("filesize_approx") or 0)

    ext = ".mp3" if (media_format == "audio" and ffmpeg_path()) else ".mp4"
    raw_stem = os.path.splitext(os.path.basename(filename))[0] or title
    clean_name = sanitize_filename(f"{raw_stem}{ext}", fallback=f"video{ext}")
    return MediaInfo(title=title, filename=clean_name, estimated_size=size)
