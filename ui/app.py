"""Modern CustomTkinter desktop UI for the download manager."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk

from downloader.engine import DownloadManager
from downloader.models import AppSettings, DownloadStatus, DownloadTask
from downloader.utils import (
    format_bytes,
    format_eta,
    format_speed,
    is_valid_http_url,
    parse_curl_or_headers,
    resolve_extension_dir,
)


STATUS_LABELS: dict[DownloadStatus, tuple[str, str]] = {
    DownloadStatus.DOWNLOADING: ("جاري التحميل", "#1f6aa5"),
    DownloadStatus.QUEUED: ("في الانتظار", "#d97706"),
    DownloadStatus.PAUSED: ("متوقف مؤقتاً", "#6b7280"),
    DownloadStatus.COMPLETED: ("مكتمل", "#16a34a"),
    DownloadStatus.FAILED: ("فشل", "#dc2626"),
    DownloadStatus.CANCELLED: ("ملغى", "#4b5563"),
}


def _app_ico_path() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "ui", "assets", "app.ico")


def _apply_window_icon(window: tk.Misc) -> None:
    """Apply app.ico to main window & CTkToplevels (re-asserting after CTk's 200ms override)."""
    ico = _app_ico_path()
    if not os.path.isfile(ico):
        return

    def _set() -> None:
        try:
            if window.winfo_exists():
                window.wm_iconbitmap(ico)
        except Exception:
            pass

    _set()
    window.after(260, _set)


class AddDownloadDialog(ctk.CTkToplevel):
    """Modal dialog for adding a new download URL."""

    def __init__(
        self,
        parent: DownloadManagerApp,
        manager: DownloadManager,
        initial_url: str = "",
    ) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.manager = manager
        self.title("إضافة تحميل جديد")
        self.geometry("620x500")
        self.resizable(False, False)
        self.transient(parent)
        _apply_window_icon(self)
        self.grab_set()

        self.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(self, text="رابط التحميل (URL):", font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=20, pady=(18, 4)
        )

        self.url_var = tk.StringVar(value=initial_url)
        self.url_entry = ctk.CTkEntry(
            self, textvariable=self.url_var, placeholder_text="https://example.com/file.zip"
        )
        self.url_entry.grid(row=1, column=0, columnspan=2, sticky="ew", padx=(20, 8), pady=4)

        self.probe_btn = ctk.CTkButton(self, text="فحص الرابط", width=100, command=self._probe_url)
        self.probe_btn.grid(row=1, column=2, padx=(0, 20), pady=4)

        self.probe_status_var = tk.StringVar(value="")
        self.probe_status_label = ctk.CTkLabel(
            self, textvariable=self.probe_status_var, text_color="#9ca3af", font=ctk.CTkFont(size=12)
        )
        self.probe_status_label.grid(row=2, column=0, columnspan=3, sticky="w", padx=20, pady=(0, 8))

        ctk.CTkLabel(self, text="اسم الملف:", font=ctk.CTkFont(size=13)).grid(
            row=3, column=0, sticky="w", padx=20, pady=6
        )
        self.filename_var = tk.StringVar(value="")
        self.filename_entry = ctk.CTkEntry(
            self, textvariable=self.filename_var, placeholder_text="تلقائي من الرابط"
        )
        self.filename_entry.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(8, 20), pady=6)

        ctk.CTkLabel(self, text="مجلد الحفظ:", font=ctk.CTkFont(size=13)).grid(
            row=4, column=0, sticky="w", padx=20, pady=6
        )
        self.save_dir_var = tk.StringVar(value=self.manager.settings.default_save_dir)
        self.dir_entry = ctk.CTkEntry(self, textvariable=self.save_dir_var)
        self.dir_entry.grid(row=4, column=1, sticky="ew", padx=(8, 8), pady=6)
        ctk.CTkButton(self, text="تصفح...", width=100, command=self._choose_dir).grid(
            row=4, column=2, padx=(0, 20), pady=6
        )

        ctk.CTkLabel(self, text="عدد الأجزاء (Threads):", font=ctk.CTkFont(size=13)).grid(
            row=5, column=0, sticky="w", padx=20, pady=6
        )
        self.segments_var = tk.StringVar(value=str(self.manager.settings.segments_per_download))
        self.segments_menu = ctk.CTkOptionMenu(
            self, variable=self.segments_var, values=["1", "2", "4", "8", "16"]
        )
        self.segments_menu.grid(row=5, column=1, sticky="w", padx=(8, 20), pady=6)

        from downloader.media import MEDIA_FORMATS

        self._format_labels = {label: key for key, label in MEDIA_FORMATS.items()}
        self.quality_var = tk.StringVar(value=MEDIA_FORMATS["best"])
        ctk.CTkOptionMenu(
            self, variable=self.quality_var, values=list(MEDIA_FORMATS.values()), width=150
        ).grid(row=5, column=1, columnspan=2, sticky="e", padx=(8, 20), pady=6)

        ctk.CTkLabel(
            self,
            text="اختياري — رؤوس HTTP / Cookies أو أمر cURL (للروابط المحمية):",
            font=ctk.CTkFont(size=12),
        ).grid(row=6, column=0, columnspan=3, sticky="w", padx=20, pady=(8, 2))

        self.headers_box = ctk.CTkTextbox(self, height=78)
        self.headers_box.grid(row=7, column=0, columnspan=3, sticky="ew", padx=20, pady=(0, 6))

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.grid(row=8, column=0, columnspan=3, sticky="ew", padx=20, pady=(12, 16))
        btn_frame.grid_columnconfigure((0, 1, 2), weight=1)

        ctk.CTkButton(
            btn_frame,
            text="إلغاء",
            fg_color="#4b5563",
            hover_color="#374151",
            command=self.destroy,
        ).grid(row=0, column=0, padx=6, sticky="ew")

        ctk.CTkButton(
            btn_frame,
            text="إضافة متوقفاً",
            fg_color="#6b7280",
            hover_color="#4b5563",
            command=lambda: self._submit(start_immediately=False),
        ).grid(row=0, column=1, padx=6, sticky="ew")

        self.start_btn = ctk.CTkButton(
            btn_frame,
            text="بدء التحميل الآن",
            fg_color="#16a34a",
            hover_color="#15803d",
            command=lambda: self._submit(start_immediately=True),
        )
        self.start_btn.grid(row=0, column=2, padx=6, sticky="ew")

        self.url_entry.focus_set()
        if initial_url and is_valid_http_url(initial_url):
            self._probe_url()

    def _choose_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.save_dir_var.get())
        if chosen:
            self.save_dir_var.set(chosen)

    def _extract_url_and_headers(self) -> tuple[str, dict[str, str]]:
        raw_headers = self.headers_box.get("1.0", "end").strip()
        curl_url, parsed_headers = parse_curl_or_headers(raw_headers)
        url = self.url_var.get().strip()
        if not url and curl_url:
            url = curl_url
            self.url_var.set(url)
        return url, parsed_headers

    def _probe_url(self) -> None:
        url, custom_headers = self._extract_url_and_headers()
        if not is_valid_http_url(url):
            self.probe_status_var.set("الرجاء إدخال رابط HTTP/HTTPS صحيح.")
            return
        self.probe_btn.configure(state="disabled")
        self.probe_status_var.set("جاري فحص الرابط...")

        def _worker() -> None:
            try:
                from downloader.media import is_media_url, probe_media

                if is_media_url(url):
                    fmt = self._format_labels.get(self.quality_var.get(), "best")
                    info = probe_media(url, fmt)
                    size_str = format_bytes(info.estimated_size) if info.estimated_size else "حجم تقريبي غير معروف"

                    def _apply_media() -> None:
                        if not self.winfo_exists():
                            return
                        self.filename_var.set(info.filename)
                        self.probe_status_var.set(f"🎬 فيديو: {info.title[:50]} | {size_str}")
                        self.probe_btn.configure(state="normal")

                    self.after(0, _apply_media)
                    return

                meta = self.manager.probe_url(url, custom_headers=custom_headers)
                if meta.is_html_login:
                    self.after(
                        0,
                        lambda: (
                            self.probe_status_var.set(
                                "تحذير: الرابط يوجه إلى صفحة تسجيل دخول! الصق أمر cURL أو Cookies."
                            ),
                            self.probe_btn.configure(state="normal"),
                        )
                        if self.winfo_exists()
                        else None,
                    )
                    return

                size_str = format_bytes(meta.total_size) if meta.total_size > 0 else "حجم غير معروف"
                range_str = "يدعم الاستئناف" if meta.supports_ranges else "لا يدعم التجزئة"

                def _apply() -> None:
                    if not self.winfo_exists():
                        return
                    if not self.filename_var.get().strip():
                        self.filename_var.set(meta.filename)
                    self.probe_status_var.set(f"الحجم: {size_str} | {range_str}")
                    self.probe_btn.configure(state="normal")

                self.after(0, _apply)
            except Exception as exc:
                self.after(
                    0,
                    lambda: (
                        self.probe_status_var.set(f"تعذر الفحص: {exc}"),
                        self.probe_btn.configure(state="normal"),
                    )
                    if self.winfo_exists()
                    else None,
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _submit(self, start_immediately: bool) -> None:
        url, custom_headers = self._extract_url_and_headers()
        if not is_valid_http_url(url):
            messagebox.showerror("خطأ", "الرجاء إدخال رابط HTTP أو HTTPS صحيح.", parent=self)
            return

        save_dir = self.save_dir_var.get().strip() or self.manager.settings.default_save_dir
        # Leaving the default folder lets the engine auto-sort into category sub-folders.
        save_dir_arg = None if os.path.normcase(os.path.abspath(save_dir)) == os.path.normcase(
            os.path.abspath(self.manager.settings.default_save_dir)
        ) else save_dir
        filename = self.filename_var.get().strip() or None
        num_segments = int(self.segments_var.get())
        media_format = self._format_labels.get(self.quality_var.get(), "best")

        self.start_btn.configure(state="disabled")
        self.probe_status_var.set("جاري إضافة التحميل...")

        def _add_worker() -> None:
            try:
                self.manager.add_download(
                    url=url,
                    save_dir=save_dir_arg,
                    filename=filename,
                    num_segments=num_segments,
                    start_immediately=start_immediately,
                    headers=custom_headers,
                    media_format=media_format,
                )
                self.after(0, lambda: self.destroy() if self.winfo_exists() else None)
            except Exception as exc:
                self.after(
                    0,
                    lambda: (
                        messagebox.showerror("خطأ", f"تعذر بدء التحميل:\n{exc}", parent=self),
                        self.start_btn.configure(state="normal"),
                    )
                    if self.winfo_exists()
                    else None,
                )

        threading.Thread(target=_add_worker, daemon=True).start()


class SettingsDialog(ctk.CTkToplevel):
    """Modal dialog for configuring application preferences."""

    def __init__(self, parent: DownloadManagerApp, manager: DownloadManager) -> None:
        super().__init__(parent)
        self.manager = manager
        self.title("إعدادات التطبيق")
        self.geometry("540x600")
        self.resizable(False, False)
        self.transient(parent)
        _apply_window_icon(self)
        self.grab_set()
        self.grid_columnconfigure(1, weight=1)

        s = manager.settings
        self._trusted = list(s.trusted_origins)

        ctk.CTkLabel(self, text="مجلد التحميل الافتراضي:").grid(
            row=0, column=0, sticky="w", padx=20, pady=(20, 8)
        )
        self.dir_var = tk.StringVar(value=s.default_save_dir)
        ctk.CTkEntry(self, textvariable=self.dir_var).grid(
            row=0, column=1, sticky="ew", padx=(8, 8), pady=(20, 8)
        )
        ctk.CTkButton(self, text="تصفح", width=70, command=self._choose_dir).grid(
            row=0, column=2, padx=(0, 20), pady=(20, 8)
        )

        ctk.CTkLabel(self, text="الحد الأقصى للتحميلات المتزامنة:").grid(
            row=1, column=0, sticky="w", padx=20, pady=8
        )
        self.concurrent_var = tk.StringVar(value=str(s.max_concurrent_downloads))
        ctk.CTkOptionMenu(
            self, variable=self.concurrent_var, values=["1", "2", "3", "4", "5", "8"]
        ).grid(row=1, column=1, sticky="w", padx=8, pady=8)

        ctk.CTkLabel(self, text="عدد الأجزاء الافتراضي لكل ملف:").grid(
            row=2, column=0, sticky="w", padx=20, pady=8
        )
        self.segments_var = tk.StringVar(value=str(s.segments_per_download))
        ctk.CTkOptionMenu(
            self, variable=self.segments_var, values=["1", "2", "4", "8", "16"]
        ).grid(row=2, column=1, sticky="w", padx=8, pady=8)

        ctk.CTkLabel(self, text="المظهر:").grid(row=3, column=0, sticky="w", padx=20, pady=8)
        self.theme_var = tk.StringVar(value=s.appearance_mode)
        ctk.CTkOptionMenu(
            self, variable=self.theme_var, values=["Dark", "Light", "System"]
        ).grid(row=3, column=1, sticky="w", padx=8, pady=8)

        ctk.CTkLabel(self, text="حد السرعة (KB/s، 0 = بدون حد):").grid(
            row=4, column=0, sticky="w", padx=20, pady=8
        )
        self.speed_var = tk.StringVar(value=str(s.speed_limit_kbps))
        ctk.CTkEntry(self, textvariable=self.speed_var, width=120).grid(
            row=4, column=1, sticky="w", padx=8, pady=8
        )

        ctk.CTkLabel(self, text="إعادة المحاولة عند انقطاع الشبكة:").grid(
            row=5, column=0, sticky="w", padx=20, pady=8
        )
        self.retries_var = tk.StringVar(value=str(s.max_retries))
        ctk.CTkOptionMenu(
            self, variable=self.retries_var, values=["0", "3", "5", "10", "20", "50"]
        ).grid(row=5, column=1, sticky="w", padx=8, pady=8)

        self.categorize_var = tk.BooleanVar(value=s.auto_categorize)
        ctk.CTkSwitch(
            self,
            text="ترتيب الملفات تلقائياً في مجلدات (فيديو، موسيقى، برامج...)",
            variable=self.categorize_var,
        ).grid(row=6, column=0, columnspan=3, sticky="w", padx=20, pady=6)

        self.tray_var = tk.BooleanVar(value=s.minimize_to_tray)
        ctk.CTkSwitch(
            self, text="عند الإغلاق: الاستمرار في الخلفية (أيقونة بجانب الساعة)", variable=self.tray_var
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=20, pady=6)

        self.notify_var = tk.BooleanVar(value=s.notifications)
        ctk.CTkSwitch(
            self, text="إشعارات Windows عند اكتمال أو فشل التحميل", variable=self.notify_var
        ).grid(row=8, column=0, columnspan=3, sticky="w", padx=20, pady=6)

        self.unpair_btn = ctk.CTkButton(
            self,
            text=f"إلغاء ربط إضافات المتصفح ({len(self._trusted)})",
            fg_color="#7c2d12",
            hover_color="#9a3412",
            command=self._unpair,
            state="normal" if self._trusted else "disabled",
        )
        self.unpair_btn.grid(row=9, column=0, columnspan=3, sticky="w", padx=20, pady=(10, 4))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=10, column=0, columnspan=3, sticky="ew", padx=20, pady=(20, 16))
        btn_row.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(btn_row, text="إلغاء", fg_color="#4b5563", command=self.destroy).grid(
            row=0, column=0, padx=6, sticky="ew"
        )
        ctk.CTkButton(btn_row, text="حفظ الإعدادات", command=self._save).grid(
            row=0, column=1, padx=6, sticky="ew"
        )

    def _choose_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get())
        if chosen:
            self.dir_var.set(chosen)

    def _unpair(self) -> None:
        self._trusted = []
        self.unpair_btn.configure(text="إلغاء ربط إضافات المتصفح (0)", state="disabled")

    def _save(self) -> None:
        import dataclasses

        try:
            speed = max(0, int(float(self.speed_var.get().strip() or "0")))
        except ValueError:
            messagebox.showerror("خطأ", "حد السرعة يجب أن يكون رقماً (KB/s).", parent=self)
            return
        new_settings = dataclasses.replace(
            self.manager.settings,
            default_save_dir=self.dir_var.get().strip() or self.manager.settings.default_save_dir,
            max_concurrent_downloads=int(self.concurrent_var.get()),
            segments_per_download=int(self.segments_var.get()),
            appearance_mode=self.theme_var.get(),
            speed_limit_kbps=speed,
            max_retries=int(self.retries_var.get()),
            auto_categorize=bool(self.categorize_var.get()),
            minimize_to_tray=bool(self.tray_var.get()),
            notifications=bool(self.notify_var.get()),
            trusted_origins=list(self._trusted),
        )
        ctk.set_appearance_mode(new_settings.appearance_mode)
        self.manager.update_settings(new_settings)
        self.destroy()


