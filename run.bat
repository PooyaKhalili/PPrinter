@echo off
chcp 65001 > nul
cd /d "%~dp0"
python print_pdf_one_by_one.py %*
echo.
pause
