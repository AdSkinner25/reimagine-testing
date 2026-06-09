"""Locator strategies for Oracle Fusion Classic ADF UI.

This module encodes the hard-won locator rules. The functions here take a
WebDriver and a target label, and return a WebElement (or raise LocatorError).

Rules baked in:
  • Progressive label fallback (drop leading words)
  • Strip role-suffix from labels ("field", "button", "section", "icon", "link")
  • `<label>` matching requires `@for` attribute (Oracle has duplicate labels;
    only the @for one is reliable)
  • Container-scoped XPath for line-level fields (never global)
  • Predictable Navigator sub-item IDs first, container XPath second
  • `<select>` vs ADF LOV branch
  • Action-menu items: `//*[@role='menuitem' and .//td[normalize-space(text())=LABEL]]`
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Iterable

from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.common.exceptions import (
    NoSuchElementException, StaleElementReferenceException, TimeoutException,
)

log = logging.getLogger("e2e_bot.locators")


class LocatorError(Exception):
    """A target could not be located. Message names the strategies that were tried."""


# Role-suffixes stripped from labels before matching. Order matters
# (longer first so "section button" wouldn't match before "section").
ROLE_SUFFIXES = (
    " section button", " menu item", " icon button",
    " section", " field", " button", " icon", " link", " label",
    " menu", " panel", " drawer", " checkbox", " radio button", " radio",
    " toggle", " switch", " dropdown", " combobox", " combo box",
    " column", " row", " cell", " group", " module group",
)


def strip_role_suffix(label: str) -> str:
    """Remove trailing role markers like 'field', 'button', 'section'."""
    norm = label.strip()
    lower = norm.lower()
    for suffix in ROLE_SUFFIXES:
        if lower.endswith(suffix):
            return norm[: len(norm) - len(suffix)].strip()
    return norm


def progressive_labels(label: str) -> list[str]:
    """Generate fallback labels by progressively dropping leading words.

    'Invoice Number' → ['Invoice Number', 'Number']
    'Invoice Date'   → ['Invoice Date', 'Date']
    'Total Amount'   → ['Total Amount', 'Amount']
    'Number'         → ['Number']
    """
    stripped = strip_role_suffix(label)
    words = stripped.split()
    out = []
    for i in range(len(words)):
        candidate = " ".join(words[i:])
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def module_slug(label: str) -> str:
    """'Payables' → 'payables'; 'General Ledger' → 'general_ledger'."""
    return label.strip().lower().replace(" ", "_").replace("-", "_")


def xpath_literal(s: str) -> str:
    """Quote arbitrary string as an XPath literal."""
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    parts = s.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"


# Oracle Fusion GL (Create Journal) field aliases.
# The visible label the step author writes → the aria-label Oracle actually renders.
# These are needed because the GL form uses non-standard label-to-aria-label mappings.
GL_FIELD_ALIASES: dict[str, list[str]] = {
    "journal name":    ["Journal Name", "Journal", "Name"],
    "period":          ["Accounting Period", "Period", "Entered Period"],
    "business unit":   ["Business Unit", "Ledger"],
    "ledger":          ["Ledger", "Business Unit"],
    "debit amount":    ["Debit Amount", "Accounted Debit", "Entered Debit", "Debit"],
    "credit amount":   ["Credit Amount", "Accounted Credit", "Entered Credit", "Credit"],
    "account":         ["Account", "Account Combination", "GL Account"],
    "description":     ["Description", "Journal Description", "Line Description"],
    "balance indicator": ["Balance Indicator", "Status", "Difference"],
    "journal status":  ["Journal Status", "Status"],
    "add line":        ["Add Row", "Add Line", "New Row"],
}


def _expand_gl_aliases(raw_label: str) -> list[str]:
    """Return the raw label plus any known GL aliases, deduped."""
    key = raw_label.strip().lower()
    aliases = GL_FIELD_ALIASES.get(key, [])
    combined: list[str] = []
    seen: set[str] = set()
    for lbl in [raw_label] + aliases:
        if lbl not in seen:
            combined.append(lbl)
            seen.add(lbl)
    return combined


# ──────────────────────────────────────────────────────────────────────────
# Field locators (label → input)
# ──────────────────────────────────────────────────────────────────────────

def find_input_by_label(driver, raw_label: str, timeout: int = 10) -> WebElement:
    """Find a form input by its visible label.

    Strategy:
      1. For each progressive label (full → drop leading words):
         a. Find <label for="..."> with matching normalized text (requires @for).
         b. Look up the input by that ID.
      2. Strict aria-label or title match on input/textarea.
      3. As LAST resort, label without @for + following::input (less reliable;
         logged with WARNING).
      4. Raise LocatorError with all attempted strategies listed.
    """
    tried: list[str] = []
    deadline = time.time() + timeout
    # Build the full label set: progressive fallbacks for every alias
    _base_labels = _expand_gl_aliases(raw_label)
    _seen: set[str] = set()
    labels_to_try: list[str] = []
    for _base in _base_labels:
        for _prog in progressive_labels(_base):
            if _prog not in _seen:
                labels_to_try.append(_prog)
                _seen.add(_prog)
    log.debug(f"find_input_by_label({raw_label!r}) → trying {labels_to_try}")

    while time.time() < deadline:
        for lbl in labels_to_try:
            xpath_l = xpath_literal(lbl)

            # Strategy 1: <label for=...> + lookup by id
            sel = (f"//label[@for and normalize-space(text())={xpath_l}]")
            tried.append(f"label-for: {lbl}")
            try:
                lbl_el = driver.find_element(By.XPATH, sel)
                target_id = lbl_el.get_attribute("for")
                if target_id:
                    # Quote target_id for XPath (it may contain :)
                    input_xpath = (f"//*[@id={xpath_literal(target_id)}]"
                                   f"[self::input or self::textarea or self::select]")
                    try:
                        input_el = driver.find_element(By.XPATH, input_xpath)
                        if input_el.is_displayed():
                            return input_el
                    except NoSuchElementException:
                        pass
            except NoSuchElementException:
                pass

            # Strategy 2: aria-label / title direct on input
            sel2 = (f"//input[normalize-space(@aria-label)={xpath_l} or "
                    f"normalize-space(@title)={xpath_l} or "
                    f"normalize-space(@placeholder)={xpath_l}] | "
                    f"//textarea[normalize-space(@aria-label)={xpath_l} or "
                    f"normalize-space(@title)={xpath_l}] | "
                    f"//select[normalize-space(@aria-label)={xpath_l} or "
                    f"normalize-space(@title)={xpath_l}]")
            tried.append(f"aria-label/title: {lbl}")
            try:
                el = driver.find_element(By.XPATH, sel2)
                if el.is_displayed():
                    return el
            except NoSuchElementException:
                pass

        time.sleep(0.5)

    # Last-resort: label without @for + following input. Log warning because
    # this is the unreliable path Oracle dual-label setups defeat.
    for lbl in labels_to_try:
        xpath_l = xpath_literal(lbl)
        sel3 = (f"(//label[normalize-space(text())={xpath_l}]/"
                f"following::input[not(@type='hidden')])[1]")
        tried.append(f"label-no-for: {lbl} (UNRELIABLE)")
        try:
            el = driver.find_element(By.XPATH, sel3)
            if el.is_displayed():
                log.warning(
                    f"find_input_by_label({raw_label!r}): matched via UNRELIABLE "
                    f"label-no-for strategy. Field has no @for-anchored label."
                )
                return el
        except NoSuchElementException:
            pass

    raise LocatorError(
        f"Could not find input for label '{raw_label}'. "
        f"Tried: {tried}"
    )


def find_line_field(driver, raw_label: str, line_index: int, timeout: int = 10) -> WebElement:
    """Find an input inside a specific line (table row) of the Lines section.

    Lines don't have label[for] association — they're table cells with
    column headers above. We:
      1. Locate the Lines table by its caption or a known summary text
      2. Get the Nth visible body row
      3. Within that row, find input/select with aria-label or title matching
         the column label
    """
    tried: list[str] = []
    deadline = time.time() + timeout
    # Expand with GL aliases (e.g. "Debit Amount" → "Accounted Debit" etc.)
    _base_labels = _expand_gl_aliases(raw_label)
    _seen_lf: set[str] = set()
    labels_to_try: list[str] = []
    for _base in _base_labels:
        for _prog in progressive_labels(_base):
            if _prog not in _seen_lf:
                labels_to_try.append(_prog)
                _seen_lf.add(_prog)

    # Container locators for the Lines table. Try multiple.
    table_locators = [
        # ADF panelBox with header text "Lines" containing a table
        ("xpath", "//*[contains(@class,'AFInstructionText') or @role='heading']"
                  "[normalize-space(.)='Lines']/ancestor::*[self::table or contains(@class,'AFTablePanel')][1]"),
        # Region that contains the word Lines and a table
        ("xpath", "//*[self::table][.//th[contains(@class,'af_column_text') or "
                  "contains(@class,'columnHeader')]][.//td]"),
        # Plain ADF table after a heading
        ("xpath", "//div[descendant::*[normalize-space(text())='Lines']]//table[.//td][1]"),
    ]

    while time.time() < deadline:
        for kind, table_xpath in table_locators:
            try:
                table = driver.find_element(By.XPATH, table_xpath)
            except NoSuchElementException:
                continue

            # Get all visible body rows
            rows = [r for r in table.find_elements(By.XPATH, ".//tr")
                    if r.is_displayed() and len(r.find_elements(By.XPATH, ".//td")) > 0]
            if not rows or line_index < 1 or line_index > len(rows):
                tried.append(f"line {line_index} not in table (has {len(rows)} rows)")
                continue
            row = rows[line_index - 1]

            for lbl in labels_to_try:
                xpath_l = xpath_literal(lbl)
                sel = (f".//input[normalize-space(@aria-label)={xpath_l} or "
                       f"normalize-space(@title)={xpath_l}] | "
                       f".//select[normalize-space(@aria-label)={xpath_l} or "
                       f"normalize-space(@title)={xpath_l}] | "
                       f".//textarea[normalize-space(@aria-label)={xpath_l} or "
                       f"normalize-space(@title)={xpath_l}]")
                tried.append(f"line {line_index} field '{lbl}'")
                try:
                    el = row.find_element(By.XPATH, sel)
                    if el.is_displayed():
                        return el
                except NoSuchElementException:
                    pass

        time.sleep(0.5)

    raise LocatorError(
        f"Could not find '{raw_label}' on line {line_index}. Tried: {tried}"
    )


# ──────────────────────────────────────────────────────────────────────────
# Button locators
# ──────────────────────────────────────────────────────────────────────────

def find_button(driver, raw_label: str, timeout: int = 10) -> WebElement:
    """Find a button by its visible label.

    Strategies (in order):
      1. <button> with normalized text
      2. <input type='button|submit'> with @value
      3. Element with @role='button' and text
      4. <a role='button'> for ADF chevrons/anchor-buttons
      5. <button title=...> / aria-label=...

    Also expands GL aliases so "Add Line" finds Oracle's "Add Row" button.
    """
    tried: list[str] = []
    deadline = time.time() + timeout

    # Build list of labels to try including GL aliases.
    # IMPORTANT: aliases like "Add Row" must NOT have " Row" stripped — it's
    # part of the label, not a role suffix.  We keep both the raw alias AND
    # the stripped version so original behaviour for non-alias labels is unchanged.
    _aliases = _expand_gl_aliases(raw_label)
    labels_to_search = []
    _seen_l: set[str] = set()
    for _a in _aliases:
        # Always add the raw alias first (exact DOM match)
        if _a not in _seen_l:
            labels_to_search.append(_a)
            _seen_l.add(_a)
        # Also add the stripped version (original behaviour)
        _s = strip_role_suffix(_a)
        if _s not in _seen_l:
            labels_to_search.append(_s)
            _seen_l.add(_s)

    label = labels_to_search[0]  # primary label (for error message)

    while time.time() < deadline:
        for lbl in labels_to_search:
            xpath_l = xpath_literal(lbl)
            selectors = [
                f"//button[normalize-space(.)={xpath_l}]",
                f"//input[(@type='button' or @type='submit') and @value={xpath_l}]",
                f"//*[@role='button' and normalize-space(.)={xpath_l}]",
                f"//a[@role='button' and normalize-space(.)={xpath_l}]",
                f"//button[normalize-space(@title)={xpath_l} or normalize-space(@aria-label)={xpath_l}]",
                f"//a[@role='button' and (normalize-space(@title)={xpath_l} or normalize-space(@aria-label)={xpath_l})]",
                f"//span[normalize-space(.)={xpath_l}]/ancestor::*[self::button or @role='button'][1]",
                # ADF task list links (class='xml', inside <ul> task panels)
                f"//a[normalize-space(.)={xpath_l}]",
                f"//li/a[normalize-space(.)={xpath_l}]",
                f"//*[contains(@class,'xml') and normalize-space(.)={xpath_l}]",
                # ADF icon-only toolbar button: <div title="X"><a role="button"><img title="X"></a></div>
                # The clickable element is the <a role="button"> inside the titled div.
                f"//div[normalize-space(@title)={xpath_l}]//a[@role='button']",
                # ADF icon button where <img> carries the title
                f"//a[@role='button'][.//img[normalize-space(@title)={xpath_l} or normalize-space(@alt)={xpath_l}]]",
                # ADF Actions dropdown menuitem: <tr role="menuitem"><td class="xo2">Label</td></tr>
                f"//*[@role='menuitem' and .//*[normalize-space(text())={xpath_l}]]",
                # ADF toolbar button with aria-describedby span containing the label
                f"//a[@role='button'][@aria-describedby][following-sibling::span[normalize-space(.)={xpath_l}] or preceding-sibling::span[normalize-space(.)={xpath_l}]]",
            ]
            for sel in selectors:
                tried.append(sel[:80])
                try:
                    el = driver.find_element(By.XPATH, sel)
                    if el.is_displayed() and el.is_enabled():
                        return el
                except NoSuchElementException:
                    pass
        time.sleep(0.3)
    raise LocatorError(
        f"Could not find button '{raw_label}'. Tried {len(tried)} strategies."
    )


# ──────────────────────────────────────────────────────────────────────────
# Section expand/collapse chevrons (idempotent)
# ──────────────────────────────────────────────────────────────────────────

def find_expand_chevron(driver, section_label: str, timeout: int = 10):
    """Find the chevron for a section.

    Returns (element, already_expanded) where already_expanded is True if
    the chevron's title is 'Collapse <Section>' (meaning it's already open).
    Raises LocatorError if neither expand nor collapse chevron is found.
    """
    deadline = time.time() + timeout
    label = strip_role_suffix(section_label)
    xpath_e = xpath_literal(f"Expand {label}")
    xpath_c = xpath_literal(f"Collapse {label}")

    while time.time() < deadline:
        # Already expanded?
        try:
            el = driver.find_element(By.XPATH,
                f"//a[@role='button' and normalize-space(@title)={xpath_c}] | "
                f"//button[normalize-space(@title)={xpath_c}]")
            if el.is_displayed():
                return el, True
        except NoSuchElementException:
            pass

        # Needs expanding?
        try:
            el = driver.find_element(By.XPATH,
                f"//a[@role='button' and normalize-space(@title)={xpath_e}] | "
                f"//button[normalize-space(@title)={xpath_e}]")
            if el.is_displayed():
                return el, False
        except NoSuchElementException:
            pass

        time.sleep(0.3)

    raise LocatorError(
        f"Could not find expand/collapse chevron for section '{section_label}'."
    )


# ──────────────────────────────────────────────────────────────────────────
# Navigator panel — module groups + sub-items
# ──────────────────────────────────────────────────────────────────────────

def open_navigator(driver, timeout: int = 10) -> None:
    """Click the hamburger (☰) to open the Navigator side panel.

    Oracle uses different selectors across Fusion versions. Try a broad set.
    """
    deadline = time.time() + timeout
    selectors = [
        # Title-based — most common across versions
        (By.XPATH, "//*[normalize-space(@title)='Navigator']"),
        (By.XPATH, "//img[normalize-space(@title)='Navigator']"),
        (By.XPATH, "//a[normalize-space(@title)='Navigator']"),
        (By.XPATH, "//button[normalize-space(@title)='Navigator']"),
        # ARIA — accessibility labels are stable
        (By.XPATH, "//*[@aria-label='Navigator']"),
        (By.XPATH, "//*[@aria-label='Open Navigator']"),
        (By.XPATH, "//*[@role='button' and @aria-label='Navigator']"),
        # ID patterns Oracle has used
        (By.CSS_SELECTOR, "a[id*='pt1:agdi'][title='Navigator']"),
        (By.CSS_SELECTOR, "[id*='globalNavigation']"),
        (By.CSS_SELECTOR, "[id*='globalMenuIconBar']"),
        (By.CSS_SELECTOR, "[id*='_navMenu']"),
        # Data attributes
        (By.CSS_SELECTOR, "[data-id*='navigator' i]"),
        # Class-based fallbacks (newer Fusion)
        (By.CSS_SELECTOR, "a.x10p[title='Navigator']"),
        (By.CSS_SELECTOR, ".AFGlobalMenuBar a[title='Navigator']"),
        # Last resort: any link/button in the top bar whose visible text contains the hamburger
        (By.XPATH, "//header//*[@title='Navigator']"),
        (By.XPATH, "//*[contains(@class,'global') and @title='Navigator']"),
    ]
    last_err = "none of the selectors matched"
    while time.time() < deadline:
        for by, sel in selectors:
            try:
                els = driver.find_elements(by, sel)
                for el in els:
                    try:
                        if el.is_displayed():
                            try:
                                el.click()
                            except Exception as ex:
                                last_err = f"found but not clickable: {ex}"
                                # Element is blocked by an overlay — use JS click
                                driver.execute_script("arguments[0].click();", el)
                            time.sleep(0.4)
                            return
                    except Exception as ex:
                        last_err = f"found but not clickable: {ex}"
                        continue
            except NoSuchElementException:
                continue
            except Exception:
                continue
        time.sleep(0.2)
    raise LocatorError(
        f"Could not find the Navigator (☰) icon. The page may not be the "
        f"Oracle Fusion home, or this pod uses a non-standard top bar. "
        f"Last selector hint: {last_err}."
    )


def click_module_subitem(driver, module_label: str, item_label: str,
                          timeout: int = 15) -> None:
    """Click a sub-item under a specific module group in the Navigator.

    Oracle Fusion pods use different DOM ID formats across versions and
    environments. We try every known pattern before falling back to XPath.

    Attempt order:
      1. Multiple predictable DOM ID patterns (several Oracle versions)
      2. Container-scoped XPath inside the module's expanded section
      3. Last resort: global link text scoped inside any navigator panel
    """
    mod_slug_v  = module_slug(module_label)     # e.g. "payables"
    item_slug_v = module_slug(item_label)        # e.g. "invoices"

    # Build every known ID pattern Oracle has used across pod versions.
    # nv_itemNode_<mod>_<mod>_<item>  — classic ADF
    # nv_itemNode_<mod>_<item>        — some pods omit the module repeat
    # itemNode_<mod>_<mod>_<item>     — without the nv_ prefix (newer pods)
    # itemNode_<mod>_<item>           — shorter form
    id_candidates = [
        f"pt1:_UISnvr:0:nv_itemNode_{mod_slug_v}_{mod_slug_v}_{item_slug_v}",
        f"pt1:_UISnvr:0:nv_itemNode_{mod_slug_v}_{item_slug_v}",
        f"pt1:_UISnvr:0:itemNode_{mod_slug_v}_{mod_slug_v}_{item_slug_v}",
        f"pt1:_UISnvr:0:itemNode_{mod_slug_v}_{item_slug_v}",
        f"nv_itemNode_{mod_slug_v}_{mod_slug_v}_{item_slug_v}",
        f"nv_itemNode_{mod_slug_v}_{item_slug_v}",
        f"itemNode_{mod_slug_v}_{mod_slug_v}_{item_slug_v}",
        f"itemNode_{mod_slug_v}_{item_slug_v}",
    ]
    log.debug(f"click_module_subitem: trying {len(id_candidates)} ID patterns for "
              f"'{module_label}' → '{item_label}'")

    module_label_l = xpath_literal(module_label)
    item_label_l   = xpath_literal(item_label)

    deadline = time.time() + timeout
    while time.time() < deadline:

        # ── 1. Predictable IDs ────────────────────────────────────────
        for cid in id_candidates:
            try:
                el = driver.find_element(By.ID, cid)
                if el.is_displayed():
                    el.click()
                    log.debug(f"click_module_subitem: matched ID '{cid}'")
                    return
                # The container element itself may not be clickable; click
                # the <a> or treeitem inside it.
                try:
                    link = el.find_element(
                        By.XPATH, ".//a | .//*[@role='link' or @role='treeitem']"
                    )
                    if link.is_displayed():
                        link.click()
                        log.debug(f"click_module_subitem: matched ID '{cid}' via inner link")
                        return
                except NoSuchElementException:
                    pass
            except NoSuchElementException:
                continue

        # ── 2. ID contains partial slug (handles unknown prefix/suffix) ──
        try:
            el = driver.find_element(
                By.XPATH,
                f"//*[contains(@id,'{mod_slug_v}') and contains(@id,'{item_slug_v}')]"
                f"[self::a or @role='link' or @role='treeitem' or "
                f"descendant::a[normalize-space(.)={item_label_l}]]"
            )
            if el.is_displayed():
                try:
                    inner = el.find_element(By.XPATH, ".//a")
                    if inner.is_displayed():
                        inner.click()
                        log.debug(f"click_module_subitem: matched partial ID slug")
                        return
                except NoSuchElementException:
                    el.click()
                    log.debug(f"click_module_subitem: matched partial ID slug (direct)")
                    return
        except NoSuchElementException:
            pass

        # ── 3. Container-scoped XPath ─────────────────────────────────
        # Find the module heading, then scope item lookup inside its group.
        container_xpath = (
            f"//*[self::a or @role='button' or @role='heading' or @role='treeitem']"
            f"[normalize-space(.)={module_label_l}]"
            f"/ancestor::*[contains(@class,'nv-module') or contains(@id,'nv_modNode') or "
            f"contains(@id,'modNode') or contains(@class,'nv-grp') or "
            f"contains(@class,'navGroup') or @role='group'][1]"
        )
        try:
            container = driver.find_element(By.XPATH, container_xpath)
            try:
                el = container.find_element(
                    By.XPATH,
                    f".//a[normalize-space(.)={item_label_l}] | "
                    f".//*[@role='link' and normalize-space(.)={item_label_l}] | "
                    f".//*[@role='treeitem' and normalize-space(.)={item_label_l}]"
                )
                if el.is_displayed():
                    el.click()
                    log.debug(f"click_module_subitem: matched container XPath")
                    return
            except NoSuchElementException:
                pass
        except NoSuchElementException:
            pass

        # ── 4. Last resort: any link in the navigator panel that exactly
        #       matches item_label and sits visually below module_label.
        #       We do this ONLY if the navigator panel is open and we can
        #       find the module heading first, so we don't pick Contract
        #       Management → Invoices instead of Payables → Invoices.
        try:
            # Find the module heading element
            mod_el = driver.find_element(
                By.XPATH,
                f"//*[@role='treeitem' or self::a or @role='link']"
                f"[normalize-space(.)={module_label_l}]"
            )
            # Get its Y position — item must be BELOW it
            mod_y = mod_el.location.get('y', 0)
            # Find all links matching item_label
            candidates = driver.find_elements(
                By.XPATH,
                f"//a[normalize-space(.)={item_label_l}] | "
                f"//*[@role='link' and normalize-space(.)={item_label_l}] | "
                f"//*[@role='treeitem' and normalize-space(.)={item_label_l}]"
            )
            # Pick the first one that is below the module heading and visible
            for cand in candidates:
                try:
                    if not cand.is_displayed():
                        continue
                    cand_y = cand.location.get('y', 0)
                    if cand_y > mod_y:
                        cand.click()
                        log.debug(
                            f"click_module_subitem: last-resort Y-position match "
                            f"(module_y={mod_y}, item_y={cand_y})"
                        )
                        return
                except Exception:
                    continue
        except NoSuchElementException:
            pass

        time.sleep(0.2)

    raise LocatorError(
        f"Could not click '{item_label}' under module '{module_label}'. "
        f"Tried {len(id_candidates)} ID patterns, container XPath, and Y-position "
        f"fallback — all failed. "
        f"ID candidates tried: {id_candidates[:3]} (+ {len(id_candidates)-3} more)."
    )


# ──────────────────────────────────────────────────────────────────────────
# Action-menu items (e.g. "Validate", "Submit for Approval")
# ──────────────────────────────────────────────────────────────────────────

def find_menu_item(driver, label: str, timeout: int = 10) -> WebElement:
    """Find a menu item by its visible label.

    ADF action menu items render as `<tr role="menuitem">` with text spread
    across <td> cells. normalize-space(.) returns the concatenation of all
    cells (including keyboard shortcuts). The reliable match is via descendant
    <td> text only.
    """
    deadline = time.time() + timeout
    xpath_l = xpath_literal(label)
    selectors = [
        # ADF: tr role="menuitem" with a td having exact label text
        f"//*[@role='menuitem' and .//td[normalize-space(text())={xpath_l}]]",
        # Plain menuitem with text
        f"//*[@role='menuitem' and normalize-space(.)={xpath_l}]",
        # Redwood: li with role menuitem
        f"//li[@role='menuitem' and normalize-space(.)={xpath_l}]",
    ]
    while time.time() < deadline:
        for sel in selectors:
            try:
                el = driver.find_element(By.XPATH, sel)
                if el.is_displayed():
                    return el
            except NoSuchElementException:
                continue
        time.sleep(0.3)
    raise LocatorError(f"Could not find menu item '{label}'.")


# ──────────────────────────────────────────────────────────────────────────
# Tasks panel / right-side drawer
# ──────────────────────────────────────────────────────────────────────────

def open_tasks_panel(driver, timeout: int = 10) -> None:
    """Click the Tasks icon to open the right-side panel.

    Also handles the Redwood 'View' / filter-panel toggle icons that appear
    as two stacked chart/list icons on the right edge of work-area pages
    (e.g. Manage Invoices). These are icon-only buttons with no visible label.
    """
    deadline = time.time() + timeout
    selectors = [
        # ADF panel drawer tab — this pod uses FndTasksList::ti as the tab id
        (By.CSS_SELECTOR, "[id*='FndTasksList']"),
        (By.XPATH, "//*[contains(@id,'FndTasksList')]"),
        # Classic ADF Tasks icon/title
        (By.XPATH, "//img[normalize-space(@title)='Tasks']/ancestor::a"),
        (By.XPATH, "//img[normalize-space(@title)='Tasks']"),
        (By.XPATH, "//div[normalize-space(@title)='Tasks']"),
        (By.XPATH, "//*[normalize-space(@title)='Tasks']"),
        (By.XPATH, "//*[@aria-label='Tasks']"),
        # Redwood right-panel toggle
        (By.XPATH, "//button[normalize-space(@title)='View']"),
        (By.XPATH, "//*[@aria-label='View']"),
        (By.XPATH, "//*[@aria-label='Toggle Filters']"),
        (By.CSS_SELECTOR, "button[title='View']"),
    ]
    while time.time() < deadline:
        for by, sel in selectors:
            try:
                els = driver.find_elements(by, sel)
                for el in els:
                    try:
                        if el.is_displayed():
                            try:
                                el.click()
                            except Exception:
                                driver.execute_script("arguments[0].click();", el)
                            time.sleep(0.5)
                            return
                    except Exception:
                        continue
            except NoSuchElementException:
                continue
        time.sleep(0.2)
    raise LocatorError(
        "Could not find Tasks / View panel icon. "
        "Tried: FndTasksList tab, Tasks (title/aria), View (title/aria)."
    )
