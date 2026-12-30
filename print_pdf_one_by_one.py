"""
Direct single-page PDF printer for Windows (manual Enter confirmation between pages).
Sends each page as an independent Windows GDI print job using PyMuPDF + pywin32 + Pillow.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
from pathlib import Path
from typing import List, Optional, Tuple

try:
    import pymupdf
except ImportError:
    print("Error: PyMuPDF is not installed. Run: pip install -r requirements.txt")
    sys.exit(1)

try:
    import win32con
    import win32print
except ImportError:
    print("Error: pywin32 is not installed. Run: pip install -r requirements.txt")
    sys.exit(1)

try:
    from PIL import Image, ImageWin
except ImportError:
    print("Error: Pillow is not installed. Run: pip install -r requirements.txt")
    sys.exit(1)


class _DOCINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_int),
        ("lpszDocName", wintypes.LPCWSTR),
        ("lpszOutput", wintypes.LPCWSTR),
        ("lpszDatatype", wintypes.LPCWSTR),
        ("fwType", wintypes.DWORD),
    ]


_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_gdi32.CreateDCW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
_gdi32.CreateDCW.restype = wintypes.HDC
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi32.GetDeviceCaps.restype = ctypes.c_int
_gdi32.StartDocW.argtypes = [wintypes.HDC, ctypes.POINTER(_DOCINFOW)]
_gdi32.StartDocW.restype = ctypes.c_int
_gdi32.EndDoc.argtypes = [wintypes.HDC]
_gdi32.EndDoc.restype = ctypes.c_int
_gdi32.StartPage.argtypes = [wintypes.HDC]
_gdi32.StartPage.restype = ctypes.c_int
_gdi32.EndPage.argtypes = [wintypes.HDC]
_gdi32.EndPage.restype = ctypes.c_int


def pick_pdf_with_dialog() -> Optional[str]:
    """Open a native Windows file picker dialog for choosing a PDF."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        file_path = filedialog.askopenfilename(
            title="انتخاب فایل PDF",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        root.destroy()
        return file_path or None
    except Exception:
        return None


def get_pdf_path(cli_arg: Optional[str]) -> Path:
    """Resolve PDF path from CLI argument, terminal input, or file dialog."""
    raw = cli_arg.strip() if cli_arg else ""
    while True:
        if not raw:
            raw = input(
                "مسیر فایل PDF را وارد کنید (یا فایل را اینجا بکشید و رها کنید؛ "
                "برای انتخاب با پنجره فقط Enter بزنید): "
            ).strip()
            if not raw:
                selected = pick_pdf_with_dialog()
                if not selected:
                    print("هیچ فایلی انتخاب نشد.")
                    continue
                raw = selected

        # Remove surrounding quotes added by Windows drag-and-drop
        cleaned = raw.strip().strip('"').strip("'")
        path = Path(cleaned).expanduser()
        if path.is_file() and path.suffix.lower() == ".pdf":
            return path.resolve()

        print(f"فایل PDF معتبر پیدا نشد: {cleaned}")
        raw = ""


def list_printers() -> Tuple[List[str], Optional[str]]:
    """Return all available Windows printers and the default printer name."""
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    printers = [info[2] for info in win32print.EnumPrinters(flags)]
    try:
        default_printer = win32print.GetDefaultPrinter()
    except Exception:
        default_printer = printers[0] if printers else None
    return printers, default_printer


def parse_custom_pages(spec: str, total_pages: int) -> Optional[List[int]]:
    """
    Parse custom page expression like '1,3,5-8' into a validated 1-indexed list.
    Returns None if syntax is invalid or any page is out of [1, total_pages].
    """
    raw = spec.strip()
    if not raw:
        return []
    result: List[int] = []
    seen = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            return None
        if "-" in token:
            bounds = token.split("-")
            if len(bounds) != 2:
                return None
            a_str, b_str = bounds[0].strip(), bounds[1].strip()
            if not a_str.isdigit() or not b_str.isdigit():
                return None
            a, b = int(a_str), int(b_str)
            if not (1 <= a <= total_pages and 1 <= b <= total_pages):
                return None
            step = 1 if a <= b else -1
            for p in range(a, b + step, step):
                if p not in seen:
                    seen.add(p)
                    result.append(p)
        else:
            if not token.isdigit():
                return None
            p = int(token)
            if not (1 <= p <= total_pages):
                return None
            if p not in seen:
                seen.add(p)
                result.append(p)
    return result


