@echo off
setlocal
title MediaTrace
cd /d "%~dp0"
if exist ".venv\.ready" goto run

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% -c "import sys; sys.exit(sys.version_info < (3, 12))" || goto nopython

echo First start. This sets up MediaTrace and needs the internet once. It takes some minutes.
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto failed
echo ok> ".venv\.ready"

:run
".venv\Scripts\python.exe" -m mediatrace web
if errorlevel 1 goto failed
exit /b 0

:nopython
echo MediaTrace needs Python 3.12 or newer. Get it from https://www.python.org/downloads/
echo Tick "Add python.exe to PATH" in the installer, then open this file again.
pause
exit /b 1

:failed
echo MediaTrace could not start. Read the message above.
pause
exit /b 1
