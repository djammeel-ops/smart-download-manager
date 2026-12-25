"""Tests for retry, speed limiting, auto-categorize and browser-bridge pairing."""

from __future__ import annotations

from http.server import ThreadingHTTPServer
import http.client
import json
import os
import tempfile
import threading
import time
import unittest

from downloader.bridge import BrowserBridge
from downloader.engine import DownloadManager, RateLimiter
from downloader.models import AppSettings, DownloadStatus
from downloader.storage import StateStorage
from downloader.utils import category_for, sanitize_filename
try:
    from test_engine import PAYLOAD, _RangeTestHandler  # `unittest discover -s tests`
except ImportError:  # pragma: no cover - run as package
    from tests.test_engine import PAYLOAD, _RangeTestHandler


class _FlakyHandler(_RangeTestHandler):
    """Drops the connection half-way through the first ``fail_count`` GET responses."""

    fail_count = 0
    _lock = threading.Lock()

    def _write_throttled(self, data: bytes) -> None:
        cls = type(self)
        with cls._lock:
            should_fail = cls.fail_count > 0
            if should_fail:
                cls.fail_count -= 1
        if should_fail:
            try:
                self.wfile.write(data[: len(data) // 2])
                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True
            return
        super()._write_throttled(data)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.save_dir = os.path.join(self.tmp.name, "downloads")
        os.makedirs(self.save_dir, exist_ok=True)
        self.storage = StateStorage(os.path.join(self.tmp.name, "data"))
        self.settings = AppSettings(default_save_dir=self.save_dir, segments_per_download=4)
        self.manager = DownloadManager(self.storage, self.settings)
        self.manager.retry_base_delay = 0.05
        self.servers: list[ThreadingHTTPServer] = []

    def tearDown(self) -> None:
        self.manager.shutdown()
        for s in self.servers:
            s.shutdown()
            s.server_close()
        self.tmp.cleanup()

    def _serve(self, handler_cls) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/file.bin"

    def _wait_status(self, task_id: str, status: DownloadStatus, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = self.manager.get_task(task_id)
            if task.status == status:
                return True
            if task.status == DownloadStatus.FAILED and status != DownloadStatus.FAILED:
                return False
            time.sleep(0.05)
        return False


class RetryTests(_Base):
    def test_recovers_from_dropped_connections(self) -> None:
        class Handler(_FlakyHandler):
            fail_count = 3

        url = self._serve(Handler)
        task = self.manager.add_download(url)
        self.assertTrue(self._wait_status(task.id, DownloadStatus.COMPLETED), task.error_message)
        with open(task.file_path, "rb") as fh:
            self.assertEqual(fh.read(), PAYLOAD)

    def test_fails_when_retries_disabled(self) -> None:
        class Handler(_FlakyHandler):
            fail_count = 1000

        self.manager.settings.max_retries = 0
        url = self._serve(Handler)
        task = self.manager.add_download(url, num_segments=1)
        self.assertTrue(self._wait_status(task.id, DownloadStatus.FAILED))


class SpeedLimitTests(_Base):
    def test_rate_limiter_throttles(self) -> None:
        limiter = RateLimiter(200 * 1024)  # 200 KB/s, 1 s burst
        start = time.monotonic()
        for _ in range(10):
            limiter.consume(64 * 1024)  # 640 KB total -> ~2.2 s after the burst
        elapsed = time.monotonic() - start
        self.assertGreater(elapsed, 1.8)
        self.assertLess(elapsed, 4.0)

    def test_unlimited_is_instant(self) -> None:
        limiter = RateLimiter(0)
        start = time.monotonic()
        for _ in range(1000):
            limiter.consume(1024 * 1024)
        self.assertLess(time.monotonic() - start, 0.5)

    def test_download_respects_limit(self) -> None:
        url = self._serve(_RangeTestHandler)
        self.manager.update_settings(
            AppSettings(default_save_dir=self.save_dir, segments_per_download=4, speed_limit_kbps=1024)
        )
        start = time.monotonic()
        task = self.manager.add_download(url)
        self.assertTrue(self._wait_status(task.id, DownloadStatus.COMPLETED, timeout=20))
        # 2.5 MB at 1 MB/s with a 1 s burst => at least ~1.4 s
        self.assertGreater(time.monotonic() - start, 1.3)
        with open(task.file_path, "rb") as fh:
            self.assertEqual(fh.read(), PAYLOAD)


class CategorizeTests(_Base):
    def test_category_for(self) -> None:
        self.assertEqual(category_for("movie.MKV"), "Videos")
        self.assertEqual(category_for("setup.exe"), "Programs")
        self.assertEqual(category_for("archive.7z"), "Compressed")
        self.assertEqual(category_for("song.mp3"), "Music")
        self.assertEqual(category_for("file.unknownext"), "")

    def test_auto_categorize_places_file_in_subfolder(self) -> None:
        url = self._serve(_RangeTestHandler)  # serves "sample_file.bin" -> no category
        self.manager.settings.auto_categorize = True
        task = self.manager.add_download(url, filename="clip.mp4")
        self.assertEqual(task.save_dir, os.path.join(self.save_dir, "Videos"))
        self.assertTrue(self._wait_status(task.id, DownloadStatus.COMPLETED))
        self.assertTrue(os.path.exists(os.path.join(self.save_dir, "Videos", "clip.mp4")))

    def test_explicit_dir_is_not_categorized(self) -> None:
        url = self._serve(_RangeTestHandler)
        self.manager.settings.auto_categorize = True
        task = self.manager.add_download(url, save_dir=self.save_dir, filename="clip.mp4", start_immediately=False)
        self.assertEqual(task.save_dir, self.save_dir)


class BridgePairingTests(unittest.TestCase):
    ORIGIN = "chrome-extension://abcdefghijklmnop"

    def setUp(self) -> None:
        self.added: list[dict] = []
        self.trusted: set[str] = set()
        self.pair_answer = False
        self.pair_calls: list[str] = []
        self.focused = 0

        def request_pairing(origin: str) -> bool:
            self.pair_calls.append(origin)
            if self.pair_answer:
                self.trusted.add(origin)
            return self.pair_answer

        self.bridge = BrowserBridge(
            on_add=self.added.append,
            port=0,
            is_trusted=lambda o: o in self.trusted,
            request_pairing=request_pairing,
            on_focus=lambda: setattr(self, "focused", self.focused + 1),
        )
        self.bridge.start()

    def tearDown(self) -> None:
        self.bridge.stop()

    def _post(self, origin: str | None, body: dict | None = None) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=5)
        headers = {"Content-Type": "application/json", "X-DM-Client": "extension"}
        if origin:
            headers["Origin"] = origin
        conn.request("POST", "/add", body=json.dumps(body or {"url": "https://example.com/a.zip"}), headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, data

    def test_web_page_origin_rejected(self) -> None:
        status, _ = self._post("https://evil.example")
        self.assertEqual(status, 403)
        self.assertEqual(self.added, [])
        self.assertEqual(self.pair_calls, [])

    def test_missing_origin_rejected(self) -> None:
        status, _ = self._post(None)
        self.assertEqual(status, 403)

    def test_unpaired_extension_denied(self) -> None:
        self.pair_answer = False
        status, data = self._post(self.ORIGIN)
        self.assertEqual(status, 403)
        self.assertEqual(data.get("error"), "not_paired")
        self.assertEqual(self.added, [])

    def test_pairing_then_trusted(self) -> None:
        self.pair_answer = True
        status, _ = self._post(self.ORIGIN)
        self.assertEqual(status, 200)
        status, _ = self._post(self.ORIGIN)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.added), 2)
        self.assertEqual(self.pair_calls, [self.ORIGIN])  # asked only once

    def test_ping_reports_paired(self) -> None:
        self.trusted.add(self.ORIGIN)
        conn = http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=5)
        conn.request("GET", "/ping", headers={"Origin": self.ORIGIN})
        data = json.loads(conn.getresponse().read())
        conn.close()
        self.assertTrue(data["paired"])

    def test_focus_endpoint_only_accepts_desktop_without_origin(self) -> None:
        # Web browser origin must be rejected
        conn = http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=5)
        conn.request("POST", "/focus", headers={"X-DM-Client": "desktop", "Origin": "https://evil.example"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()
        self.assertEqual(self.focused, 0)

        # Local desktop launcher without Origin succeeds
        conn = http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=5)
        conn.request("POST", "/focus", headers={"X-DM-Client": "desktop"})
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.assertEqual(self.focused, 1)


class FilenameCompatibilityTests(unittest.TestCase):
    def test_fullwidth_bar_and_emojis_cleaned_for_cp1256(self) -> None:
        raw = "الملك ميرويم ضد غون البالغ｜Hunter x Hunter 🔥.mp4"
        cleaned = sanitize_filename(raw, fallback="video.mp4", ansi_encoding="cp1256")
        self.assertEqual(cleaned, "الملك ميرويم ضد غون البالغ-Hunter x Hunter.mp4")
        # Must round-trip in Windows-1256 without '?'
        self.assertEqual(cleaned.encode("cp1256").decode("cp1256"), cleaned)

    def test_preserves_arabic_and_french_accents_in_cp1256(self) -> None:
        raw = "Chanson Emblématique قسماً.mp4"
        cleaned = sanitize_filename(raw, fallback="video.mp4", ansi_encoding="cp1256")
        self.assertEqual(cleaned, raw)

    def test_unencodable_stem_falls_back_preserving_ext(self) -> None:
        cleaned = sanitize_filename("日本語タイトル.mp4", fallback="video.mp4", ansi_encoding="cp1256")
        self.assertEqual(cleaned, "video.mp4")

    def test_ydl_options_escapes_percent_and_sets_format_sort(self) -> None:
        from downloader.media import build_ydl_options

        with tempfile.TemporaryDirectory() as tmpdir:
            opts = build_ydl_options(tmpdir, "720", filename="100% عربي｜Test.mp4")
            self.assertEqual("100%% عربي-Test.%(ext)s", opts["outtmpl"])
            self.assertEqual(opts["paths"]["home"], tmpdir)
            self.assertTrue(opts["paths"]["temp"].endswith(".dm_parts"))
            if "format_sort" in opts:
                self.assertIn("vcodec:h264", opts["format_sort"])
                self.assertIn("res:720", opts["format_sort"])


class MediaAutoRetryAndCleanPartsTests(_Base):
    def test_parts_dir_removed_after_download(self) -> None:
        url = self._serve(_RangeTestHandler)
        task = self.manager.add_download(url, num_segments=1)
        self.assertTrue(self._wait_status(task.id, DownloadStatus.COMPLETED))
        self.assertFalse(os.path.exists(os.path.join(self.save_dir, ".dm_parts")))

    def test_media_task_auto_retries_transient_error(self) -> None:
        from unittest.mock import patch
        from downloader.models import DownloadTask

        calls = [0]
        out_file = os.path.join(self.save_dir, "clip.mp4")

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                calls[0] += 1
                if calls[0] < 3:
                    raise ConnectionError("Read timed out")
                with open(out_file, "wb") as fh:
                    fh.write(b"ok-video")
                return {"requested_downloads": [{"filepath": out_file}]}

        task = DownloadTask(
            url="https://www.youtube.com/watch?v=test123",
            save_dir=self.save_dir,
            filename="clip.mp4",
            kind="media",
            status=DownloadStatus.QUEUED,
        )
        with self.manager._lock:
            self.manager._tasks[task.id] = task
        with patch("yt_dlp.YoutubeDL", FakeYDL):
            self.manager._schedule_queue()
            self.assertTrue(self._wait_status(task.id, DownloadStatus.COMPLETED))
        self.assertEqual(calls[0], 3)
        self.assertEqual(task.error_message, "")
        self.assertFalse(os.path.exists(os.path.join(self.save_dir, ".dm_parts")))


class ExtensionOnboardingTests(unittest.TestCase):
    def test_resolve_extension_dir_in_source_tree(self) -> None:
        from downloader.utils import resolve_extension_dir

        path = resolve_extension_dir()
        self.assertTrue(os.path.isfile(os.path.join(path, "manifest.json")))

    def test_resolve_extension_dir_extracts_when_frozen_onefile(self) -> None:
        from unittest.mock import patch
        from downloader.utils import resolve_extension_dir
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            meipass = os.path.join(tmp, "_MEI123")
            bundled_ext = os.path.join(meipass, "browser_extension")
            os.makedirs(bundled_ext)
            with open(os.path.join(bundled_ext, "manifest.json"), "w", encoding="utf-8") as fh:
                fh.write('{"manifest_version": 3}')
            data_dir = os.path.join(tmp, "appdata")
            fake_exe = os.path.join(tmp, "bin", "SmartDownloadManager.exe")

            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "_MEIPASS", meipass, create=True
            ), patch.object(sys, "executable", fake_exe):
                resolved = resolve_extension_dir(data_dir)
                self.assertEqual(resolved, os.path.join(data_dir, "browser_extension"))
                self.assertTrue(os.path.isfile(os.path.join(resolved, "manifest.json")))

    def test_extension_prompt_dismissed_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = StateStorage(tmp)
            s = AppSettings(default_save_dir=tmp, extension_prompt_dismissed=True)
            storage.save_settings(s)
            loaded = storage.load_settings(tmp)
            self.assertTrue(loaded.extension_prompt_dismissed)


if __name__ == "__main__":
    unittest.main()
