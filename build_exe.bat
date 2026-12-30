@echo off
chcp 65001 > nul
set "SRC=%~dp0"
set "BUILD=%TEMP%\PPrinterBuild"
set "DIST=%SRC%"

echo [1/2] Building lean PPrinter.exe (v1.7.2)...
python -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --windowed ^
  --name PPrinter ^
  --icon "%SRC%pprinter.ico" ^
  --collect-all customtkinter ^
  --add-data "%SRC%pprinter.ico;." ^
  --add-data "%SRC%pprinter.png;." ^
  --exclude-module matplotlib ^
  --exclude-module scipy ^
  --exclude-module pandas ^
  --exclude-module numpy ^
  --exclude-module pytest ^
  --exclude-module unittest ^
  --paths "%SRC%" ^
  --workpath "%BUILD%\app_work" ^
  --specpath "%BUILD%" ^
  --distpath "%DIST%" ^
  "%SRC%app_gui.py"

if %ERRORLEVEL% NEQ 0 (
  echo App build FAILED!
  pause
  exit /b %ERRORLEVEL%
)

echo.
echo [2/2] Building PPrinter_Setup_v1.7.2.exe ...
python -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --windowed ^
  --name PPrinter_Setup_v1.7.2 ^
  --icon "%SRC%pprinter.ico" ^
  --add-data "%DIST%PPrinter.exe;." ^
  --add-data "%SRC%pprinter.ico;." ^
  --workpath "%BUILD%\setup_work" ^
  --specpath "%BUILD%" ^
  --distpath "%DIST%" ^
  "%SRC%installer.py"

if %ERRORLEVEL% NEQ 0 (
  echo Installer build FAILED!
  pause
  exit /b %ERRORLEVEL%
)

echo.
echo DONE:
echo   App:       "%DIST%PPrinter.exe"
echo   Installer: "%DIST%PPrinter_Setup_v1.7.2.exe"
pause
