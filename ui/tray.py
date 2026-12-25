"""System-tray icon with menu and Windows toast notifications (via pystray)."""

from __future__ import annotations

import os
import sys
from typing import Callable


def _resolve_tray_icon_path() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for rel in (
        os.path.join("ui", "assets", "icon256.png"),
        os.path.join("browser_extension", "icons", "icon128.png"),
    ):
        candidate = os.path.join(base, rel)
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(base, "ui", "assets", "icon256.png")


ICON_PATH = _resolve_tray_icon_path()


class TrayIcon:
    """Wraps a pystray icon. Callbacks run on the tray thread — marshal to Tk yourself."""

    def __init__(
        self,
        on_show: Callable[[], None],
        on_add: Callable[[], None],
        on_pause_all: Callable[[], None],
        on_resume_all: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        import pystray
        from PIL import Image

        try:
            image = Image.open(ICON_PATH)
        except OSError:
            image = Image.new("RGB", (64, 64), "#16a34a")

        def item(text: str, cb: Callable[[], None], default: bool = False):
            return pystray.MenuItem(text, lambda _icon, _item: cb(), default=default)

        menu = pystray.Menu(
            item("إظهار النافذة", on_show, default=True),
            item("+ إضافة رابط", on_add),
            pystray.Menu.SEPARATOR,
            item("إيقاف الكل", on_pause_all),
            item("استئناف الكل", on_resume_all),
            pystray.Menu.SEPARATOR,
            item("خروج", on_quit),
        )
        self._icon = pystray.Icon("smart_download_manager", image, "مدير التحميل الذكي", menu)

    def start(self) -> None:
        self._icon.run_detached()

    def set_tooltip(self, text: str) -> None:
        try:
            self._icon.title = text[:120]
        except Exception:
            pass

    def notify(self, title: str, message: str) -> None:
        try:
            self._icon.notify(message[:250], title[:60])
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self._icon.stop()
        except Exception:
            pass


def create_tray(**callbacks: Callable[[], None]) -> TrayIcon | None:
    """Create and start the tray icon, or return None if unavailable."""
    try:
        tray = TrayIcon(**callbacks)
        tray.start()
        return tray
    except Exception:
        return None
