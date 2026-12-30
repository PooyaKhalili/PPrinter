"""
Lightweight GitHub Releases auto-updater for PPrinter.
Uses only Python standard library (urllib + json) for zero extra dependencies.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Tuple

DEFAULT_GITHUB_REPO = "PooyaKhalili/PPrinter"


def get_config_path() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    cfg_dir = Path(local_app) / "Programs" / "PPrinter"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "updater.json"


def _load_config_dict() -> dict:
    cfg_path = get_config_path()
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_config_dict(data: dict) -> None:
    cfg_path = get_config_path()
    cfg_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_github_repo() -> str:
    """Load configured GitHub repository ('owner/repo') or default."""
    data = _load_config_dict()
    repo = str(data.get("github_repo", "")).strip()
    return repo or DEFAULT_GITHUB_REPO


def save_github_repo(repo: str) -> None:
    """Persist GitHub repository ('owner/repo' or full GitHub URL)."""
    data = _load_config_dict()
    data["github_repo"] = normalize_repo_slug(repo)
    _save_config_dict(data)


def load_print_prefs() -> dict:
    """Load saved print preferences with highest quality (600 DPI) default."""
    data = _load_config_dict()
    prefs = data.get("print_prefs")
    if not isinstance(prefs, dict):
        prefs = {}
    return {
        "printer": str(prefs.get("printer", "")).strip(),
        "dpi": str(prefs.get("dpi", "600")).strip() or "600",
        "mode": str(prefs.get("mode", "همه صفحه‌ها")).strip() or "همه صفحه‌ها",
    }


def save_print_prefs(printer: str, dpi: str, mode: str) -> None:
    """Persist last-used print preferences without losing GitHub repo config."""
    data = _load_config_dict()
    data["print_prefs"] = {
        "printer": printer.strip(),
        "dpi": str(dpi).strip(),
        "mode": mode.strip(),
    }
    _save_config_dict(data)


def normalize_repo_slug(value: str) -> str:
    """Convert 'https://github.com/user/repo' or 'user/repo' into 'user/repo'."""
    text = value.strip().rstrip("/")
    if not text:
        return ""
    match = re.search(r"github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?$", text, re.IGNORECASE)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    if "/" in text and " " not in text:
        parts = [p for p in text.split("/") if p]
        if len(parts) == 2:
            return f"{parts[0]}/{parts[1]}"
    return text


def parse_version(ver: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", ver)
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums)


def is_newer_version(remote_tag: str, current_version: str) -> bool:
    return parse_version(remote_tag) > parse_version(current_version)


def check_for_update(current_version: str, repo: Optional[str] = None) -> dict:
    """
    Check GitHub Releases API for a newer version.
    Returns dict with keys:
      status: 'empty' | 'up_to_date' | 'update_available' | 'error'
      version: str (remote tag if found)
      asset_url: str
      asset_name: str
      message: str
    """
    slug = normalize_repo_slug(repo if repo is not None else load_github_repo())
    if not slug:
        return {"status": "empty", "message": "لینک ریپازیتوری گیت‌هاب تنظیم نشده است"}

    api_url = f"https://api.github.com/repos/{slug}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PPrinter/{current_version}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"status": "up_to_date", "message": "نسخه جدیدی منتشر نشده است"}
        return {"status": "error", "message": f"خطا در ارتباط با سرور: {exc.code}"}
    except Exception:
        return {"status": "error", "message": "امکان بررسی بروزرسانی وجود ندارد"}

    tag = str(data.get("tag_name", "")).strip()
    if not tag or not is_newer_version(tag, current_version):
        return {"status": "up_to_date", "version": tag or current_version, "message": "برنامه به‌روز است"}

    assets = data.get("assets") or []
    chosen = None
    # Prefer direct PPrinter.exe for seamless self-replacement
    for asset in assets:
        name = str(asset.get("name", ""))
        if name.lower() == "pprinter.exe":
            chosen = asset
            break
    if chosen is None:
        for asset in assets:
            name = str(asset.get("name", "")).lower()
            if name.endswith(".exe"):
                chosen = asset
                break

    if chosen is None:
        return {
            "status": "up_to_date",
            "version": tag,
            "message": "فایل اجرایی در نسخه جدید پیدا نشد",
        }

    return {
        "status": "update_available",
        "version": tag.lstrip("vV"),
        "asset_name": str(chosen.get("name", "PPrinter.exe")),
        "asset_url": str(chosen.get("browser_download_url", "")),
        "message": f"نسخه جدید {tag.lstrip('vV')} موجود است",
    }


def download_asset(
    url: str,
    dest_name: str,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """Download an update file to TEMP with streaming progress callback."""
    fd, tmp_path = tempfile.mkstemp(prefix="pprinter_upd_", suffix="_" + dest_name)
    os.close(fd)
    dest = Path(tmp_path)

    req = urllib.request.Request(url, headers={"User-Agent": "PPrinter-Updater"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with dest.open("wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total)
        return dest
    except Exception:
        try:
            if dest.exists():
                dest.unlink()
        except OSError:
            pass
        raise


def apply_update_and_restart(downloaded_file: Path, asset_name: str) -> None:
    """Replace current executable (or launch setup) after this process exits."""
    is_setup = "setup" in asset_name.lower()
    current_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None

    # Strip PyInstaller environment variables so the newly launched .exe
    # does NOT try to load DLLs from this exiting process's deleted _MEI folder.
    clean_env = os.environ.copy()
    for key in list(clean_env.keys()):
        if key.startswith("_MEIPASS") or key.startswith("_PYI_"):
            clean_env.pop(key, None)
    clean_env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"

    if is_setup or current_exe is None:
        subprocess.Popen([str(downloaded_file), "--silent"], env=clean_env, close_fds=True)
        return

    fd, bat_path = tempfile.mkstemp(prefix="pprinter_apply_", suffix=".bat")
    os.close(fd)
    bat = Path(bat_path)
    script = (
        "@echo off\r\n"
        'set "_MEIPASS="\r\n'
        'set "_MEIPASS2="\r\n'
        'set "_PYI_APPLICATION_HOME_DIR="\r\n'
        'set "_PYI_ARCHIVE_FILE="\r\n'
        'set "_PYI_PARENT_PROCESS_LEVEL="\r\n'
        'set "_PYI_SPLASH_IPC="\r\n'
        'set "PYINSTALLER_RESET_ENVIRONMENT=1"\r\n'
        "timeout /t 2 /nobreak > nul\r\n"
        ":waitloop\r\n"
        f'move /Y "{downloaded_file}" "{current_exe}" > nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        "  timeout /t 1 /nobreak > nul\r\n"
        "  goto waitloop\r\n"
        ")\r\n"
        "timeout /t 1 /nobreak > nul\r\n"
        f'start "" /D "{current_exe.parent}" "{current_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    bat.write_text(script, encoding="utf-8")
    subprocess.Popen(
        ["cmd", "/c", str(bat)],
        env=clean_env,
        creationflags=0x08000000,  # CREATE_NO_WINDOW
        close_fds=True,
    )
