"""Chrome WebDriver factory.

Single responsibility: produce a configured Selenium Chrome WebDriver,
auto-installing chromedriver via webdriver-manager.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("e2e_bot.driver")


def build_driver(headless: bool = False, download_dir: Path | None = None,
                 page_load_timeout: int = 60):
    """Build a Selenium Chrome driver.

    Args:
        headless: run browser without a visible window
        download_dir: where Chrome should save downloads
        page_load_timeout: seconds before page-load is considered failed
    """
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.service import Service
        from selenium.webdriver.chrome.options import Options
    except ImportError as e:
        raise RuntimeError(
            "Selenium is not installed. Run:  pip install selenium==4.21.0"
        ) from e

    try:
        from webdriver_manager.chrome import ChromeDriverManager
    except ImportError as e:
        raise RuntimeError(
            "webdriver-manager is not installed. Run:  pip install webdriver-manager==4.0.1"
        ) from e

    opts = Options()
    if headless:
        opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--start-maximized")
    opts.add_argument("--window-size=1600,1000")
    opts.add_argument("--ignore-certificate-errors")
    # Speed: disable features that slow down page load without helping tests
    opts.add_argument("--disable-extensions")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--disable-infobars")
    opts.add_argument("--dns-prefetch-disable")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    # Suppress "Chrome is being controlled by automated test software" infobar
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)

    # Suppress Chrome's password / breach / save-password popups. These pop up
    # over Oracle's UI on the first login and freeze the bot's clicks.
    # Two-layer defense: command-line flags + prefs.
    opts.add_argument("--disable-features=PasswordCheck,PasswordLeakDetection,"
                      "PasswordChange,AutofillEnableAccountWalletStorage,"
                      "AutofillServerCommunication,AutofillCreditCardEnabled,"
                      "TranslateUI,InterestFeedV2,MediaRouter")
    opts.add_argument("--disable-popup-blocking")
    opts.add_argument("--disable-notifications")
    opts.add_argument("--disable-save-password-bubble")
    # Merge password-related prefs with any existing download prefs below
    password_prefs = {
        "credentials_enable_service":                     False,
        "profile.password_manager_enabled":               False,
        "profile.password_manager_leak_detection":        False,
        "profile.default_content_setting_values.notifications": 2,
        "autofill.profile_enabled":                       False,
        "autofill.credit_card_enabled":                   False,
        "safebrowsing.enabled":                           False,
        "safebrowsing.disable_download_protection":       True,
    }

    # Build the prefs dict — combine password suppression with optional
    # download configuration.
    prefs = dict(password_prefs)
    if download_dir:
        download_dir = Path(download_dir).resolve()
        download_dir.mkdir(parents=True, exist_ok=True)
        prefs.update({
            "download.default_directory": str(download_dir),
            "download.prompt_for_download": False,
        })
    opts.add_experimental_option("prefs", prefs)

    # Honour a user-pinned chromedriver if they have one (corporate firewall case)
    pinned = os.getenv("CHROMEDRIVER_PATH", "").strip().strip('"')
    if pinned and Path(pinned).exists():
        log.info(f"Using pinned chromedriver: {pinned}")
        service = Service(executable_path=pinned)
    else:
        log.info("Acquiring chromedriver via webdriver-manager...")
        try:
            raw_path = ChromeDriverManager().install()
        except Exception as e:
            raise RuntimeError(
                f"Could not download chromedriver. If your network blocks "
                f"chromedriver downloads, set CHROMEDRIVER_PATH in .env "
                f"pointing to a manually-downloaded chromedriver.exe. "
                f"Original error: {e}"
            ) from e

        # webdriver-manager 4.0.x has a known bug where it sometimes returns
        # the path to a non-executable file inside the extracted archive
        # (THIRD_PARTY_NOTICES, LICENSE, etc.) instead of chromedriver.exe.
        # Detect this and locate the actual executable in the same folder.
        driver_path = _resolve_chromedriver_executable(raw_path)
        log.info(f"Using chromedriver: {driver_path}")
        service = Service(executable_path=driver_path)

    try:
        driver = webdriver.Chrome(service=service, options=opts)
    except OSError as e:
        # WinError 193 = "%1 is not a valid Win32 application" — chromedriver
        # path is wrong arch or pointing at a non-executable file.
        if getattr(e, "winerror", None) == 193 or "not a valid Win32 application" in str(e):
            raise RuntimeError(
                f"Chromedriver at '{getattr(service, 'path', 'unknown')}' is not a "
                f"valid Windows executable. This usually means webdriver-manager "
                f"cached a corrupt or wrong-arch driver.\n\n"
                f"Fix in this order:\n"
                f"  1. Delete the webdriver-manager cache:\n"
                f"     Windows: rmdir /s /q \"%USERPROFILE%\\.wdm\"\n"
                f"     Then re-run the test — it will re-download a fresh driver.\n\n"
                f"  2. If step 1 doesn't fix it, download chromedriver manually:\n"
                f"     a. Check your Chrome version: open chrome://settings/help\n"
                f"     b. Download matching win64 driver from:\n"
                f"        https://googlechromelabs.github.io/chrome-for-testing/\n"
                f"     c. Extract chromedriver.exe somewhere stable\n"
                f"     d. Add to .env:  CHROMEDRIVER_PATH=C:\\path\\to\\chromedriver.exe\n"
                f"\nOriginal error: {e}"
            ) from e
        raise

    driver.set_page_load_timeout(page_load_timeout)
    # Implicit wait: Selenium retries element lookups for up to this many
    # seconds before raising NoSuchElementException. Set low (1s) because
    # all our locators have their own deadline loops — we don't want implicit
    # wait doubling the timeout on every miss.
    driver.implicitly_wait(1)
    log.info(f"Chrome started (headless={headless})")
    return driver


def _resolve_chromedriver_executable(raw_path: str) -> str:
    """webdriver-manager 4.0.x sometimes returns a path to a non-executable
    file inside the extracted archive (THIRD_PARTY_NOTICES, LICENSE.chromedriver,
    etc.) instead of chromedriver.exe. Find the real executable in the same
    folder and return its path.

    On Windows we expect chromedriver.exe; on Linux/Mac just chromedriver.
    """
    import platform
    p = Path(raw_path)
    is_windows = platform.system() == "Windows"
    expected_name = "chromedriver.exe" if is_windows else "chromedriver"

    # If the path itself is already correct, return it
    if p.name.lower() == expected_name.lower() and p.exists():
        return str(p)

    # Look in the same directory for the real chromedriver
    if p.exists():
        folder = p.parent
        candidates = list(folder.glob(f"**/{expected_name}"))
        # Filter out anything in NOTICES/LICENSE folders
        candidates = [c for c in candidates
                      if "third_party" not in str(c).lower()
                      and "notices" not in c.name.lower()]
        if candidates:
            real = candidates[0]
            log.warning(f"webdriver-manager returned wrong file ({p.name}); "
                        f"using {real} instead.")
            return str(real)

    # Last resort — return as-is and let Selenium fail with a clearer error
    log.warning(f"Could not verify chromedriver executable at {p}. "
                f"Will attempt anyway.")
    return str(p)
