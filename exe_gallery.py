#!/usr/bin/env python3
"""
ExE Gallery — Desktop game archive gallery for r36s_archives.json.

Place this file in your project root alongside `data_extractor.py` and
`r36s_archives.json`, then run:

    python exe_gallery.py

Optional (recommended for displaying PNG/JPG/WebP cover images):
    pip install pillow
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

try:
    from PIL import Image, ImageOps, ImageTk

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# ---------------------------------------------------------------------------
# Project paths & constants
# ---------------------------------------------------------------------------
APP_TITLE = "ExE Gallery"
PROJECT_DIR = Path(__file__).resolve().parent
JSON_PATH = PROJECT_DIR / "r36s_archives.json"
EXTRACTOR_PATH = PROJECT_DIR / "data_extractor.py"
DOWNLOADS_DIR = PROJECT_DIR / "downloads"
CACHE_DIR = PROJECT_DIR / ".cache" / "thumbnails"

USER_AGENT = "ExE-Gallery/1.0 (Python Tkinter)"
CARDS_PER_PAGE = 24
CARD_IMG_W = 210
CARD_IMG_H = 140
MIN_SPLASH_SECONDS = 1.2

# Color palette (modern dark slate)
BG_MAIN = "#0F172A"
BG_HEADER = "#111C33"
BG_CARD = "#1E293B"
BG_CARD_HOVER = "#293548"
BG_INPUT = "#1E293B"
BORDER_SUBTLE = "#334155"
ACCENT = "#38BDF8"
ACCENT_HOVER = "#0EA5E9"
DANGER = "#EF4444"
DANGER_HOVER = "#DC2626"
SUCCESS = "#22C55E"
TEXT_PRIMARY = "#F8FAFC"
TEXT_MUTED = "#94A3B8"


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------
def format_bytes(num_bytes: float | None) -> str:
    """Format a byte count into a human-readable string (e.g., 14.2 MB)."""
    if num_bytes is None or num_bytes < 0:
        return "Unknown size"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} TB"


def extract_filename_from_url(url: str) -> str:
    """Decode a clean filename from a direct download URL."""
    parsed = urlparse(url)
    raw_name = unquote(Path(parsed.path).name)
    if not raw_name:
        return "archive_download"
    # Sanitize characters invalid on Windows filesystems
    invalid_chars = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in invalid_chars else ch for ch in raw_name).strip()
    return cleaned or "archive_download"


def open_folder_in_explorer(folder: Path) -> None:
    """Open a directory in the OS file manager."""
    folder.mkdir(parents=True, exist_ok=True)
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
    except Exception as exc:
        messagebox.showerror(APP_TITLE, f"Could not open folder:\n{exc}")


def download_file_stream(
    url: str,
    dest_path: Path,
    cancel_event: threading.Event,
    on_progress: Any = None,
    chunk_size: int = 65536,
) -> Path:
    """
    Download a URL to dest_path in chunks, supporting cancellation and progress callbacks.

    Writes to a `.part` file first and atomically replaces dest_path on completion.
    Raises RuntimeError("Cancelled") if cancel_event is set during download.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")

    req = Request(url, headers={"User-Agent": USER_AGENT})
    downloaded = 0
    start_time = time.monotonic()

    try:
        with urlopen(req, timeout=30) as resp:
            content_length = resp.headers.get("Content-Length")
            total_size = int(content_length) if content_length and content_length.isdigit() else None

            if on_progress:
                on_progress(0, total_size, 0.0)

            with open(part_path, "wb") as fh:
                while True:
                    if cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    elapsed = max(time.monotonic() - start_time, 0.001)
                    speed = downloaded / elapsed
                    if on_progress:
                        on_progress(downloaded, total_size, speed)

        if cancel_event.is_set():
            raise RuntimeError("Cancelled")

        part_path.replace(dest_path)
        return dest_path
    except Exception:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass
        raise


