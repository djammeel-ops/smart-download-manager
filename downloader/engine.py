"""Multi-threaded HTTP/HTTPS download engine and queue manager."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
import threading
import time
from typing import Callable

import requests

from .models import AppSettings, DownloadStatus, DownloadTask, SegmentState
from .storage import StateStorage
from .utils import (
    category_for,
    ensure_hidden_dir,
    ensure_unique_path,
    extract_filename_from_cd,
    extract_filename_from_url,
    remove_dir_if_empty,
    sanitize_filename,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CHUNK_SIZE = 256 * 1024  # 256 KB
MIN_SEGMENTED_SIZE = 512 * 1024  # 512 KB


@dataclass
class UrlMetadata:
    """Metadata discovered by probing a URL."""

    final_url: str
    filename: str
    total_size: int
    supports_ranges: bool
    is_html_login: bool = False
    content_type: str = ""


class RateLimiter:
    """Thread-safe token bucket shared by every download worker.

    ``rate_bps`` of 0 means unlimited. Workers "borrow" bytes and sleep off any debt,
    so chunks larger than the per-second budget still work at low limits.
    """

    def __init__(self, rate_bps: int = 0) -> None:
        self._lock = threading.Lock()
        self._rate = max(0, int(rate_bps))
        self._allowance = float(self._rate)
        self._last = time.monotonic()

    @property
    def rate(self) -> int:
        return self._rate

    def set_rate(self, rate_bps: int) -> None:
        with self._lock:
            self._rate = max(0, int(rate_bps))
            self._allowance = float(self._rate)
            self._last = time.monotonic()

    def consume(self, num_bytes: int, stop_event: threading.Event | None = None) -> None:
        with self._lock:
            rate = self._rate
            if rate <= 0:
                return
            now = time.monotonic()
            # Allow at most ~1 second of burst
            self._allowance = min(float(rate), self._allowance + (now - self._last) * rate)
            self._last = now
            self._allowance -= num_bytes
            wait = -self._allowance / rate if self._allowance < 0 else 0.0
        if wait > 0:
            if stop_event is not None:
                stop_event.wait(wait)
            else:
                time.sleep(wait)


def _is_retryable(exc: BaseException) -> bool:
    """Network hiccups and 5xx/408/429 responses are worth retrying; 4xx are not."""
    if isinstance(exc, requests.HTTPError):
        resp = exc.response
        code = resp.status_code if resp is not None else 0
        return code >= 500 or code in (408, 425, 429)
    return isinstance(exc, (requests.RequestException, ConnectionError, TimeoutError))


class _TaskRuntime:
    """Runtime synchronization state for an active download task."""

    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.pause_requested = False
        self.cancel_requested = False
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None


class DownloadManager:
    """Manages download queue, segmented workers, pause/resume, and persistence."""

    def __init__(
        self,
        storage: StateStorage,
        settings: AppSettings,
        on_tasks_changed: Callable[[], None] | None = None,
    ) -> None:
        self.storage = storage
        self.settings = settings
        self.on_tasks_changed = on_tasks_changed

        self._lock = threading.RLock()
        self._tasks: dict[str, DownloadTask] = {}
        self._runtimes: dict[str, _TaskRuntime] = {}
        self._last_save_time = 0.0
        self.limiter = RateLimiter(settings.speed_limit_kbps * 1024)

        for task in self.storage.load_tasks():
            self._tasks[task.id] = task

    def _notify(self) -> None:
        if self.on_tasks_changed:
            try:
                self.on_tasks_changed()
            except Exception:
                pass

    def _save_state(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_save_time) < 1.0:
            return
        with self._lock:
            tasks = list(self._tasks.values())
        self.storage.save_tasks(tasks)
        self._last_save_time = now

    def get_tasks(self) -> list[DownloadTask]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: t.created_at, reverse=True)

    def get_task(self, task_id: str) -> DownloadTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def update_settings(self, settings: AppSettings) -> None:
        with self._lock:
            self.settings = settings
        self.limiter.set_rate(settings.speed_limit_kbps * 1024)
        self.storage.save_settings(settings)
        self._schedule_queue()

    @staticmethod
    def probe_url(
        url: str,
        custom_headers: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> UrlMetadata:
        """Inspect remote URL for filename, total size, and range support."""
        headers = {"User-Agent": USER_AGENT}
        if custom_headers:
            headers.update(custom_headers)
        session = requests.Session()
        session.headers.update(headers)

        total_size = 0
        supports_ranges = False
        filename: str | None = None
        final_url = url
        content_type = ""

        try:
            resp = session.head(url, allow_redirects=True, timeout=timeout)
            final_url = resp.url or url
            content_type = resp.headers.get("Content-Type", "").lower()
            if resp.status_code < 400:
                filename = extract_filename_from_cd(resp.headers.get("Content-Disposition"))
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_size = int(cl)
                accept_ranges = resp.headers.get("Accept-Ranges", "").lower()
                supports_ranges = accept_ranges == "bytes"
        except requests.RequestException:
            pass

        # Fallback GET with Range: bytes=0-0 if HEAD lacked info or was rejected
        if total_size == 0 or not supports_ranges or not filename:
            try:
                with session.get(
                    url,
                    headers={"Range": "bytes=0-0"},
                    stream=True,
                    allow_redirects=True,
                    timeout=timeout,
                ) as resp:
                    final_url = resp.url or final_url
                    content_type = resp.headers.get("Content-Type", content_type).lower()
                    if not filename:
                        filename = extract_filename_from_cd(resp.headers.get("Content-Disposition"))
                    if resp.status_code == 206:
                        supports_ranges = True
                        cr = resp.headers.get("Content-Range", "")
                        if "/" in cr:
                            total_part = cr.split("/")[-1].strip()
                            if total_part.isdigit():
                                total_size = int(total_part)
                    elif resp.status_code == 200:
                        cl = resp.headers.get("Content-Length")
                        if cl and cl.isdigit():
                            total_size = int(cl)
                        accept_ranges = resp.headers.get("Accept-Ranges", "").lower()
                        supports_ranges = accept_ranges == "bytes"
            except requests.RequestException:
                pass

        if total_size <= 0:
            supports_ranges = False

        if not filename:
            filename = extract_filename_from_url(final_url)

        lower_final = final_url.lower()
        is_html_login = "text/html" in content_type and any(
            kw in lower_final for kw in ("servicelogin", "/login", "/signin", "accounts.google.com")
        )

        return UrlMetadata(
            final_url=final_url,
            filename=sanitize_filename(filename),
            total_size=total_size,
            supports_ranges=supports_ranges,
            is_html_login=is_html_login,
            content_type=content_type,
        )

    def add_download(
        self,
        url: str,
        save_dir: str | None = None,
        filename: str | None = None,
        num_segments: int | None = None,
        start_immediately: bool = True,
        headers: dict[str, str] | None = None,
        media_format: str = "best",
    ) -> DownloadTask:
        """Create a new download task and optionally queue it for execution.

        When ``save_dir`` is omitted and auto-categorize is enabled, the file goes into
        a sub-folder of the default directory chosen by its type (Videos, Music, ...).
        """
        auto_dir = save_dir is None and self.settings.auto_categorize
        target_dir = save_dir or self.settings.default_save_dir

        from .media import is_media_url, probe_media

        if is_media_url(url):
            info = probe_media(url, media_format)
            if auto_dir:
                target_dir = os.path.join(target_dir, "Music" if media_format == "audio" else "Videos")
            os.makedirs(target_dir, exist_ok=True)
            ext_fb = "video.mp3" if media_format == "audio" else "video.mp4"
            clean_media_name = sanitize_filename(filename, fallback=ext_fb) if filename else info.filename
            clean_media_name = ensure_unique_path(target_dir, clean_media_name)
            task = DownloadTask(
                url=url,
                save_dir=target_dir,
                filename=clean_media_name,
                total_size=info.estimated_size,
                num_segments=1,
                status=DownloadStatus.QUEUED if start_immediately else DownloadStatus.PAUSED,
                kind="media",
                media_format=media_format,
            )
            with self._lock:
                self._tasks[task.id] = task
            self._save_state(force=True)
            self._notify()
            if start_immediately:
                self._schedule_queue()
            return task

        custom_headers = dict(headers) if headers else {}
        meta = self.probe_url(url, custom_headers=custom_headers)
        if meta.is_html_login:
            raise ValueError(
                "هذا الرابط يوجّه إلى صفحة تسجيل دخول (مثل Google Login) وليس إلى ملف مباشر.\n"
                "لتحميل الروابط المحمية، انسخ الطلب كـ cURL من أدوات المطور في المتصفح (F12 -> Network -> Copy as cURL) والصقه في حقل الرؤوس/Cookies."
            )

        chosen_name = sanitize_filename(filename) if filename else meta.filename
        if auto_dir:
            category = category_for(chosen_name)
            if category:
                target_dir = os.path.join(target_dir, category)
        os.makedirs(target_dir, exist_ok=True)
        chosen_name = ensure_unique_path(target_dir, chosen_name)

        segments_count = num_segments or self.settings.segments_per_download
        if not meta.supports_ranges or meta.total_size < MIN_SEGMENTED_SIZE:
            segments_count = 1

        task = DownloadTask(
            url=meta.final_url,
            save_dir=target_dir,
            filename=chosen_name,
            total_size=meta.total_size,
            supports_ranges=meta.supports_ranges,
            num_segments=segments_count,
            status=DownloadStatus.QUEUED if start_immediately else DownloadStatus.PAUSED,
            headers=custom_headers,
        )
        task.segments = self._build_segments(task)

        with self._lock:
            self._tasks[task.id] = task
        self._save_state(force=True)
        self._notify()

        if start_immediately:
            self._schedule_queue()
        return task

    @staticmethod
    def _build_segments(task: DownloadTask) -> list[SegmentState]:
        if task.total_size <= 0 or task.num_segments <= 1 or not task.supports_ranges:
            end_byte = task.total_size - 1 if task.total_size > 0 else -1
            return [SegmentState(index=0, start_byte=0, end_byte=end_byte)]

        count = min(task.num_segments, max(1, task.total_size // MIN_SEGMENTED_SIZE))
        if count <= 1:
            return [SegmentState(index=0, start_byte=0, end_byte=task.total_size - 1)]

        part_size = task.total_size // count
        segments: list[SegmentState] = []
        for idx in range(count):
            start = idx * part_size
            end = (task.total_size - 1) if idx == count - 1 else ((idx + 1) * part_size - 1)
            segments.append(SegmentState(index=idx, start_byte=start, end_byte=end))
        return segments

    def _parts_dir(self, task: DownloadTask) -> str:
        return ensure_hidden_dir(os.path.join(task.save_dir, ".dm_parts"))

    def _part_file_path(self, task: DownloadTask, seg_index: int) -> str:
        return os.path.join(self._parts_dir(task), f"{task.id}.part.{seg_index}")

    def _cleanup_parts(self, task: DownloadTask) -> None:
        parts_dir = os.path.join(task.save_dir, ".dm_parts")
        for seg in task.segments:
            p = os.path.join(parts_dir, f"{task.id}.part.{seg.index}")
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if task.kind == "media" and task.filename:
            stem = os.path.splitext(task.filename)[0]
            for folder in (parts_dir, task.save_dir):
                if not os.path.isdir(folder):
                    continue
                for entry in os.listdir(folder):
                    is_temp = folder == parts_dir or entry.endswith((".part", ".ytdl"))
                    if is_temp and entry.startswith(f"{stem}."):
                        try:
                            os.remove(os.path.join(folder, entry))
                        except OSError:
                            pass
        remove_dir_if_empty(parts_dir)

    def _schedule_queue(self) -> None:
        with self._lock:
            active_count = sum(
                1 for t in self._tasks.values() if t.status == DownloadStatus.DOWNLOADING
            )
            slots = max(0, self.settings.max_concurrent_downloads - active_count)
            if slots <= 0:
                return
            queued = sorted(
                (t for t in self._tasks.values() if t.status == DownloadStatus.QUEUED),
                key=lambda t: t.created_at,
            )
            for task in queued[:slots]:
                self._start_task_locked(task)

    def _start_task_locked(self, task: DownloadTask) -> None:
        task.status = DownloadStatus.DOWNLOADING
        task.error_message = ""
        task.speed_bps = 0.0

        runtime = _TaskRuntime()
        self._runtimes[task.id] = runtime
        thread = threading.Thread(
            target=self._run_media_task if task.kind == "media" else self._run_task,
            args=(task, runtime),
            name=f"dl-{task.id}",
            daemon=True,
        )
        runtime.thread = thread
        thread.start()
        self._notify()

    def pause_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            if task.status == DownloadStatus.QUEUED:
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                self._save_state(force=True)
                self._notify()
                return
            runtime = self._runtimes.get(task_id)
            if runtime:
                runtime.pause_requested = True
                runtime.stop_event.set()

    def resume_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            if task.status in (DownloadStatus.PAUSED, DownloadStatus.FAILED):
                task.status = DownloadStatus.QUEUED
                task.error_message = ""
                if not task.segments and task.kind != "media":
                    task.segments = self._build_segments(task)
                self._save_state(force=True)
                self._notify()
        self._schedule_queue()

    def cancel_task(self, task_id: str, remove_entry: bool = False) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            runtime = self._runtimes.get(task_id)
            if runtime:
                runtime.cancel_requested = True
                runtime.stop_event.set()
            else:
                self._cleanup_parts(task)
                if remove_entry:
                    self._tasks.pop(task_id, None)
                else:
                    task.status = DownloadStatus.CANCELLED
                    task.speed_bps = 0.0
                self._save_state(force=True)
                self._notify()
                return

        if remove_entry:
            # Wait briefly in background so runtime finishes cleanup before removal
            def _deferred_remove() -> None:
                if runtime and runtime.thread:
                    runtime.thread.join(timeout=5.0)
                with self._lock:
                    self._tasks.pop(task_id, None)
                self._save_state(force=True)
                self._notify()

            threading.Thread(target=_deferred_remove, daemon=True).start()

    def remove_task(self, task_id: str) -> None:
        self.cancel_task(task_id, remove_entry=True)

    def pause_all(self) -> None:
        for task in self.get_tasks():
            if task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED):
                self.pause_task(task.id)

    def resume_all(self) -> None:
        for task in self.get_tasks():
            if task.status in (DownloadStatus.PAUSED, DownloadStatus.FAILED):
                self.resume_task(task.id)

    def clear_completed(self) -> None:
        with self._lock:
            to_remove = [
                tid
                for tid, t in self._tasks.items()
                if t.status in (DownloadStatus.COMPLETED, DownloadStatus.CANCELLED)
            ]
            for tid in to_remove:
                self._tasks.pop(tid, None)
        self._save_state(force=True)
        self._notify()

    def shutdown(self) -> None:
        """Gracefully pause active tasks and persist state before app exit."""
        with self._lock:
            runtimes = list(self._runtimes.values())
            for rt in runtimes:
                rt.pause_requested = True
                rt.stop_event.set()
        for rt in runtimes:
            if rt.thread and rt.thread.is_alive():
                rt.thread.join(timeout=3.0)
        self._save_state(force=True)

    def _run_task(self, task: DownloadTask, runtime: _TaskRuntime) -> None:
        """Execute all segments for a task, merge parts, and update final status."""
        speed_stop = threading.Event()
        speed_thread = threading.Thread(
            target=self._speed_monitor,
            args=(task, runtime, speed_stop),
            daemon=True,
        )
        speed_thread.start()

        try:
            # Reconcile segment downloaded_bytes with actual part files on disk
            for seg in task.segments:
                part_path = self._part_file_path(task, seg.index)
                if os.path.exists(part_path):
                    actual_len = os.path.getsize(part_path)
                    if seg.total_bytes > 0 and actual_len > seg.total_bytes:
                        actual_len = seg.total_bytes
                    seg.downloaded_bytes = actual_len
                    seg.completed = seg.total_bytes > 0 and actual_len >= seg.total_bytes
                else:
                    seg.downloaded_bytes = 0
                    seg.completed = False

            task.downloaded_size = sum(s.downloaded_bytes for s in task.segments)

            pending_segments = [s for s in task.segments if not s.completed]
            if pending_segments:
                max_workers = max(1, len(pending_segments))
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = [
                        pool.submit(self._download_segment, task, seg, runtime)
                        for seg in pending_segments
                    ]
                    for fut in futures:
                        fut.result()

            if runtime.cancel_requested:
                self._cleanup_parts(task)
                task.status = DownloadStatus.CANCELLED
                task.speed_bps = 0.0
            elif runtime.pause_requested:
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
            elif all(s.completed for s in task.segments):
                self._merge_parts(task)
                task.status = DownloadStatus.COMPLETED
                task.completed_at = time.time()
                task.speed_bps = 0.0
                if task.total_size <= 0:
                    task.total_size = task.downloaded_size
            else:
                task.status = DownloadStatus.FAILED
                task.error_message = "Incomplete segments"
                task.speed_bps = 0.0

        except Exception as exc:
            if runtime.cancel_requested:
                self._cleanup_parts(task)
                task.status = DownloadStatus.CANCELLED
            elif runtime.pause_requested:
                task.status = DownloadStatus.PAUSED
            else:
                task.status = DownloadStatus.FAILED
                task.error_message = str(exc)
            task.speed_bps = 0.0
        finally:
            speed_stop.set()
            speed_thread.join(timeout=1.0)
            with self._lock:
                self._runtimes.pop(task.id, None)
            self._save_state(force=True)
            self._notify()
            self._schedule_queue()

    def _run_media_task(self, task: DownloadTask, runtime: _TaskRuntime) -> None:
        """Download a video/audio page using yt-dlp with progress + pause/cancel support."""
        import yt_dlp

        from .media import build_ydl_options

        class _Stop(Exception):
            pass

        last_notify = [0.0]

        def hook(d: dict) -> None:
            if runtime.stop_event.is_set():
                raise _Stop()
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if total:
                    task.total_size = int(total)
                dl_now = int(d.get("downloaded_bytes") or 0)
                if dl_now > 0 and task.error_message:
                    task.error_message = ""
                task.downloaded_size = dl_now
                task.speed_bps = float(d.get("speed") or 0.0)
                fname = d.get("filename")
                if fname and task.filename in ("", "video"):
                    task.filename = os.path.basename(fname)
                now = time.monotonic()
                if now - last_notify[0] > 0.3:
                    last_notify[0] = now
                    self._save_state()
                    self._notify()

        non_retryable = (
            "private video",
            "video unavailable",
            "has been removed",
            "copyright",
            "unsupported url",
        )
        attempts = 0
        max_retries = max(3, self.settings.max_retries)

        try:
            while True:
                before_bytes = task.downloaded_size
                opts = build_ydl_options(task.save_dir, task.media_format, filename=task.filename)
                opts["progress_hooks"] = [hook]
                if self.limiter.rate > 0:
                    opts["ratelimit"] = self.limiter.rate
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(task.url, download=True)
                        final_path = None
                        for rd in info.get("requested_downloads") or []:
                            final_path = rd.get("filepath") or final_path
                        if final_path:
                            task.filename = os.path.basename(final_path)
                            if os.path.exists(final_path):
                                task.total_size = os.path.getsize(final_path)
                                task.downloaded_size = task.total_size
                    task.error_message = ""
                    task.status = DownloadStatus.COMPLETED
                    task.completed_at = time.time()
                    break
                except Exception as exc:
                    if (
                        runtime.stop_event.is_set()
                        or runtime.cancel_requested
                        or runtime.pause_requested
                        or isinstance(exc, _Stop)
                        or "_Stop" in repr(exc)
                    ):
                        raise
                    low_msg = str(exc).lower()
                    if any(tok in low_msg for tok in non_retryable):
                        raise
                    if task.downloaded_size > before_bytes:
                        attempts = 0
                    attempts += 1
                    if attempts > max_retries:
                        raise
                    delay = min(15.0, self.retry_base_delay * (2 ** (attempts - 1)))
                    task.speed_bps = 0.0
                    task.error_message = (
                        f"انقطع الاتصال — إعادة الاستئناف تلقائياً ({attempts}/{max_retries})..."
                    )
                    self._notify()
                    if runtime.stop_event.wait(delay):
                        raise _Stop()
        except Exception as exc:
            if runtime.cancel_requested:
                self._cleanup_parts(task)
                task.status = DownloadStatus.CANCELLED
            elif runtime.pause_requested or isinstance(exc, _Stop) or "_Stop" in repr(exc):
                task.status = DownloadStatus.PAUSED
            else:
                task.status = DownloadStatus.FAILED
                msg = str(exc)
                task.error_message = msg.replace("ERROR: ", "")[:200]
        finally:
            task.speed_bps = 0.0
            remove_dir_if_empty(os.path.join(task.save_dir, ".dm_parts"))
            with self._lock:
                self._runtimes.pop(task.id, None)
            self._save_state(force=True)
            self._notify()
            self._schedule_queue()

    def _speed_monitor(
        self, task: DownloadTask, runtime: _TaskRuntime, stop_event: threading.Event
    ) -> None:
        last_bytes = task.downloaded_size
        last_time = time.monotonic()
        ema_speed = 0.0
        while not stop_event.wait(0.35):
            now = time.monotonic()
            dt = max(0.05, now - last_time)
            current_bytes = task.downloaded_size
            delta = max(0, current_bytes - last_bytes)
            inst_speed = delta / dt
            ema_speed = inst_speed if ema_speed == 0.0 else (0.35 * inst_speed + 0.65 * ema_speed)
            task.speed_bps = ema_speed
            last_bytes = current_bytes
            last_time = now
            self._save_state(force=False)
            self._notify()

    def _download_segment(
        self, task: DownloadTask, seg: SegmentState, runtime: _TaskRuntime
    ) -> None:
        """Download a segment, automatically retrying transient network failures.

        Each retry resumes from the last byte written (when the server supports
        ranges). The retry counter resets whenever an attempt made progress, so a
        flaky-but-working connection never exhausts the budget.
        """
        attempts = 0
        while True:
            before = seg.downloaded_bytes
            try:
                self._download_segment_once(task, seg, runtime)
                if attempts:
                    task.error_message = ""
                return
            except Exception as exc:
                if runtime.stop_event.is_set():
                    return
                if not _is_retryable(exc):
                    raise
                if seg.downloaded_bytes > before:
                    attempts = 0
                attempts += 1
                max_retries = self.settings.max_retries
                if attempts > max_retries:
                    raise
                delay = min(30.0, self.retry_base_delay * (2 ** (attempts - 1)))
                task.error_message = f"انقطع الاتصال — إعادة المحاولة {attempts}/{max_retries}..."
                self._notify()
                if runtime.stop_event.wait(delay):
                    return

    retry_base_delay = 1.0

    def _download_segment_once(
        self, task: DownloadTask, seg: SegmentState, runtime: _TaskRuntime
    ) -> None:
        if runtime.stop_event.is_set():
            return

        part_path = self._part_file_path(task, seg.index)
        headers = {"User-Agent": USER_AGENT}
        if task.headers:
            headers.update(task.headers)
        mode = "wb"

        if task.supports_ranges and seg.end_byte >= seg.start_byte:
            resume_from = seg.next_byte
            if resume_from > seg.end_byte:
                seg.completed = True
                return
            headers["Range"] = f"bytes={resume_from}-{seg.end_byte}"
            if seg.downloaded_bytes > 0 and os.path.exists(part_path):
                mode = "ab"
            else:
                seg.downloaded_bytes = 0
                mode = "wb"
        else:
            # Server does not support range requests; restart segment cleanly
            with runtime.lock:
                task.downloaded_size -= seg.downloaded_bytes
                seg.downloaded_bytes = 0

        with requests.get(
            task.url,
            headers=headers,
            stream=True,
            allow_redirects=True,
            timeout=(15, 30),
        ) as resp:
            resp.raise_for_status()
            # If server ignored Range and sent 200 OK instead of 206, reset segment
            if "Range" in headers and resp.status_code == 200 and seg.index == 0 and mode == "ab":
                mode = "wb"
                with runtime.lock:
                    task.downloaded_size -= seg.downloaded_bytes
                    seg.downloaded_bytes = 0

            with open(part_path, mode) as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                    if runtime.stop_event.is_set():
                        return
                    if not chunk:
                        continue
                    fh.write(chunk)
                    chunk_len = len(chunk)
                    with runtime.lock:
                        seg.downloaded_bytes += chunk_len
                        task.downloaded_size += chunk_len
                    self.limiter.consume(chunk_len, runtime.stop_event)

        if runtime.stop_event.is_set():
            return
        if seg.total_bytes > 0 and seg.downloaded_bytes < seg.total_bytes:
            # Connection closed early without an error: treat as retryable drop.
            raise requests.ConnectionError(
                f"segment {seg.index} ended early ({seg.downloaded_bytes}/{seg.total_bytes} bytes)"
            )
        seg.completed = True

    def _merge_parts(self, task: DownloadTask) -> None:
        os.makedirs(task.save_dir, exist_ok=True)
        final_name = ensure_unique_path(task.save_dir, task.filename)
        task.filename = final_name
        dest_path = task.file_path
        tmp_dest = f"{dest_path}.assembling"

        ordered = sorted(task.segments, key=lambda s: s.index)
        if len(ordered) == 1:
            single_part = self._part_file_path(task, ordered[0].index)
            os.replace(single_part, dest_path)
            remove_dir_if_empty(os.path.dirname(single_part))
            return

        with open(tmp_dest, "wb") as out_fh:
            for seg in ordered:
                part_path = self._part_file_path(task, seg.index)
                with open(part_path, "rb") as in_fh:
                    while True:
                        buf = in_fh.read(1024 * 1024)
                        if not buf:
                            break
                        out_fh.write(buf)
        os.replace(tmp_dest, dest_path)
        self._cleanup_parts(task)
