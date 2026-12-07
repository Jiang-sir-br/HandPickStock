@echo off
rem Pure ASCII only -- cmd parses .bat in the OEM codepage and UTF-8 Chinese
rem bytes break the line structure. Chinese messages live in the .py files.
rem
rem Keeps the service running: if it exits, watchdog restarts it after 5s.
rem Stop with Ctrl+C, or close this window.
setlocal
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

set "PY="

rem 1) python on PATH, skipping the Microsoft Store alias
for /f "delims=" %%P in ('where python 2^>nul ^| findstr /i /v "WindowsApps"') do (
    if not defined PY "%%P" -c "import numpy" >nul 2>nul && set "PY=%%P"
)

rem 2) interpreters bundled with the IDE
if not defined PY (
    for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do (
        if not defined PY if exist "%%D\python.exe" (
            "%%D\python.exe" -c "import numpy" >nul 2>nul && set "PY=%%D\python.exe"
        )
    )
)

if not defined PY (
    echo [ERROR] No Python with numpy found. Run start.bat first to see the diagnosis.
    pause
    exit /b 1
)

echo [ok] python: %PY%
echo [ok] port:   %PORT%
echo.
echo Service is supervised. Close this window to stop it.
echo.

:loop
"%PY%" -m tools.watchdog %PORT%
echo.
echo [watchdog] exited. Restart in 10s (Ctrl+C to abort).
timeout /t 10 /nobreak >nul
goto loop
