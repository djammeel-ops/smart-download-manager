"""Data models for the download manager."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import time
import uuid


class DownloadStatus(str, Enum):
    """Lifecycle states of a download task."""

    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class SegmentState:
    """Represents a single byte-range segment of a download."""

    index: int
    start_byte: int
    end_byte: int
    downloaded_bytes: int = 0
    completed: bool = False

    @property
    def total_bytes(self) -> int:
        if self.end_byte < self.start_byte:
            return 0
        return self.end_byte - self.start_byte + 1

    @property
    def next_byte(self) -> int:
        return self.start_byte + self.downloaded_bytes

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> SegmentState:
        return cls(**data)


@dataclass
class DownloadTask:
    """Represents a file download task and its runtime/persisted metadata."""

    url: str
    save_dir: str
    filename: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    total_size: int = 0
    downloaded_size: int = 0
    status: DownloadStatus = DownloadStatus.QUEUED
    supports_ranges: bool = False
    num_segments: int = 4
    segments: list[SegmentState] = field(default_factory=list)
    error_message: str = ""
    created_at: float = field(default_factory=time.time)
    completed_at: float | None = None
    speed_bps: float = 0.0
    headers: dict[str, str] = field(default_factory=dict)
    kind: str = "file"  # "file" (direct HTTP) or "media" (video sites via yt-dlp)
    media_format: str = "best"

    @property
    def file_path(self) -> str:
        import os

        return os.path.join(self.save_dir, self.filename)

    @property
    def progress(self) -> float:
        if self.total_size <= 0:
            return 1.0 if self.status == DownloadStatus.COMPLETED else 0.0
        return min(1.0, self.downloaded_size / self.total_size)

    @property
    def eta_seconds(self) -> float | None:
        if self.speed_bps <= 0 or self.total_size <= 0:
            return None
        remaining = max(0, self.total_size - self.downloaded_size)
        return remaining / self.speed_bps

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "url": self.url,
            "save_dir": self.save_dir,
            "filename": self.filename,
            "total_size": self.total_size,
            "downloaded_size": self.downloaded_size,
            "status": self.status.value,
            "supports_ranges": self.supports_ranges,
            "num_segments": self.num_segments,
            "segments": [s.to_dict() for s in self.segments],
            "error_message": self.error_message,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "headers": self.headers,
            "kind": self.kind,
            "media_format": self.media_format,
        }

    @classmethod
    def from_dict(cls, data: dict) -> DownloadTask:
        segments = [SegmentState.from_dict(s) for s in data.get("segments", [])]
        status_raw = data.get("status", DownloadStatus.QUEUED.value)
        status = DownloadStatus(status_raw)
        # Recover interrupted active downloads as paused so user can resume cleanly.
        if status == DownloadStatus.DOWNLOADING:
            status = DownloadStatus.PAUSED
        return cls(
            id=data["id"],
            url=data["url"],
            save_dir=data["save_dir"],
            filename=data["filename"],
            total_size=data.get("total_size", 0),
            downloaded_size=data.get("downloaded_size", 0),
            status=status,
            supports_ranges=data.get("supports_ranges", False),
            num_segments=data.get("num_segments", 4),
            segments=segments,
            error_message=data.get("error_message", ""),
            created_at=data.get("created_at", time.time()),
            completed_at=data.get("completed_at"),
            headers=dict(data.get("headers", {})),
            kind=data.get("kind", "file"),
            media_format=data.get("media_format", "best"),
        )


@dataclass
class AppSettings:
    """User-configurable application settings."""

    default_save_dir: str
    max_concurrent_downloads: int = 3
    segments_per_download: int = 4
    clipboard_monitor: bool = False
    appearance_mode: str = "Dark"
    speed_limit_kbps: int = 0  # 0 = unlimited (applies to all downloads combined)
    max_retries: int = 5  # automatic retries per segment on network errors
    auto_categorize: bool = False  # sort files into Videos/Music/Programs/... subfolders
    minimize_to_tray: bool = True
    notifications: bool = True
    trusted_origins: list[str] = field(default_factory=list)  # paired browser extensions
    extension_prompt_dismissed: bool = False  # don't auto-suggest extension on startup

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict, fallback_dir: str) -> AppSettings:
        return cls(
            default_save_dir=data.get("default_save_dir", fallback_dir),
            max_concurrent_downloads=max(1, int(data.get("max_concurrent_downloads", 3))),
            segments_per_download=max(1, min(16, int(data.get("segments_per_download", 4)))),
            clipboard_monitor=bool(data.get("clipboard_monitor", False)),
            appearance_mode=data.get("appearance_mode", "Dark"),
            speed_limit_kbps=max(0, int(data.get("speed_limit_kbps", 0) or 0)),
            max_retries=max(0, min(50, int(data.get("max_retries", 5)))),
            auto_categorize=bool(data.get("auto_categorize", False)),
            minimize_to_tray=bool(data.get("minimize_to_tray", True)),
            notifications=bool(data.get("notifications", True)),
            trusted_origins=[str(o) for o in data.get("trusted_origins", []) if o],
            extension_prompt_dismissed=bool(data.get("extension_prompt_dismissed", False)),
        )
