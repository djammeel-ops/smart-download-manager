"""Entry point for Smart Download Manager."""

from __future__ import annotations

import ctypes
import os
import sys

from downloader.engine import DownloadManager
from downloader.storage import StateStorage
from ui.app import DownloadManagerApp


def _ensure_std_streams() -> None:
    """Redirect None stdout/stderr in windowed (.exe --noconsole) mode to devnull."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _focus_running_instance() -> bool:
    """If an instance is already running in the tray, bring it to front and return True."""
    import http.client
    from downloader.bridge import BRIDGE_HOST, BRIDGE_PORT

    try:
        conn = http.client.HTTPConnection(BRIDGE_HOST, BRIDGE_PORT, timeout=0.8)
        conn.request("POST", "/focus", headers={"X-DM-Client": "desktop"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status == 200
    except OSError:
        return False


def main() -> None:
    _ensure_std_streams()
    if _focus_running_instance():
        return
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "SmartDownloadManager.Desktop.App.1"
            )
        except Exception:
            pass
    app_data_dir = os.path.join(os.path.expanduser("~"), ".smart_download_manager")
    default_downloads = os.path.join(os.path.expanduser("~"), "Downloads")

    storage = StateStorage(app_data_dir)
    settings = storage.load_settings(default_downloads)
    manager = DownloadManager(storage=storage, settings=settings)

    app = DownloadManagerApp(manager)
    app.mainloop()


if __name__ == "__main__":
    main()