def get_printer_jobs(printer_name: str) -> List[dict]:
    """Return active/queued Windows spooler jobs for the given printer."""
    hprinter = None
    try:
        hprinter = win32print.OpenPrinter(printer_name)
        jobs = win32print.EnumJobs(hprinter, 0, -1, 1)
        return list(jobs) if jobs else []
    except Exception:
        return []
    finally:
        if hprinter is not None:
            try:
                win32print.ClosePrinter(hprinter)
            except Exception:
                pass


def cancel_printer_jobs(printer_name: str) -> Tuple[int, int]:
    """
    Attempt to cancel all queued/active jobs on the given printer.
    Returns (cancelled_count, failed_count).
    """
    cancelled = 0
    failed = 0
    hprinter = None
    try:
        hprinter = win32print.OpenPrinter(printer_name)
        jobs = win32print.EnumJobs(hprinter, 0, -1, 1)
        for job in jobs or []:
            job_id = job.get("JobId")
            if job_id is None:
                continue
            try:
                win32print.SetJob(hprinter, job_id, 0, None, win32print.JOB_CONTROL_DELETE)
                cancelled += 1
            except Exception:
                failed += 1
    except Exception:
        return 0, 1
    finally:
        if hprinter is not None:
            try:
                win32print.ClosePrinter(hprinter)
            except Exception:
                pass
    return cancelled, failed


def get_printer_status(printer_name: str) -> dict:
    """
    Query live printer status and job count from Windows Spooler.
    Returns dict with keys: state ('ready' | 'printing' | 'error' | 'offline'), label (Persian), jobs (int).
    """
    hprinter = None
    try:
        hprinter = win32print.OpenPrinter(printer_name)
        info = win32print.GetPrinter(hprinter, 2)
        status = int(info.get("Status", 0) or 0)
        jobs = win32print.EnumJobs(hprinter, 0, -1, 1) or []
        job_count = len(jobs)

        if status & getattr(win32print, "PRINTER_STATUS_PAPER_JAM", 0x00000008):
            return {"state": "error", "label": "گیر کردن کاغذ", "jobs": job_count}
        if status & getattr(win32print, "PRINTER_STATUS_PAPER_OUT", 0x00000010):
            return {"state": "error", "label": "کاغذ تمام شده است", "jobs": job_count}
        if status & getattr(win32print, "PRINTER_STATUS_OFFLINE", 0x00000080):
            return {"state": "offline", "label": "پرینتر آفلاین است", "jobs": job_count}
        if status & getattr(win32print, "PRINTER_STATUS_ERROR", 0x00000002):
            return {"state": "error", "label": "خطا در پرینتر", "jobs": job_count}
        if status & getattr(win32print, "PRINTER_STATUS_PAUSED", 0x00000001):
            return {"state": "error", "label": "پرینتر متوقف شده", "jobs": job_count}
        if status & getattr(win32print, "PRINTER_STATUS_PRINTING", 0x00000400) or job_count > 0:
            return {"state": "printing", "label": f"در حال چاپ ({job_count} کار در صف)", "jobs": job_count}
        return {"state": "ready", "label": "آماده چاپ", "jobs": 0}
    except Exception:
        return {"state": "offline", "label": "وضعیت در دسترس نیست", "jobs": 0}
    finally:
        if hprinter is not None:
            try:
                win32print.ClosePrinter(hprinter)
            except Exception:
                pass


def choose_printer() -> str:
    """Let the user choose a printer or accept the Windows default."""
    printers, default_printer = list_printers()
    if not printers:
        raise RuntimeError("هیچ پرینتری روی ویندوز پیدا نشد.")

    print("\nپرینترهای موجود:")
    for idx, name in enumerate(printers, start=1):
        tag = "  [پیش‌فرض]" if name == default_printer else ""
        print(f"  {idx}. {name}{tag}")

    while True:
        choice = input(
            f"\nشماره پرینتر را وارد کنید (برای پیش‌فرض فقط Enter بزنید): "
        ).strip()
        if not choice:
            if default_printer:
                return default_printer
            return printers[0]
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(printers):
                return printers[num - 1]
        print("لطفاً یک عدد معتبر از لیست وارد کنید.")


