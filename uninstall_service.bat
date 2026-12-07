@echo off
rem Pure ASCII only. Stops and removes the Windows service.
rem Thin forwarder: install_service.bat already handles UAC elevation, python
rem discovery and the nssm lookup, so --remove reuses all of it.
setlocal
cd /d "%~dp0"

call "%~dp0install_service.bat" --remove
exit /b %ERRORLEVEL%