def load_archives_json(json_path: Path = JSON_PATH) -> list[dict[str, Any]]:
    """Load and normalize records from r36s_archives.json."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Expected a JSON array of archive objects.")

    normalized: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "Untitled Archive").strip()
        image = entry.get("image")
        image_url = str(image).strip() if isinstance(image, str) and image.strip() else None

        raw_files = entry.get("file") or []
        if isinstance(raw_files, str):
            files = [raw_files] if raw_files.strip() else []
        elif isinstance(raw_files, list):
            files = [str(f).strip() for f in raw_files if isinstance(f, str) and f.strip()]
        else:
            files = []

        normalized.append({"title": title, "image": image_url, "file": files})
    return normalized


# ---------------------------------------------------------------------------
# Splash Screen
# ---------------------------------------------------------------------------
class SplashScreen(tk.Toplevel):
    """Startup splash screen that checks for r36s_archives.json and runs data_extractor.py if missing."""

    def __init__(self, master: tk.Tk, on_ready: Any) -> None:
        super().__init__(master)
        self.on_ready = on_ready
        self.overrideredirect(True)
        self.configure(bg=BG_MAIN)

        width, height = 480, 250
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        x = (screen_w - width) // 2
        y = (screen_h - height) // 2
        self.geometry(f"{width}x{height}+{x}+{y}")

        outer = tk.Frame(
            self,
            bg=BG_CARD,
            highlightbackground=ACCENT,
            highlightthickness=2,
            padx=28,
            pady=28,
        )
        outer.pack(fill="both", expand=True)

        tk.Label(
            outer,
            text=APP_TITLE,
            font=("Segoe UI", 28, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(pady=(16, 4))

        tk.Label(
            outer,
            text="R36S Ports & Archive Browser",
            font=("Segoe UI", 10),
            fg=ACCENT,
            bg=BG_CARD,
        ).pack(pady=(0, 22))

        self.status_var = tk.StringVar(value="Checking r36s_archives.json...")
        tk.Label(
            outer,
            textvariable=self.status_var,
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            wraplength=410,
            justify="center",
        ).pack(pady=(0, 12))

        self.progress = ttk.Progressbar(
            outer,
            mode="indeterminate",
            length=380,
            style="Accent.Horizontal.TProgressbar",
        )
        self.progress.pack(pady=(0, 8))
        self.progress.start(12)

        threading.Thread(target=self._bootstrap, daemon=True).start()

    def _set_status(self, message: str) -> None:
        self.after(0, lambda: self.status_var.set(message))

    def _bootstrap(self) -> None:
        started = time.monotonic()
        try:
            if not JSON_PATH.exists():
                if not EXTRACTOR_PATH.exists():
                    raise FileNotFoundError(
                        f"Neither '{JSON_PATH.name}' nor '{EXTRACTOR_PATH.name}' was found in:\n{PROJECT_DIR}"
                    )
                self._set_status(
                    f"{JSON_PATH.name} not found — running {EXTRACTOR_PATH.name}..."
                )
                proc = subprocess.Popen(
                    [sys.executable, str(EXTRACTOR_PATH), "-o", str(JSON_PATH)],
                    cwd=str(PROJECT_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                assert proc.stderr is not None
                for line in proc.stderr:
                    clean = line.strip()
                    if clean:
                        self._set_status(clean)
                return_code = proc.wait()
                if return_code != 0 or not JSON_PATH.exists():
                    raise RuntimeError(
                        f"{EXTRACTOR_PATH.name} exited with code {return_code} and did not create {JSON_PATH.name}."
                    )

            self._set_status(f"Loading {JSON_PATH.name}...")
            items = load_archives_json(JSON_PATH)

            elapsed = time.monotonic() - started
            if elapsed < MIN_SPLASH_SECONDS:
                time.sleep(MIN_SPLASH_SECONDS - elapsed)

            self.after(0, lambda: self._finish_success(items))
        except Exception as exc:
            self.after(0, lambda err=exc: self._finish_error(err))

    def _finish_success(self, items: list[dict[str, Any]]) -> None:
        self.progress.stop()
        self.destroy()
        self.on_ready(items)

    def _finish_error(self, exc: Exception) -> None:
        self.progress.stop()
        self.destroy()
        messagebox.showerror(f"{APP_TITLE} — Startup Error", str(exc))
        self.master.destroy()


# ---------------------------------------------------------------------------
# Multi-file Picker Popup
# ---------------------------------------------------------------------------
class FilePickerDialog(tk.Toplevel):
    """Popup window listing all downloadable archive files for an item."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        file_urls: list[str],
        on_select: Any,
    ) -> None:
        super().__init__(master)
        self.title(f"Select File — {title}")
        self.configure(bg=BG_MAIN)
        self.resizable(True, True)
        self.transient(master)
        self.grab_set()

        width, height = 560, min(480, 150 + len(file_urls) * 56)
        self.geometry(f"{width}x{height}")
        self._center_over_parent(master, width, height)

        header = tk.Frame(self, bg=BG_HEADER, padx=18, pady=14)
        header.pack(fill="x")

        tk.Label(
            header,
            text=title,
            font=("Segoe UI", 12, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_HEADER,
            wraplength=510,
            justify="left",
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            header,
            text=f"{len(file_urls)} archive files available — click any file to start downloading:",
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_HEADER,
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        # Scrollable list of files
        container = tk.Frame(self, bg=BG_MAIN, padx=14, pady=12)
        container.pack(fill="both", expand=True)

        canvas = tk.Canvas(container, bg=BG_MAIN, highlightthickness=0)
        scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        list_frame = tk.Frame(canvas, bg=BG_MAIN)

        list_frame.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas_window = canvas.create_window((0, 0), window=list_frame, anchor="nw")
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(canvas_window, width=e.width),
        )
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        for url in file_urls:
            filename = extract_filename_from_url(url)
            ext = Path(filename).suffix.upper().lstrip(".") or "FILE"

            row = tk.Frame(
                list_frame,
                bg=BG_CARD,
                highlightbackground=BORDER_SUBTLE,
                highlightthickness=1,
                padx=12,
                pady=10,
                cursor="hand2",
            )
            row.pack(fill="x", pady=4)

            badge = tk.Label(
                row,
                text=ext,
                font=("Segoe UI", 8, "bold"),
                fg=BG_MAIN,
                bg=ACCENT,
                padx=7,
                pady=2,
            )
            badge.pack(side="left", padx=(0, 10))

            name_lbl = tk.Label(
                row,
                text=filename,
                font=("Segoe UI", 10),
                fg=TEXT_PRIMARY,
                bg=BG_CARD,
                anchor="w",
                justify="left",
                wraplength=390,
            )
            name_lbl.pack(side="left", fill="x", expand=True)

            dl_lbl = tk.Label(
                row,
                text="Download",
                font=("Segoe UI", 9, "bold"),
                fg=ACCENT,
                bg=BG_CARD,
                padx=6,
            )
            dl_lbl.pack(side="right")

            def _choose(selected_url: str = url) -> None:
                self.destroy()
                on_select(selected_url)

            def _on_enter(_e: Any, r: tk.Frame = row, n: tk.Label = name_lbl, d: tk.Label = dl_lbl) -> None:
                r.configure(bg=BG_CARD_HOVER, highlightbackground=ACCENT)
                n.configure(bg=BG_CARD_HOVER)
                d.configure(bg=BG_CARD_HOVER)

            def _on_leave(_e: Any, r: tk.Frame = row, n: tk.Label = name_lbl, d: tk.Label = dl_lbl) -> None:
                r.configure(bg=BG_CARD, highlightbackground=BORDER_SUBTLE)
                n.configure(bg=BG_CARD)
                d.configure(bg=BG_CARD)

            for widget in (row, badge, name_lbl, dl_lbl):
                widget.bind("<Button-1>", lambda _e, fn=_choose: fn())
                widget.bind("<Enter>", _on_enter)
                widget.bind("<Leave>", _on_leave)

        footer = tk.Frame(self, bg=BG_MAIN, padx=14, pady=(0, 12))
        footer.pack(fill="x")
        tk.Button(
            footer,
            text="Close",
            command=self.destroy,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=BG_CARD_HOVER,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            padx=16,
            pady=6,
            cursor="hand2",
        ).pack(side="right")

    def _center_over_parent(self, parent: tk.Misc, w: int, h: int) -> None:
        parent.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(px, 20)}+{max(py, 20)}")