def ask_int(prompt: str, min_val: int, max_val: int, default: Optional[int] = None) -> int:
    """Prompt for an integer within [min_val, max_val]."""
    while True:
        raw = input(prompt).strip()
        if not raw and default is not None:
            return default
        if raw.isdigit():
            val = int(raw)
            if min_val <= val <= max_val:
                return val
        print(f"لطفاً عددی بین {min_val} تا {max_val} وارد کنید.")


def build_page_list(start_page: int, end_page: int) -> List[int]:
    """Ask user for ordering/parity mode and return the 1-indexed page list."""
    print("\nحالت پرینت:")
    print("  1. همه صفحه‌ها به ترتیب (پیش‌فرض)")
    print("  2. فقط صفحه‌های فرد (روی اول دو رو دستی)")
    print("  3. فقط صفحه‌های زوج - به ترتیب")
    print("  4. فقط صفحه‌های زوج - معکوس (از آخر به اول)")

    mode = ask_int("انتخاب حالت (1 تا 4، پیش‌فرض 1): ", 1, 4, default=1)
    pages = list(range(start_page, end_page + 1))

    if mode == 2:
        pages = [p for p in pages if p % 2 == 1]
    elif mode == 3:
        pages = [p for p in pages if p % 2 == 0]
    elif mode == 4:
        pages = [p for p in pages if p % 2 == 0][::-1]

    return pages


def render_page_to_image(page: pymupdf.Page, dpi: int) -> Image.Image:
    """Render a single PDF page to an RGB Pillow image."""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)


def fit_rect(img_w: int, img_h: int, box_w: int, box_h: int) -> Tuple[int, int, int, int]:
    """Compute centered aspect-ratio-preserving destination rectangle."""
    scale = min(box_w / img_w, box_h / img_h)
    draw_w = max(1, int(img_w * scale))
    draw_h = max(1, int(img_h * scale))
    left = (box_w - draw_w) // 2
    top = (box_h - draw_h) // 2
    return left, top, left + draw_w, top + draw_h


def print_single_page(
    doc: pymupdf.Document,
    page_number: int,
    printer_name: str,
    dpi: int,
    job_prefix: str,
) -> None:
    """Render and send exactly one PDF page as its own Windows print job."""
    print_pages_batch(doc, [page_number], printer_name, dpi, f"{job_prefix} - Page {page_number}")


def print_pages_batch(
    doc: pymupdf.Document,
    page_numbers: List[int],
    printer_name: str,
    dpi: int,
    job_name: str,
    progress_cb=None,
) -> None:
    """Render and send a batch of PDF pages inside a single Windows print job."""
    if not page_numbers:
        return

    hdc = _gdi32.CreateDCW("WINSPOOL", printer_name, None, None)
    if not hdc:
        raise RuntimeError(f"اتصال به پرینتر ناموفق بود: {printer_name}")

    try:
        printable_w = _gdi32.GetDeviceCaps(hdc, win32con.HORZRES)
        printable_h = _gdi32.GetDeviceCaps(hdc, win32con.VERTRES)

        doc_info = _DOCINFOW()
        doc_info.cbSize = ctypes.sizeof(_DOCINFOW)
        doc_info.lpszDocName = job_name
        doc_info.lpszOutput = None
        doc_info.lpszDatatype = None
        doc_info.fwType = 0

        if _gdi32.StartDocW(hdc, ctypes.byref(doc_info)) <= 0:
            raise RuntimeError("شروع کار چاپ (StartDoc) ناموفق بود.")
        try:
            total = len(page_numbers)
            for idx, page_number in enumerate(page_numbers, start=1):
                page = doc.load_page(page_number - 1)
                img = render_page_to_image(page, dpi=dpi)

                # Auto-rotate image if page orientation does not match printer orientation
                if (img.width > img.height) != (printable_w > printable_h):
                    img = img.rotate(90, expand=True)

                rect = fit_rect(img.width, img.height, printable_w, printable_h)
                dib = ImageWin.Dib(img)

                if _gdi32.StartPage(hdc) <= 0:
                    raise RuntimeError("شروع صفحه چاپ (StartPage) ناموفق بود.")
                dib.draw(int(hdc), rect)
                if _gdi32.EndPage(hdc) <= 0:
                    raise RuntimeError("پایان صفحه چاپ (EndPage) ناموفق بود.")

                if progress_cb is not None:
                    progress_cb(idx, total, page_number)
        finally:
            _gdi32.EndDoc(hdc)
    finally:
        _gdi32.DeleteDC(hdc)


