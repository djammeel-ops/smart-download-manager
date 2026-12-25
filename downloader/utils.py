"""Utility helpers for formatting and filename/URL handling."""

from __future__ import annotations

import ctypes
import functools
import os
import re
import sys
from urllib.parse import unquote, urlparse


_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f＜＞？＊]')
_SEPARATOR_TRANSLATION = str.maketrans(
    {
        "｜": "-",
        "|": "-",
        "：": "-",
        ":": "-",
        "／": "-",
        "⧸": "-",
        "＼": "-",
        "—": "-",
        "–": "-",
        "―": "-",
        "＂": "'",
        "“": "'",
        "”": "'",
        "„": "'",
        "’": "'",
        "‘": "'",
    }
)
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@functools.lru_cache(maxsize=1)
def _win32_ansi_encoding() -> str | None:
    """Return active Windows ANSI codepage (e.g. 'cp1256') for legacy Win32 apps."""
    if sys.platform != "win32":
        return None
    try:
        acp = ctypes.windll.kernel32.GetACP()
        if acp and acp != 65001:
            "a".encode(f"cp{acp}")
            return f"cp{acp}"
    except Exception:
        pass
    return None


def sanitize_filename(
    name: str,
    fallback: str = "download.bin",
    ansi_encoding: str | None = "auto",
) -> str:
    """Produce a safe filename compatible with Windows/POSIX and legacy Win32 players.

    Many classic Windows media players (QQPlayer, old MPC-HC, Free FLV Player, etc.)
    use ANSI Win32 file APIs and fail to open files containing characters outside the
    system's active codepage (such as fullwidth ``｜`` U+FF5C or emojis).
    """
    raw = (name or "").strip()
    raw_stem, raw_ext = os.path.splitext(raw)

    def _clean_part(part: str) -> str:
        part = part.translate(_SEPARATOR_TRANSLATION)
        part = _INVALID_FILENAME_CHARS.sub("_", part)
        enc = _win32_ansi_encoding() if ansi_encoding == "auto" else ansi_encoding
        if enc:
            part = "".join(ch if not _cannot_encode(ch, enc) else " " for ch in part)
        return re.sub(r"\s+", " ", part)

    stem = _clean_part(raw_stem).strip(" .-_")
    ext_body = _clean_part(raw_ext.lstrip(".")).strip(" .-_")

    fb_stem, fb_ext = os.path.splitext(fallback)
    used_fallback = False
    if not stem:
        stem = fb_stem or "download"
        used_fallback = True
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    if ext_body:
        final_ext = f".{ext_body}"
    elif used_fallback:
        final_ext = fb_ext
    else:
        final_ext = ""
    return f"{stem}{final_ext}"


def _cannot_encode(ch: str, enc: str) -> bool:
    try:
        ch.encode(enc)
        return False
    except UnicodeEncodeError:
        return True


def extract_filename_from_cd(content_disposition: str | None) -> str | None:
    """Extract filename from a Content-Disposition header if present."""
    if not content_disposition:
        return None
    # Prefer RFC 5987 filename*
    match_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;]+)", content_disposition)
    if match_ext:
        return sanitize_filename(unquote(match_ext.group(1).strip().strip('"\'')))
    match = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)', content_disposition)
    if match:
        raw = (match.group(1) or match.group(2) or "").strip().strip('"\'')
        return sanitize_filename(unquote(raw))
    return None


def extract_filename_from_url(url: str) -> str:
    """Derive a safe filename from a URL path."""
    parsed = urlparse(url)
    basename = os.path.basename(unquote(parsed.path))
    return sanitize_filename(basename, fallback="download.bin")


def ensure_unique_path(directory: str, filename: str) -> str:
    """Return a non-colliding filename inside directory (e.g. file (1).zip)."""
    base, ext = os.path.splitext(filename)
    candidate = filename
    counter = 1
    while os.path.exists(os.path.join(directory, candidate)):
        candidate = f"{base} ({counter}){ext}"
        counter += 1
    return candidate


def format_bytes(num_bytes: float) -> str:
    """Format byte count into human-readable string."""
    if num_bytes < 0:
        num_bytes = 0
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.2f} TB"


def format_speed(bps: float) -> str:
    """Format bytes/second into human-readable speed."""
    return f"{format_bytes(bps)}/s"


