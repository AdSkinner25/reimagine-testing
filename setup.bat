@echo off
REM ============================================================================
REM  Reimagine Testing - Setup
REM  Safe to re-run anytime. All paths are relative - works on any machine.
REM ============================================================================
setlocal enabledelayedexpansion
title Reimagine Testing - Setup
cd /d "%~dp0"

echo.
echo ============================================================================
echo   Reimagine Testing - Setup
echo   Installs Python dependencies into a local .venv\ folder.
echo   Safe to re-run anytime - will rebuild .venv from scratch.
echo ============================================================================
echo.

REM ----------------------------------------------------------------------------
REM  [0/6] Warn if inside a cloud-sync folder (OneDrive etc causes file locks)
REM ----------------------------------------------------------------------------
echo [0/6] Checking install location...
set "CURRENT_PATH=%CD%"
set IN_SYNCED=0
echo !CURRENT_PATH! | findstr /I "OneDrive"    >nul && set IN_SYNCED=1
echo !CURRENT_PATH! | findstr /I "SharePoint"  >nul && set IN_SYNCED=1
echo !CURRENT_PATH! | findstr /I "Dropbox"     >nul && set IN_SYNCED=1
echo !CURRENT_PATH! | findstr /I "Google Drive">nul && set IN_SYNCED=1
echo !CURRENT_PATH! | findstr /I "iCloudDrive" >nul && set IN_SYNCED=1
echo !CURRENT_PATH! | findstr /I "Box Sync"    >nul && set IN_SYNCED=1

if "!IN_SYNCED!"=="1" (
    echo.
    echo  WARNING: This folder is inside a cloud-sync directory.
    echo  Python venvs contain thousands of small files that OneDrive keeps
    echo  locked while syncing. Move to C:\dev\reimagine-testing\ and re-run.
    echo.
    choice /C YN /M "Continue anyway (NOT recommended)"
    if errorlevel 2 (
        echo Setup cancelled.
        pause
        exit /b 2
    )
    echo       WARNING: Proceeding. Expect intermittent permission errors.
) else (
    echo       OK - not in a sync folder
)
echo.

REM ----------------------------------------------------------------------------
REM  [1/6] Find Python 3.11 or newer (tries py launcher first, then PATH)
REM ----------------------------------------------------------------------------
echo [1/6] Looking for Python 3.11 or newer...
set PY_CMD=
set PY_VER=
for %%V in (3.13 3.12 3.11) do (
    if not defined PY_CMD (
        py -%%V --version >nul 2>&1
        if not errorlevel 1 (
            set PY_CMD=py -%%V
            for /f "tokens=2 delims= " %%v in ('py -%%V --version 2^>^&1') do set PY_VER=%%v
        )
    )
)
if not defined PY_CMD (
    python --version >nul 2>&1
    if not errorlevel 1 (
        for /f "tokens=2 delims= " %%v in ('python --version 2^>^&1') do set PY_VER=%%v
        for /f "tokens=1,2 delims=." %%a in ("!PY_VER!") do (
            if %%a GEQ 3 if %%b GEQ 11 set PY_CMD=python
        )
    )
)
if not defined PY_CMD (
    echo.
    echo   ERROR: Python 3.11+ not found.
    echo   Download from https://www.python.org/downloads/
    echo   During install, CHECK "Add python.exe to PATH"
    echo   Then re-run setup.bat
    echo.
    pause
    exit /b 1
)
echo       Found Python !PY_VER!
echo.

REM ----------------------------------------------------------------------------
REM  [2/6] Check Google Chrome
REM ----------------------------------------------------------------------------
echo [2/6] Checking for Google Chrome...
set CHROME_FOUND=0
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe"      set CHROME_FOUND=1
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set CHROME_FOUND=1
if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"      set CHROME_FOUND=1

if "!CHROME_FOUND!"=="0" (
    echo.
    echo   WARNING: Google Chrome not found.
    echo   Download from https://www.google.com/chrome/
    echo   Without Chrome, only demo mode will work.
    echo.
    choice /C YN /M "Continue setup without Chrome"
    if errorlevel 2 ( pause & exit /b 1 )
) else (
    echo       Chrome found
)
echo.

REM ----------------------------------------------------------------------------
REM  [3/6] Create virtual environment (always rebuild for clean state)
REM ----------------------------------------------------------------------------
echo [3/6] Creating Python virtual environment (.venv\)...
if exist .venv (
    REM Rename instead of delete - instant, never blocks, works even when
    REM Windows Defender / VS Code / IDE has the folder open.
    REM The renamed folder is harmless and will be cleaned up below.
    set "VENV_OLD=.venv_old_%RANDOM%_%RANDOM%"
    rename .venv "!VENV_OLD!" >nul 2>&1
    if exist .venv (
        REM Rename failed - something has an exclusive lock on the folder itself.
        REM Kill any python from inside .venv, wait, retry once.
        taskkill /F /IM python.exe  >nul 2>&1
        taskkill /F /IM pythonw.exe >nul 2>&1
        timeout /t 3 /nobreak >nul
        rename .venv "!VENV_OLD!" >nul 2>&1
    )
    if exist .venv (
        echo.
        echo   ERROR: Cannot rename .venv. Please:
        echo     1. Close VS Code / PyCharm if the project is open
        echo     2. Close all other PowerShell / CMD windows
        echo     3. Right-click setup.bat and Run as Administrator
        echo.
        pause
        exit /b 1
    )
    echo       Renamed old .venv to !VENV_OLD!
)

