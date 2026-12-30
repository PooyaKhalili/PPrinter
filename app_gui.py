"""
PPrinter v1.4 — Modern step-by-step GUI for single-sheet manual PDF & HTML printing (Windows).
- Reads the REAL active tab URL from Chrome / Edge / Firefox via Windows UI Automation
  and automatically selects local PDF or HTML files (no manual picking needed).
- Also detects Adobe Acrobat Reader and Chrome hex-encoded PDF titles as fallback.
- Background GitHub Releases auto-updater with non-intrusive VS Code-style bottom-right toast
  + progress bar + manual Check for Updates button in Settings.
- Clean RTL-safe UI layout (no scrambled mixed Persian/English bidi text in Tk).
- Minimizes to System Tray on close (X) with explicit Exit option and ~0% idle CPU.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import winreg
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from tkinter import filedialog, messagebox

import customtkinter as ctk
import pymupdf
import pystray
import win32gui
import win32process
from PIL import Image

from print_pdf_one_by_one import (
    cancel_printer_jobs,
    get_printer_jobs,
    get_printer_status,
    list_printers,
    parse_custom_pages,
    print_pages_batch,
    print_single_page,
)
import updater

APP_NAME = "PPrinter"
APP_VERSION = "1.7.2"
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
INSTANCE_MUTEX_NAME = r"Local\PPrinter_SingleInstance_Mutex"
SHOW_EVENT_NAME = r"Local\PPrinter_ShowEvent"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
INFINITE = 0xFFFFFFFF

VIEWERS: Dict[str, Tuple[str, str]] = {
    "chrome.exe": ("chrome", "Google Chrome"),
    "msedge.exe": ("edge", "Microsoft Edge"),
    "firefox.exe": ("firefox", "Mozilla Firefox"),
    "acrobat.exe": ("acrobat", "Adobe Acrobat Reader"),
    "acrord32.exe": ("acrobat", "Adobe Acrobat Reader"),
}

VIEWER_ORDER: List[Tuple[str, str]] = [
    ("chrome", "Google Chrome"),
    ("edge", "Microsoft Edge"),
    ("firefox", "Mozilla Firefox"),
    ("acrobat", "Adobe Acrobat Reader"),
]

SUPPORTED_EXTS = (".pdf", ".html", ".htm")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".heic")
PDF_NAME_RE = re.compile(r'([^\\/:\*\?"<>\|\r\n]+?\.pdf)\b', re.IGNORECASE)
HEX_ANGLE_RE = re.compile(r"<([0-9A-Fa-f]{8,})>")
TITLE_SUFFIXES = (
    " - Google Chrome",
    " - Microsoft\u200b Edge",
    " - Microsoft Edge",
    " \u2014 Mozilla Firefox",
    " - Mozilla Firefox",
    " - Adobe Acrobat Reader (64-bit)",
    " - Adobe Acrobat Reader (32-bit)",
    " - Adobe Acrobat Reader DC",
    " - Adobe Acrobat Reader",
    " - Adobe Acrobat Pro",
    " - Adobe Acrobat",
)

ADDRESS_BAR_NAMES = (
    "Address and search bar",           # Chrome & Edge (English)
    "Search with Google or enter address",  # Firefox (English)
    "نوار آدرس و جستجو",               # Chrome/Edge (Persian)
)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.OpenEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = [wintypes.HANDLE]
_kernel32.SetEvent.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD


def acquire_single_instance() -> Optional[Tuple[int, int]]:
    """
    Enforce a single running instance of PPrinter.
    If another instance is already running (e.g., minimized in System Tray),
    signal it to restore and bring itself to front, then return None.
    Otherwise return (mutex_handle, show_event_handle).
    """
    mutex = _kernel32.CreateMutexW(None, False, INSTANCE_MUTEX_NAME)
    if not mutex:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(mutex)
        ev = _kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_EVENT_NAME)
        if ev:
            _kernel32.SetEvent(ev)
            _kernel32.CloseHandle(ev)
        return None
    show_event = _kernel32.CreateEventW(None, False, False, SHOW_EVENT_NAME)
    return int(mutex), int(show_event) if show_event else 0


def resource_path(filename: str) -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / filename
    return Path(__file__).resolve().parent / filename


def get_exe_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return Path(__file__).resolve()


def is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enable: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                exe = get_exe_path()
                if getattr(sys, "frozen", False):
                    cmd = f'"{exe}" --minimized'
                else:
                    cmd = f'"{sys.executable}" "{exe}" --minimized'
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def find_headless_browser() -> Optional[Path]:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    for name in ("msedge.exe", "chrome.exe"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def convert_html_to_pdf(html_path: Path) -> Path:
    browser = find_headless_browser()
    if browser is None:
        raise RuntimeError("مرورگر Edge یا Chrome برای تبدیل فایل HTML پیدا نشد.")

    fd, out_name = tempfile.mkstemp(prefix="pprinter_html_", suffix=".pdf")
    os.close(fd)
    out_pdf = Path(out_name)

    cmd = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={out_pdf}",
        html_path.resolve().as_uri(),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=45,
            creationflags=0x08000000,
        )
        if proc.returncode != 0 or not out_pdf.is_file() or out_pdf.stat().st_size == 0:
            raise RuntimeError("تبدیل فایل HTML به PDF ناموفق بود.")
        return out_pdf
    except Exception:
        try:
            if out_pdf.exists():
                out_pdf.unlink()
        except OSError:
            pass
        raise


def get_process_name(pid: int) -> Optional[str]:
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value).lower()
        return None
    finally:
        _kernel32.CloseHandle(handle)


def url_to_local_supported_file(raw_url: str) -> Optional[Path]:
    """Convert a browser address bar URL/path into a local PDF or HTML Path if it exists."""
    if not raw_url:
        return None
    url = raw_url.strip()
    if url.lower().startswith("file:///"):
        path_part = urllib.parse.unquote(url[8:])
    elif url.lower().startswith("file://"):
        path_part = urllib.parse.unquote(url[7:])
    elif re.match(r"^[a-zA-Z]:[\\/]", url):
        path_part = urllib.parse.unquote(url)
    else:
        return None

    # Strip #page=... or ?query
    path_part = path_part.split("#", 1)[0].split("?", 1)[0]
    path_part = path_part.replace("/", os.sep)
    candidate = Path(path_part)
    if candidate.is_file() and candidate.suffix.lower() in SUPPORTED_EXTS:
        return candidate.resolve()
    return None


def url_to_online_pdf_url(raw_url: str) -> Optional[str]:
    """Return a normalized http(s) URL if it points to a PDF document."""
    if not raw_url:
        return None
    url = raw_url.strip()
    if not url.lower().startswith(("http://", "https://")):
        # Chrome sometimes hides https:// in the address bar; only treat explicit schemes
        # unless it clearly looks like a domain/path ending in .pdf
        if re.match(r"^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/.*\.pdf(?:[?#].*)?$", url, re.IGNORECASE):
            url = "https://" + url
        else:
            return None

    parsed = urllib.parse.urlsplit(url)
    if parsed.path.lower().endswith(".pdf"):
        # Strip fragment (#page=...) while keeping query string (auth tokens, etc.)
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
    return None


def get_url_filename(url: str) -> str:
    """Extract a readable filename from a PDF URL."""
    parsed = urllib.parse.urlsplit(url)
    name = urllib.parse.unquote(os.path.basename(parsed.path)) or "online_document.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def download_online_pdf(
    url: str,
    cancel_event: threading.Event,
    progress_cb=None,
) -> Path:
    """Download an online PDF to a temporary file with progress and cancellation support."""
    fd, tmp_name = tempfile.mkstemp(prefix="pprinter_web_", suffix=".pdf")
    os.close(fd)
    dest = Path(tmp_name)

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "application/pdf,*/*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with dest.open("wb") as out:
                while True:
                    if cancel_event.is_set():
                        raise RuntimeError("دانلود توسط کاربر لغو شد.")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)

        # Quick magic-byte check to catch HTML login walls
        with dest.open("rb") as chk:
            head = chk.read(5)
        if head != b"%PDF-":
            raise RuntimeError(
                "لینک مستقیم PDF نیست یا نیاز به ورود به حساب دارد؛ لطفاً فایل را از مرورگر ذخیره کنید."
            )
        return dest
    except Exception:
        try:
            if dest.exists():
                dest.unlink()
        except OSError:
            pass
        raise
def read_browser_address_bar(hwnd: int) -> Optional[str]:
    """Read the active tab URL/path from a Chrome, Edge, or Firefox window via UI Automation."""
    try:
        import uiautomation as auto

        ctrl = auto.ControlFromHandle(hwnd)
        for bar_name in ADDRESS_BAR_NAMES:
            edit = ctrl.EditControl(searchDepth=12, Name=bar_name)
            if edit.Exists(0.05):
                try:
                    val = edit.GetValuePattern().Value
                    if val:
                        return val.strip()
                except Exception:
                    continue
        # Fallback: first EditControl whose value looks like a local file path or web PDF
        first_edit = ctrl.EditControl(searchDepth=10)
        if first_edit.Exists(0.05):
            try:
                val = first_edit.GetValuePattern().Value
                if val and (
                    val.lower().startswith(("file:", "http://", "https://"))
                    or re.match(r"^[a-zA-Z]:[\\/]", val)
                    or ".pdf" in val.lower()
                ):
                    return val.strip()
            except Exception:
                pass
    except Exception:
        pass
    return None


def normalize_persian(text: str) -> str:
    return (
        text.lower()
        .replace("\u064a", "\u06cc")
        .replace("\u0643", "\u06a9")
        .replace("\u200c", " ")
        .replace("_", " ")
        .strip()
    )


def decode_hex_title_if_needed(text: str) -> str:
    def _replace(match: re.Match) -> str:
        hex_str = match.group(1)
        if len(hex_str) % 2 != 0:
            return match.group(0)
        try:
            raw = bytes.fromhex(hex_str)
        except ValueError:
            return match.group(0)
        for enc in ("utf-8", "cp1256", "utf-16-be", "utf-16-le", "latin-1"):
            try:
                decoded = raw.decode(enc)
                if ".pdf" in decoded.lower():
                    return decoded.strip("\x00 ")
            except Exception:
                continue
        return match.group(0)

    return HEX_ANGLE_RE.sub(_replace, text)


def clean_viewer_title(title: str) -> str:
    cleaned = title.strip()
    for suffix in TITLE_SUFFIXES:
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break
    cleaned = decode_hex_title_if_needed(cleaned)
    if cleaned.lower().count(" - ") >= 1 and not cleaned.lower().endswith(".pdf"):
        cleaned = re.sub(r"\s+-\s+[^-]+$", "", cleaned)
    return cleaned


def search_local_pdf(filename: str) -> Optional[Path]:
    home = Path.home()
    candidates = [
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
        home / "OneDrive" / "Desktop",
        home / "OneDrive" / "Documents",
        Path(r"D:\TelegramDownload"),
        Path(r"G:\My Drive\Shared WorkSpace"),
    ]
    target_exact = filename.lower()
    target_norm = normalize_persian(filename)
    for folder in candidates:
        if not folder.is_dir():
            continue
        try:
            direct = folder / filename
            if direct.is_file():
                return direct.resolve()
            for item in folder.iterdir():
                if item.is_file() and item.suffix.lower() == ".pdf":
                    if item.name.lower() == target_exact or normalize_persian(item.name) == target_norm:
                        return item.resolve()
                elif item.is_dir():
                    try:
                        for sub in item.iterdir():
                            if sub.is_file() and sub.suffix.lower() == ".pdf":
                                if sub.name.lower() == target_exact or normalize_persian(sub.name) == target_norm:
                                    return sub.resolve()
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def detect_viewer_files(read_urls: bool = True) -> Dict[str, dict]:
    """
    Scan Chrome, Edge, Firefox, and Adobe Acrobat Reader.
    Uses UI Automation address-bar reading first to grab the EXACT local PDF/HTML path.
    """
    result: Dict[str, dict] = {
        key: {
            "label": label,
            "running": False,
            "file_found": False,
            "file_name": None,
            "local_path": None,
            "source_url": None,
            "online_url": None,
        }
        for key, label in VIEWER_ORDER
    }

    windows: List[Tuple[str, int, str]] = []

    def enum_cb(hwnd: int, _: int) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return True
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return True
        exe = get_process_name(pid)
        if exe not in VIEWERS:
            return True
        key, _ = VIEWERS[exe]
        result[key]["running"] = True
        windows.append((key, hwnd, title))
        return True

    try:
        win32gui.EnumWindows(enum_cb, 0)
    except Exception:
        pass

    # Initialize COM/UIAutomation cleanly in worker thread if needed
    uia_init = None
    if read_urls and any(k in ("chrome", "edge", "firefox") for k, _, _ in windows):
        try:
            import uiautomation as auto
            uia_init = auto.UIAutomationInitializerInThread()
        except Exception:
            uia_init = None

    try:
        for key, hwnd, title in windows:
            entry = result[key]
            if entry["local_path"] is not None:
                continue

            # 1. Exact address bar detection for browsers
            if read_urls and key in ("chrome", "edge", "firefox"):
                url = read_browser_address_bar(hwnd)
                if url:
                    local_file = url_to_local_supported_file(url)
                    if local_file is not None:
                        entry["file_found"] = True
                        entry["file_name"] = local_file.name
                        entry["local_path"] = local_file
                        entry["source_url"] = url
                        continue
                    online_url = url_to_online_pdf_url(url)
                    if online_url is not None:
                        entry["file_found"] = True
                        entry["file_name"] = get_url_filename(online_url)
                        entry["online_url"] = online_url
                        entry["source_url"] = url
                        continue

            # 2. Fallback: window title (.pdf + hex decode + shallow disk search)
            cleaned = clean_viewer_title(title)
            match = PDF_NAME_RE.search(cleaned)
            if match and not entry["file_found"]:
                pdf_name = match.group(1).strip()
                entry["file_found"] = True
                entry["file_name"] = pdf_name
                entry["local_path"] = search_local_pdf(pdf_name)
    finally:
        if uia_init is not None:
            try:
                del uia_init
            except Exception:
                pass

    return result


class PPrinterApp(ctk.CTk):
    def __init__(
        self,
        start_minimized: bool = False,
        instance_mutex: Optional[int] = None,
        show_event: Optional[int] = None,
    ) -> None:
        super().__init__()

        self._instance_mutex = instance_mutex
        self._show_event = show_event
        self._closing_app = False

        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")

        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("860x720")
        self.minsize(780, 660)

        self._set_window_icon()

        self.font_family = "Tahoma"
        self.font_title = ctk.CTkFont(family=self.font_family, size=20, weight="bold")
        self.font_h2 = ctk.CTkFont(family=self.font_family, size=14, weight="bold")
        self.font_body = ctk.CTkFont(family=self.font_family, size=12)
        self.font_small = ctk.CTkFont(family=self.font_family, size=11)
        self.font_btn = ctk.CTkFont(family=self.font_family, size=13, weight="bold")

        # App state
        self.current_step = 1
        self.selected_pdf: Optional[Path] = None
        self.selected_source_path: Optional[Path] = None
        self.display_name: str = ""
        self._temp_pdf_path: Optional[Path] = None
        self.pdf_doc: Optional[pymupdf.Document] = None
        self.total_pages = 0

        self.print_pages: List[int] = []
        self.print_index = 0
        self.duplex_active = False
        self.duplex_split_index = 0
        self.duplex_prompt_shown = False
        self.selected_printer = ""
        self.selected_dpi = 600
        self.is_printing = False
        self.is_converting = False
        self.is_scanning = False
        self.is_downloading_online = False
        self._attempted_online_urls: set[str] = set()
        self.user_cleared_manual = False
        self.print_finished = False
        self._poll_job: Optional[str] = None
        self._queue_poll_job: Optional[str] = None
        self._preview_ctk_img: Optional[ctk.CTkImage] = None
        self._toast_hide_job: Optional[str] = None
        self._pending_update: Optional[dict] = None
        self._is_active_window = not start_minimized
        self._is_in_tray = False
        self._tray_icon: Optional[pystray.Icon] = None

        self._build_header()
        self.content_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.content_frame.pack(fill="both", expand=True, padx=20, pady=(0, 8))

        self.step1_frame = ctk.CTkFrame(self.content_frame, corner_radius=12)
        self.step2_frame = ctk.CTkFrame(self.content_frame, corner_radius=12)
        self.step3_frame = ctk.CTkFrame(self.content_frame, corner_radius=12)

        self._build_step1()
        self._build_step2()
        self._build_step3()
        self._build_footer()
        self._build_toast()

        self.bind("<Return>", self._on_enter_key)
        self.bind("<r>", self._on_reprint_key)
        self.bind("<R>", self._on_reprint_key)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Map>", self._on_map)
        self.bind("<Unmap>", self._on_unmap)
        self.protocol("WM_DELETE_WINDOW", self._minimize_to_tray)

        for arg in sys.argv[1:]:
            if arg.startswith("--"):
                continue
            arg_path = Path(arg.strip('"'))
            if arg_path.is_file() and arg_path.suffix.lower() in SUPPORTED_EXTS:
                self._open_file_async(arg_path)
                break

        self._start_tray_icon()
        self._start_show_listener()
        self._show_step(1)

        if start_minimized:
            self._minimize_to_tray()
        else:
            self._trigger_scan_async(reschedule=True)
            # Silent background update check 2s after launch
            self.after(2000, lambda: self._check_updates_async(manual=False))

    # ---------- Icon & System Tray ----------

    def _set_window_icon(self) -> None:
        ico = resource_path("pprinter.ico")
        if ico.is_file():
            try:
                self.iconbitmap(default=str(ico))
            except Exception:
                pass

    def _load_tray_image(self) -> Image.Image:
        png = resource_path("pprinter.png")
        if png.is_file():
            return Image.open(png).convert("RGBA").resize((64, 64), Image.LANCZOS)
        ico = resource_path("pprinter.ico")
        if ico.is_file():
            return Image.open(ico).convert("RGBA").resize((64, 64), Image.LANCZOS)
        return Image.new("RGBA", (64, 64), (22, 110, 210, 255))

    def _start_tray_icon(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem(f"Open {APP_NAME}", lambda *_: self.after(0, self._restore_from_tray), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", lambda *_: self.after(0, self._exit_app)),
        )
        self._tray_icon = pystray.Icon(
            APP_NAME,
            self._load_tray_image(),
            f"{APP_NAME} v{APP_VERSION}",
            menu,
        )
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def _minimize_to_tray(self) -> None:
        self._is_in_tray = True
        self._is_active_window = False
        self._cancel_poll()
        self._cancel_queue_poll()
        self.withdraw()

    def _restore_from_tray(self) -> None:
        self._is_in_tray = False
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()
        self._is_active_window = True
        if self.current_step == 1:
            self._trigger_scan_async(reschedule=True)

    def _cleanup_temp_pdf(self) -> None:
        if self._temp_pdf_path is not None:
            try:
                if self._temp_pdf_path.exists():
                    self._temp_pdf_path.unlink()
            except OSError:
                pass
            self._temp_pdf_path = None

    def _start_show_listener(self) -> None:
        """Listen (0% CPU kernel wait) for a second launch signaling us to restore."""
        if not self._show_event:
            return
        ev = self._show_event

        def waiter() -> None:
            while not self._closing_app:
                res = _kernel32.WaitForSingleObject(ev, INFINITE)
                if self._closing_app:
                    break
                if res == 0:
                    self.after(0, self._restore_from_tray)

        threading.Thread(target=waiter, daemon=True).start()

    def _exit_app(self) -> None:
        self._closing_app = True
        self._cancel_poll()
        self._cancel_queue_poll()
        if self._show_event:
            try:
                _kernel32.SetEvent(self._show_event)
                _kernel32.CloseHandle(self._show_event)
            except Exception:
                pass
            self._show_event = None
        if self._instance_mutex:
            try:
                _kernel32.CloseHandle(self._instance_mutex)
            except Exception:
                pass
            self._instance_mutex = None
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
        if self.pdf_doc is not None:
            try:
                self.pdf_doc.close()
            except Exception:
                pass
            self.pdf_doc = None
        self._cleanup_temp_pdf()
        self.destroy()

    # ---------- Window lifecycle for 0% idle CPU ----------

    def _can_poll(self) -> bool:
        try:
            return (
                not self._is_in_tray
                and self.current_step == 1
                and self._is_active_window
                and self.state() == "normal"
            )
        except Exception:
            return False

    def _can_poll_queue(self) -> bool:
        try:
            return (
                not self._is_in_tray
                and self.current_step == 3
                and self._is_active_window
                and self.state() == "normal"
                and bool(self.selected_printer)
            )
        except Exception:
            return False

    def _cancel_queue_poll(self) -> None:
        if self._queue_poll_job is not None:
            try:
                self.after_cancel(self._queue_poll_job)
            except Exception:
                pass
            self._queue_poll_job = None

    def _schedule_queue_poll(self) -> None:
        self._cancel_queue_poll()
        if self._can_poll_queue():
            self._queue_poll_job = self.after(2500, self._refresh_queue_status)

    def _refresh_queue_status(self) -> None:
        if self.current_step != 3 or not self.selected_printer:
            return
        printer = self.selected_printer

        def worker() -> None:
            st = get_printer_status(printer)
            self.after(0, lambda: self._apply_queue_status(st))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_queue_status(self, st: dict) -> None:
        if self.current_step != 3:
            return
        state = st.get("state", "offline")
        label = st.get("label", "وضعیت نامشخص")
        if state == "ready":
            self.queue_status_lbl.configure(
                text=f"وضعیت پرینتر: {label}",
                fg_color=("#dcfce7", "#143d27"),
                text_color=("#14532d", "#bbf7d0"),
            )
        elif state == "printing":
            self.queue_status_lbl.configure(
                text=f"وضعیت پرینتر: {label}",
                fg_color=("#dbeafe", "#1e3a5f"),
                text_color=("#1e3a8a", "#bfdbfe"),
            )
        elif state == "error":
            self.queue_status_lbl.configure(
                text=f"هشدار پرینتر: {label}",
                fg_color=("#fee2e2", "#3f1d1d"),
                text_color=("#7f1d1d", "#fecaca"),
            )
        else:
            self.queue_status_lbl.configure(
                text=f"وضعیت پرینتر: {label}",
                fg_color=("gray85", "gray26"),
                text_color=("gray25", "gray80"),
            )
        self._schedule_queue_poll()

    def _on_focus_in(self, event) -> None:
        if event.widget is self and not self._is_in_tray:
            self._is_active_window = True
            if self.current_step == 1 and self.state() == "normal":
                self._trigger_scan_async(reschedule=True)
            elif self.current_step == 3 and self.state() == "normal":
                self._refresh_queue_status()

    def _on_focus_out(self, event) -> None:
        if event.widget is self:
            self._is_active_window = False
            self._cancel_poll()
            self._cancel_queue_poll()

    def _on_map(self, event) -> None:
        if event.widget is self and self._is_active_window and not self._is_in_tray:
            if self.current_step == 1:
                self._trigger_scan_async(reschedule=True)
            elif self.current_step == 3:
                self._refresh_queue_status()

    def _on_unmap(self, event) -> None:
        if event.widget is self:
            self._cancel_poll()
            self._cancel_queue_poll()

    # ---------- VS Code-style Bottom-Right Update Toast ----------

    def _build_toast(self) -> None:
        self.toast = ctk.CTkFrame(
            self,
            corner_radius=10,
            border_width=1,
            border_color=("gray75", "gray32"),
            fg_color=("gray96", "#1f242d"),
            width=340,
        )
        top = ctk.CTkFrame(self.toast, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(8, 4))

        ctk.CTkButton(
            top,
            text="×",
            width=24,
            height=24,
            fg_color="transparent",
            hover_color=("gray85", "gray30"),
            text_color=("gray20", "gray85"),
            command=self._hide_toast,
        ).pack(side="right")

        self.toast_label = ctk.CTkLabel(
            top,
            text="",
            font=self.font_small,
            anchor="w",
            wraplength=270,
            justify="left",
        )
        self.toast_label.pack(side="left", fill="x", expand=True)

        self.toast_progress = ctk.CTkProgressBar(self.toast, width=310, height=6)
        self.toast_action_btn = ctk.CTkButton(
            self.toast,
            text="دانلود و نصب",
            font=self.font_small,
            height=28,
            width=120,
            fg_color="#1f7a4c",
            hover_color="#18603c",
            command=self._start_update_download,
        )

    def _show_toast(
        self,
        message: str,
        show_progress: bool = False,
        progress: float = 0.0,
        show_action: bool = False,
        auto_hide_ms: Optional[int] = None,
    ) -> None:
        if self._toast_hide_job is not None:
            try:
                self.after_cancel(self._toast_hide_job)
            except Exception:
                pass
            self._toast_hide_job = None

        self.toast_label.configure(text=message)
        if show_progress:
            self.toast_progress.pack(padx=12, pady=(2, 8))
            self.toast_progress.set(progress)
        else:
            self.toast_progress.pack_forget()

        if show_action:
            self.toast_action_btn.pack(anchor="e", padx=12, pady=(0, 8))
        else:
            self.toast_action_btn.pack_forget()

        self.toast.place(relx=1.0, rely=1.0, x=-16, y=-48, anchor="se")
        self.toast.lift()

        if auto_hide_ms is not None:
            self._toast_hide_job = self.after(auto_hide_ms, self._hide_toast)

    def _hide_toast(self) -> None:
        if self._toast_hide_job is not None:
            try:
                self.after_cancel(self._toast_hide_job)
            except Exception:
                pass
            self._toast_hide_job = None
        self.toast.place_forget()

    def _check_updates_async(self, manual: bool = False) -> None:
        repo = updater.load_github_repo()
        if not repo:
            if manual:
                self._show_toast("لینک ریپازیتوری در تنظیمات خالی است", auto_hide_ms=4000)
            return

        if manual:
            self._show_toast("در حال بررسی بروزرسانی...", show_progress=True, progress=0.25)

        def worker() -> None:
            info = updater.check_for_update(APP_VERSION, repo)
            self.after(0, lambda: self._on_update_checked(info, manual))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_checked(self, info: dict, manual: bool) -> None:
        status = info.get("status")
        if status == "update_available":
            self._pending_update = info
            self._show_toast(
                info.get("message", "نسخه جدید موجود است"),
                show_progress=False,
                show_action=True,
                auto_hide_ms=None,
            )
        elif status == "up_to_date":
            if manual:
                self._show_toast(info.get("message", "برنامه به‌روز است"), auto_hide_ms=3500)
        elif status == "empty":
            if manual:
                self._show_toast(info.get("message", ""), auto_hide_ms=4000)
        else:
            if manual:
                self._show_toast(info.get("message", "خطا در بررسی بروزرسانی"), auto_hide_ms=4500)

    def _start_update_download(self) -> None:
        if not self._pending_update:
            return
        url = self._pending_update.get("asset_url", "")
        name = self._pending_update.get("asset_name", "PPrinter.exe")
        if not url:
            return

        self._show_toast("در حال دانلود بروزرسانی... 0%", show_progress=True, progress=0.0)

        def progress_cb(done: int, total: int) -> None:
            if total > 0:
                pct = min(1.0, done / total)
                text = f"در حال دانلود بروزرسانی... {int(pct * 100)}%"
            else:
                pct = 0.5
                text = f"در حال دانلود... {done // 1024} KB"
            self.after(0, lambda: self._show_toast(text, show_progress=True, progress=pct))

        def worker() -> None:
            try:
                downloaded = updater.download_asset(url, name, progress_cb=progress_cb)
                self.after(0, lambda: self._apply_downloaded_update(downloaded, name))
            except Exception:
                self.after(0, lambda: self._show_toast("خطا در دانلود بروزرسانی", auto_hide_ms=4500))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_downloaded_update(self, downloaded: Path, name: str) -> None:
        self._show_toast("دانلود کامل شد — در حال نصب...", show_progress=True, progress=1.0)
        try:
            updater.apply_update_and_restart(downloaded, name)
            self.after(700, self._exit_app)
        except Exception as exc:
            self._show_toast(f"خطا در نصب: {exc}", auto_hide_ms=5000)

    # ---------- Settings Dialog ----------

    def _open_settings(self) -> None:
        win = ctk.CTkToplevel(self)
        win.title("تنظیمات")
        win.geometry("460x260")
        win.resizable(False, False)
        win.transient(self)
        win.grab_set()

        ctk.CTkLabel(win, text="تنظیمات بروزرسانی و اجرا", font=self.font_h2).pack(anchor="e", padx=20, pady=(16, 10))

        ctk.CTkLabel(win, text="GitHub Repo (owner/repo or URL)", font=self.font_small).pack(anchor="w", padx=20)
        repo_var = ctk.StringVar(value=updater.load_github_repo())
        repo_entry = ctk.CTkEntry(win, textvariable=repo_var, width=420, placeholder_text="https://github.com/username/PPrinter")
        repo_entry.pack(padx=20, pady=(4, 12))

        startup_var = ctk.BooleanVar(value=is_startup_enabled())
        ctk.CTkCheckBox(
            win,
            text="اجرا هنگام روشن شدن ویندوز",
            variable=startup_var,
            font=self.font_small,
            command=lambda: set_startup_enabled(startup_var.get()),
        ).pack(anchor="e", padx=20, pady=(0, 16))

        btn_row = ctk.CTkFrame(win, fg_color="transparent")
        btn_row.pack(fill="x", padx=20)

        def save_repo() -> None:
            updater.save_github_repo(repo_var.get())
            self._show_toast("تنظیمات ذخیره شد", auto_hide_ms=2500)

        def save_and_check() -> None:
            updater.save_github_repo(repo_var.get())
            win.destroy()
            self._check_updates_async(manual=True)

        ctk.CTkButton(btn_row, text="ذخیره", width=100, command=save_repo).pack(side="left")
        ctk.CTkButton(
            btn_row,
            text="بررسی بروزرسانی",
            width=150,
            fg_color="#1f7a4c",
            hover_color="#18603c",
            command=save_and_check,
        ).pack(side="right")

    # ---------- Header & Footer ----------

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, corner_radius=0, height=108)
        header.pack(fill="x", pady=(0, 12))
        header.pack_propagate(False)

        top_row = ctk.CTkFrame(header, fg_color="transparent")
        top_row.pack(pady=(12, 8))

        ctk.CTkLabel(top_row, text=f"{APP_NAME} v{APP_VERSION}", font=self.font_title).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(top_row, text="|", font=self.font_title, text_color=("gray60", "gray45")).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(top_row, text="چاپگر تک‌به‌تک اسناد", font=self.font_h2).pack(side="left")

        steps_row = ctk.CTkFrame(header, fg_color="transparent")
        steps_row.pack()

        self.step_badges: Dict[int, ctk.CTkLabel] = {}
        labels = [
            (1, "①  انتخاب فایل"),
            (2, "②  تنظیمات چاپ"),
            (3, "③  چاپ مرحله‌ای"),
        ]
        for idx, (step_num, text) in enumerate(labels):
            lbl = ctk.CTkLabel(
                steps_row,
                text=text,
                font=self.font_small,
                corner_radius=14,
                padx=14,
                pady=4,
            )
            lbl.pack(side="left", padx=6)
            self.step_badges[step_num] = lbl
            if idx < len(labels) - 1:
                ctk.CTkLabel(steps_row, text="›", font=self.font_h2).pack(side="left")

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, corner_radius=0, height=40, fg_color=("gray90", "gray14"))
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)

        ctk.CTkButton(
            footer,
            text="تنظیمات و بروزرسانی",
            font=self.font_small,
            height=26,
            width=145,
            fg_color=("gray80", "gray26"),
            hover_color=("gray70", "gray34"),
            text_color=("black", "white"),
            command=self._open_settings,
        ).pack(side="left", padx=12)

        ctk.CTkLabel(
            footer,
            text=f"v{APP_VERSION}  •  Made By Pooya❤️",
            font=ctk.CTkFont(family=self.font_family, size=11, weight="bold"),
            text_color=("gray35", "gray70"),
        ).pack(side="right", padx=16)

    def _update_step_badges(self) -> None:
        for num, lbl in self.step_badges.items():
            if num < self.current_step:
                lbl.configure(fg_color="#1f7a4c", text_color="white")
            elif num == self.current_step:
                lbl.configure(fg_color="#1f6aa5", text_color="white")
            else:
                lbl.configure(fg_color=("gray82", "gray28"), text_color=("gray30", "gray75"))

    def _show_step(self, step: int) -> None:
        self.current_step = step
        for frame in (self.step1_frame, self.step2_frame, self.step3_frame):
            frame.pack_forget()

        if step == 1:
            self._cancel_queue_poll()
            self.step1_frame.pack(fill="both", expand=True)
            if self._can_poll():
                self._schedule_poll()
        elif step == 2:
            self._cancel_poll()
            self._cancel_queue_poll()
            self._populate_step2()
            self.step2_frame.pack(fill="both", expand=True)
        elif step == 3:
            self._cancel_poll()
            self.step3_frame.pack(fill="both", expand=True)
            self._refresh_queue_status()

        self._update_step_badges()

    # ---------- Step 1: Viewer Auto-Detection & Selection ----------

    def _build_step1(self) -> None:
        f = self.step1_frame

        ctk.CTkLabel(
            f,
            text="مرحله اول: شناسایی خودکار یا انتخاب فایل",
            font=self.font_h2,
        ).pack(anchor="e", padx=20, pady=(16, 6))

        self.step1_banner = ctk.CTkLabel(
            f,
            text="در حال بررسی برنامه‌های باز...",
            font=self.font_body,
            corner_radius=8,
            height=42,
            padx=12,
        )
        self.step1_banner.pack(fill="x", padx=20, pady=(0, 12))

        self.viewer_rows: Dict[str, Tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        list_box = ctk.CTkFrame(f, fg_color=("gray92", "gray18"), corner_radius=10)
        list_box.pack(fill="x", padx=20, pady=(0, 12))

        for key, label in VIEWER_ORDER:
            row = ctk.CTkFrame(list_box, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=8)

            name_lbl = ctk.CTkLabel(row, text=label, font=self.font_body, anchor="w")
            name_lbl.pack(side="left")

            status_lbl = ctk.CTkLabel(row, text="در حال بررسی...", font=self.font_small, anchor="e")
            status_lbl.pack(side="right")
            self.viewer_rows[key] = (name_lbl, status_lbl)

        self.selected_pdf_label = ctk.CTkLabel(
            f,
            text="هنوز فایلی انتخاب نشده است",
            font=self.font_small,
            wraplength=620,
            justify="left",
        )
        self.selected_pdf_label.pack(anchor="w", padx=22, pady=(2, 12))

        btns = ctk.CTkFrame(f, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=(0, 10))

        self.browse_btn = ctk.CTkButton(
            btns,
            text="انتخاب دستی فایل",
            font=self.font_btn,
            height=40,
            width=155,
            command=self._browse_file,
        )
        self.browse_btn.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btns,
            text="بررسی مجدد",
            font=self.font_body,
            height=40,
            width=110,
            fg_color=("gray75", "gray30"),
            hover_color=("gray65", "gray38"),
            text_color=("black", "white"),
            command=lambda: self._trigger_scan_async(reschedule=True, force_rescan=True),
        ).pack(side="left")

        self.step1_next_btn = ctk.CTkButton(
            btns,
            text="ادامه",
            font=self.font_btn,
            height=40,
            width=130,
            fg_color="#1f7a4c",
            hover_color="#18603c",
            state="disabled",
            command=lambda: self._show_step(2),
        )
        self.step1_next_btn.pack(side="right")

        ctk.CTkLabel(
            f,
            text="فایل باز شده در مرورگر به‌صورت خودکار از نوار آدرس خوانده و انتخاب می‌شود",
            font=self.font_small,
            text_color=("gray40", "gray65"),
        ).pack(anchor="e", padx=20, pady=(8, 2))

        ctk.CTkLabel(
            f,
            text="فرمت‌های پشتیبانی‌شده: PDF و HTML  •  چاپ عکس فعلاً پشتیبانی نمی‌شود",
            font=self.font_small,
            text_color=("gray45", "gray60"),
        ).pack(anchor="e", padx=20, pady=(0, 10))

    def _schedule_poll(self) -> None:
        self._cancel_poll()
        if self._can_poll():
            self._poll_job = self.after(4000, lambda: self._trigger_scan_async(reschedule=True))

    def _cancel_poll(self) -> None:
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None

    def _trigger_scan_async(self, reschedule: bool = False, force_rescan: bool = False) -> None:
        if self.current_step != 1 or self.is_scanning:
            if reschedule:
                self._schedule_poll()
            return

        if force_rescan:
            self.user_cleared_manual = False

        self.is_scanning = True

        def worker() -> None:
            statuses = detect_viewer_files(read_urls=True)
            self.after(0, lambda: self._apply_scan_results(statuses, reschedule))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_scan_results(self, statuses: Dict[str, dict], reschedule: bool) -> None:
        self.is_scanning = False
        if self.current_step != 1:
            return

        any_found = False
        auto_path: Optional[Path] = None
        auto_online_url: Optional[str] = None
        auto_online_name: Optional[str] = None
        detected_name: Optional[str] = None
        detected_source: Optional[str] = None

        for key, info in statuses.items():
            _, status_lbl = self.viewer_rows[key]
            if info["file_found"]:
                any_found = True
                if info["local_path"] is not None and auto_path is None:
                    auto_path = info["local_path"]
                    detected_name = info["file_name"]
                    detected_source = info["label"]
                elif info.get("online_url") and auto_online_url is None:
                    auto_online_url = info["online_url"]
                    auto_online_name = info["file_name"]
                    detected_name = info["file_name"]
                    detected_source = info["label"]
                elif detected_name is None:
                    detected_name = info["file_name"]
                    detected_source = info["label"]

                if info["local_path"] is not None:
                    status_lbl.configure(
                        text="انتخاب شد ✓",
                        text_color=("#1a7f37", "#4ade80"),
                    )
                elif info.get("online_url"):
                    status_lbl.configure(
                        text="لینک آنلاین شناسایی شد",
                        text_color=("#1f6aa5", "#60a5fa"),
                    )
                else:
                    status_lbl.configure(
                        text="فایل شناسایی شد",
                        text_color=("#9a6700", "#fbbf24"),
                    )
            elif info["running"]:
                status_lbl.configure(
                    text="باز است — سند پیدا نشد",
                    text_color=("#9a6700", "#fbbf24"),
                )
            else:
                status_lbl.configure(
                    text="باز نیست",
                    text_color=("gray45", "gray60"),
                )

        # 1. Auto-select exact local file from browser address bar
        if (
            auto_path is not None
            and not self.is_converting
            and not self.is_downloading_online
            and not self.user_cleared_manual
            and auto_path != self.selected_source_path
        ):
            self._open_file_async(auto_path, from_auto=True)
            if reschedule:
                self._schedule_poll()
            return

        # 2. Auto-download online PDF from browser address bar with visible popup
        if (
            auto_online_url is not None
            and not self.is_converting
            and not self.is_downloading_online
            and not self.user_cleared_manual
            and auto_online_url not in self._attempted_online_urls
        ):
            self._attempted_online_urls.add(auto_online_url)
            self._start_online_pdf_download(auto_online_url, auto_online_name or "document.pdf")
            if reschedule:
                self._schedule_poll()
            return

        if self.is_converting:
            self.step1_banner.configure(
                text="در حال آماده‌سازی فایل...",
                fg_color=("#fef3c7", "#3d2f14"),
                text_color=("#78350f", "#fde68a"),
            )
            self.step1_next_btn.configure(state="disabled")
        elif self.selected_pdf is not None:
            self.step1_banner.configure(
                text=f"فایل آماده چاپ است  —  {self.total_pages} صفحه",
                fg_color=("#dcfce7", "#143d27"),
                text_color=("#14532d", "#bbf7d0"),
            )
            self.selected_pdf_label.configure(
                text=str(self.selected_source_path or self.display_name),
                text_color=("#1a7f37", "#4ade80"),
            )
            self.step1_next_btn.configure(state="normal")
        elif any_found:
            self.step1_banner.configure(
                text="سند آنلاین شناسایی شد — در صورت نیاز دستی انتخاب کنید",
                fg_color=("#fef3c7", "#3d2f14"),
                text_color=("#78350f", "#fde68a"),
            )
            self.selected_pdf_label.configure(
                text=f"{detected_source} : {detected_name}",
                text_color=("#9a6700", "#fbbf24"),
            )
            self.step1_next_btn.configure(state="disabled")
        else:
            self.step1_banner.configure(
                text="هنوز سندی در مرورگر یا برنامه باز نیست",
                fg_color=("#fee2e2", "#3f1d1d"),
                text_color=("#7f1d1d", "#fecaca"),
            )
            self.selected_pdf_label.configure(
                text="یک سند در مرورگر باز کنید یا دکمه انتخاب دستی فایل را بزنید",
                text_color=("gray35", "gray70"),
            )
            self.step1_next_btn.configure(state="disabled")

        if reschedule:
            self._schedule_poll()

    def _browse_file(self) -> None:
        if self.is_converting:
            return
        initial = str(Path.home() / "Downloads")
        path_str = filedialog.askopenfilename(
            title="انتخاب فایل چاپی",
            initialdir=initial if os.path.isdir(initial) else None,
            filetypes=[
                ("PDF & HTML files", "*.pdf *.html *.htm"),
                ("PDF files", "*.pdf"),
                ("HTML files", "*.html *.htm"),
                ("All files", "*.*"),
            ],
        )
        if path_str:
            self.user_cleared_manual = True
            self._open_file_async(Path(path_str), from_auto=False)

    def _start_online_pdf_download(self, url: str, file_name: str) -> None:
        """Show a prominent modal popup while downloading and preparing an online PDF."""
        self.is_downloading_online = True
        cancel_event = threading.Event()

        dlg = ctk.CTkToplevel(self)
        dlg.title("دانلود فایل آنلاین")
        dlg.geometry("440x210")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()

        # Center dialog relative to main window
        self.update_idletasks()
        x = self.winfo_x() + (self.winfo_width() - 440) // 2
        y = self.winfo_y() + (self.winfo_height() - 210) // 2
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")

        ctk.CTkLabel(
            dlg,
            text="در حال دانلود و آماده‌سازی فایل آنلاین",
            font=self.font_h2,
        ).pack(pady=(18, 6))

        ctk.CTkLabel(
            dlg,
            text=file_name,
            font=self.font_small,
            text_color=("gray35", "gray70"),
            wraplength=400,
        ).pack(pady=(0, 12))

        pbar = ctk.CTkProgressBar(dlg, width=380, height=12)
        pbar.pack(pady=(0, 8))
        pbar.set(0)

        status_lbl = ctk.CTkLabel(dlg, text="لطفاً کمی صبر کنید...", font=self.font_small)
        status_lbl.pack(pady=(0, 14))

        def on_cancel() -> None:
            cancel_event.set()
            status_lbl.configure(text="در حال لغو...")

        dlg.protocol("WM_DELETE_WINDOW", on_cancel)
        ctk.CTkButton(
            dlg,
            text="لغو",
            width=100,
            height=30,
            fg_color=("gray75", "gray30"),
            hover_color=("gray65", "gray38"),
            text_color=("black", "white"),
            command=on_cancel,
        ).pack()

        def progress_cb(done: int, total: int) -> None:
            if total > 0:
                pct = min(1.0, done / total)
                msg = f"دانلود شده: {int(pct * 100)}%"
            else:
                pct = 0.5
                msg = f"دانلود شده: {done // 1024} KB"
            self.after(0, lambda: (pbar.set(pct), status_lbl.configure(text=msg)) if dlg.winfo_exists() else None)

        def finish(temp_pdf: Optional[Path], error: Optional[str]) -> None:
            self.is_downloading_online = False
            try:
                if dlg.winfo_exists():
                    dlg.grab_release()
                    dlg.destroy()
            except Exception:
                pass

            if error is not None or temp_pdf is None:
                if not cancel_event.is_set():
                    messagebox.showwarning(
                        "خطا در دانلود فایل آنلاین",
                        error or "امکان دانلود خودکار این فایل وجود نداشت. لطفاً آن را از مرورگر ذخیره کنید.",
                    )
                return

            if self._load_pdf_file(temp_pdf, source_path=temp_pdf, is_temp=True, silent=False):
                self.display_name = file_name
                self.selected_source_path = None
                self._refresh_step1_ready_state()

        def worker() -> None:
            temp_pdf: Optional[Path] = None
            err: Optional[str] = None
            try:
                temp_pdf = download_online_pdf(url, cancel_event, progress_cb=progress_cb)
                self.after(0, lambda: status_lbl.configure(text="در حال باز کردن فایل...") if dlg.winfo_exists() else None)
            except Exception as exc:
                err = str(exc)
            self.after(0, lambda: finish(temp_pdf, err))

        threading.Thread(target=worker, daemon=True).start()

    def _warn_unsupported_format(self, path: Path) -> None:
        ext = path.suffix.lower()
        if ext in IMAGE_EXTS:
            messagebox.showwarning(
                "فرمت پشتیبانی نمی‌شود",
                "چاپ مستقیم عکس فعلاً پشتیبانی نمی‌شود.\n"
                "لطفاً فایل PDF یا HTML انتخاب کنید.",
            )
        else:
            messagebox.showwarning(
                "فرمت پشتیبانی نمی‌شود",
                "این برنامه فقط از فایل‌های PDF و HTML پشتیبانی می‌کند.\n"
                "چاپ عکس فعلاً پشتیبانی نمی‌شود.",
            )

    def _open_file_async(self, path: Path, from_auto: bool = False) -> None:
        ext = path.suffix.lower()
        if ext not in SUPPORTED_EXTS:
            if not from_auto:
                self._warn_unsupported_format(path)
            return
        if ext in (".html", ".htm"):
            self.is_converting = True
            self.selected_source_path = path.resolve()
            self.browse_btn.configure(state="disabled")
            self.step1_next_btn.configure(state="disabled")
            self.step1_banner.configure(
                text="در حال تبدیل خودکار فایل HTML...",
                fg_color=("#fef3c7", "#3d2f14"),
                text_color=("#78350f", "#fde68a"),
            )
            self.selected_pdf_label.configure(text=str(path), text_color=("#9a6700", "#fbbf24"))

            def worker() -> None:
                temp_pdf: Optional[Path] = None
                err: Optional[str] = None
                try:
                    temp_pdf = convert_html_to_pdf(path)
                except Exception as exc:
                    err = str(exc)
                self.after(0, lambda: self._on_html_converted(path, temp_pdf, err, from_auto))

            threading.Thread(target=worker, daemon=True).start()
        else:
            if self._load_pdf_file(path, source_path=path, is_temp=False, silent=from_auto):
                self._refresh_step1_ready_state()

    def _on_html_converted(
        self,
        original_path: Path,
        temp_pdf: Optional[Path],
        error: Optional[str],
        from_auto: bool,
    ) -> None:
        self.is_converting = False
        self.browse_btn.configure(state="normal")
        if error is not None or temp_pdf is None:
            if not from_auto:
                messagebox.showerror("خطا در تبدیل فایل", error or "تبدیل ناموفق بود.")
            self.selected_source_path = None
            return
        if self._load_pdf_file(temp_pdf, source_path=original_path, is_temp=True, silent=from_auto):
            self._refresh_step1_ready_state()

    def _refresh_step1_ready_state(self) -> None:
        if self.current_step != 1 or self.selected_pdf is None:
            return
        self.step1_banner.configure(
            text=f"فایل آماده چاپ است  —  {self.total_pages} صفحه",
            fg_color=("#dcfce7", "#143d27"),
            text_color=("#14532d", "#bbf7d0"),
        )
        self.selected_pdf_label.configure(
            text=str(self.selected_source_path) if self.selected_source_path else self.display_name,
            text_color=("#1a7f37", "#4ade80"),
        )
        self.step1_next_btn.configure(state="normal")

    def _load_pdf_file(
        self,
        path: Path,
        source_path: Path,
        is_temp: bool,
        silent: bool = False,
    ) -> bool:
        try:
            doc = pymupdf.open(str(path))
            if doc.needs_pass:
                doc.close()
                if not silent:
                    messagebox.showwarning(
                        "فایل رمزدار",
                        "این فایل رمز عبور دارد. لطفاً نسخه بدون رمز آن را انتخاب کنید.",
                    )
                return False
            if doc.page_count == 0:
                doc.close()
                if not silent:
                    messagebox.showwarning("فایل خالی", "این فایل هیچ صفحه‌ای ندارد.")
                return False

            if self.pdf_doc is not None:
                try:
                    self.pdf_doc.close()
                except Exception:
                    pass
            self._cleanup_temp_pdf()

            self.pdf_doc = doc
            self.selected_pdf = path.resolve()
            self.selected_source_path = source_path.resolve()
            self.display_name = source_path.name
            self._temp_pdf_path = path.resolve() if is_temp else None
            self.total_pages = doc.page_count
            return True
        except Exception as exc:
            if not silent:
                messagebox.showerror("خطا در باز کردن فایل", str(exc))
            return False

    # ---------- Step 2: Print Settings ----------

    def _build_step2(self) -> None:
        f = self.step2_frame

        ctk.CTkLabel(f, text="مرحله دوم: تنظیمات چاپ", font=self.font_h2).pack(anchor="e", padx=20, pady=(18, 6))

        file_banner = ctk.CTkFrame(
            f,
            corner_radius=8,
            fg_color=("#dcfce7", "#143d27"),
            height=40,
        )
        file_banner.pack(fill="x", padx=20, pady=(0, 14))
        file_banner.pack_propagate(False)

        self.step2_pages_badge = ctk.CTkLabel(
            file_banner,
            text="",
            font=self.font_body,
            text_color=("#14532d", "#bbf7d0"),
        )
        self.step2_pages_badge.pack(side="left", padx=14)

        self.step2_file_label = ctk.CTkLabel(
            file_banner,
            text="",
            font=self.font_body,
            text_color=("#14532d", "#bbf7d0"),
        )
        self.step2_file_label.pack(side="right", padx=14)

        grid = ctk.CTkFrame(f, fg_color=("gray92", "gray18"), corner_radius=10)
        grid.pack(fill="x", padx=20, pady=(0, 12))

        label_w = 115

        self.start_var = ctk.StringVar(value="1")
        self.end_var = ctk.StringVar(value="1")
        self.custom_pages_var = ctk.StringVar(value="")
        self.start_var.trace_add("write", lambda *_: self._update_page_preview())
        self.end_var.trace_add("write", lambda *_: self._update_page_preview())
        self.custom_pages_var.trace_add("write", lambda *_: self._update_page_preview())

        # Start page (separate row, label on right, input on left)
        start_row = ctk.CTkFrame(grid, fg_color="transparent")
        start_row.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(start_row, text="از صفحه", font=self.font_body, width=label_w, anchor="e").pack(side="right", padx=(12, 0))
        ctk.CTkEntry(start_row, textvariable=self.start_var, width=110, justify="center").pack(side="right")

        # End page (separate row, label on right, input on left)
        end_row = ctk.CTkFrame(grid, fg_color="transparent")
        end_row.pack(fill="x", padx=16, pady=6)
        ctk.CTkLabel(end_row, text="تا صفحه", font=self.font_body, width=label_w, anchor="e").pack(side="right", padx=(12, 0))
        ctk.CTkEntry(end_row, textvariable=self.end_var, width=110, justify="center").pack(side="right")

        # Custom page selection (e.g. 1,3,5-8)
        custom_row = ctk.CTkFrame(grid, fg_color="transparent")
        custom_row.pack(fill="x", padx=16, pady=6)
        ctk.CTkLabel(custom_row, text="صفحات دلخواه", font=self.font_body, width=label_w, anchor="e").pack(side="right", padx=(12, 0))
        ctk.CTkEntry(
            custom_row,
            textvariable=self.custom_pages_var,
            width=260,
            justify="left",
            placeholder_text="1,3,5-8  (اختیاری)",
        ).pack(side="right")

        # Print mode (radio buttons — avoids Windows native Tk Menu reversing Persian word order)
        mode_row = ctk.CTkFrame(grid, fg_color="transparent")
        mode_row.pack(fill="x", padx=16, pady=8)
        self.mode_var = ctk.StringVar(value="همه صفحه‌ها")
        ctk.CTkLabel(mode_row, text="حالت چاپ", font=self.font_body, width=label_w, anchor="e").pack(side="right", padx=(12, 0), anchor="n", pady=(4, 0))

        mode_box = ctk.CTkFrame(mode_row, fg_color=("gray86", "gray22"), corner_radius=8)
        mode_box.pack(side="right", fill="x", expand=False)

        mode_choices = [
            "همه صفحه‌ها",
            "دو رو دستی هوشمند",
            "فقط صفحه‌های فرد",
            "فقط صفحه‌های زوج",
            "صفحه‌های زوج معکوس",
        ]
        for idx, text in enumerate(mode_choices):
            r = idx // 2
            c = 1 - (idx % 2)  # place first option on right column (RTL)
            ctk.CTkRadioButton(
                mode_box,
                text=text,
                variable=self.mode_var,
                value=text,
                font=self.font_small,
                radiobutton_width=16,
                radiobutton_height=16,
                command=self._update_page_preview,
            ).grid(row=r, column=c, sticky="e", padx=12, pady=5)

        # Printer
        printer_row = ctk.CTkFrame(grid, fg_color="transparent")
        printer_row.pack(fill="x", padx=16, pady=6)
        self.printer_var = ctk.StringVar(value="")
        ctk.CTkLabel(printer_row, text="انتخاب پرینتر", font=self.font_body, width=label_w, anchor="e").pack(side="right", padx=(12, 0))
        self.printer_menu = ctk.CTkOptionMenu(
            printer_row,
            variable=self.printer_var,
            values=["..."],
            font=self.font_body,
            width=360,
        )
        self.printer_menu.pack(side="right")

        # DPI (default highest quality: 600)
        dpi_row = ctk.CTkFrame(grid, fg_color="transparent")
        dpi_row.pack(fill="x", padx=16, pady=(6, 14))
        self.dpi_var = ctk.StringVar(value="600")
        ctk.CTkLabel(dpi_row, text="کیفیت چاپ", font=self.font_body, width=label_w, anchor="e").pack(side="right", padx=(12, 0))
        ctk.CTkOptionMenu(
            dpi_row,
            variable=self.dpi_var,
            values=["150", "200", "300", "600"],
            font=self.font_body,
            width=110,
        ).pack(side="right")

        self.preview_label = ctk.CTkLabel(f, text="", font=self.font_body, justify="right")
        self.preview_label.pack(anchor="e", padx=22, pady=(4, 14))

        btns = ctk.CTkFrame(f, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=(4, 16))

        ctk.CTkButton(
            btns,
            text="بازگشت",
            font=self.font_body,
            height=42,
            width=120,
            fg_color=("gray75", "gray30"),
            hover_color=("gray65", "gray38"),
            text_color=("black", "white"),
            command=lambda: self._show_step(1),
        ).pack(side="left")

        ctk.CTkButton(
            btns,
            text="شروع چاپ تک‌به‌تک",
            font=self.font_btn,
            height=42,
            width=200,
            fg_color="#1f7a4c",
            hover_color="#18603c",
            command=self._start_printing_session,
        ).pack(side="right")

    def _populate_step2(self) -> None:
        if self.selected_pdf is None:
            return
        self.step2_file_label.configure(text=self.display_name)
        self.step2_pages_badge.configure(text=f"{self.total_pages} صفحه")
        self.start_var.set("1")
        self.end_var.set(str(self.total_pages))
        self.custom_pages_var.set("")

        prefs = updater.load_print_prefs()
        valid_modes = [
            "همه صفحه‌ها",
            "دو رو دستی هوشمند",
            "فقط صفحه‌های فرد",
            "فقط صفحه‌های زوج",
            "صفحه‌های زوج معکوس",
        ]
        if prefs["mode"] in valid_modes:
            self.mode_var.set(prefs["mode"])
        if prefs["dpi"] in ("150", "200", "300", "600"):
            self.dpi_var.set(prefs["dpi"])
        else:
            self.dpi_var.set("600")

        printers, default_printer = list_printers()
        if printers:
            self.printer_menu.configure(values=printers)
            if prefs["printer"] in printers:
                self.printer_var.set(prefs["printer"])
            else:
                self.printer_var.set(default_printer or printers[0])
        else:
            self.printer_menu.configure(values=["پرینتری پیدا نشد"])
            self.printer_var.set("پرینتری پیدا نشد")

        self._update_page_preview()

    def _compute_pages(self) -> Optional[Tuple[List[int], bool, int]]:
        """Return (pages_list, is_smart_duplex, duplex_split_index) or None if invalid."""
        if self.total_pages <= 0:
            return None

        custom_raw = self.custom_pages_var.get().strip()
        if custom_raw:
            base_pages = parse_custom_pages(custom_raw, self.total_pages)
            if base_pages is None:
                return None
        else:
            s_raw = self.start_var.get().strip()
            e_raw = self.end_var.get().strip()
            if not s_raw.isdigit() or not e_raw.isdigit():
                return None
            s, e = int(s_raw), int(e_raw)
            if not (1 <= s <= e <= self.total_pages):
                return None
            base_pages = list(range(s, e + 1))

        mode = self.mode_var.get()
        if mode == "دو رو دستی هوشمند":
            odds = [p for p in base_pages if p % 2 == 1]
            evens = [p for p in base_pages if p % 2 == 0][::-1]
            if not odds and not evens:
                return ([], False, 0)
            return (odds + evens, bool(odds and evens), len(odds))
        if "فرد" in mode:
            return ([p for p in base_pages if p % 2 == 1], False, 0)
        if "معکوس" in mode:
            return ([p for p in base_pages if p % 2 == 0][::-1], False, 0)
        if "زوج" in mode:
            return ([p for p in base_pages if p % 2 == 0], False, 0)
        return (base_pages, False, 0)

    def _update_page_preview(self) -> None:
        computed = self._compute_pages()
        if computed is None:
            self.preview_label.configure(
                text=f"لطفاً بازه یا الگوی صفحات معتبر وارد کنید (1 تا {self.total_pages})",
                text_color=("#cf222e", "#f87171"),
            )
            return
        pages, is_duplex, split_idx = computed
        if not pages:
            self.preview_label.configure(
                text="با این فیلتر صفحه‌ای برای چاپ باقی نمی‌ماند",
                text_color=("#9a6700", "#fbbf24"),
            )
        elif is_duplex:
            evens_count = len(pages) - split_idx
            self.preview_label.configure(
                text=f"دو رو هوشمند: {split_idx} صفحه فرد و سپس {evens_count} صفحه زوج",
                text_color=("#1a7f37", "#4ade80"),
            )
        else:
            self.preview_label.configure(
                text=f"تعداد صفحات آماده چاپ: {len(pages)} صفحه",
                text_color=("#1a7f37", "#4ade80"),
            )

    def _confirm_existing_jobs(self, printer: str, jobs: List[dict]) -> bool:
        """
        Ask user whether to cancel active print jobs on the same printer.
        Returns True to proceed (after cancelling), False to abort starting this print.
        """
        count = len(jobs)
        ans = messagebox.askyesno(
            "چاپ قبلی در حال انجام است",
            f"روی پرینتر «{printer}» تعداد {count} کار چاپ در صف یا در حال انجام است.\n\n"
            "آیا پرینت‌های قبلی لغو شوند و این چاپ شروع شود؟\n"
            "• بله = لغو پرینت‌های قبلی و شروع این چاپ\n"
            "• خیر = انصراف تا پرینت قبلی تمام شود",
        )
        if not ans:
            return False
        cancelled, failed = cancel_printer_jobs(printer)
        if failed > 0 and cancelled == 0:
            messagebox.showwarning(
                "خطا در لغو صف چاپ",
                "امکان لغو خودکار برخی از کارهای قبلی وجود نداشت (ممکن است نیاز به دسترسی مدیر داشته باشد).",
            )
        return True

    def _start_printing_session(self) -> None:
        computed = self._compute_pages()
        if not computed or not computed[0]:
            messagebox.showwarning("تنظیمات نامعتبر", "لطفاً بازه یا الگوی صفحات معتبری انتخاب کنید.")
            return

        pages, is_duplex, split_idx = computed
        printer = self.printer_var.get().strip()
        if not printer or printer == "پرینتری پیدا نشد":
            messagebox.showerror("خطا", "هیچ پرینتر فعالی روی ویندوز پیدا نشد.")
            return

        # Check if there are previous print jobs on THIS same printer
        existing_jobs = get_printer_jobs(printer)
        if existing_jobs:
            if not self._confirm_existing_jobs(printer, existing_jobs):
                return

        # Save user preferences for next launch
        updater.save_print_prefs(printer, self.dpi_var.get(), self.mode_var.get())

        self.print_pages = pages
        self.print_index = 0
        self.duplex_active = is_duplex
        self.duplex_split_index = split_idx
        self.duplex_prompt_shown = False
        self.selected_printer = printer
        self.selected_dpi = int(self.dpi_var.get())
        self.print_finished = False
        self.is_printing = False

        self.step3_progress.set(0)
        if is_duplex:
            odds = pages[:split_idx]
            self.step3_status.configure(
                text=f"دو رو هوشمند: آماده چاپ یکجای {len(odds)} صفحه فرد",
                fg_color=("#dbeafe", "#1e3a5f"),
                text_color=("#1e3a8a", "#bfdbfe"),
            )
            self.step3_next_btn.configure(text=f"چاپ یکجای صفحه‌های فرد ({len(odds)})", state="normal", fg_color="#1f7a4c")
        else:
            self.step3_status.configure(
                text=f"آماده ارسال اولین صفحه — شماره {pages[0]}",
                fg_color=("#dbeafe", "#1e3a5f"),
                text_color=("#1e3a8a", "#bfdbfe"),
            )
            self.step3_next_btn.configure(text=f"چاپ صفحه {pages[0]}", state="normal", fg_color="#1f7a4c")
        self.step3_counter.configure(text=f"0 از {len(pages)} صفحه چاپ شده")
        self.step3_reprint_btn.configure(state="disabled")
        self._render_preview_page(pages[0])
        self._show_step(3)

    # ---------- Step 3: Manual Enter Printing + Large Thumbnail + Live Queue ----------

    def _build_step3(self) -> None:
        f = self.step3_frame

        # Two-column layout: Left = Large Preview Card, Right = Controls & Live Queue Status
        body = ctk.CTkFrame(f, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=14)

        # Left preview panel (generous size so content is clearly readable)
        preview_card = ctk.CTkFrame(body, width=320, fg_color=("gray92", "gray18"), corner_radius=12)
        preview_card.pack(side="left", fill="y", padx=(0, 14))
        preview_card.pack_propagate(False)

        self.preview_title_lbl = ctk.CTkLabel(preview_card, text="پیش‌نمایش صفحه", font=self.font_h2)
        self.preview_title_lbl.pack(pady=(12, 8))

        self.preview_img_lbl = ctk.CTkLabel(
            preview_card,
            text="بدون پیش‌نمایش",
            font=self.font_small,
            text_color=("gray45", "gray60"),
        )
        self.preview_img_lbl.pack(expand=True, padx=10, pady=(0, 12))

        # Right controls panel
        right = ctk.CTkFrame(body, fg_color="transparent")
        right.pack(side="right", fill="both", expand=True)

        ctk.CTkLabel(right, text="مرحله سوم: چاپ مرحله‌به‌مرحله", font=self.font_h2).pack(anchor="e", pady=(4, 10))

        self.queue_status_lbl = ctk.CTkLabel(
            right,
            text="وضعیت پرینتر: در حال بررسی...",
            font=self.font_small,
            corner_radius=8,
            height=34,
            padx=12,
        )
        self.queue_status_lbl.pack(fill="x", pady=(0, 16))

        self.step3_counter = ctk.CTkLabel(right, text="", font=self.font_h2)
        self.step3_counter.pack(pady=(6, 8))

        self.step3_progress = ctk.CTkProgressBar(right, height=16)
        self.step3_progress.pack(fill="x", padx=8, pady=(0, 18))
        self.step3_progress.set(0)

        self.step3_status = ctk.CTkLabel(
            right,
            text="",
            font=self.font_body,
            corner_radius=10,
            height=82,
            wraplength=420,
            padx=14,
        )
        self.step3_status.pack(fill="x", pady=(0, 22))

        self.step3_next_btn = ctk.CTkButton(
            right,
            text="چاپ صفحه بعدی",
            font=ctk.CTkFont(family=self.font_family, size=15, weight="bold"),
            height=54,
            width=280,
            fg_color="#1f7a4c",
            hover_color="#18603c",
            command=self._send_next_page,
        )
        self.step3_next_btn.pack(pady=(4, 8))

        ctk.CTkLabel(
            right,
            text="Enter = چاپ صفحه بعدی    |    R = چاپ مجدد صفحه قبلی",
            font=self.font_small,
            text_color=("gray45", "gray60"),
        ).pack(pady=(0, 18))

        sub_btns = ctk.CTkFrame(right, fg_color="transparent")
        sub_btns.pack(pady=(0, 10))

        self.step3_reprint_btn = ctk.CTkButton(
            sub_btns,
            text="چاپ مجدد صفحه قبلی",
            font=self.font_body,
            height=38,
            width=180,
            state="disabled",
            command=self._reprint_last_page,
        )
        self.step3_reprint_btn.pack(side="left", padx=6)

        ctk.CTkButton(
            sub_btns,
            text="توقف و بازگشت",
            font=self.font_body,
            height=38,
            width=140,
            fg_color=("gray75", "gray30"),
            hover_color=("gray65", "gray38"),
            text_color=("black", "white"),
            command=lambda: self._show_step(2),
        ).pack(side="left", padx=6)

    def _render_preview_page(self, page_num: int) -> None:
        """Render a crisp, clearly readable preview of page_num inside Step 3."""
        if self.pdf_doc is None or not (1 <= page_num <= self.total_pages):
            return
        try:
            page = self.pdf_doc.load_page(page_num - 1)
            rect = page.rect
            max_w, max_h = 290, 410
            scale = min(max_w / max(rect.width, 1), max_h / max(rect.height, 1))
            mat = pymupdf.Matrix(scale * 1.5, scale * 1.5)
            pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB, alpha=False)
            pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            disp_w = max(1, int(rect.width * scale))
            disp_h = max(1, int(rect.height * scale))
            self._preview_ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(disp_w, disp_h))
            self.preview_img_lbl.configure(image=self._preview_ctk_img, text="")
            self.preview_title_lbl.configure(text=f"پیش‌نمایش صفحه {page_num}")
        except Exception:
            self.preview_img_lbl.configure(image=None, text="خطا در نمایش پیش‌نمایش")

    def _show_duplex_flip_dialog(self, odd_pages: List[int], even_pages: List[int]) -> None:
        """Show a clear, accurate step-by-step flip guide between odd and even batches."""
        dlg = ctk.CTkToplevel(self)
        dlg.title("راهنمای برگرداندن برگه‌ها")
        dlg.geometry("500x360")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()

        self.update_idletasks()
        x = self.winfo_x() + (self.winfo_width() - 500) // 2
        y = self.winfo_y() + (self.winfo_height() - 360) // 2
        dlg.geometry(f"+{max(0, x)}+{max(0, y)}")

        ctk.CTkLabel(
            dlg,
            text="مرحله اول تمام شد — صفحه‌های فرد چاپ شدند",
            font=self.font_h2,
            text_color=("#1a7f37", "#4ade80"),
        ).pack(pady=(16, 10))

        steps_card = ctk.CTkFrame(dlg, fg_color=("gray92", "gray18"), corner_radius=10)
        steps_card.pack(fill="x", padx=20, pady=(0, 10))

        guide_lines = [
            "1. صبر کنید تا تمام برگه‌های فرد از پرینتر خارج شوند.",
            "2. دسته برگه‌ها را بدون به‌هم زدن ترتیبشان بردارید.",
            "3. دسته را برعکس داخل سینی قرار دهید (روی چاپ‌شده به سمت پایین یا پشت به غلتک، مطابق جهت پرینتر شما).",
        ]
        for line in guide_lines:
            ctk.CTkLabel(
                steps_card,
                text=line,
                font=self.font_small,
                anchor="e",
                justify="right",
                wraplength=430,
            ).pack(fill="x", padx=14, pady=5)

        if len(odd_pages) > len(even_pages):
            last_odd = odd_pages[-1]
            ctk.CTkLabel(
                dlg,
                text=f"توجه: تعداد صفحات فرد است — صفحه {last_odd} (آخرین برگه) را کنار بگذارید!",
                font=self.font_small,
                text_color=("#9a6700", "#fbbf24"),
                wraplength=450,
            ).pack(pady=(2, 6))

        preview_order = "، ".join(map(str, even_pages[:10])) + (" ..." if len(even_pages) > 10 else "")
        ctk.CTkLabel(
            dlg,
            text=f"ترتیب چاپ پشت برگه‌ها:  {preview_order}",
            font=self.font_small,
            text_color=("gray35", "gray70"),
        ).pack(pady=(0, 14))

        ctk.CTkButton(
            dlg,
            text="آماده‌ام — چاپ یکجای صفحه‌های زوج",
            font=self.font_btn,
            height=42,
            width=280,
            fg_color="#1f7a4c",
            hover_color="#18603c",
            command=lambda: (dlg.grab_release(), dlg.destroy()),
        ).pack(pady=(0, 14))

    def _send_next_page(self) -> None:
        if self.is_printing or self.print_finished or self.print_index >= len(self.print_pages):
            return
        if self.duplex_active:
            if self.print_index < self.duplex_split_index:
                batch = self.print_pages[:self.duplex_split_index]
                self._dispatch_batch_print(batch, phase="odd")
            else:
                batch = self.print_pages[self.duplex_split_index:]
                self._dispatch_batch_print(batch, phase="even")
            return
        self._dispatch_print(self.print_pages[self.print_index], advance_on_success=True)

    def _dispatch_batch_print(self, batch: List[int], phase: str) -> None:
        if self.pdf_doc is None or self.selected_pdf is None or not batch:
            return
        self.is_printing = True
        self.step3_next_btn.configure(state="disabled")
        self.step3_reprint_btn.configure(state="disabled")
        phase_label = "فرد" if phase == "odd" else "زوج"
        self.step3_status.configure(
            text=f"در حال ارسال یکجای {len(batch)} صفحه {phase_label}...",
            fg_color=("#fef3c7", "#3d2f14"),
            text_color=("#78350f", "#fde68a"),
        )

        job_name = f"{Path(self.display_name).stem[:32]} - {phase.upper()} ({len(batch)}p)"
        printer = self.selected_printer
        dpi = self.selected_dpi
        base_done = 0 if phase == "odd" else self.duplex_split_index
        total_all = len(self.print_pages)

        def progress_cb(done_in_batch: int, _batch_total: int, page_num: int) -> None:
            overall = base_done + done_in_batch
            self.after(
                0,
                lambda: (
                    self.step3_progress.set(overall / total_all),
                    self.step3_counter.configure(text=f"{overall} از {total_all} صفحه ارسال شده"),
                    self._render_preview_page(page_num),
                ),
            )

        def worker() -> None:
            err: Optional[str] = None
            try:
                print_pages_batch(self.pdf_doc, batch, printer, dpi, job_name, progress_cb=progress_cb)
            except Exception as exc:
                err = str(exc)
            self.after(0, lambda: self._on_batch_done(phase, len(batch), err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_batch_done(self, phase: str, count: int, error: Optional[str]) -> None:
        self.is_printing = False
        total = len(self.print_pages)

        if error is not None:
            self.step3_status.configure(
                text="خطا در چاپ گروهی",
                fg_color=("#fee2e2", "#3f1d1d"),
                text_color=("#7f1d1d", "#fecaca"),
            )
            messagebox.showerror("خطا در چاپ", error)
            self.step3_next_btn.configure(state="normal")
            return

        if phase == "odd":
            self.print_index = self.duplex_split_index
            self.step3_progress.set(self.print_index / total)
            self.step3_counter.configure(text=f"{self.print_index} از {total} صفحه ارسال شده")
            even_pages = self.print_pages[self.duplex_split_index:]
            odd_pages = self.print_pages[:self.duplex_split_index]
            if not even_pages:
                self.print_finished = True
                self.step3_status.configure(
                    text="تمام صفحات با موفقیت ارسال شدند ✓",
                    fg_color=("#dcfce7", "#143d27"),
                    text_color=("#14532d", "#bbf7d0"),
                )
                self.step3_next_btn.configure(text="پایان یافت ✓", state="disabled")
                return

            self.step3_status.configure(
                text="روی اول تمام شد — برگه‌ها را برعکس بگذارید و دکمه را بزنید",
                fg_color=("#fef3c7", "#3d2f14"),
                text_color=("#78350f", "#fde68a"),
            )
            self.step3_next_btn.configure(
                text=f"چاپ یکجای صفحه‌های زوج ({len(even_pages)})",
                state="normal",
            )
            self._render_preview_page(even_pages[0])
            self.after(150, lambda: self._show_duplex_flip_dialog(odd_pages, even_pages))
        else:
            self.print_index = total
            self.print_finished = True
            self.step3_progress.set(1.0)
            self.step3_counter.configure(text=f"{total} از {total} صفحه ارسال شده")
            self.step3_status.configure(
                text="چاپ دو رو هوشمند با موفقیت انجام شد ✓",
                fg_color=("#dcfce7", "#143d27"),
                text_color=("#14532d", "#bbf7d0"),
            )
            self.step3_next_btn.configure(text="پایان یافت ✓", state="disabled")

    def _on_enter_key(self, _event) -> None:
        if self.current_step == 3 and not self.is_printing and not self.print_finished:
            self._send_next_page()

    def _on_reprint_key(self, _event) -> None:
        if self.current_step == 3 and not self.is_printing and not self.duplex_active and self.print_index > 0:
            self._reprint_last_page()

    def _reprint_last_page(self) -> None:
        if self.is_printing or self.print_index == 0 or self.duplex_active:
            return
        if self.pdf_doc is None or self.selected_pdf is None:
            return
        self._dispatch_print(self.print_pages[self.print_index - 1], advance_on_success=False)

    def _dispatch_print(self, page_num: int, advance_on_success: bool) -> None:
        if self.pdf_doc is None or self.selected_pdf is None:
            return
        self.is_printing = True
        self.step3_next_btn.configure(state="disabled")
        self.step3_reprint_btn.configure(state="disabled")
        self.step3_status.configure(
            text=f"در حال ارسال صفحه {page_num} به پرینتر...",
            fg_color=("#fef3c7", "#3d2f14"),
            text_color=("#78350f", "#fde68a"),
        )

        job_prefix = Path(self.display_name).stem[:40]
        printer = self.selected_printer
        dpi = self.selected_dpi

        def worker() -> None:
            err: Optional[str] = None
            try:
                print_single_page(self.pdf_doc, page_num, printer, dpi, job_prefix)
            except Exception as exc:
                err = str(exc)
            self.after(0, lambda: self._on_print_done(page_num, advance_on_success, err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_print_done(self, page_num: int, advance: bool, error: Optional[str]) -> None:
        self.is_printing = False
        total = len(self.print_pages)

        if error is not None:
            self.step3_status.configure(
                text=f"خطا در چاپ صفحه {page_num}",
                fg_color=("#fee2e2", "#3f1d1d"),
                text_color=("#7f1d1d", "#fecaca"),
            )
            messagebox.showerror("خطا در چاپ", error)
            self.step3_next_btn.configure(state="normal")
            if self.print_index > 0:
                self.step3_reprint_btn.configure(state="normal")
            return

        if advance:
            self.print_index += 1

        self.step3_progress.set(self.print_index / total)
        self.step3_counter.configure(text=f"{self.print_index} از {total} صفحه چاپ شده")
        self.step3_reprint_btn.configure(state="normal")

        if self.print_index >= total:
            self.print_finished = True
            self.step3_status.configure(
                text="تمام صفحات با موفقیت ارسال شدند ✓",
                fg_color=("#dcfce7", "#143d27"),
                text_color=("#14532d", "#bbf7d0"),
            )
            self.step3_next_btn.configure(text="پایان یافت ✓", state="disabled")
        else:
            next_p = self.print_pages[self.print_index]
            self._render_preview_page(next_p)
            self.step3_status.configure(
                text=f"صفحه {page_num} ارسال شد — کاغذ را برگردانید و دکمه را بزنید",
                fg_color=("#dbeafe", "#1e3a5f"),
                text_color=("#1e3a8a", "#bfdbfe"),
            )
            self.step3_next_btn.configure(text=f"چاپ صفحه {next_p}", state="normal")


if __name__ == "__main__":
    handles = acquire_single_instance()
    if handles is None:
        sys.exit(0)
    mutex_h, event_h = handles
    start_min = "--minimized" in sys.argv[1:]
    app = PPrinterApp(
        start_minimized=start_min,
        instance_mutex=mutex_h,
        show_event=event_h,
    )
    app.mainloop()
