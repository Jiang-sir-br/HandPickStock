@echo off
rem Pure ASCII only. Do NOT put Chinese text in this file:
rem cmd parses batch files in the OEM codepage (GBK on zh-CN),
rem and UTF-8 Chinese bytes break the line structure of the script.
rem All user-facing messages live in start.py instead.
rem
rem Selection rule: a machine can have several Pythons (py launcher, python.org,
rem conda, IDE-bundled). We pick the first one that can already import numpy,
rem because that is the only dependency this project has. "First found" is wrong
rem -- it happily picks an empty 3.14 while the working 3.13 sits next to it.
setlocal
cd /d "%~dp0"

set "PY="
set "FALLBACK="

rem ---------- 1. python on PATH, skipping the Microsoft Store placeholder ----------
rem %LOCALAPPDATA%\Microsoft\WindowsApps\python.exe is an app-execution alias,
rem not a real interpreter: running it fails with "file not found".
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY (
        echo %%P| findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            "%%P" -c "import numpy" >nul 2>nul
            if not errorlevel 1 (
                set "PY=%%P"
            ) else (
                if not defined FALLBACK set "FALLBACK=%%P"
            )
        )
    )
)

rem ---------- 2. py launcher ----------
if not defined PY (
    py -3 -c "import numpy" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 if not defined FALLBACK set "FALLBACK=py -3"
)

rem ---------- 3. common install locations ----------
if not defined PY (
    for %%D in (
        "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
        "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
        "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
        "%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
        "C:\Python313\python.exe"
        "C:\Python312\python.exe"
    ) do (
        if not defined PY if exist %%D (
            %%D -c "import numpy" >nul 2>nul
            if not errorlevel 1 (
                set "PY=%%D"
            ) else (
                if not defined FALLBACK set "FALLBACK=%%D"
            )
        )
    )
)

rem ---------- 4. versions bundled with the IDE ----------
if not defined PY (
    for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do (
        if not defined PY if exist "%%D\python.exe" (
            "%%D\python.exe" -c "import numpy" >nul 2>nul
            if not errorlevel 1 (
                set "PY=%%D\python.exe"
            ) else (
                if not defined FALLBACK set "FALLBACK=%%D\python.exe"
            )
        )
    )
)

rem ---------- 5. nothing has numpy: fall back to any interpreter ----------
if not defined PY if defined FALLBACK set "PY=%FALLBACK%"

if not defined PY goto :nopython

:found
echo [ok] python: %PY%
%PY% "%~dp0start.py" %*
goto :done

:nopython
echo.
echo [ERROR] No usable Python found.
echo.
echo Found only the Microsoft Store placeholder, or nothing at all.
echo.
echo Fix it in one of two ways:
echo   1. Install Python 3.11+ from https://www.python.org/downloads/
echo      and check "Add Python to PATH" during setup.
echo   2. If Python is already installed, point this script at it:
echo          set PY=C:\path\to\python.exe
echo          start.bat
echo.
pause
exit /b 1

:done
echo.
if errorlevel 1 pause
