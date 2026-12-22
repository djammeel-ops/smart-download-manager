"""Entry point for Smart Download Manager."""

from __future__ import annotations

import os

from downloader.engine import DownloadManager
from downloader.storage import StateStorage
from ui.app import DownloadManagerApp


def main() -> None:
    app_data_dir = os.path.join(os.path.expanduser("~"), ".smart_download_manager")
    default_downloads = os.path.join(os.path.expanduser("~"), "Downloads")

    storage = StateStorage(app_data_dir)
    settings = storage.load_settings(default_downloads)
    manager = DownloadManager(storage=storage, settings=settings)

    app = DownloadManagerApp(manager)
    app.mainloop()


if __name__ == "__main__":
    main()
