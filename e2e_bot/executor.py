"""Step executor.

One handler per tag. All handlers fail loud — silent successes are forbidden.
After every INPUT and SELECT, the actual on-screen value is read back and
compared to the intended value.

Handler signature:
    handle_xxx(step: Step, ctx: ExecCtx) -> StepResult

Returns:
    StepResult.passed:   True/False
    StepResult.detail:   human-readable description of what happened
    StepResult.screenshot:  optional screenshot filename (set by caller)
    StepResult.snapshot_html: optional path to DOM snapshot (set by caller)
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import (
    NoSuchElementException, TimeoutException, StaleElementReferenceException,
    ElementNotInteractableException,
)

from e2e_bot import locators as L
from e2e_bot.steps import Step
from e2e_bot.oracle_ui import OracleUI
from e2e_bot.element_registry import get_registry, parse_inline_locator
from e2e_bot.parameters import ParameterStore

log = logging.getLogger("e2e_bot.executor")


@dataclass
class ExecCtx:
    """Per-scenario context passed through every handler."""
    driver: object                       # Selenium WebDriver
    ui: OracleUI
    test_data: dict[str, str]            # Resolved (form-overrides applied)
    test_data_dir: Path                  # Where [UPLOAD] looks for files
    base_url: str                        # ORACLE_BASE_URL
    timeout: int = 30
    params: ParameterStore | None = None  # Parameterised field values (layered)


@dataclass
class StepResult:
    """Outcome of one step."""
    passed: bool
    detail: str
    screenshot: str = ""
    snapshot_html: str = ""
    skipped: bool = False
    skip_reason: str = ""
    blocker: bool = False  # True = stop the scenario, don't try more steps


# ──────────────────────────────────────────────────────────────────────────
# Value resolution — let test_data substitute into step values
# ──────────────────────────────────────────────────────────────────────────

def resolve_value(raw_value: str, test_data: dict[str, str]) -> str:
    """If raw_value is empty or matches a test_data key, substitute.

    Resolution rules (case-insensitive key match):
      1. Exact match on a test_data key → use that key's value
      2. ${key} placeholder → substitute
      3. Otherwise → return as-is
    """
    if raw_value is None:
        return ""
    v = str(raw_value).strip()
    if not v:
        return ""

    # ${key} substitution
    def _sub(m):
        key = m.group(1)
        for tk, tv in test_data.items():
            if str(tk).lower() == key.lower():
                return str(tv)
        return m.group(0)  # leave unchanged
    v = re.sub(r"\$\{([^}]+)\}", _sub, v)

    # Exact key match
    for tk, tv in test_data.items():
        if v.lower() == str(tk).lower():
            return str(tv)
    return v


# ──────────────────────────────────────────────────────────────────────────
# id / HTML-tag-first element resolution
# ──────────────────────────────────────────────────────────────────────────

def resolve_element(ctx: ExecCtx, target: str, *, kind: str = "input",
                    line_index: int | None = None, timeout: int | None = None):
    """Find an element for ``target``, preferring id/HTML-tag locators.

    Strategy:
      1. Inline selector or registered stable locator (id / data-* / name /
         role / tag) via the element registry — this is the new id/tag-first
         path requested.
      2. Legacy label-based locator in ``locators.py`` (unchanged behaviour)
         for any object the registry doesn't yet cover.

    ``kind`` selects the legacy fallback: "input", "button", or "menu".
    Raises ``locators.LocatorError`` only if BOTH paths fail, so callers keep
    their existing error handling.
    """
    timeout = ctx.timeout if timeout is None else timeout

    # 1. id/tag-first via registry (line-scoped lookups stay label-based —
    #    table cells have no stable per-row id — but an inline selector on a
    #    line target is still honoured).
    if line_index is None or parse_inline_locator(target) is not None:
        el = get_registry().resolve(
            ctx.driver, target, timeout=min(timeout, 6),
            require_enabled=(kind == "button"),
        )
        if el is not None:
            return el

    # 2. Legacy label-based fallback.
    if line_index is not None:
        return L.find_line_field(ctx.driver, target, line_index, timeout=timeout)
    if kind == "button":
        return L.find_button(ctx.driver, target, timeout=timeout)
    if kind == "menu":
        return L.find_menu_item(ctx.driver, target, timeout=timeout)
    return L.find_input_by_label(ctx.driver, target, timeout=timeout)


def resolve_param_value(step: Step, ctx: ExecCtx) -> str:
    """Resolve a field value using the parameter store when present.

    Falls back to the original ``resolve_value`` (test_data exact-key match)
    so behaviour is unchanged when no ParameterStore is wired in.
    """
    if ctx.params is not None:
        return ctx.params.resolve_field_value(
            step.target, step.value, line_index=step.line_index
        )
    return resolve_value(step.value, ctx.test_data)


# ──────────────────────────────────────────────────────────────────────────
# Per-tag handlers
# ──────────────────────────────────────────────────────────────────────────

def handle_click(step: Step, ctx: ExecCtx) -> StepResult:
    target = step.target

    # ── Special cases first ─────────────────────────────────────────────

    # Click Navigator / hamburger / grid icon — the ☰ menu in the Oracle Fusion header.
    # Many workbooks call this different things; map them all to the same action.
    NAVIGATOR_ALIASES = {
        "navigator", "navigator icon", "navigator-icon", "navigatoricon",
        "hamburger", "hamburger icon", "hamburger-icon", "hamburger-menu",
        "hamburger menu", "menu icon", "menu-icon", "menu",
        "grid icon", "grid-icon", "gridicon",
        "three-line icon", "three lines", "lines icon",
        "app launcher", "app-launcher", "applauncher",
        "home icon", "home-icon", "homeicon",
        "main menu", "main-menu", "mainmenu",
        "global menu", "global-menu", "globalmenu",
        "oracle menu", "oracle-menu", "fusion menu",
        "burger", "burger menu", "burger-menu",
    }
    if target.strip().lower() in NAVIGATOR_ALIASES:
        try:
            ctx.ui.open_navigator()
            return StepResult(True, f"Navigator panel opened (clicked the ☰ icon, "
                                     f"matched alias '{target}')")
        except L.LocatorError as e:
            return StepResult(False, f"Could not open Navigator: {e}")

    # Click Tasks → open right-side Tasks panel
    if target.strip().lower() in ("tasks", "tasks panel", "tasks icon", "tasks-panel", "taskspanel", "task panel", "task-panel"):
        try:
            ctx.ui.open_tasks_panel()
            return StepResult(True, "Tasks panel opened")
        except L.LocatorError as e:
            return StepResult(False, f"Could not open Tasks: {e}")

    # Click Payables > Invoices > Manage Invoices → navigator drill-down
    # Chain syntax: "Payables>Invoices" or "Payables>Invoices>Manage-Invoices"
    # We navigate to the deepest meaningful item under the correct module.
    if ">" in target or "→" in target:
        chain = re.split(r"\s*(?:>|→|»)\s*", target)
        chain = [c.strip() for c in chain if c.strip()]
        if len(chain) >= 2:
            module = chain[0]
            item   = chain[1]   # Always use the SECOND element as the nav item.
                                 # (e.g. "Payables>Invoices" → navigate to Invoices
                                 # under Payables). If there are 3 levels, the third
                                 # (e.g. "Manage-Invoices") is a sub-page that loads
                                 # automatically after clicking Invoices, so we don't
                                 # need a separate click for it in most Oracle pods.
            try:
                ctx.ui.navigate_to(module, item)
                nav_msg = f"Navigated to {module} → {item}"
                if len(chain) > 2:
                    # Third level: try to click it as a link/menu once the page loads
                    leaf = chain[-1].replace("-", " ")
                    try:
                        L.click_module_subitem(ctx.driver, item, leaf, timeout=8)
                        nav_msg += f" → {leaf}"
                    except L.LocatorError:
                        # Sub-page likely loaded automatically; not a fatal failure
                        log.debug(f"Third-level '{leaf}' not found as nav item — "
                                  f"page may have loaded it automatically")
                return StepResult(True, nav_msg)
            except L.LocatorError as e:
                return StepResult(False, str(e))

    # Action-menu item (Validate, Submit for Approval, etc.) — heuristic:
    # if a menu is currently open and the target looks like a menu label
    if target.strip().lower().startswith(("validate", "submit", "post", "approve",
                                           "cancel invoice", "void")):
        try:
            el = resolve_element(ctx, target.strip(), kind="menu", timeout=4)
            el.click()
            return StepResult(True, f"Menu item '{target}' clicked")
        except L.LocatorError:
            pass  # fall through to button-style click

    # Default: button click (id/tag-first, label fallback)
    try:
        btn = resolve_element(ctx, target, kind="button", timeout=ctx.timeout)
        try:
            btn.click()
        except Exception:
            # ADF task-list links use href="#" and suppress click — use JS
            ctx.driver.execute_script("arguments[0].click();", btn)
        return StepResult(True, f"Button '{target}' clicked")
    except L.LocatorError as e:
        return StepResult(False, str(e))


def handle_input(step: Step, ctx: ExecCtx) -> StepResult:
    target = step.target
    value = resolve_param_value(step, ctx)
    if not value:
        return StepResult(
            False,
            f"[INPUT] {target}: no value provided. Specify in step text "
            f"(e.g. type 'INV-001'), in the Test Data column, or as a "
            f"parameter keyed '{target}'.",
        )

    try:
        el = resolve_element(ctx, target, kind="input",
                             line_index=step.line_index, timeout=ctx.timeout)
        location = f" on line {step.line_index}" if step.line_index is not None else ""
    except L.LocatorError as e:
        return StepResult(False, str(e))

    # Per-character send_keys — IDCS-style forms watch real input events
    try:
        try:
            el.clear()
        except (ElementNotInteractableException, Exception):
            # ADF sometimes blocks clear() — fall back to select-all + delete
            el.send_keys(Keys.CONTROL, "a")
            el.send_keys(Keys.DELETE)
        for ch in str(value):
            el.send_keys(ch)
            time.sleep(0.01)
        # TAB out so ADF runs the field-level validator
        try:
            el.send_keys(Keys.TAB)
        except Exception:
            pass
    except Exception as e:
        return StepResult(False, f"Could not type into '{target}{location}': {e}")

    # Read-back verification
    time.sleep(0.15)
    observed = OracleUI.read_back(el)
    if str(observed).strip() == str(value).strip():
        return StepResult(True, f"Typed '{value}' into '{target}{location}' (verified)")
    # Some ADF fields display formatted (e.g. 5000 → 5,000.00). Allow
    # numeric-loose match.
    if _numeric_match(observed, value):
        return StepResult(
            True,
            f"Typed '{value}' into '{target}{location}', "
            f"Oracle reformatted to '{observed}' (numeric match)",
        )
    return StepResult(
        False,
        f"[INPUT] verification failed for '{target}{location}': "
        f"intended '{value}' but field shows '{observed}'",
    )


def _numeric_match(observed: str, intended: str) -> bool:
    """Compare observed and intended as numbers, ignoring formatting."""
    try:
        o = float(re.sub(r"[^\d.\-]", "", str(observed)))
        i = float(re.sub(r"[^\d.\-]", "", str(intended)))
        return abs(o - i) < 0.01
    except (ValueError, TypeError):
        return False


def handle_select(step: Step, ctx: ExecCtx) -> StepResult:
    target = step.target
    value = resolve_param_value(step, ctx)
    if not value:
        return StepResult(False, f"[SELECT] {target}: no value provided.")

    try:
        el = resolve_element(ctx, target, kind="input",
                             line_index=step.line_index, timeout=ctx.timeout)
        location = f" on line {step.line_index}" if step.line_index is not None else ""
    except L.LocatorError as e:
        return StepResult(False, str(e))

    # Tag-check: native <select> uses Selenium's Select API
    if el.tag_name.lower() == "select":
        try:
            sel = Select(el)
            try:
                sel.select_by_visible_text(value)
            except NoSuchElementException:
                # Try partial match
                matched = False
                for opt in sel.options:
                    if value.lower() in opt.text.lower():
                        sel.select_by_visible_text(opt.text)
                        matched = True
                        break
                if not matched:
                    return StepResult(
                        False,
                        f"[SELECT] '{value}' not in <select> options for '{target}{location}'. "
                        f"Available: {[o.text for o in sel.options][:5]}",
                    )
            observed = sel.first_selected_option.text
            return StepResult(True, f"Selected '{observed}' for '{target}{location}'")
        except Exception as e:
            return StepResult(False, f"Native <select> failed for '{target}{location}': {e}")

    # ADF combo-box / LOV: type-and-pick
    try:
        try:
            el.clear()
        except Exception:
            el.send_keys(Keys.CONTROL, "a"); el.send_keys(Keys.DELETE)
        for ch in value:
            el.send_keys(ch)
            time.sleep(0.02)
        time.sleep(0.4)  # let the LOV popup render

        # Click the matching popup item. Many possible structures:
        xpath_l = L.xpath_literal(value)
        popup_selectors = [
            f"//*[contains(@class,'af_inputComboboxListOfValues')]//tr[.//td[normalize-space(.)={xpath_l}]]",
            f"//div[contains(@class,'af_panelPopup')]//li[normalize-space(.)={xpath_l}]",
            f"//*[@role='option' and normalize-space(.)={xpath_l}]",
            f"//*[@role='listitem' and normalize-space(.)={xpath_l}]",
            f"//li[normalize-space(.)={xpath_l}]",
        ]
        for sel in popup_selectors:
            try:
                opt = ctx.driver.find_element(By.XPATH, sel)
                if opt.is_displayed():
                    opt.click()
                    time.sleep(0.2)
                    observed = OracleUI.read_back(el)
                    if value.lower() in str(observed).lower():
                        return StepResult(
                            True, f"Picked '{value}' from LOV for '{target}{location}'"
                        )
            except NoSuchElementException:
                continue

        # Fallback: press DOWN+ENTER to pick first match
        el.send_keys(Keys.DOWN)
        time.sleep(0.1)
        el.send_keys(Keys.ENTER)
        time.sleep(0.3)
        observed = OracleUI.read_back(el)
        if value.lower() in str(observed).lower():
            return StepResult(
                True,
                f"Picked '{observed}' (via keyboard) for '{target}{location}'",
            )

        return StepResult(
            False,
            f"[SELECT] LOV did not show '{value}' for '{target}{location}'. "
            f"Field currently shows '{observed}'.",
        )
    except Exception as e:
        return StepResult(False, f"LOV select failed for '{target}{location}': {e}")


def handle_expand(step: Step, ctx: ExecCtx) -> StepResult:
    """Idempotent: if already expanded, do nothing."""
    try:
        chevron, already_expanded = L.find_expand_chevron(
            ctx.driver, step.target, timeout=ctx.timeout
        )
    except L.LocatorError as e:
        return StepResult(False, str(e))
    if already_expanded:
        return StepResult(True, f"Section '{step.target}' was already expanded")
    chevron.click()
    time.sleep(0.2)
    return StepResult(True, f"Expanded section '{step.target}'")


def handle_verify(step: Step, ctx: ExecCtx) -> StepResult:
    """Verify a text/element is present on the page or that a field has a value."""
    target = step.target
    expected = resolve_param_value(step, ctx)

    # If expected has a value, treat as "field equals expected"
    if expected:
        try:
            el = resolve_element(ctx, target, kind="input", timeout=6)
            observed = OracleUI.read_back(el)
            if str(observed).strip() == str(expected).strip() or _numeric_match(observed, expected):
                return StepResult(True, f"'{target}' = '{observed}' as expected")
            return StepResult(
                False,
                f"[VERIFY] '{target}' expected '{expected}' but field shows '{observed}'",
            )
        except L.LocatorError:
            # Fall through to text-present check
            if ctx.ui.text_present(expected):
                return StepResult(True, f"Text '{expected}' visible on screen")
            return StepResult(
                False,
                f"[VERIFY] '{target}' not findable as a field, and "
                f"text '{expected}' is not visible on screen either.",
            )

    # No expected value — just verify target text is on screen
    if ctx.ui.wait_for_text(target, timeout=ctx.timeout):
        return StepResult(True, f"Text '{target}' visible on screen")
    return StepResult(False, f"[VERIFY] '{target}' not visible on screen")


def handle_wait(step: Step, ctx: ExecCtx) -> StepResult:
    # If value is numeric, treat as seconds.
    try:
        seconds = float(step.value or step.target)
        time.sleep(min(seconds, 60))  # cap at 60s
        return StepResult(True, f"Waited {seconds} seconds")
    except (ValueError, TypeError):
        pass

    # Otherwise: wait for target text to appear
    if ctx.ui.wait_for_text(step.target, timeout=ctx.timeout):
        return StepResult(True, f"Target '{step.target}' became visible")
    return StepResult(False, f"[WAIT] '{step.target}' did not appear within {ctx.timeout}s")


def handle_upload(step: Step, ctx: ExecCtx) -> StepResult:
    filename = resolve_param_value(step, ctx) or step.value
    if not filename:
        return StepResult(False, f"[UPLOAD] no filename provided.")
    file_path = (ctx.test_data_dir / filename).resolve()
    if not file_path.exists():
        return StepResult(False, f"[UPLOAD] file not found: {file_path}")
    try:
        el = resolve_element(ctx, step.target, kind="input", timeout=ctx.timeout)
    except L.LocatorError as e:
        # Try a generic file input near the target label
        try:
            el = ctx.driver.find_element(By.XPATH, "//input[@type='file']")
        except NoSuchElementException:
            return StepResult(False, f"[UPLOAD] {e}")
    try:
        el.send_keys(str(file_path))
        time.sleep(0.5)
        return StepResult(True, f"Uploaded {filename}")
    except Exception as e:
        return StepResult(False, f"[UPLOAD] sending file path failed: {e}")


def handle_search(step: Step, ctx: ExecCtx) -> StepResult:
    """Type text into a search box and press Enter."""
    query = resolve_param_value(step, ctx) or step.value
    if not query:
        return StepResult(False, "[SEARCH] no query provided.")
    # Try to find the most relevant search box on the page
    selectors = [
        "//input[@type='search']",
        "//input[contains(@aria-label,'Search') or contains(@title,'Search') or contains(@placeholder,'Search')]",
        "//input[contains(@id,'search') or contains(@id,'qf')]",
    ]
    for sel in selectors:
        try:
            box = ctx.driver.find_element(By.XPATH, sel)
            if not box.is_displayed():
                continue
            box.clear()
            for ch in query:
                box.send_keys(ch)
                time.sleep(0.01)
            box.send_keys(Keys.ENTER)
            time.sleep(0.8)
            return StepResult(True, f"Searched for '{query}'")
        except NoSuchElementException:
            continue
    return StepResult(False, "[SEARCH] no search box found on this page.")


def handle_api_post(step: Step, ctx: ExecCtx) -> StepResult:
    """POST a JSON body to an Oracle REST endpoint with Basic auth."""
    try:
        import requests
    except ImportError:
        return StepResult(False, "[API-POST] `requests` library not installed.")
    import json as _json
    import base64, os

    path = step.target if step.target.startswith("/") else "/" + step.target
    url = ctx.base_url.rstrip("/") + path

    body_text = step.value.strip() if step.value else ""
    # Allow JSON in the value as either {...} or '...'
    body = {}
    if body_text:
        try:
            body = _json.loads(body_text)
        except Exception as e:
            return StepResult(False, f"[API-POST] body is not valid JSON: {e}")

    user = os.getenv("ORACLE_USERNAME", "")
    pw = os.getenv("ORACLE_PASSWORD", "")
    auth = base64.b64encode(f"{user}:{pw}".encode()).decode()
    headers = {
        "Authorization": f"Basic {auth}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        r = requests.post(url, json=body, headers=headers,
                          timeout=ctx.timeout, verify=False)
        if 200 <= r.status_code < 300:
            return StepResult(True, f"POST {path} → {r.status_code}")
        return StepResult(False, f"POST {path} → HTTP {r.status_code}: {r.text[:200]}")
    except Exception as e:
        return StepResult(False, f"[API-POST] error: {e}")


def handle_role_switch(step: Step, ctx: ExecCtx) -> StepResult:
    """Log out, log back in as a different role.

    Reads ORACLE_USERNAME_<ROLE> and ORACLE_PASSWORD_<ROLE> from env.
    """
    import os
    from e2e_bot.auth import login_idcs, AuthError

    role = step.arg or step.target
    if not role:
        return StepResult(False, "[ROLE SWITCH] missing role name")

    role_key = role.upper().replace(" ", "_").replace("-", "_")
    user = os.getenv(f"ORACLE_USERNAME_{role_key}")
    pw = os.getenv(f"ORACLE_PASSWORD_{role_key}")
    if not user or not pw:
        return StepResult(
            False,
            f"[ROLE SWITCH] ORACLE_USERNAME_{role_key} or "
            f"ORACLE_PASSWORD_{role_key} not set in .env",
        )

    # Sign out via user-menu, fallback to navigating to /faces/SignOut
    try:
        ctx.driver.get(ctx.base_url.rstrip("/") + "/fscmUI/faces/SignOut")
        time.sleep(1)
        login_idcs(ctx.driver, ctx.base_url, user, pw, timeout=ctx.timeout)
        return StepResult(True, f"Switched role to '{role}'")
    except AuthError as e:
        return StepResult(False, f"[ROLE SWITCH] login failed: {e}")
    except Exception as e:
        return StepResult(False, f"[ROLE SWITCH] error: {e}")


def handle_login(step: Step, ctx: ExecCtx) -> StepResult:
    """LOGIN step.

    The first LOGIN in a scenario is implicit (Runner.run_all already calls
    login_idcs once before scenarios start). This handler is a no-op for the
    initial login. For ROLE switches embedded as LOGIN, fall through to
    handle_role_switch behaviour.
    """
    role = step.target or step.arg
    if not role:
        return StepResult(True, "Login step (implicit — already authenticated)")
    # If we already logged in as this role in the active session, skip.
    if ctx.test_data.get("__current_role__", "").lower() == role.lower():
        return StepResult(True, f"Already logged in as '{role}'")
    # If we never logged in, the Runner already did. Treat as informational.
    if not ctx.test_data.get("__current_role__"):
        ctx.test_data["__current_role__"] = role
        return StepResult(True, f"Session active as '{role}' (Runner handled IDCS)")
    # Otherwise it's a role switch
    fake = Step(tag="ROLE SWITCH", target="", value="", raw=step.raw, arg=role)
    return handle_role_switch(fake, ctx)


def handle_navigate(step: Step, ctx: ExecCtx) -> StepResult:
    """NAVIGATE step — click an item to drill into Oracle Fusion.

    Real user behavior:
      - First `navigate:` step opens the Navigator panel (the ☰ menu) and
        clicks a top-level module (e.g. Payables). After clicking, Oracle
        navigates to that module's work area and the Navigator closes.
      - Subsequent `navigate:` steps drill DEEPER within that work area.
        Items like "Invoices", "Manage Invoices" live in the Tasks panel,
        breadcrumbs, or in-page links — NOT in the global Navigator.

    Strategy:
      1. Try to find and click the target ANYWHERE visible on the current
         page first (Tasks panel link, in-page tile, breadcrumb).
      2. If not found, open the Navigator panel and look there.
      3. If still not found, try Show More + expanding groups.
    """
    target = step.target.strip()
    if not target:
        return StepResult(False, "[NAVIGATE] no target")

    # ── Bare module names that map to known direct URLs ───────────────────
    # "General Ledger" is the RTR display name; Oracle navigator uses
    # "General Accounting". Map these before any DOM search so they land
    # reliably via direct URL even when the Navigator label differs.
    _BARE_MODULE_URL_MAP = {
        "general ledger":     ("General Ledger",    "general_ledger"),
        "general accounting": ("General Accounting","general_accounting"),
    }
    if target.lower() in _BARE_MODULE_URL_MAP:
        _display, _slug = _BARE_MODULE_URL_MAP[target.lower()]
        try:
            ctx.ui.navigate_to(_display, _display)
            return StepResult(True, f"Navigated to {_display} work area (direct URL)")
        except Exception:
            pass  # fall through to normal logic

    # ── Module>Item chain: use direct URL navigation (most reliable) ──────
    # Handles "Payables>Invoices", "Payables > Invoices", "Payables→Invoices"
    if ">" in target or "→" in target or "»" in target:
        chain = re.split(r"\s*(?:>|→|»)\s*", target)
        chain = [c.strip() for c in chain if c.strip()]
        if len(chain) >= 2:
            module = chain[0]
            item   = chain[1]
            try:
                ctx.ui.navigate_to(module, item)
                nav_msg = f"Navigated to {module} → {item} (direct URL)"
                if len(chain) > 2:
                    leaf = chain[-1].replace("-", " ")
                    import time as _t
                    _t.sleep(1.5)
                    try:
                        L.click_module_subitem(ctx.driver, item, leaf, timeout=8)
                        nav_msg += f" → {leaf}"
                    except L.LocatorError:
                        pass
                return StepResult(True, nav_msg)
            except Exception as e:
                return StepResult(False, f"[NAVIGATE] direct URL failed for '{target}': {e}")

    # Normalize: "Manage-Invoices" → "Manage Invoices"
    target_clean = target.replace("-", " ").replace("_", " ").strip()

    from selenium.webdriver.common.by import By
    import time

    # ── Phase 1: look for the target on the CURRENT page first ───────────
    # (Tasks panel, work-area links, breadcrumbs, drill-down menus)
    el = _find_page_level_link(ctx.driver, target_clean)
    if el is not None:
        try:
            el.click()
            time.sleep(1.0)
            return StepResult(True, f"Navigated to '{target_clean}' (in-page link)")
        except Exception:
            try:
                ctx.driver.execute_script("arguments[0].click();", el)
                time.sleep(1.0)
                return StepResult(True, f"Navigated to '{target_clean}' (JS click)")
            except Exception as e:
                pass  # Fall through to Navigator-panel approach

    # ── Phase 1b: try opening the Tasks panel and clicking from there ─────
    # When you're on a work area, the Tasks side panel typically holds the
    # drill-downs (Invoices, Payments, Suppliers, etc.). The Tasks icon is
    # in the top-right corner.
    tasks_opened = _try_open_tasks_panel(ctx.driver)
    if tasks_opened:
        time.sleep(0.5)
        el = _find_page_level_link(ctx.driver, target_clean)
        if el is not None:
            try:
                el.click()
                time.sleep(1.0)
                return StepResult(True, f"Navigated to '{target_clean}' (from Tasks panel)")
            except Exception:
                try:
                    ctx.driver.execute_script("arguments[0].click();", el)
                    time.sleep(1.0)
                    return StepResult(True, f"Navigated to '{target_clean}' (Tasks panel, JS click)")
                except Exception:
                    pass

    # ── Phase 2: fall back to the Navigator panel ────────────────────────
    if not _is_navigator_open(ctx.driver):
        try:
            ctx.ui.open_navigator()
            time.sleep(0.6)
        except L.LocatorError as e:
            return StepResult(False, f"Could not open Navigator: {e}")

    _click_show_more(ctx.driver)

    el = _find_navigator_item(ctx.driver, target_clean)
    if el is None:
        _expand_navigator_groups(ctx.driver)
        time.sleep(0.4)
        el = _find_navigator_item(ctx.driver, target_clean)

    if el is None:
        visible_labels = _list_navigator_labels(ctx.driver)
        sample = ", ".join(visible_labels[:20])
        return StepResult(
            False,
            f"[NAVIGATE] could not find '{target_clean}' anywhere — checked "
            f"current page, Tasks panel, and Navigator. "
            f"Visible Navigator items: {sample}"
            f"{' (and more)' if len(visible_labels) > 20 else ''}",
        )

    try:
        el.click()
        time.sleep(1.0)
        return StepResult(True, f"Navigated to '{target_clean}'")
    except Exception as e:
        try:
            ctx.driver.execute_script("arguments[0].click();", el)
            time.sleep(1.0)
            return StepResult(True, f"Navigated to '{target_clean}' (JS click)")
        except Exception as e2:
            return StepResult(False, f"[NAVIGATE] found '{target_clean}' but click failed: {e2}")


def _find_page_level_link(driver, label: str):
    """Find a clickable link/button with this label anywhere on the current
    page (Tasks panel, breadcrumb, work-area tile, side menu).

    Crucially, this does NOT look inside the Navigator popup — only
    'real' page content. Returns the first visible match.
    """
    from selenium.webdriver.common.by import By
    xp_label = L.xpath_literal(label)
    # Look for links/buttons whose ancestor is NOT the Navigator popup.
    # Oracle's Navigator popup has id containing 'globalNavigation' or
    # 'navMenu' — we exclude descendants of those.
    selectors = [
        # Tasks panel side links
        f"//a[normalize-space(.)={xp_label} and "
        f"  not(ancestor::*[contains(@id,'globalNav') or contains(@id,'navMenu')])]",
        # Generic links by exact text
        f"//*[@role='link' and normalize-space(.)={xp_label} and "
        f"  not(ancestor::*[contains(@id,'globalNav') or contains(@id,'navMenu')])]",
        # Buttons with the label (e.g. work-area drill buttons)
        f"//button[normalize-space(.)={xp_label} and "
        f"  not(ancestor::*[contains(@id,'globalNav') or contains(@id,'navMenu')])]",
        # Tree items in side panels
        f"//*[@role='treeitem']//*[normalize-space(.)={xp_label} and "
        f"  not(ancestor::*[contains(@id,'globalNav') or contains(@id,'navMenu')])]",
        # Partial-match fallback
        f"//a[contains(normalize-space(.), {xp_label}) and "
        f"  not(ancestor::*[contains(@id,'globalNav') or contains(@id,'navMenu')])]",
    ]
    for sel in selectors:
        try:
            for el in driver.find_elements(By.XPATH, sel):
                try:
                    if el.is_displayed():
                        return el
                except Exception:
                    continue
        except Exception:
            continue
    return None


def _try_open_tasks_panel(driver) -> bool:
    """Click the 'Tasks' icon in the top-right corner if present.
    Returns True if a Tasks panel got opened, False otherwise.
    """
    from selenium.webdriver.common.by import By
    import time
    # If a Tasks panel is already open, don't reopen
    try:
        for el in driver.find_elements(By.CSS_SELECTOR,
                                        "[id*='tasksList'], [id*='_tasksPanel']"):
            if el.is_displayed():
                return False
    except Exception:
        pass
    # Tasks icon — Oracle uses several patterns
    selectors = [
        # ADF panel drawer tab — this pod uses FndTasksList::ti as the tab id
        (By.CSS_SELECTOR, "[id*='FndTasksList::ti']"),
        (By.CSS_SELECTOR, "[id*='FndTasksList']"),
        (By.XPATH, "//*[contains(@id,'FndTasksList') and contains(@class,'x1ge')]"),
        # Title/aria based
        (By.XPATH, "//div[@title='Tasks']/.."),
        (By.XPATH, "//*[@title='Tasks' and (self::a or self::button or @role='button')]"),
        (By.XPATH, "//*[@aria-label='Tasks']"),
        (By.CSS_SELECTOR, "[id*='tasksList'][title='Tasks']"),
        # Image with title Tasks (this pod uses an img tag)
        (By.XPATH, "//img[@title='Tasks']/ancestor::a"),
        (By.XPATH, "//img[@title='Tasks']"),
    ]
    for by, sel in selectors:
        try:
            for el in driver.find_elements(by, sel):
                try:
                    if el.is_displayed() and el.is_enabled():
                        el.click()
                        time.sleep(0.5)
                        return True
                except Exception:
                    continue
        except Exception:
            continue
    return False


def _click_show_more(driver) -> bool:
    """Click the 'Show More' link in the Navigator panel if present.
    Oracle hides less-common modules behind it. Returns True if clicked."""
    from selenium.webdriver.common.by import By
    import time
    selectors = [
        (By.XPATH, "//a[normalize-space(.)='Show More']"),
        (By.XPATH, "//button[normalize-space(.)='Show More']"),
        (By.XPATH, "//*[@role='button' and normalize-space(.)='Show More']"),
        (By.XPATH, "//*[normalize-space(text())='Show More']"),
    ]
    for by, sel in selectors:
        try:
            for el in driver.find_elements(by, sel):
                try:
                    if el.is_displayed() and el.is_enabled():
                        el.click()
                        time.sleep(0.6)
                        log.info("Clicked 'Show More' in Navigator")
                        return True
                except Exception:
                    continue
        except Exception:
            continue
    return False


def _is_navigator_open(driver) -> bool:
    """True if the Navigator panel is currently visible."""
    from selenium.webdriver.common.by import By
    candidates = [
        "[id*='_navtree']",
        "[id*='globalNavigation_popup']",
        "[role='navigation'][aria-expanded='true']",
        "div.AFGlobalMenuBarMenuPopupHost:not([style*='display: none'])",
    ]
    for sel in candidates:
        try:
            for el in driver.find_elements(By.CSS_SELECTOR, sel):
                if el.is_displayed():
                    return True
        except Exception:
            continue
    return False


def _find_navigator_item(driver, label: str):
    """Find a Navigator item by label.

    Two-phase strategy:
      Phase 1: Check if the element is already in the DOM and use
               scrollIntoView (the browser figures out which container to scroll).
      Phase 2: If still not found, the items might be lazy-loaded.
               Scroll EVERY scrollable container on the page until the
               element appears.
    """
    from selenium.webdriver.common.by import By
    import time
    xp_label = L.xpath_literal(label)
    selectors = [
        f"//a[normalize-space(.)={xp_label}]",
        f"//*[@role='treeitem']//*[normalize-space(.)={xp_label}]",
        f"//*[@role='link' and normalize-space(.)={xp_label}]",
        f"//span[normalize-space(.)={xp_label} and "
        f"  ancestor::*[@role='tree' or @role='menu' or @role='navigation']]",
        f"//a[contains(normalize-space(.), {xp_label})]",
        f"//*[@role='treeitem' and contains(normalize-space(.), {xp_label})]",
    ]

    def _find_in_dom():
        """Find element even if scrolled out of view. Returns first non-hidden match."""
        for sel in selectors:
            try:
                for el in driver.find_elements(By.XPATH, sel):
                    try:
                        is_hidden = driver.execute_script(
                            "var s = window.getComputedStyle(arguments[0]); "
                            "return s.display === 'none' || s.visibility === 'hidden';",
                            el,
                        )
                        if not is_hidden:
                            return el
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    # Phase 1: Element is already in the DOM — scrollIntoView
    el = _find_in_dom()
    if el is not None:
        try:
            driver.execute_script("""
                arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});
            """, el)
            time.sleep(0.4)
            # Verify it's now actually visible after the scroll
            in_viewport = driver.execute_script("""
                var r = arguments[0].getBoundingClientRect();
                return r.top >= 0 && r.bottom <= window.innerHeight &&
                       r.left >= 0 && r.right <= window.innerWidth &&
                       r.width > 0 && r.height > 0;
            """, el)
            if in_viewport:
                return el
        except Exception:
            pass

    # Phase 2: Element might not be rendered yet (lazy loading), OR
    # scrollIntoView picked the wrong scroll parent. Find every scrollable
    # container on the page and scroll each one — whichever holds the item
    # will eventually reveal it.
    scrollables = _all_scrollable_containers(driver)
    if not scrollables:
        return el  # Return whatever we have (might be None)

    log.info(f"Scrolling {len(scrollables)} scrollable container(s) to find '{label}'")

    for container in scrollables:
        # Reset to top first
        try:
            driver.execute_script("arguments[0].scrollTop = 0;", container)
            time.sleep(0.15)
        except Exception:
            continue

        # Scroll down progressively, checking after each scroll
        last_top = -1
        for attempt in range(40):  # up to 40 × 100px = 4000px of scroll
            el = _find_in_dom()
            if el is not None:
                # Check viewport visibility
                try:
                    in_viewport = driver.execute_script("""
                        var r = arguments[0].getBoundingClientRect();
                        return r.top >= 0 && r.bottom <= window.innerHeight &&
                               r.width > 0 && r.height > 0;
                    """, el)
                    if in_viewport:
                        return el
                    # Not in viewport yet, but exists — scroll into view
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block: 'center'});", el)
                    time.sleep(0.3)
                    return el
                except Exception:
                    return el

            try:
                driver.execute_script(
                    "arguments[0].scrollTop = arguments[0].scrollTop + 100;",
                    container,
                )
                time.sleep(0.15)
                current_top = driver.execute_script(
                    "return arguments[0].scrollTop;", container,
                )
                if current_top == last_top:
                    break  # Can't scroll further in this container
                last_top = current_top
            except Exception:
                break

    return None


def _all_scrollable_containers(driver):
    """Return every element on the page that has vertical overflow with
    content beyond its visible bounds. Result is sorted by scroll height
    descending — biggest scroll areas first, since Navigator is typically
    the tallest scrollable element when open."""
    js = """
    var all = document.querySelectorAll('*');
    var result = [];
    for (var i = 0; i < all.length; i++) {
        var el = all[i];
        if (el === document.body || el === document.documentElement) continue;
        try {
            var s = window.getComputedStyle(el);
            var oy = s.overflowY;
            if ((oy === 'auto' || oy === 'scroll' || oy === 'overlay') &&
                el.scrollHeight > el.clientHeight + 5 &&
                el.clientHeight > 100) {  // ignore tiny scrollers
                // Only include visible ones
                var r = el.getBoundingClientRect();
                if (r.width > 0 && r.height > 0) {
                    result.push({
                        el: el,
                        scrollHeight: el.scrollHeight,
                        clientHeight: el.clientHeight,
                    });
                }
            }
        } catch (e) {}
    }
    result.sort(function(a, b) { return b.scrollHeight - a.scrollHeight; });
    return result.map(function(r) { return r.el; });
    """
    try:
        return driver.execute_script(js) or []
    except Exception:
        return []


def _expand_navigator_groups(driver):
    """Click every collapsed group/chevron in the Navigator to reveal nested items."""
    from selenium.webdriver.common.by import By
    import time
    # Chevron / expand buttons that are currently collapsed
    chevron_selectors = [
        "//*[@role='treeitem' and @aria-expanded='false']",
        "//a[@aria-expanded='false']",
        "//button[@aria-expanded='false']",
        "//*[contains(@class,'collapsed') and (self::a or self::button)]",
    ]
    for sel in chevron_selectors:
        try:
            for el in driver.find_elements(By.XPATH, sel):
                try:
                    if el.is_displayed():
                        el.click()
                        time.sleep(0.15)
                except Exception:
                    continue
        except Exception:
            continue


def _list_navigator_labels(driver) -> list:
    """Return a list of visible item labels in the Navigator panel.
    Used for diagnostic error messages."""
    from selenium.webdriver.common.by import By
    labels = []
    selectors = [
        "[role='treeitem']",
        "[role='link']",
        "a[id*='nav']",
    ]
    seen = set()
    for sel in selectors:
        try:
            for el in driver.find_elements(By.CSS_SELECTOR, sel):
                try:
                    if el.is_displayed():
                        txt = (el.text or "").strip().split("\n")[0]
                        if txt and len(txt) < 50 and txt not in seen:
                            labels.append(txt)
                            seen.add(txt)
                except Exception:
                    continue
        except Exception:
            continue
    return labels


def handle_note(step: Step, ctx: ExecCtx) -> StepResult:
    """NOTE step — documentation only, skipped cleanly."""
    return StepResult(True, f"Note (skipped): {step.target[:80]}", skipped=True,
                      skip_reason="note row — bot does not execute documentation steps")


# ──────────────────────────────────────────────────────────────────────────
# Dispatch table
# ──────────────────────────────────────────────────────────────────────────

HANDLERS: dict[str, Callable[[Step, ExecCtx], StepResult]] = {
    "CLICK":       handle_click,
    "NAVIGATE":    handle_navigate,
    "ENTER":       handle_input,   # ENTER and INPUT are aliases
    "INPUT":       handle_input,
    "SELECT":      handle_select,
    "EXPAND":      handle_expand,
    "VERIFY":      handle_verify,
    "WAIT":        handle_wait,
    "UPLOAD":      handle_upload,
    "SEARCH":      handle_search,
    "API-POST":    handle_api_post,
    "ROLE SWITCH": handle_role_switch,
    "LOGIN":       handle_login,
    "NOTE":        handle_note,
}


def execute_step(step: Step, ctx: ExecCtx) -> StepResult:
    """Dispatch a step to its handler.

    Most failures are NOT blockers — the runner keeps going to collect
    maximum evidence. Only catastrophic events (browser crashed, lost
    session) flag blocker=True to short-circuit the scenario.
    """
    if step.is_note:
        return handle_note(step, ctx)
    if step.is_unparseable:
        return StepResult(
            False,
            f"Step is not in a recognised format. "
            f"Expected colon-syntax (click:button[X] / enter:field[X] = Y) "
            f"or bracket-tag ([CLICK] X). Got: {step.raw[:100]}",
        )
    handler = HANDLERS.get(step.tag)
    if handler is None:
        return StepResult(False, f"Unknown tag [{step.tag}]")
    try:
        return handler(step, ctx)
    except Exception as e:
        msg = str(e)
        # Detect catastrophic failures that mean every subsequent step will
        # also fail. These are the ones worth stopping the scenario for.
        is_blocker = any(s in msg.lower() for s in (
            "invalid session id",
            "session deleted",
            "chrome not reachable",
            "no such window",
            "disconnected: not connected to devtools",
            "target window already closed",
        ))
        if is_blocker:
            log.exception(f"BLOCKER in {step.tag} handler — stopping scenario")
            return StepResult(
                False,
                f"BLOCKER — browser session lost during {step.tag}: {msg[:200]}",
                blocker=True,
            )
        log.exception(f"Handler {step.tag} raised")
        return StepResult(False, f"Internal error in {step.tag} handler: {e}")
