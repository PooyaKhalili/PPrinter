# PPrinter v1.7.2

**PPrinter** is a lightweight Windows desktop app for single-sheet manual PDF & HTML printing. It sends one page at a time as an independent print job and waits for `Enter` before printing the next sheet.

## Key Features

- **Auto-detect from browser address bar:** Automatically reads the active tab path in **Google Chrome**, **Microsoft Edge**, and **Mozilla Firefox** via Windows UI Automation and selects local `.pdf` or `.html` files instantly.
- **Adobe Acrobat Reader support:** Detects open PDFs in Acrobat Reader with hex-encoded title decoding.
- **Online PDF auto-download:** Detects online `.pdf` URLs opened in browsers and downloads them with a clear modal progress popup before loading.
- **Supported formats:** `.pdf` and `.html`/`.htm` (images are not supported yet).
- **Duplex-friendly print modes:** Normal (all pages), **Smart Duplex** (odd pages → guided flip prompt → even pages reversed), odd only, even only, or even reversed.
- **Custom page selection:** Enter expressions like `1,3,5-8` or use start/end page fields.
- **Large page preview & live queue status:** Clear thumbnail preview of the next page plus real-time Windows spooler status (`Ready`, `Printing`, `Paper Jam`, `Out of Paper`, `Offline`).
- **Active print-job detection:** Warns if another job is active on the same printer and asks whether to cancel it or wait.
- **Saved preferences:** Remembers last printer, mode, and quality (defaulting to highest quality: `600 DPI`).
- **System Tray & low footprint:** Minimizes to the tray on close (`X`) with `Exit` in the tray menu, starts minimized on Windows boot, and uses ~0% CPU when idle.
- **Auto-updater (GitHub Releases):** Checks for updates in the background and shows a non-intrusive bottom-right toast with download progress. Also accessible manually from **Settings**.

## Installation

Download and run **`PPrinter_Setup_v1.7.2.exe`** from the Releases page (no Python or extra dependencies required).

## Build from Source

```bash
pip install -r requirements.txt
build_exe.bat
```

---

**Made By Pooya❤️**
