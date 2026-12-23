@echo off
title JOBSHEET MZ COMPUTER CHUKAI
cd /d "%~dp0"

set "PYEXE="
if exist "%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe" (
    set "PYEXE=%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe"
) else (
    where python >nul 2>nul && set "PYEXE=python"
)

if "%PYEXE%"=="" (
    where py >nul 2>nul && set "PYEXE=py"
)

if "%PYEXE%"=="" (
    echo Could not find Python on this computer.
    echo Please install Python 3 or run app.py manually with Python.
    pause
    exit /b 1
)

echo Starting JOBSHEET MZ COMPUTER CHUKAI...
echo Keep this black window open while using the system.
echo.
"%PYEXE%" app.py
pause
