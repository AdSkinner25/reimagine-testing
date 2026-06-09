"""Authentication for Oracle Fusion — supports multiple login UX variants.

Oracle Fusion pods use different identity stacks depending on tenancy age,
region, and IAM configuration. This module tries each known login flow in
sequence and uses whichever one matches what's actually on the page.

Supported flows:
  • IDCS classic — two-step (username → Next → password → Sign In)
  • IAM / OCI Identity Domains — same two-step but different selectors
  • Classic Oracle Cloud login — single-page form (user + pass + Sign In)
  • Generic fallback — broad CSS selectors that work on most variants

Federated SSO (Microsoft, Okta, ADFS, Ping) is NOT supported and is
reported clearly. The bot cannot drive a third-party login page.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlparse

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import (
    NoSuchElementException, TimeoutException, ElementNotInteractableException,
)

log = logging.getLogger("e2e_bot.auth")


class AuthError(Exception):
    """Login failed and we can't proceed. Message is user-friendly."""


# Third-party IdP host patterns. If Oracle redirects here, the bot can't
# automate the login — federated SSO needs the user's MFA/cert/etc.
_BLOCKED_IDP_PATTERNS = (
    (r"login\.microsoftonline\.com", "Microsoft / Azure AD"),
    (r"\.okta\.com",                  "Okta"),
    (r"\.pingidentity\.com",          "PingIdentity"),
    (r"\.pingone\.com",               "PingOne"),
    (r"adfs\.",                       "ADFS"),
    (r"\.auth0\.com",                 "Auth0"),
    (r"/saml/",                       "SAML federation"),
)


def _identify_blocked_idp(url: str) -> str | None:
    """Return the IdP name if the URL is a known external IdP, else None."""
    if not url:
        return None
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    for pattern, label in _BLOCKED_IDP_PATTERNS:
        if re.search(pattern, host) or re.search(pattern, path):
            return label
    return None


def login_idcs(driver, base_url: str, username: str, password: str, timeout: int = 60) -> None:
    """Log in to Oracle Fusion.

    Despite the historical function name, this dispatcher tries multiple
    login flows (IDCS, IAM Identity Domains, classic single-page) and uses
    whichever matches the actual page. Raises AuthError on any failure with
    a message that tells the user what to do.
    """
    if not base_url:
        raise AuthError(
            "Oracle pod URL is not set. Open the dashboard's Configuration "
            "screen and fill in Oracle Pod URL (or set ORACLE_BASE_URL / "
            "ORACLE_URL in .env)."
        )
    if not username or not password:
        raise AuthError(
            "Oracle Username or Password is not set. Open the dashboard's "
            "Configuration screen and fill them in (or set ORACLE_USERNAME "
            "and ORACLE_PASSWORD in .env)."
        )

    # Echo what the bot is about to use so the user can verify the right
    # creds are loaded. Password is masked. Note: this appears in the bot
    # log but does NOT get shown to web users unless they read logs/.
    masked_pw = password[0] + "*" * (len(password) - 2) + password[-1] if len(password) > 2 else "***"
    log.info(f"Login attempt:")
    log.info(f"  URL:      {base_url}")
    log.info(f"  Username: {username}")
    log.info(f"  Password: {masked_pw}  ({len(password)} chars)")

    log.info(f"Navigating to {base_url}")
    driver.get(base_url)

    # Give the page up to `timeout` seconds to settle into a login state
    deadline = time.time() + timeout
    saw_login_page = False
    while time.time() < deadline:
        current = driver.current_url
        idp = _identify_blocked_idp(current)
        if idp:
            raise AuthError(
                f"Oracle redirected to {idp} ({current[:100]}). This pod uses "
                f"federated SSO, which the bot cannot drive automatically. "
                f"You would need to use a service account that bypasses SSO, "
                f"or run the bot inside a pre-authenticated browser session."
            )
        # Look for ANY recognisable login element
        if _looks_like_login_page(driver):
            saw_login_page = True
            break
        time.sleep(0.5)

    if not saw_login_page:
        raise AuthError(
            f"After {timeout}s, the page does not look like a login form. "
            f"Last URL: {driver.current_url[:120]}. "
            f"Either the pod URL is wrong, or there's a redirect issue. "
            f"Try opening the URL in a regular Chrome window to see what's there."
        )

    # Try each login flow in order. First one that finds its key element wins.
    log.info("On a login page. Detecting login flow...")
    flow_attempted = []

    if _try_two_step_login(driver, username, password, timeout, flow_attempted):
        log.info("Two-step login flow succeeded.")
    elif _try_single_page_login(driver, username, password, timeout, flow_attempted):
        log.info("Single-page login flow succeeded.")
    else:
        # All flows failed — give a useful diagnostic
        url = driver.current_url[:150]
        title = (driver.title or "")[:80]
        attempted_str = " then ".join(flow_attempted) if flow_attempted else "none"
        raise AuthError(
            f"Could not match this login page to any known Oracle Fusion login "
            f"flow.\n"
            f"  • Page URL:     {url}\n"
            f"  • Page title:   {title}\n"
            f"  • Tried:        {attempted_str}\n"
            f"\n"
            f"Fixes:\n"
            f"  1. Check ORACLE_BASE_URL / ORACLE_URL points at the Fusion home page\n"
            f"     (not the IDCS console directly).\n"
            f"  2. Open the URL in a normal browser. If you see Microsoft / Okta /\n"
            f"     ADFS, the pod uses federated SSO — the bot can't drive that.\n"
            f"  3. If the login page has unusual field IDs, run with --verbose\n"
            f"     and paste the page source so we can add selectors for it."
        )

    # Wait for redirect to the Fusion home (page that's NOT the login domain)
    log.info("Login submitted. Waiting for Fusion home page...")
    # Chrome sometimes shows "password found in data breach" or "save password"
    # popups right after submit. Dismiss them if they appear.
    _dismiss_chrome_password_popups(driver)
    _wait_for_post_login(driver, timeout)
    # One more dismissal pass after we're on the home page — popups can appear
    # later too (e.g. when Oracle JS triggers an autofill check).
    _dismiss_chrome_password_popups(driver)
    log.info("Successfully signed in.")


