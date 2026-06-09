@echo off
REM ============================================================================
REM  Reimagine Testing - Daily Launcher (fixed for Python 3.14+)
REM  Double-click this to start the dashboard.
REM  Run setup.bat first if you haven't already.
REM ============================================================================
setlocal
title Reimagine Testing
cd /d "%~dp0"

REM Cloud-sync warning (doesn't block, just informs)
set "CURRENT_PATH=%CD%"
set IN_SYNCED=0
echo %CURRENT_PATH% | findstr /I "OneDrive SharePoint Dropbox" >nul && set IN_SYNCED=1
if "%IN_SYNCED%"=="1" (
    echo.
    echo  WARNING: Running from a cloud-sync folder.
    echo  If you see "Permission denied" errors, move to C:\dev\reimagine-testing\
    echo.
)

REM -----------------------------------------------------------------------
REM  If .venv exists, use it. Otherwise fall back to system Python.
REM -----------------------------------------------------------------------
if exist .venv\Scripts\python.exe (
    echo  Using virtual environment ^(.venv\^)
    call .venv\Scripts\activate.bat
    set PYTHON_CMD=python
) else (
    echo  NOTE: .venv not found - trying system Python instead.
    echo  ^(Run setup.bat to create a proper venv next time.^)
    echo.

    REM Try py launcher versions 3.14 down to 3.11
    set PYTHON_CMD=
    for %%V in (3.14 3.13 3.12 3.11) do (
        if not defined PYTHON_CMD (
            py -%%V --version >nul 2>&1
            if not errorlevel 1 set PYTHON_CMD=py -%%V
        )
    )

    REM Fall back to plain python
    if not defined PYTHON_CMD (
        python --version >nul 2>&1
        if not errorlevel 1 set PYTHON_CMD=python
    )

    if not defined PYTHON_CMD (
        echo.
        echo  ERROR: No Python found. Install Python 3.11+ from https://www.python.org/
        echo.
        pause
        exit /b 1
    )

    echo  Found Python: %PYTHON_CMD%
)

REM Check .env exists
if not exist .env (
    echo  Note: No .env file found. Server will start in demo mode.
    echo  Oracle credentials needed for real browser runs.
    echo  Copy .env.example to .env and fill in your details.
    echo.
)

REM Ensure output folders exist (safe to run every time)
if not exist logs                mkdir logs
if not exist screenshots         mkdir screenshots
if not exist reports             mkdir reports
if not exist reports\snapshots   mkdir reports\snapshots
if not exist test_scripts        mkdir test_scripts
if not exist test_data\downloads mkdir test_data\downloads

echo.
echo  Reimagine Testing starting...
echo  Dashboard: http://localhost:5050
echo  Press Ctrl+C to stop.
echo.

start /B cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:5050"
%PYTHON_CMD% reimagine_server.py

pause
endlocal