# ---------------------------------------------------------------------------
# Download Progress Dialog (with file size & cancel)
# ---------------------------------------------------------------------------
class DownloadDialog(tk.Toplevel):
    """Modal download dialog showing live progress, file size, speed, and a Cancel button."""

    def __init__(self, master: tk.Misc, url: str, downloads_dir: Path = DOWNLOADS_DIR) -> None:
        super().__init__(master)
        self.url = url
        self.filename = extract_filename_from_url(url)
        self.dest_path = downloads_dir / self.filename
        self.cancel_event = threading.Event()
        self.finished = False

        self.title(f"Downloading — {self.filename}")
        self.configure(bg=BG_MAIN)
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close_request)

        width, height = 500, 225
        parent_x = master.winfo_rootx() + (master.winfo_width() - width) // 2
        parent_y = master.winfo_rooty() + (master.winfo_height() - height) // 2
        self.geometry(f"{width}x{height}+{max(parent_x, 20)}+{max(parent_y, 20)}")

        body = tk.Frame(self, bg=BG_MAIN, padx=22, pady=18)
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text="Downloading File",
            font=("Segoe UI", 12, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_MAIN,
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            body,
            text=self.filename,
            font=("Segoe UI", 10),
            fg=ACCENT,
            bg=BG_MAIN,
            anchor="w",
            wraplength=456,
            justify="left",
        ).pack(fill="x", pady=(4, 14))

        self.progress = ttk.Progressbar(
            body,
            mode="determinate",
            maximum=100,
            length=456,
            style="Accent.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x")

        info_row = tk.Frame(body, bg=BG_MAIN)
        info_row.pack(fill="x", pady=(8, 16))

        self.size_var = tk.StringVar(value="Connecting...")
        tk.Label(
            info_row,
            textvariable=self.size_var,
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_MAIN,
            anchor="w",
        ).pack(side="left")

        self.pct_var = tk.StringVar(value="0.0%")
        tk.Label(
            info_row,
            textvariable=self.pct_var,
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_MAIN,
            anchor="e",
        ).pack(side="right")

        btn_row = tk.Frame(body, bg=BG_MAIN)
        btn_row.pack(fill="x", side="bottom")

        self.open_btn = tk.Button(
            btn_row,
            text="Open Folder",
            command=lambda: open_folder_in_explorer(self.dest_path.parent),
            bg=ACCENT,
            fg=BG_MAIN,
            activebackground=ACCENT_HOVER,
            activeforeground=BG_MAIN,
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=14,
            pady=6,
            cursor="hand2",
        )

        self.cancel_btn = tk.Button(
            btn_row,
            text="Cancel Download",
            command=self._cancel_download,
            bg=DANGER,
            fg=TEXT_PRIMARY,
            activebackground=DANGER_HOVER,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            padx=14,
            pady=6,
            cursor="hand2",
        )
        self.cancel_btn.pack(side="right")

        self._indeterminate_active = False
        threading.Thread(target=self._run_download, daemon=True).start()

    def _run_download(self) -> None:
        last_ui_update = 0.0

        def on_progress(downloaded: int, total: int | None, speed: float) -> None:
            nonlocal last_ui_update
            now = time.monotonic()
            if now - last_ui_update < 0.08 and (total is None or downloaded < total):
                return
            last_ui_update = now
            self.after(0, lambda d=downloaded, t=total, s=speed: self._update_ui(d, t, s))

        try:
            saved_path = download_file_stream(
                self.url,
                self.dest_path,
                self.cancel_event,
                on_progress=on_progress,
            )
            self.after(0, lambda p=saved_path: self._on_complete(p))
        except RuntimeError as exc:
            if str(exc) == "Cancelled":
                self.after(0, self._on_cancelled)
            else:
                self.after(0, lambda e=exc: self._on_error(e))
        except Exception as exc:
            self.after(0, lambda e=exc: self._on_error(e))

    def _update_ui(self, downloaded: int, total: int | None, speed: float) -> None:
        if not self.winfo_exists() or self.finished:
            return
        speed_txt = f" ({format_bytes(speed)}/s)" if speed > 0 else ""
        if total and total > 0:
            if self._indeterminate_active:
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=100)
                self._indeterminate_active = False
            pct = min(100.0, (downloaded / total) * 100.0)
            self.progress["value"] = pct
            self.pct_var.set(f"{pct:.1f}%")
            self.size_var.set(f"{format_bytes(downloaded)} / {format_bytes(total)}{speed_txt}")
        else:
            if not self._indeterminate_active:
                self.progress.configure(mode="indeterminate")
                self.progress.start(12)
                self._indeterminate_active = True
            self.pct_var.set("...")
            self.size_var.set(f"{format_bytes(downloaded)} / Unknown size{speed_txt}")

    def _on_complete(self, saved_path: Path) -> None:
        self.finished = True
        if self._indeterminate_active:
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=100)
        self.progress["value"] = 100
        self.pct_var.set("100%")
        final_size = saved_path.stat().st_size if saved_path.exists() else None
        self.size_var.set(f"Completed — {format_bytes(final_size)} saved to downloads/")
        self.cancel_btn.configure(
            text="Close",
            bg=BG_CARD,
            activebackground=BG_CARD_HOVER,
            command=self.destroy,
        )
        self.open_btn.pack(side="right", padx=(0, 8))

    def _on_cancelled(self) -> None:
        self.finished = True
        if self._indeterminate_active:
            self.progress.stop()
        self.size_var.set("Download cancelled.")
        self.pct_var.set("Cancelled")
        self.cancel_btn.configure(
            text="Close",
            bg=BG_CARD,
            activebackground=BG_CARD_HOVER,
            command=self.destroy,
        )

    def _on_error(self, exc: Exception) -> None:
        self.finished = True
        if self._indeterminate_active:
            self.progress.stop()
        self.size_var.set(f"Error: {exc}")
        self.pct_var.set("Failed")
        self.cancel_btn.configure(
            text="Close",
            bg=BG_CARD,
            activebackground=BG_CARD_HOVER,
            command=self.destroy,
        )

    def _cancel_download(self) -> None:
        self.cancel_event.set()
        self.size_var.set("Cancelling...")
        self.cancel_btn.configure(state="disabled")

    def _on_close_request(self) -> None:
        if not self.finished:
            self._cancel_download()
        self.destroy()


