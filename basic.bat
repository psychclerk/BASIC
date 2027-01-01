@echo off
rem PyBASIC launcher: basic.bat [options] script.bas [args...]
rem Locates Python the same way the .py file association does, without
rem needing python.exe on PATH.

where py >nul 2>nul
if not errorlevel 1 goto :runpy

where python >nul 2>nul
if not errorlevel 1 goto :runpython

echo Python was not found on this machine.
echo Install Python from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^)
echo or disable the Microsoft Store python aliases, then re-open this window.
exit /b 1

:runpy
py "%~dp0basic.py" %*
exit /b %errorlevel%

:runpython
python "%~dp0basic.py" %*
exit /b %errorlevel%