def _looks_like_login_page(driver) -> bool:
    """Heuristic: does this page contain a password field or recognised
    username field? Cheap probe, used to know when to stop waiting."""
    probes = [
        "input[type='password']",
        "input[name='userName']",
        "input[name='username']",
        "input[id*='username']",
        "input[id*='userName']",
        "input[name='user_name']",
        "[id*='signin']",
    ]
    for sel in probes:
        try:
            if driver.find_elements(By.CSS_SELECTOR, sel):
                return True
        except Exception:
            continue
    return False


def _try_two_step_login(driver, username, password, timeout, attempted: list) -> bool:
    """IDCS / IAM Identity Domains two-step flow.
    Step 1: username + Next, Step 2: password + Sign In.
    Returns True if completed successfully, False if this flow doesn't fit.
    """
    attempted.append("two-step (IDCS / IAM Identity Domains)")
    username_input = _find_first(driver, [
        # IDCS pipe-style IDs
        (By.CSS_SELECTOR, "input[id$='username|input']"),
        (By.CSS_SELECTOR, "input[id='idcs-signin-basic-signin-form-username|input']"),
        # IAM Identity Domains
        (By.CSS_SELECTOR, "input[name='userName']"),
        (By.CSS_SELECTOR, "oj-input-text[id*='username'] input"),
    ], timeout=8)

    if username_input is None:
        return False  # Not a two-step form, let caller try the next flow

    log.info("Two-step flow detected. Submitting username...")
    _send_keys_carefully(username_input, username)

    next_btn = _find_first(driver, [
        (By.ID, "idcs-signin-basic-signin-form-submit"),
        (By.CSS_SELECTOR, "button[id*='signin-form-submit']"),
        (By.CSS_SELECTOR, "oj-button[id*='submit']"),
        (By.XPATH, "//button[normalize-space(.)='Next']"),
        (By.XPATH, "//button[contains(@class,'next')]"),
    ], timeout=8)
    if next_btn is None:
        # Maybe pressing Enter on the username field advances?
        username_input.send_keys(Keys.RETURN)
    else:
        next_btn.click()

    log.info("Submitting password...")
    password_input = _find_first(driver, [
        (By.CSS_SELECTOR, "input[id$='password|input']"),
        (By.CSS_SELECTOR, "input[type='password']"),
        (By.CSS_SELECTOR, "oj-input-password[id*='password'] input"),
        (By.ID, "password"),
    ], timeout=10)
    if password_input is None:
        raise AuthError(
            "Submitted username but password field never appeared. "
            "The Next button may not have advanced the form, OR your username "
            "may be wrong (the page might be showing an inline error)."
        )

    _send_keys_carefully(password_input, password)

    signin_btn = _find_first(driver, [
        (By.ID, "idcs-signin-basic-signin-form-submit"),
        (By.CSS_SELECTOR, "button[id*='signin-form-submit']"),
        (By.XPATH, "//button[normalize-space(.)='Sign In']"),
        (By.XPATH, "//button[normalize-space(.)='Sign in']"),
        (By.XPATH, "//button[normalize-space(.)='Login']"),
    ], timeout=8)
    if signin_btn is None:
        password_input.send_keys(Keys.RETURN)
    else:
        signin_btn.click()
    return True