# ---------------------------------------------------------------------------
# Main Gallery Window
# ---------------------------------------------------------------------------
class ExEGalleryApp:
    """Main Tkinter application for ExE Gallery."""

    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG_MAIN)
        self.root.geometry("1120x740")
        self.root.minsize(760, 520)

        self._configure_styles()

        self.all_items: list[dict[str, Any]] = []
        self.filtered_items: list[dict[str, Any]] = []
        self.current_page = 0
        self.render_generation = 0
        self.image_refs: list[Any] = []
        self.executor = ThreadPoolExecutor(max_workers=6)

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

        # Hide main window while splash screen runs
        self.root.withdraw()
        self.root.protocol("WM_DELETE_WINDOW", self._on_exit)
        SplashScreen(self.root, on_ready=self._on_data_ready)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor=BG_MAIN,
            background=ACCENT,
            bordercolor=BORDER_SUBTLE,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
        )

    def _on_data_ready(self, items: list[dict[str, Any]]) -> None:
        self.all_items = items
        self.filtered_items = list(items)
        self._build_main_ui()
        self.root.deiconify()
        self._render_page()

        if not HAS_PIL:
            messagebox.showinfo(
                APP_TITLE,
                "Pillow is not installed, so cover images will show placeholders.\n"
                "Install it anytime with:\n\n    pip install pillow",
            )

    def _build_main_ui(self) -> None:
        # Top bar
        header = tk.Frame(self.root, bg=BG_HEADER, padx=20, pady=14)
        header.pack(fill="x")

        tk.Label(
            header,
            text=APP_TITLE,
            font=("Segoe UI", 18, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_HEADER,
        ).pack(side="left")

        self.count_var = tk.StringVar()
        tk.Label(
            header,
            textvariable=self.count_var,
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_HEADER,
            padx=12,
        ).pack(side="left", pady=(4, 0))

        tk.Button(
            header,
            text="Downloads Folder",
            command=lambda: open_folder_in_explorer(DOWNLOADS_DIR),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=BG_CARD_HOVER,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9),
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
        ).pack(side="right")

        # Search input
        search_frame = tk.Frame(header, bg=BG_INPUT, highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        search_frame.pack(side="right", padx=(0, 12))

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search_change)
        search_entry = tk.Entry(
            search_frame,
            textvariable=self.search_var,
            font=("Segoe UI", 10),
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            width=28,
        )
        search_entry.pack(side="left", padx=8, pady=5)
        search_entry.insert(0, "")

        tk.Label(
            header,
            text="Search:",
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_HEADER,
        ).pack(side="right", padx=(0, 6))

        # Scrollable cards canvas
        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(body, bg=BG_MAIN, highlightthickness=0)
        v_scroll = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.grid_frame = tk.Frame(self.canvas, bg=BG_MAIN, padx=16, pady=16)

        self.grid_frame.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas_win = self.canvas.create_window((0, 0), window=self.grid_frame, anchor="nw")
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.configure(yscrollcommand=v_scroll.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        v_scroll.pack(side="right", fill="y")

        # Mouse wheel scrolling
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)
        self.root.bind_all("<Button-4>", lambda _e: self.canvas.yview_scroll(-3, "units"))
        self.root.bind_all("<Button-5>", lambda _e: self.canvas.yview_scroll(3, "units"))

        # Pagination footer
        footer = tk.Frame(self.root, bg=BG_HEADER, padx=20, pady=10)
        footer.pack(fill="x")

        self.prev_btn = tk.Button(
            footer,
            text="← Previous",
            command=self._prev_page,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=BG_CARD_HOVER,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        )
        self.prev_btn.pack(side="left")

        self.page_var = tk.StringVar()
        tk.Label(
            footer,
            textvariable=self.page_var,
            font=("Segoe UI", 10),
            fg=TEXT_MUTED,
            bg=BG_HEADER,
        ).pack(side="left", expand=True)

        self.next_btn = tk.Button(
            footer,
            text="Next →",
            command=self._next_page,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=BG_CARD_HOVER,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        )
        self.next_btn.pack(side="right")

        self._last_cols = 4

    def _on_canvas_resize(self, event: Any) -> None:
        self.canvas.itemconfigure(self.canvas_win, width=event.width)
        new_cols = max(1, (event.width - 32) // (CARD_IMG_W + 44))
        if new_cols != self._last_cols and self.filtered_items:
            self._last_cols = new_cols
            self._render_page()

    def _on_mousewheel(self, event: Any) -> None:
        if self.canvas.winfo_exists():
            delta = -1 * int(event.delta / 120) if event.delta else 0
            if delta:
                self.canvas.yview_scroll(delta * 3, "units")

    def _on_search_change(self, *_args: Any) -> None:
        term = self.search_var.get().strip().lower()
        if not term:
            self.filtered_items = list(self.all_items)
        else:
            self.filtered_items = [
                item for item in self.all_items if term in item["title"].lower()
            ]
        self.current_page = 0
        self._render_page()

    def _total_pages(self) -> int:
        return max(1, (len(self.filtered_items) + CARDS_PER_PAGE - 1) // CARDS_PER_PAGE)

    def _prev_page(self) -> None:
        if self.current_page > 0:
            self.current_page -= 1
            self._render_page()

    def _next_page(self) -> None:
        if self.current_page + 1 < self._total_pages():
            self.current_page += 1
            self._render_page()

    def _render_page(self) -> None:
        self.render_generation += 1
        gen = self.render_generation

        for child in self.grid_frame.winfo_children():
            child.destroy()
        self.image_refs.clear()

        total_items = len(self.filtered_items)
        total_pages = self._total_pages()
        self.current_page = min(self.current_page, total_pages - 1)

        start = self.current_page * CARDS_PER_PAGE
        end = start + CARDS_PER_PAGE
        page_items = self.filtered_items[start:end]

        self.count_var.set(f"{total_items} archives")
        self.page_var.set(f"Page {self.current_page + 1} of {total_pages}")
        self.prev_btn.configure(state="normal" if self.current_page > 0 else "disabled")
        self.next_btn.configure(state="normal" if self.current_page + 1 < total_pages else "disabled")

        if not page_items:
            tk.Label(
                self.grid_frame,
                text="No archives match your search.",
                font=("Segoe UI", 12),
                fg=TEXT_MUTED,
                bg=BG_MAIN,
                pady=60,
            ).pack(expand=True)
            return

        cols = max(1, self._last_cols)
        for c in range(cols):
            self.grid_frame.columnconfigure(c, weight=1, uniform="card_col")

        for idx, item in enumerate(page_items):
            r, c = divmod(idx, cols)
            self._create_card(item, r, c, gen)

        self.canvas.yview_moveto(0)

    def _create_card(self, item: dict[str, Any], row: int, col: int, gen: int) -> None:
        card = tk.Frame(
            self.grid_frame,
            bg=BG_CARD,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=10,
            pady=10,
            cursor="hand2",
        )
        card.grid(row=row, column=col, padx=8, pady=8, sticky="nsew")

        img_box = tk.Frame(card, bg="#0B1220", width=CARD_IMG_W, height=CARD_IMG_H)
        img_box.pack_propagate(False)
        img_box.pack(fill="x")

        img_label = tk.Label(
            img_box,
            text="Loading..." if (item["image"] and HAS_PIL) else "No Image",
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg="#0B1220",
        )
        img_label.pack(fill="both", expand=True)

        title_text = item["title"]
        if len(title_text) > 54:
            title_text = title_text[:51].rstrip() + "..."

        title_lbl = tk.Label(
            card,
            text=title_text,
            font=("Segoe UI", 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            wraplength=CARD_IMG_W,
            justify="left",
            anchor="w",
            height=2,
        )
        title_lbl.pack(fill="x", pady=(8, 4))

        file_count = len(item["file"])
        badge_text = (
            "No files"
            if file_count == 0
            else ("1 archive" if file_count == 1 else f"{file_count} archives")
        )
        badge_fg = TEXT_MUTED if file_count == 0 else ACCENT

        meta_lbl = tk.Label(
            card,
            text=badge_text,
            font=("Segoe UI", 8, "bold"),
            fg=badge_fg,
            bg=BG_CARD,
            anchor="w",
        )
        meta_lbl.pack(fill="x")

        def _on_click(_e: Any, current_item: dict[str, Any] = item) -> None:
            self._handle_card_press(current_item)

        def _on_enter(_e: Any) -> None:
            card.configure(bg=BG_CARD_HOVER, highlightbackground=ACCENT)
            title_lbl.configure(bg=BG_CARD_HOVER)
            meta_lbl.configure(bg=BG_CARD_HOVER)

        def _on_leave(_e: Any) -> None:
            card.configure(bg=BG_CARD, highlightbackground=BORDER_SUBTLE)
            title_lbl.configure(bg=BG_CARD)
            meta_lbl.configure(bg=BG_CARD)

        for widget in (card, img_box, img_label, title_lbl, meta_lbl):
            widget.bind("<Button-1>", _on_click)
            widget.bind("<Enter>", _on_enter)
            widget.bind("<Leave>", _on_leave)

        if item["image"] and HAS_PIL:
            self.executor.submit(self._load_thumbnail, item["image"], img_label, gen)

    def _load_thumbnail(self, image_url: str, target_label: tk.Label, gen: int) -> None:
        """Fetch, resize, and disk-cache a card thumbnail on a worker thread."""
        cache_key = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:24] + ".png"
        cache_file = CACHE_DIR / cache_key

        try:
            if cache_file.exists():
                img = Image.open(cache_file)
                img.load()
            else:
                req = Request(image_url, headers={"User-Agent": USER_AGENT})
                with urlopen(req, timeout=15) as resp:
                    raw_bytes = resp.read()
                img = Image.open(io.BytesIO(raw_bytes))
                img = ImageOps.contain(img.convert("RGB"), (CARD_IMG_W, CARD_IMG_H))
                try:
                    img.save(cache_file, format="PNG")
                except OSError:
                    pass

            def _apply() -> None:
                if gen != self.render_generation or not target_label.winfo_exists():
                    return
                photo = ImageTk.PhotoImage(img)
                self.image_refs.append(photo)
                target_label.configure(image=photo, text="")

            self.root.after(0, _apply)
        except Exception:
            def _fallback() -> None:
                if gen == self.render_generation and target_label.winfo_exists():
                    target_label.configure(text="No Preview")

            self.root.after(0, _fallback)

    def _handle_card_press(self, item: dict[str, Any]) -> None:
        files = item["file"]
        if len(files) == 0:
            messagebox.showinfo(
                APP_TITLE,
                f"No downloadable .7z, .rar, or .zip files were found for:\n{item['title']}",
            )
        elif len(files) == 1:
            self._start_download(files[0])
        else:
            FilePickerDialog(
                self.root,
                title=item["title"],
                file_urls=files,
                on_select=self._start_download,
            )

    def _start_download(self, url: str) -> None:
        DownloadDialog(self.root, url=url, downloads_dir=DOWNLOADS_DIR)

    def _on_exit(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    ExEGalleryApp().run()