def main() -> None:
    print("=== چاپ تک‌به‌تک فایل PDF (با تایید Enter) ===\n")

    cli_pdf = sys.argv[1] if len(sys.argv) > 1 else None
    pdf_path = get_pdf_path(cli_pdf)

    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:
        print(f"خطا در باز کردن فایل PDF: {exc}")
        sys.exit(1)

    with doc:
        if doc.needs_pass:
            pwd = input("این فایل رمز دارد. لطفاً رمز PDF را وارد کنید: ")
            if not doc.authenticate(pwd):
                print("رمز اشتباه است.")
                sys.exit(1)

        total_pages = doc.page_count
        if total_pages == 0:
            print("این PDF هیچ صفحه‌ای ندارد.")
            sys.exit(1)

        print(f"\nفایل: {pdf_path.name}")
        print(f"تعداد کل صفحه‌ها: {total_pages}")

        start_page = ask_int(
            f"\nاز صفحه چندم شروع شود؟ (1 تا {total_pages}): ",
            1,
            total_pages,
        )
        end_page = ask_int(
            f"تا صفحه چندم چاپ شود؟ ({start_page} تا {total_pages}): ",
            start_page,
            total_pages,
        )

        pages = build_page_list(start_page, end_page)
        if not pages:
            print("\nبا این تنظیمات هیچ صفحه‌ای برای چاپ وجود ندارد.")
            return

        printer_name = choose_printer()
        dpi = ask_int(
            "\nکیفیت چاپ DPI (پیش‌فرض 300، بازه 100 تا 600): ",
            100,
            600,
            default=300,
        )

        print("\n-----------------------------------------")
        print(f"پرینتر: {printer_name}")
        print(f"صفحه‌ها ({len(pages)} صفحه): {pages}")
        print(f"کیفیت: {dpi} DPI")
        print("-----------------------------------------")
        confirm = input("برای شروع و چاپ اولین صفحه Enter بزنید (یا q برای خروج): ").strip().lower()
        if confirm == "q":
            print("لغو شد.")
            return

        job_prefix = pdf_path.stem[:40]
        idx = 0
        while idx < len(pages):
            page_num = pages[idx]
            print(f"\n[{idx + 1}/{len(pages)}] در حال ارسال صفحه {page_num} به پرینتر...")
            try:
                print_single_page(doc, page_num, printer_name, dpi, job_prefix)
                print(f"صفحه {page_num} با موفقیت ارسال شد.")
            except Exception as exc:
                print(f"خطا در چاپ صفحه {page_num}: {exc}")
                retry = input("Enter = تلاش مجدد | s = رد کردن این صفحه | q = خروج: ").strip().lower()
                if retry == "q":
                    print("متوقف شد.")
                    return
                if retry == "s":
                    idx += 1
                continue

            if idx == len(pages) - 1:
                print("\nتمام صفحه‌های انتخاب‌شده چاپ شدند.")
                break

            next_page = pages[idx + 1]
            while True:
                action = input(
                    f"کاغذ را برگردانید/وارد کنید.\n"
                    f"Enter = چاپ صفحه بعدی ({next_page}) | r = چاپ مجدد صفحه {page_num} | q = خروج: "
                ).strip().lower()
                if action == "":
                    idx += 1
                    break
                if action == "r":
                    break
                if action == "q":
                    print("چاپ توسط کاربر متوقف شد.")
                    return
                print("دستور نامعتبر. Enter، r یا q را وارد کنید.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nچاپ توسط کاربر لغو شد.")
