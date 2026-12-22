"""Unit and integration tests for the download manager engine."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import tempfile
import threading
import time
import unittest

from downloader.engine import DownloadManager
from downloader.models import AppSettings, DownloadStatus
from downloader.storage import StateStorage


PAYLOAD = os.urandom(2560 * 1024)  # 2.5 MB (allows 4 x 512 KB+ segments)


class _RangeTestHandler(BaseHTTPRequestHandler):
    supports_ranges = True
    throttle_delay = 0.0

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        if self.supports_ranges:
            self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", 'attachment; filename="sample_file.bin"')
        self.end_headers()

    def do_GET(self) -> None:
        range_hdr = self.headers.get("Range")
        if self.supports_ranges and range_hdr and range_hdr.startswith("bytes="):
            spec = range_hdr.replace("bytes=", "").strip()
            start_s, end_s = spec.split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(PAYLOAD) - 1
            end = min(end, len(PAYLOAD) - 1)
            chunk = PAYLOAD[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(PAYLOAD)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self._write_throttled(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self._write_throttled(PAYLOAD)

    def _write_throttled(self, data: bytes) -> None:
        step = 32 * 1024
        for offset in range(0, len(data), step):
            if self.throttle_delay > 0:
                time.sleep(self.throttle_delay)
            try:
                self.wfile.write(data[offset : offset + step])
                self.wfile.flush()
            except OSError:
                break


class DownloadEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = os.path.join(self.tmp.name, "data")
        self.save_dir = os.path.join(self.tmp.name, "downloads")
        os.makedirs(self.save_dir, exist_ok=True)
        self.storage = StateStorage(self.data_dir)
        self.settings = AppSettings(default_save_dir=self.save_dir, segments_per_download=4)
        self.manager = DownloadManager(self.storage, self.settings)

    def tearDown(self) -> None:
        self.manager.shutdown()
        self.tmp.cleanup()

    def _start_server(self, supports_ranges: bool = True, throttle_delay: float = 0.0):
        class Handler(_RangeTestHandler):
            pass

        Handler.supports_ranges = supports_ranges
        Handler.throttle_delay = throttle_delay
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        return server

    def _wait_until(self, predicate, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def test_segmented_download_completes_and_matches_bytes(self) -> None:
        server = self._start_server(supports_ranges=True)
        try:
            url = f"http://127.0.0.1:{server.server_port}/test.bin"
            task = self.manager.add_download(url)
            self.assertEqual(task.filename, "sample_file.bin")
            self.assertTrue(task.supports_ranges)
            self.assertEqual(len(task.segments), 4)

            done = self._wait_until(
                lambda: self.manager.get_task(task.id).status == DownloadStatus.COMPLETED
            )
            self.assertTrue(done, "Segmented download did not complete in time")

            with open(task.file_path, "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
        finally:
            server.shutdown()
            server.server_close()

    def test_single_stream_fallback_when_no_ranges(self) -> None:
        server = self._start_server(supports_ranges=False)
        try:
            url = f"http://127.0.0.1:{server.server_port}/fallback.bin"
            task = self.manager.add_download(url)
            self.assertFalse(task.supports_ranges)
            self.assertEqual(len(task.segments), 1)

            done = self._wait_until(
                lambda: self.manager.get_task(task.id).status == DownloadStatus.COMPLETED
            )
            self.assertTrue(done)
            with open(task.file_path, "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
        finally:
            server.shutdown()
            server.server_close()

    def test_pause_and_resume_completes_intact(self) -> None:
        server = self._start_server(supports_ranges=True, throttle_delay=0.02)
        try:
            url = f"http://127.0.0.1:{server.server_port}/pause_test.bin"
            task = self.manager.add_download(url)

            started = self._wait_until(lambda: self.manager.get_task(task.id).downloaded_size > 0)
            self.assertTrue(started)

            self.manager.pause_task(task.id)
            paused = self._wait_until(
                lambda: self.manager.get_task(task.id).status == DownloadStatus.PAUSED
            )
            self.assertTrue(paused)

            self.manager.resume_task(task.id)
            done = self._wait_until(
                lambda: self.manager.get_task(task.id).status == DownloadStatus.COMPLETED,
                timeout=15.0,
            )
            self.assertTrue(done)
            with open(task.file_path, "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
