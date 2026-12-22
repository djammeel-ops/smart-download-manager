"""JSON persistence for download tasks and application settings."""

from __future__ import annotations

import json
import os
import threading

from .models import AppSettings, DownloadTask


class StateStorage:
    """Thread-safe atomic JSON storage for tasks and settings."""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = data_dir
        os.makedirs(self.data_dir, exist_ok=True)
        self.tasks_path = os.path.join(self.data_dir, "downloads.json")
        self.settings_path = os.path.join(self.data_dir, "settings.json")
        self._lock = threading.Lock()

    def _atomic_write_json(self, path: str, payload: object) -> None:
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)

    def load_tasks(self) -> list[DownloadTask]:
        with self._lock:
            if not os.path.exists(self.tasks_path):
                return []
            try:
                with open(self.tasks_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                return [DownloadTask.from_dict(item) for item in raw]
            except Exception:
                return []

    def save_tasks(self, tasks: list[DownloadTask]) -> None:
        with self._lock:
            payload = [t.to_dict() for t in tasks]
            self._atomic_write_json(self.tasks_path, payload)

    def load_settings(self, fallback_download_dir: str) -> AppSettings:
        with self._lock:
            if not os.path.exists(self.settings_path):
                return AppSettings(default_save_dir=fallback_download_dir)
            try:
                with open(self.settings_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                return AppSettings.from_dict(raw, fallback_download_dir)
            except Exception:
                return AppSettings(default_save_dir=fallback_download_dir)

    def save_settings(self, settings: AppSettings) -> None:
        with self._lock:
            self._atomic_write_json(self.settings_path, settings.to_dict())
