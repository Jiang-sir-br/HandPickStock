@echo off
rem Pure ASCII only. cmd parses .bat in the OEM codepage, so UTF-8 Chinese
rem bytes would swallow quotes and newlines. Chinese messages live in the .py.
rem
rem Installs the app as a Windows service via nssm (auto-downloaded if missing).
rem Self-elevates: double-click is enough, a UAC prompt will appear.
rem
rem   install_service.bat            default port 8000
rem   install_service.bat 8010       custom port
rem   install_service.bat --check    diagnose only, no admin, no changes
rem   install_service.bat --remove   stop and remove the service
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ---------- self-elevate (skip for --check, it needs no rights) ----------
net session >nul 2>&1
if errorlevel 1 (
    if /i "%~1"=="--check" goto :run
    echo Requesting administrator privileges, please click "Yes" on the UAC prompt...
    rem %~1 is expanded at parse time (not a runtime variable), so it is safe
    rem inside a block. set/if-defined with %VAR% here would read an empty value.
    if "%~1"=="" (
        powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    ) else (
        powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%~1' -Verb RunAs"
    )
    if errorlevel 1 (
        echo.
        echo [ERROR] Could not elevate. Right-click this file and choose
        echo         "Run as administrator" instead.
        echo         Or use run_forever.bat, which needs no admin rights.
        pause
    )
    exit /b 0
)

:run
set "PY="

rem 1) python on PATH, skipping the Microsoft Store stub (exists but cannot run)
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
    echo [ERROR] No Python with numpy found.
    echo         Run start.bat once to see the full diagnosis.
    pause
    exit /b 1
)

"%PY%" "%~dp0install_service.py" %*
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" echo [exit code %RC%]
pause
exit /b %RC%