def _try_single_page_login(driver, username, password, timeout, attempted: list) -> bool:
    """Classic Oracle Cloud single-page login.
    Both username and password are visible at once with one Sign In button.
    Returns True if completed, False if this flow doesn't fit.
    """
    attempted.append("single-page (Classic Oracle Cloud)")

    # In a single-page form, password field is visible from the start.
    password_input = _find_first(driver, [
        (By.CSS_SELECTOR, "input[type='password']:not([style*='display: none'])"),
    ], timeout=5)
    if password_input is None:
        return False

    username_input = _find_first(driver, [
        (By.CSS_SELECTOR, "input[name='userName']"),
        (By.CSS_SELECTOR, "input[name='username']"),
        (By.CSS_SELECTOR, "input[name='user_name']"),
        (By.CSS_SELECTOR, "input[id*='username']"),
        (By.CSS_SELECTOR, "input[id*='userName']"),
        (By.CSS_SELECTOR, "input[id*='user_name']"),
        (By.CSS_SELECTOR, "input[type='text']:not([style*='display: none'])"),
        (By.CSS_SELECTOR, "input[type='email']"),
    ], timeout=5)
    if username_input is None:
        return False

    log.info("Single-page flow detected. Submitting credentials...")
    _send_keys_carefully(username_input, username)
    _send_keys_carefully(password_input, password)

    signin_btn = _find_first(driver, [
        (By.XPATH, "//button[normalize-space(.)='Sign In']"),
        (By.XPATH, "//button[normalize-space(.)='Sign in']"),
        (By.XPATH, "//button[normalize-space(.)='Login']"),
        (By.XPATH, "//button[normalize-space(.)='Log In']"),
        (By.XPATH, "//input[@type='submit']"),
        (By.CSS_SELECTOR, "button[type='submit']"),
    ], timeout=5)
    if signin_btn is None:
        password_input.send_keys(Keys.RETURN)
    else:
        signin_btn.click()
    return True


def _dismiss_chrome_password_popups(driver) -> None:
    """Try to dismiss any password-breach / save-password / leak-detection
    popups that Chrome (or Oracle) might show right after login.

    Chrome's browser-chrome popups can't be touched via Selenium directly.
    They're best disabled at launch via opts (see driver.py). But Oracle
    sometimes layers its OWN warning dialogs on top of the page, and those
    we CAN dismiss by clicking common close buttons.

    Safe to call multiple times — does nothing if no popup is visible.
    """
    import time as _time
    # Strategies, in priority order. First match wins.
    dismiss_strategies = [
        # Oracle JET dialogs
        (By.XPATH, "//div[contains(@class,'oj-dialog')]"
                   "//button[normalize-space(.)='OK' or normalize-space(.)='Cancel' "
                   "or normalize-space(.)='Close' or normalize-space(.)='Continue' "
                   "or normalize-space(.)='Yes' or normalize-space(.)='Dismiss']"),
        # Generic modal close buttons
        (By.CSS_SELECTOR, "[role='dialog'] button[aria-label='Close']"),
        (By.CSS_SELECTOR, "[role='dialog'] .close, [role='dialog'] .dismiss"),
        # Chrome-rendered "Save password" prompt — this one lives in PageInfoBubble
        # which IS in the page DOM on some Chrome builds.
        (By.XPATH, "//*[normalize-space(.)='Never' and (self::button or self::a)]"),
        (By.XPATH, "//*[normalize-space(.)='Not now' and (self::button or self::a)]"),
        (By.XPATH, "//*[normalize-space(.)='No thanks' and (self::button or self::a)]"),
        # Oracle "session conflict" warning
        (By.XPATH, "//button[contains(.,'Continue this session') "
                   "or contains(.,'Use this session')]"),
    ]

    # Run the sweep up to 3 times — sometimes one dismiss triggers another popup
    for _ in range(3):
        dismissed_something = False
        for by, sel in dismiss_strategies:
            try:
                els = driver.find_elements(by, sel)
                for el in els:
                    try:
                        if el.is_displayed() and el.is_enabled():
                            log.info(f"Dismissing popup: {el.text[:50] or sel[:60]}")
                            el.click()
                            dismissed_something = True
                            _time.sleep(0.4)
                            break
                    except Exception:
                        continue
            except Exception:
                continue
        if not dismissed_something:
            return


