"""
Self-contained Windows Installer for PPrinter v1.2.
Installs PPrinter.exe into %LOCALAPPDATA%\\Programs\\PPrinter,
creates Desktop & Start Menu shortcuts (with PPrinter icon),
enables Windows Startup (--minimized in System Tray),
and removes old ManualPdfPrinter shortcuts/startup entries.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import winreg
from pathlib import Path
from tkinter import messagebox
import tkinter as tk

APP_NAME = "PPrinter"
LEGACY_NAME = "ManualPdfPrinter"
APP_TITLE = "PPrinter - چاپگر تک‌به‌تک PDF"
APP_VERSION = "1.5.1"
PAYLOAD_NAME = "PPrinter.exe"
ICON_NAME = "pprinter.ico"
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def resource_path(filename: str) -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / filename
    return Path(__file__).resolve().parent / filename


def get_install_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "Programs" / APP_NAME


def get_special_folder(name: str) -> Path:
    cmd = [
        "powershell",
        "-NoProfile",
        "-Command",
        f"[Environment]::GetFolderPath('{name}')",
    ]
    out = subprocess.check_output(cmd, creationflags=0x08000000, text=True).strip()
    return Path(out)


def create_shortcut(
    shortcut_path: Path,
    target_exe: Path,
    work_dir: Path,
    description: str,
    icon_path: Path,
) -> None:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(shortcut_path).replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{str(target_exe).replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{str(work_dir).replace(chr(39), chr(39)*2)}'; "
        f"$s.Description = '{description.replace(chr(39), chr(39)*2)}'; "
        f"$s.IconLocation = '{str(icon_path).replace(chr(39), chr(39)*2)},0'; "
        "$s.Save()"
    )
    subprocess.check_call(
        ["powershell", "-NoProfile", "-Command", ps],
        creationflags=0x08000000,
    )


def enable_startup(target_exe: Path) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{target_exe}" --minimized')


def cleanup_legacy(desktop_dir: Path, startmenu_dir: Path) -> None:
    # Kill legacy running process
    subprocess.run(
        ["taskkill", "/F", "/IM", f"{LEGACY_NAME}.exe"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x08000000,
    )
    # Remove legacy startup entry
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, LEGACY_NAME)
    except OSError:
        pass
    # Remove legacy shortcuts
    for old_lnk in (desktop_dir / f"{LEGACY_NAME}.lnk", startmenu_dir / f"{LEGACY_NAME}.lnk"):
        try:
            if old_lnk.exists():
                old_lnk.unlink()
        except OSError:
            pass


def write_uninstaller(install_dir: Path, desktop_lnk: Path, startmenu_lnk: Path) -> None:
    uninstall_bat = install_dir / "uninstall.bat"
    content = (
        "@echo off\r\n"
        "chcp 65001 > nul\r\n"
        f'taskkill /F /IM {PAYLOAD_NAME} > nul 2>&1\r\n'
        f'reg delete "HKCU\\{STARTUP_REG_PATH}" /v "{APP_NAME}" /f > nul 2>&1\r\n'
        f'if exist "{desktop_lnk}" del /F /Q "{desktop_lnk}"\r\n'
        f'if exist "{startmenu_lnk}" del /F /Q "{startmenu_lnk}"\r\n'
        "echo Uninstalled PPrinter successfully.\r\n"
        "pause\r\n"
    )
    uninstall_bat.write_text(content, encoding="utf-8")


def perform_install(create_desktop: bool = True, add_startup: bool = True) -> dict:
    payload = resource_path(PAYLOAD_NAME)
    icon_src = resource_path(ICON_NAME)
    if not payload.is_file():
        raise FileNotFoundError(f"فایل نصب‌شونده پیدا نشد: {payload}")

    install_dir = get_install_dir()
    install_dir.mkdir(parents=True, exist_ok=True)
    target_exe = install_dir / PAYLOAD_NAME
    target_icon = install_dir / ICON_NAME

    desktop_dir = get_special_folder("Desktop")
    startmenu_dir = get_special_folder("Programs")

    cleanup_legacy(desktop_dir, startmenu_dir)

    subprocess.run(
        ["taskkill", "/F", "/IM", PAYLOAD_NAME],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x08000000,
    )

    shutil.copy2(payload, target_exe)
    if icon_src.is_file():
        shutil.copy2(icon_src, target_icon)

    desktop_lnk = desktop_dir / f"{APP_NAME}.lnk"
    startmenu_lnk = startmenu_dir / f"{APP_NAME}.lnk"
    icon_for_lnk = target_icon if target_icon.is_file() else target_exe

    if create_desktop:
        create_shortcut(desktop_lnk, target_exe, install_dir, f"{APP_TITLE} v{APP_VERSION}", icon_for_lnk)
    create_shortcut(startmenu_lnk, target_exe, install_dir, f"{APP_TITLE} v{APP_VERSION}", icon_for_lnk)

    if add_startup:
        enable_startup(target_exe)

    write_uninstaller(install_dir, desktop_lnk, startmenu_lnk)

    return {
        "install_dir": str(install_dir),
        "exe": str(target_exe),
        "desktop_shortcut": str(desktop_lnk),
        "startmenu_shortcut": str(startmenu_lnk),
        "startup": add_startup,
    }


def main() -> None:
    silent = "--silent" in sys.argv[1:]
    if silent:
        info = perform_install(create_desktop=True, add_startup=True)
        print("INSTALLED:", info)
        return

    root = tk.Tk()
    root.title(f"نصب {APP_NAME} v{APP_VERSION}")
    root.geometry("460x270")
    root.resizable(False, False)

    ico = resource_path(ICON_NAME)
    if ico.is_file():
        try:
            root.iconbitmap(default=str(ico))
        except Exception:
            pass

    tk.Label(
        root,
        text=f"{APP_TITLE}  (v{APP_VERSION})",
        font=("Tahoma", 13, "bold"),
        pady=12,
    ).pack()

    tk.Label(
        root,
        text="این برنامه روی سیستم نصب می‌شود، شورتکات دسکتاپ با آیکون PPrinter\nمی‌سازد و با استارتاپ ویندوز (مینیمایز در System Tray) فعال می‌شود.",
        font=("Tahoma", 9),
        justify="center",
    ).pack(pady=(0, 10))

    desktop_var = tk.BooleanVar(value=True)
    startup_var = tk.BooleanVar(value=True)

    tk.Checkbutton(root, text="ایجاد شورتکات روی دسکتاپ", variable=desktop_var, font=("Tahoma", 9)).pack(anchor="e", padx=60)
    tk.Checkbutton(root, text="اجرا در استارتاپ ویندوز (Tray)", variable=startup_var, font=("Tahoma", 9)).pack(anchor="e", padx=60)

    def on_install() -> None:
        try:
            info = perform_install(
                create_desktop=desktop_var.get(),
                add_startup=startup_var.get(),
            )
            messagebox.showinfo(
                "نصب کامل شد",
                f"برنامه {APP_NAME} با موفقیت نصب شد!\n\nمسیر نصب:\n{info['exe']}",
            )
            root.destroy()
        except Exception as exc:
            messagebox.showerror("خطا در نصب", str(exc))

    tk.Button(
        root,
        text="نصب PPrinter",
        font=("Tahoma", 10, "bold"),
        bg="#1f7a4c",
        fg="white",
        width=18,
        height=2,
        command=on_install,
    ).pack(pady=14)

    tk.Label(root, text="Made By Pooya❤️", font=("Tahoma", 8), fg="gray").pack(side="bottom", pady=4)
    root.mainloop()


if __name__ == "__main__":
    main()