class ExtensionOnboardingDialog(ctk.CTkToplevel):
    """Guides the user to install & connect the Chrome/Edge extension on a new PC."""

    def __init__(
        self,
        parent: DownloadManagerApp,
        manager: DownloadManager,
        auto_prompt: bool = False,
    ) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.manager = manager
        self.auto_prompt = auto_prompt
        self.ext_dir = resolve_extension_dir(manager.storage.data_dir)

        self.title("ربط المتصفح وتفعيل زر التحميل في يوتيوب")
        self.geometry("600x430")
        self.resizable(False, False)
        self.transient(parent)
        _apply_window_icon(self)
        self.after(250, lambda: self.grab_set() if self.winfo_exists() else None)
        self.grid_columnconfigure(0, weight=1)

        header = (
            "🌐 لم يتم ربط إضافة المتصفح على هذا الحاسوب بعد!"
            if auto_prompt
            else "🌐 تثبيت وربط إضافة المتصفح (Chrome / Edge)"
        )
        ctk.CTkLabel(
            self, text=header, font=ctk.CTkFont(size=16, weight="bold"), anchor="w"
        ).grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 4))

        ctk.CTkLabel(
            self,
            text=(
                "ثبّت الإضافة خلال أقل من دقيقة لتفعيل زر «⬇ تحميل» داخل يوتيوب "
                "والتقاط التحميلات تلقائياً من المتصفح:"
            ),
            text_color="#9ca3af",
            font=ctk.CTkFont(size=12),
            justify="left",
            wraplength=555,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=22, pady=(0, 10))

        steps_box = ctk.CTkFrame(self, corner_radius=10)
        steps_box.grid(row=2, column=0, sticky="ew", padx=22, pady=4)
        steps_box.grid_columnconfigure(0, weight=1)

        steps_text = (
            "1️⃣ افتح صفحة الإضافات في متصفحك عبر لصق الرابط في شريط العنوان:\n"
            "     • في Chrome:   chrome://extensions\n"
            "     • في Edge:       edge://extensions\n"
            "2️⃣ فعّل خيار «وضع مطوّر البرامج» (Developer mode).\n"
            "3️⃣ اضغط «تحميل إضافة تم فك حزمتها» (Load unpacked)، ثم الصق المسار (Ctrl+V) واختر المجلد."
        )
        ctk.CTkLabel(
            steps_box,
            text=steps_text,
            font=ctk.CTkFont(size=13),
            justify="left",
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=12)

        url_btns = ctk.CTkFrame(self, fg_color="transparent")
        url_btns.grid(row=3, column=0, sticky="ew", padx=22, pady=(8, 4))
        url_btns.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(
            url_btns,
            text="📋 نسخ chrome://extensions",
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=lambda: self._copy_text("chrome://extensions", "تم نسخ رابط Chrome — الصقه في شريط العنوان"),
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")

        ctk.CTkButton(
            url_btns,
            text="📋 نسخ edge://extensions",
            fg_color="#0284c7",
            hover_color="#0369a1",
            command=lambda: self._copy_text("edge://extensions", "تم نسخ رابط Edge — الصقه في شريط العنوان"),
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

        path_row = ctk.CTkFrame(self, fg_color="transparent")
        path_row.grid(row=4, column=0, sticky="ew", padx=22, pady=(6, 4))
        path_row.grid_columnconfigure(0, weight=1)

        path_entry = ctk.CTkEntry(path_row)
        path_entry.insert(0, self.ext_dir)
        path_entry.configure(state="readonly")
        path_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        ctk.CTkButton(
            path_row,
            text="📂 نسخ المسار وفتح المجلد",
            fg_color="#16a34a",
            hover_color="#15803d",
            width=190,
            command=self._open_and_copy_folder,
        ).grid(row=0, column=1)

        self.feedback_var = tk.StringVar(value="")
        ctk.CTkLabel(
            self,
            textvariable=self.feedback_var,
            text_color="#22c55e",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=5, column=0, sticky="w", padx=22, pady=(2, 4))

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=6, column=0, sticky="ew", padx=22, pady=(6, 14))
        footer.grid_columnconfigure(0, weight=1)

        self.dismiss_var = tk.BooleanVar(value=manager.settings.extension_prompt_dismissed)
        ctk.CTkCheckBox(
            footer,
            text="عدم اقتراح تثبيت الإضافة تلقائياً عند بدء التشغيل",
            variable=self.dismiss_var,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            footer,
            text="لاحقاً" if auto_prompt else "إغلاق",
            width=110,
            fg_color="#4b5563",
            hover_color="#374151",
            command=self._close,
        ).grid(row=0, column=1, sticky="e")

        self.protocol("WM_DELETE_WINDOW", self._close)

    def _copy_text(self, value: str, feedback: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(value)
        self.feedback_var.set(f"✅ {feedback}")

    def _open_and_copy_folder(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.ext_dir)
        self.feedback_var.set("✅ تم نسخ مسار المجلد وفتحه — اختره من المتصفح (أو الصق المسار بـ Ctrl+V)")
        if sys.platform == "win32" and os.path.isdir(self.ext_dir):
            os.startfile(self.ext_dir)

    def _close(self) -> None:
        import dataclasses

        want_dismiss = bool(self.dismiss_var.get())
        if want_dismiss != self.manager.settings.extension_prompt_dismissed:
            new_settings = dataclasses.replace(
                self.manager.settings, extension_prompt_dismissed=want_dismiss
            )
            self.manager.update_settings(new_settings)
        self.destroy()


class DownloadCard(ctk.CTkFrame):
    """Visual card representing a single download task."""

    def __init__(self, master: ctk.CTkScrollableFrame, manager: DownloadManager, task: DownloadTask) -> None:
        super().__init__(master, corner_radius=10)
        self.manager = manager
        self.task_id = task.id

        self.grid_columnconfigure(0, weight=1)

        # Row 0: Title + status badge
        top_row = ctk.CTkFrame(self, fg_color="transparent")
        top_row.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 2))
        top_row.grid_columnconfigure(0, weight=1)

        self.title_label = ctk.CTkLabel(
            top_row, text=task.filename, font=ctk.CTkFont(size=14, weight="bold"), anchor="w"
        )
        self.title_label.grid(row=0, column=0, sticky="w")

        self.status_badge = ctk.CTkLabel(
            top_row,
            text="",
            corner_radius=6,
            padx=8,
            pady=2,
            text_color="white",
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.status_badge.grid(row=0, column=1, sticky="e", padx=(8, 0))

        # Row 1: URL subtitle
        self.url_label = ctk.CTkLabel(
            self, text="", text_color="#9ca3af", font=ctk.CTkFont(size=11), anchor="w"
        )
        self.url_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 6))

        # Row 2: Progress bar
        self.progress_bar = ctk.CTkProgressBar(self, height=10)
        self.progress_bar.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 6))

        # Row 3: Metrics + Action buttons
        bottom_row = ctk.CTkFrame(self, fg_color="transparent")
        bottom_row.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 10))
        bottom_row.grid_columnconfigure(0, weight=1)

        self.metrics_label = ctk.CTkLabel(
            bottom_row, text="", font=ctk.CTkFont(size=12), anchor="w"
        )
        self.metrics_label.grid(row=0, column=0, sticky="w")

        actions = ctk.CTkFrame(bottom_row, fg_color="transparent")
        actions.grid(row=0, column=1, sticky="e")

        self.toggle_btn = ctk.CTkButton(actions, text="إيقاف", width=80, height=28, command=self._toggle)
        self.toggle_btn.pack(side="left", padx=4)

        self.folder_btn = ctk.CTkButton(
            actions,
            text="المجلد",
            width=70,
            height=28,
            fg_color="#4b5563",
            hover_color="#374151",
            command=self._open_folder,
        )
        self.folder_btn.pack(side="left", padx=4)

        self.remove_btn = ctk.CTkButton(
            actions,
            text="حذف",
            width=64,
            height=28,
            fg_color="#b91c1c",
            hover_color="#991b1b",
            command=self._remove,
        )
        self.remove_btn.pack(side="left", padx=(4, 0))

        self.update_task(task)

    def update_task(self, task: DownloadTask) -> None:
        self.title_label.configure(text=task.filename)
        short_url = task.url if len(task.url) <= 85 else f"{task.url[:82]}..."
        self.url_label.configure(text=short_url)

        label_text, badge_color = STATUS_LABELS[task.status]
        self.status_badge.configure(text=label_text, fg_color=badge_color)

        self.progress_bar.set(task.progress)
        pct = task.progress * 100.0
        dl_str = format_bytes(task.downloaded_size)
        total_str = format_bytes(task.total_size) if task.total_size > 0 else "غير معروف"

        if task.status == DownloadStatus.DOWNLOADING:
            tail = "فيديو" if task.kind == "media" else f"{len(task.segments)} أجزاء"
            retry_note = f"  •  {task.error_message}" if task.error_message else ""
            metrics = (
                f"{dl_str} / {total_str} ({pct:.1f}%)  •  "
                f"{format_speed(task.speed_bps)}  •  "
                f"المتبقي: {format_eta(task.eta_seconds)}  •  "
                f"{tail}{retry_note}"
            )
            self.toggle_btn.configure(text="إيقاف", state="normal", fg_color="#d97706")
        elif task.status == DownloadStatus.QUEUED:
            metrics = f"{dl_str} / {total_str} ({pct:.1f}%)  •  في قائمة الانتظار"
            self.toggle_btn.configure(text="إيقاف", state="normal", fg_color="#d97706")
        elif task.status in (DownloadStatus.PAUSED, DownloadStatus.FAILED):
            err = f"  •  {task.error_message}" if task.error_message else ""
            metrics = f"{dl_str} / {total_str} ({pct:.1f}%){err}"
            self.toggle_btn.configure(text="استئناف", state="normal", fg_color="#16a34a")
        elif task.status == DownloadStatus.COMPLETED:
            metrics = f"{total_str}  •  تم التحميل بنجاح"
            self.toggle_btn.configure(text="مكتمل", state="disabled", fg_color="#374151")
        else:
            metrics = f"{dl_str} / {total_str}  •  ملغى"
            self.toggle_btn.configure(text="ملغى", state="disabled", fg_color="#374151")

        self.metrics_label.configure(text=metrics)

    def _toggle(self) -> None:
        task = self.manager.get_task(self.task_id)
        if not task:
            return
        if task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED):
            self.manager.pause_task(self.task_id)
        elif task.status in (DownloadStatus.PAUSED, DownloadStatus.FAILED):
            self.manager.resume_task(self.task_id)

    def _open_folder(self) -> None:
        task = self.manager.get_task(self.task_id)
        if not task:
            return
        target = task.file_path if os.path.exists(task.file_path) else task.save_dir
        if sys.platform == "win32":
            if os.path.isfile(target):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
            else:
                os.startfile(task.save_dir)
        else:
            subprocess.Popen(["xdg-open", task.save_dir])

    def _remove(self) -> None:
        self.manager.remove_task(self.task_id)