def _wait_for_post_login(driver, timeout: int) -> None:
    """Wait until we're past the login page.

    Best signal: no visible password input remains anywhere. That's true
    on every Fusion home regardless of URL shape. As a secondary signal,
    we also recognise common Fusion URL patterns.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = driver.current_url.lower()

        # Strong positive: no password field visible anywhere means we're
        # past the login. Works on every Fusion variant.
        try:
            visible_passwords = [
                el for el in driver.find_elements(By.CSS_SELECTOR, "input[type='password']")
                if el.is_displayed()
            ]
            if not visible_passwords:
                # Double-check we're not on a blank intermediate page by
                # confirming something Fusion-shaped is loaded
                if (any(s in current for s in (
                            "homepage", "atkhomepage", "/fa/", "/fscm", "/hcm",
                            "/scm", "/prc", "/cx", "/fusion", "fnd/", "/atk/",
                            "/faces/", "/welcome", "/spring"))
                    or driver.title and "oracle" in driver.title.lower()):
                    return
        except Exception:
            pass

        # Stuck on login = bad creds or other issue
        if "signin" in current or "/login" in current or "/sso/" in current:
            try:
                err_el = driver.find_element(
                    By.CSS_SELECTOR,
                    "[id*='error'], .oj-message-error, .oj-messaging-inline-container, "
                    "[role='alert']",
                )
                err_text = (err_el.text or "").strip()
                if err_text:
                    raise AuthError(f"Login rejected by Oracle: {err_text[:200]}")
            except NoSuchElementException:
                pass
        time.sleep(1)

    # Final attempt — log what we see so the user can diagnose
    last_url = driver.current_url
    last_title = (driver.title or "")[:80]
    try:
        has_pw = any(el.is_displayed()
                     for el in driver.find_elements(By.CSS_SELECTOR, "input[type='password']"))
    except Exception:
        has_pw = "unknown"
    raise AuthError(
        f"Login did not complete within {timeout} seconds.\n"
        f"  Last URL:           {last_url[:160]}\n"
        f"  Page title:         {last_title}\n"
        f"  Password visible?:  {has_pw}\n"
        f"\n"
        f"If the URL looks like a Fusion home page (contains AtkHomePage, "
        f"fscmUI, /homepage, etc.), login probably DID succeed and this is a "
        f"false-negative — the bot's redirect detector doesn't recognise the "
        f"URL shape. Re-run with --verbose to dump page state.\n"
        f"\n"
        f"Otherwise likely causes:\n"
        f"  - MFA / second-factor prompt the bot can't drive\n"
        f"  - 'Session already open' dialog blocking the page\n"
        f"  - Bad password (Oracle didn't show an inline error)\n"
    )


def _find_first(driver, locators, timeout=10):
    """Return the first locator that's present, visible, and enabled, else None."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for by, value in locators:
            try:
                els = driver.find_elements(by, value)
                for el in els:
                    if el.is_displayed() and el.is_enabled():
                        return el
            except Exception:
                continue
        time.sleep(0.3)
    return None


def _send_keys_carefully(element, text: str) -> None:
    """Per-character send_keys. Required for Oracle JET inputs that watch
    real keystroke events — bulk fill() leaves the form in 'invalid input'.
    """
    try:
        element.click()
    except (ElementNotInteractableException, Exception):
        pass
    try:
        element.clear()
    except Exception:
        pass
    for ch in text:
        try:
            element.send_keys(ch)
            time.sleep(0.01)
        except Exception:
            # Some IDCS pages have inputs that reject specific characters via JS;
            # try JS injection as last resort.
            element.parent.execute_script(
                "arguments[0].value = (arguments[0].value || '') + arguments[1]; "
                "arguments[0].dispatchEvent(new Event('input', {bubbles: true}));",
                element, ch,
            )