REM Build fresh venv
%PY_CMD% -m venv .venv
if errorlevel 1 (
    echo   ERROR: Could not create virtual environment. Try as Administrator.
    pause
    exit /b 1
)
echo       Created

REM Clean up any leftover old venvs silently in the background
for /d %%D in (.venv_old_*) do start /b cmd /c "rmdir /s /q %%D 2>nul"
echo.

REM ----------------------------------------------------------------------------
REM  [4/6] Upgrade pip
REM ----------------------------------------------------------------------------
echo [4/6] Upgrading pip...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip --quiet --disable-pip-version-check
echo       Done
echo.

REM ----------------------------------------------------------------------------
REM  [5/6] Install packages (3 retry strategies for corporate networks)
REM ----------------------------------------------------------------------------
echo [5/6] Installing packages from requirements.txt...
echo       This takes 1-3 minutes on first install.
echo.

pip install -r requirements.txt --disable-pip-version-check
set INSTALL_RC=%errorlevel%

if !INSTALL_RC! NEQ 0 (
    echo   Retry 1: adding trusted-host flags for corporate SSL inspection...
    pip install -r requirements.txt --disable-pip-version-check ^
        --trusted-host pypi.org ^
        --trusted-host files.pythonhosted.org ^
        --trusted-host pypi.python.org
    set INSTALL_RC=!errorlevel!
)

if !INSTALL_RC! NEQ 0 (
    echo   Retry 2: adding --no-cache-dir...
    pip install -r requirements.txt --disable-pip-version-check ^
        --no-cache-dir ^
        --trusted-host pypi.org ^
        --trusted-host files.pythonhosted.org
    set INSTALL_RC=!errorlevel!
)

if !INSTALL_RC! NEQ 0 (
    echo.
    echo  ============================================================================
    echo   ERROR: Package install failed after 3 attempts.
    echo  ============================================================================
    echo.
    echo   Common fixes:
    echo     Corporate proxy  - pip config set global.proxy http://proxy:8080
    echo     SSL inspection   - pip config set global.cert C:\path\to\corp-ca.crt
    echo     Offline machine  - pip download -r requirements.txt -d wheels^/  (online)
    echo                        pip install --no-index --find-links=wheels^/ -r requirements.txt
    echo.
    pause
    exit /b 1
)

echo.
echo       Verifying key packages...
python -c "import flask, selenium, openpyxl; print('       Flask', flask.__version__); print('       Selenium', selenium.__version__); print('       openpyxl', openpyxl.__version__)" 2>nul
echo.

REM ----------------------------------------------------------------------------
REM  [6/6] Create .env if it doesn't exist
REM ----------------------------------------------------------------------------
echo [6/6] Setting up .env credentials file...
if exist .env (
    echo       .env already exists - leaving it alone
    echo       Edit with Notepad to update Oracle credentials
) else (
    if exist .env.example (
        copy /Y .env.example .env >nul
        echo       Created .env from template
        echo       IMPORTANT: Open .env in Notepad and fill in your Oracle credentials
    ) else (
        (
            echo # Reimagine Testing - credentials
            echo # Fill in your Oracle Fusion pod details, then save.
            echo.
            echo ORACLE_BASE_URL=https://your-pod.fa.us2.oraclecloud.com
            echo ORACLE_USERNAME=
            echo ORACLE_PASSWORD=
            echo.
            echo # Show Chrome window during runs (false) or hide it (true)
            echo HEADLESS=false
            echo.
            echo # Optional: pin a specific chromedriver.exe if webdriver-manager can't download
            echo # CHROMEDRIVER_PATH=C:\tools\chromedriver.exe
        ) > .env
        echo       Created .env - open it in Notepad and fill in credentials
    )
)
echo.

REM Ensure output folders exist
if not exist logs          mkdir logs
if not exist screenshots   mkdir screenshots
if not exist reports       mkdir reports
if not exist reports\snapshots mkdir reports\snapshots
if not exist test_scripts  mkdir test_scripts
if not exist test_data\downloads mkdir test_data\downloads
echo       Output folders ready
echo.

echo ============================================================================
echo   SETUP COMPLETE
echo ============================================================================
echo.
echo   Python:    !PY_VER!  (in .venv\)
echo   Dashboard: http://localhost:5050
echo.
echo   NEXT STEPS:
echo     1. Edit .env with Notepad - add your Oracle URL and credentials
echo     2. Double-click run.bat to start the dashboard
echo     3. Open http://localhost:5050 in Chrome
echo     4. Click "Browse Excel" and select your V7 workbook
echo.
echo   To PURGE screenshots and logs:  double-click purge_outputs.bat
echo ============================================================================
echo.
choice /C YN /M "Start the server now"
if errorlevel 2 goto :skip_start

echo.
echo Starting server...
start /B cmd /c "timeout /t 3 /nobreak >nul && start http://localhost:5050"
python reimagine_server.py
goto :end

:skip_start
echo Run later with:  run.bat

:end
echo.
pause
endlocal