class DownloadManagerApp(ctk.CTk):
    """Main application window."""

    def __init__(self, manager: DownloadManager) -> None:
        super().__init__()
        self.manager = manager
        ctk.set_appearance_mode(manager.settings.appearance_mode)
        ctk.set_default_color_theme("blue")

        self.title("مدير التحميل الذكي — Smart Download Manager")
        self.geometry("920x620")
        self.minsize(760, 480)
        _apply_window_icon(self)

        self._dirty = False
        self._cards: dict[str, DownloadCard] = {}
        self._last_clipboard = ""
        self._filter_mode = "all"
        self._closing = False
        self._ext_dialog: ExtensionOnboardingDialog | None = None

        self.manager.on_tasks_changed = self._mark_dirty

        import queue

        self._ui_events: queue.Queue = queue.Queue()
        self._pair_lock = threading.Lock()
        self._pending_pairs: dict[str, dict] = {}
        self._last_status: dict[str, DownloadStatus] = {t.id: t.status for t in manager.get_tasks()}
        self._recent_browser_urls: dict[tuple[str, str], float] = {}
        self._tray_hint_shown = False
        self.bridge = None
        self._bridge_status = "إضافة المتصفح: غير متصلة (المنفذ مشغول)"
        try:
            from downloader.bridge import BrowserBridge

            self.bridge = BrowserBridge(
                on_add=self._on_browser_add,
                is_trusted=self._is_trusted_origin,
                request_pairing=self._request_pairing,
                on_focus=lambda: self._ui_events.put(("focus", None)),
            )
            self.bridge.start()
            self._bridge_status = f"🔗 جاهز لاستقبال الروابط من المتصفح (المنفذ {self.bridge.port})"
        except OSError:
            pass

        from ui.tray import create_tray

        self.tray = create_tray(
            on_show=lambda: self._ui_events.put(("focus", None)),
            on_add=lambda: self._ui_events.put(("add", None)),
            on_pause_all=self.manager.pause_all,
            on_resume_all=self.manager.resume_all,
            on_quit=lambda: self._ui_events.put(("quit", None)),
        )

        self._build_ui()
        self._refresh_list()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.after(250, self._ui_tick)
        self.after(900, self._maybe_suggest_extension)
        self.after(1200, self._clipboard_tick)

    def _on_browser_add(self, payload: dict) -> None:
        """Called from the bridge server thread when the extension sends a link."""
        import time

        url = str(payload.get("url") or "").strip()
        fmt = str(payload.get("media_format") or "best")
        now = time.monotonic()
        last = self._recent_browser_urls.get((url, fmt), 0.0)
        if now - last < 5.0:
            return
        self._recent_browser_urls[(url, fmt)] = now
        self._ui_events.put(("probing", url))

        def _worker() -> None:
            try:
                headers = {str(k): str(v) for k, v in (payload.get("headers") or {}).items() if v}
                task = self.manager.add_download(
                    url=payload["url"],
                    filename=payload.get("filename") or None,
                    headers=headers,
                    media_format=payload.get("media_format") or "best",
                )
                self._ui_events.put(("added", task.filename))
            except Exception as exc:
                self._ui_events.put(("error", f"{payload.get('url', '')}\n\n{exc}"))

        threading.Thread(target=_worker, daemon=True).start()
        self._ui_events.put(("focus", None))

    # ---- Browser extension pairing (called from bridge server threads) ----
    def _is_trusted_origin(self, origin: str) -> bool:
        return origin in self.manager.settings.trusted_origins

    def _request_pairing(self, origin: str) -> bool:
        with self._pair_lock:
            pending = self._pending_pairs.get(origin)
            if pending is None:
                pending = {"event": threading.Event(), "approved": False}
                self._pending_pairs[origin] = pending
                self._ui_events.put(("pair", origin))
        pending["event"].wait(timeout=120)
        return pending["approved"]

    def _handle_pair_request(self, origin: str) -> None:
        if self._ext_dialog is not None and self._ext_dialog.winfo_exists():
            self._ext_dialog.destroy()
            self._ext_dialog = None
        self._show_window()
        approved = messagebox.askyesno(
            "ربط إضافة المتصفح",
            "إضافة متصفح تطلب إرسال روابط إلى التطبيق:\n\n"
            f"{origin}\n\n"
            "وافق فقط إذا كانت هذه إضافة «مدير التحميل الذكي» وقد ضغطت للتو على تحميل.\n"
            "سيتم تذكّر الموافقة ولن يُطلب منك ذلك مجدداً.",
            parent=self,
        )
        if approved and origin not in self.manager.settings.trusted_origins:
            self.manager.settings.trusted_origins.append(origin)
            self.manager.update_settings(self.manager.settings)
        with self._pair_lock:
            pending = self._pending_pairs.pop(origin, None)
        if pending:
            pending["approved"] = approved
            pending["event"].set()

    def _show_window(self) -> None:
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(300, lambda: self.attributes("-topmost", False))

    def _notify_user(self, title: str, message: str) -> None:
        if self.tray and self.manager.settings.notifications:
            self.tray.notify(title, message)

    def _process_ui_events(self) -> None:
        while not self._ui_events.empty():
            kind, data = self._ui_events.get_nowait()
            if kind == "focus":
                self._show_window()
            elif kind == "probing":
                self.status_bar.configure(text=f"⏳ جاري فحص الرابط وإضافته: {data[:70]}...")
            elif kind == "added":
                self.status_bar.configure(text=f"✅ تمت إضافة: {data}")
            elif kind == "error":
                messagebox.showerror("تعذر إضافة التحميل", data, parent=self)
            elif kind == "pair":
                self._handle_pair_request(data)
            elif kind == "add":
                self._show_window()
                self._open_add_dialog()
            elif kind == "quit":
                self._quit()
                return

    def _maybe_suggest_extension(self) -> None:
        """On a new PC where no browser extension is paired yet, offer 1-click setup."""
        if self._closing or not self.winfo_exists():
            return
        s = self.manager.settings
        if not s.trusted_origins and not s.extension_prompt_dismissed:
            self._open_extension_guide(auto_prompt=True)

    def _open_extension_guide(self, auto_prompt: bool = False) -> None:
        if self._ext_dialog is not None and self._ext_dialog.winfo_exists():
            self._ext_dialog.lift()
            self._ext_dialog.focus_set()
            return
        self._ext_dialog = ExtensionOnboardingDialog(self, self.manager, auto_prompt=auto_prompt)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Top toolbar
        toolbar = ctk.CTkFrame(self, corner_radius=0)
        toolbar.grid(row=0, column=0, sticky="ew")

        ctk.CTkButton(
            toolbar,
            text="+ إضافة رابط",
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="#16a34a",
            hover_color="#15803d",
            command=self._open_add_dialog,
        ).pack(side="left", padx=(14, 6), pady=10)

        ctk.CTkButton(
            toolbar, text="إيقاف الكل", width=95, fg_color="#d97706", command=self.manager.pause_all
        ).pack(side="left", padx=4, pady=10)

        ctk.CTkButton(
            toolbar, text="استئناف الكل", width=105, command=self.manager.resume_all
        ).pack(side="left", padx=4, pady=10)

        ctk.CTkButton(
            toolbar,
            text="مسح المكتمل",
            width=105,
            fg_color="#4b5563",
            hover_color="#374151",
            command=self.manager.clear_completed,
        ).pack(side="left", padx=4, pady=10)

        ctk.CTkButton(
            toolbar,
            text="الإعدادات",
            width=90,
            fg_color="#374151",
            command=lambda: SettingsDialog(self, self.manager),
        ).pack(side="right", padx=(6, 14), pady=10)

        ctk.CTkButton(
            toolbar,
            text="🌐 إضافة المتصفح",
            width=120,
            fg_color="#7c3aed",
            hover_color="#6d28d9",
            command=self._open_extension_guide,
        ).pack(side="right", padx=4, pady=10)

        self.clipboard_var = tk.BooleanVar(value=self.manager.settings.clipboard_monitor)
        ctk.CTkSwitch(
            toolbar,
            text="مراقبة الحافظة",
            variable=self.clipboard_var,
            command=self._toggle_clipboard_monitor,
        ).pack(side="right", padx=10, pady=10)

        # Filter + Search bar
        filter_bar = ctk.CTkFrame(self, fg_color="transparent")
        filter_bar.grid(row=1, column=0, sticky="ew", padx=14, pady=(10, 6))
        filter_bar.grid_columnconfigure(1, weight=1)

        self.filter_seg = ctk.CTkSegmentedButton(
            filter_bar,
            values=["الكل", "نشط", "متوقف", "مكتمل", "فشل"],
            command=self._on_filter_change,
        )
        self.filter_seg.set("الكل")
        self.filter_seg.grid(row=0, column=0, sticky="w")

        self.search_var = tk.StringVar(value="")
        self.search_var.trace_add("write", lambda *_: self._mark_dirty())
        ctk.CTkEntry(
            filter_bar,
            textvariable=self.search_var,
            placeholder_text="بحث باسم الملف أو الرابط...",
            width=260,
        ).grid(row=0, column=1, sticky="e")

        # Scrollable list
        self.scroll_frame = ctk.CTkScrollableFrame(self, corner_radius=10)
        self.scroll_frame.grid(row=2, column=0, sticky="nsew", padx=14, pady=(0, 8))
        self.scroll_frame.grid_columnconfigure(0, weight=1)

        self.empty_label = ctk.CTkLabel(
            self.scroll_frame,
            text="لا توجد تحميلات حالياً. اضغط على «+ إضافة رابط» لبدء التحميل.",
            text_color="#9ca3af",
            font=ctk.CTkFont(size=14),
        )

        # Status bar
        self.status_bar = ctk.CTkLabel(
            self, text="", anchor="w", font=ctk.CTkFont(size=12), text_color="#9ca3af"
        )
        self.status_bar.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 8))

    def _mark_dirty(self) -> None:
        self._dirty = True

    def _ui_tick(self) -> None:
        if self._closing:
            return
        self._process_ui_events()
        if self._closing:
            return
        if self._dirty:
            self._dirty = False
            self._refresh_list()
        self.after(250, self._ui_tick)

    def _clipboard_tick(self) -> None:
        if self.clipboard_var.get():
            try:
                text = self.clipboard_get().strip()
                if text != self._last_clipboard and is_valid_http_url(text):
                    self._last_clipboard = text
                    if messagebox.askyesno(
                        "رابط جديد في الحافظة",
                        f"تم اكتشاف رابط تحميل:\n{text}\n\nهل تريد إضافته؟",
                        parent=self,
                    ):
                        AddDownloadDialog(self, self.manager, initial_url=text)
            except tk.TclError:
                pass
        self.after(1200, self._clipboard_tick)

    def _toggle_clipboard_monitor(self) -> None:
        self.manager.settings.clipboard_monitor = bool(self.clipboard_var.get())
        self.manager.update_settings(self.manager.settings)

    def _on_filter_change(self, value: str) -> None:
        mapping = {
            "الكل": "all",
            "نشط": "active",
            "متوقف": "paused",
            "مكتمل": "completed",
            "فشل": "failed",
        }
        self._filter_mode = mapping.get(value, "all")
        self._refresh_list()

    def _matches_filter(self, task: DownloadTask) -> bool:
        query = self.search_var.get().strip().lower()
        if query and query not in task.filename.lower() and query not in task.url.lower():
            return False
        if self._filter_mode == "active":
            return task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED)
        if self._filter_mode == "paused":
            return task.status == DownloadStatus.PAUSED
        if self._filter_mode == "completed":
            return task.status == DownloadStatus.COMPLETED
        if self._filter_mode == "failed":
            return task.status == DownloadStatus.FAILED
        return True

    def _refresh_list(self) -> None:
        all_tasks = self.manager.get_tasks()
        visible = [t for t in all_tasks if self._matches_filter(t)]
        visible_ids = [t.id for t in visible]

        # Remove cards no longer visible
        for tid in list(self._cards.keys()):
            if tid not in visible_ids:
                card = self._cards.pop(tid)
                card.destroy()

        if not visible:
            self.empty_label.grid(row=0, column=0, pady=60)
        else:
            self.empty_label.grid_forget()
            for idx, task in enumerate(visible):
                card = self._cards.get(task.id)
                if card is None:
                    card = DownloadCard(self.scroll_frame, self.manager, task)
                    self._cards[task.id] = card
                else:
                    card.update_task(task)
                card.grid(row=idx, column=0, sticky="ew", padx=4, pady=5)

        active_tasks = [t for t in all_tasks if t.status == DownloadStatus.DOWNLOADING]
        total_speed = sum(t.speed_bps for t in active_tasks)

        # Desktop notifications on status transitions
        for t in all_tasks:
            prev = self._last_status.get(t.id)
            if prev is not None and prev != t.status:
                if t.status == DownloadStatus.COMPLETED:
                    self._notify_user("✅ اكتمل التحميل", t.filename)
                elif t.status == DownloadStatus.FAILED:
                    self._notify_user("❌ فشل التحميل", f"{t.filename}\n{t.error_message}")
            self._last_status[t.id] = t.status

        if self.tray:
            self.tray.set_tooltip(
                f"مدير التحميل الذكي — نشط: {len(active_tasks)}  |  {format_speed(total_speed)}"
            )

        limit = self.manager.settings.speed_limit_kbps
        limit_str = f"  |  ⏱ حد السرعة: {limit} KB/s" if limit > 0 else ""
        self.status_bar.configure(
            text=(
                f"إجمالي المهام: {len(all_tasks)}  |  "
                f"نشط: {len(active_tasks)}  |  "
                f"السرعة الكلية: {format_speed(total_speed)}{limit_str}  |  {self._bridge_status}"
            )
        )

    def _open_add_dialog(self) -> None:
        initial = ""
        try:
            clip = self.clipboard_get().strip()
            if is_valid_http_url(clip):
                initial = clip
        except tk.TclError:
            pass
        AddDownloadDialog(self, self.manager, initial_url=initial)

    def _on_close(self) -> None:
        """Window X button: hide to tray (if enabled) so downloads keep running."""
        if self.tray and self.manager.settings.minimize_to_tray:
            self.withdraw()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.notify(
                    "مدير التحميل الذكي",
                    "التطبيق يعمل في الخلفية. استخدم الأيقونة بجانب الساعة لإظهاره أو للخروج.",
                )
            return
        self._quit()

    def _quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        # Unblock any extension still waiting for a pairing answer
        with self._pair_lock:
            for pending in self._pending_pairs.values():
                pending["event"].set()
            self._pending_pairs.clear()
        if self.bridge:
            try:
                self.bridge.stop()
            except Exception:
                pass
        if self.tray:
            self.tray.stop()
        self.manager.shutdown()
        self.destroy()