def format_eta(seconds: float | None) -> str:
    """Format remaining seconds into HH:MM:SS or MM:SS."""
    if seconds is None or seconds < 0:
        return "--:--"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def is_valid_http_url(url: str) -> bool:
    """Check whether string is a valid http or https URL."""
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def parse_curl_or_headers(raw_text: str) -> tuple[str | None, dict[str, str]]:
    """Parse a pasted cURL command or Header: Value lines into (optional_url, headers)."""
    text = raw_text.strip()
    if not text:
        return None, {}

    headers: dict[str, str] = {}
    extracted_url: str | None = None

    if text.lower().startswith("curl "):
        # Normalize Windows cmd caret escapes (^" or ^&) and line continuations
        normalized = text.replace("^\n", " ").replace("\\\n", " ").replace("^\"", '"').replace("^&", "&")
        # Extract URL (first http/https token)
        url_match = re.search(r"""['"]?(https?://[^\s'"]+)['"]?""", normalized)
        if url_match:
            extracted_url = url_match.group(1)
        # Extract -H / --header "..." or '...'
        for match in re.finditer(r"""(?:-H|--header)\s+(['"])(.*?)\1""", normalized):
            hdr = match.group(2)
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                headers[k.strip()] = v.strip()
        # Extract -b / --cookie "..." or '...'
        cookie_match = re.search(r"""(?:-b|--cookie)\s+(['"])(.*?)\1""", normalized)
        if cookie_match:
            headers["Cookie"] = cookie_match.group(2).strip()
        return extracted_url, headers

    # Otherwise treat as "Header: Value" lines (or raw cookie string if no colon)
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if ":" in line and not line.lower().startswith(("http://", "https://")):
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
        elif "=" in line and ";" in line and "Cookie" not in headers:
            headers["Cookie"] = line

    return extracted_url, headers


_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Videos": (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg", ".3gp", ".ts"),
    "Music": (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"),
    "Programs": (".exe", ".msi", ".msix", ".apk", ".dmg", ".deb", ".rpm", ".appx", ".bat"),
    "Compressed": (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".tgz"),
    "Documents": (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".epub", ".csv", ".odt", ".rtf"),
    "Images": (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".tiff", ".heic", ".ico"),
}


def category_for(filename: str) -> str:
    """Return a sub-folder name (e.g. "Videos") for a filename, or "" if unknown."""
    ext = os.path.splitext(filename or "")[1].lower()
    for category, extensions in _CATEGORIES.items():
        if ext in extensions:
            return category
    return ""


def ensure_hidden_dir(path: str) -> str:
    """Create a directory and mark it hidden on Windows so temp folders don't clutter Downloads."""
    os.makedirs(path, exist_ok=True)
    if sys.platform == "win32":
        try:
            FILE_ATTRIBUTE_HIDDEN = 0x02
            attrs = ctypes.windll.kernel32.GetFileAttributesW(path)
            if attrs != -1 and not (attrs & FILE_ATTRIBUTE_HIDDEN):
                ctypes.windll.kernel32.SetFileAttributesW(path, attrs | FILE_ATTRIBUTE_HIDDEN)
        except Exception:
            pass
    return path


def remove_dir_if_empty(path: str) -> None:
    """Remove directory if it exists and contains no files."""
    if os.path.isdir(path):
        try:
            os.rmdir(path)
        except OSError:
            pass


def resolve_extension_dir(persistent_data_dir: str | None = None) -> str:
    """Return a permanent on-disk path to ``browser_extension`` (works in source & frozen .exe).

    When packaged as a single-file PyInstaller ``.exe``, ``sys._MEIPASS`` is deleted on
    exit, so we copy ``browser_extension`` into ``persistent_data_dir`` so Chrome/Edge
    can keep loading the unpacked extension permanently on the target computer.
    """
    import shutil

    if getattr(sys, "frozen", False):
        next_to_exe = os.path.join(os.path.dirname(sys.executable), "browser_extension")
        if os.path.isdir(next_to_exe):
            return next_to_exe
        bundled = os.path.join(getattr(sys, "_MEIPASS", ""), "browser_extension")
        if os.path.isdir(bundled) and persistent_data_dir:
            target = os.path.join(persistent_data_dir, "browser_extension")
            shutil.copytree(bundled, target, dirs_exist_ok=True)
            return target

    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "browser_extension")
