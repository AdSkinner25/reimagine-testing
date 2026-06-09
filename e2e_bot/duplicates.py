"""Duplicate detection.

When a scenario creates a record with a uniqueness rule (invoice number,
journal name, etc.), search Oracle for it first via the search box. If the
record already exists, the runner skips the scenario cleanly.

The detection is deliberately conservative — we only flag obvious duplicates
that match by ID-style fields. Anything ambiguous is allowed to proceed.
"""
from __future__ import annotations

import logging
import re

from e2e_bot.workbook import Scenario

log = logging.getLogger("e2e_bot.duplicates")

# Fields where uniqueness matters. If a scenario's INPUT step targets one of
# these, we know we should check for an existing record before creating.
UNIQUENESS_FIELDS = (
    "Invoice Number",
    "Number",          # short form on Create Invoice
    "Journal Name",
    "Journal",
    "Batch Name",
    "Receipt Number",
    "Supplier Number",
    "Customer Number",
    "Bank Account Number",
)


def find_uniqueness_value(scn: Scenario) -> tuple[str, str] | None:
    """Return (field_label, value) for the first uniqueness field this
    scenario tries to populate, or None.

    Used as the search key against Oracle's manage page.
    """
    for step in scn.steps:
        if step.tag != "INPUT":
            continue
        target_norm = step.target.lower().strip()
        for field in UNIQUENESS_FIELDS:
            if field.lower() == target_norm or field.lower() in target_norm:
                if step.value:
                    return field, step.value
    return None


def likely_duplicate(driver, search_value: str, search_box_locators: list) -> bool:
    """Search Oracle for `search_value` and return True if a record exists.

    Caller passes a list of XPath locators to try for the search box, in priority order.
    `driver` is the active Selenium WebDriver — we don't navigate anywhere, just type.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.common.exceptions import (
        NoSuchElementException, TimeoutException, StaleElementReferenceException,
    )

    for locator in search_box_locators:
        try:
            box = driver.find_element(By.XPATH, locator)
            box.clear()
            box.send_keys(search_value)
            box.send_keys(Keys.ENTER)
            # Wait for the search to settle
            import time
            time.sleep(2)
            # Crude check: look for a results table row that contains the search value
            try:
                # Manage Invoices result table cell containing the number
                # We look for any visible text node equal to the search value
                # in a table row context
                xpath = (f"//tr[.//td[normalize-space(.)={_xpath_literal(search_value)}]] "
                         f"| //tr[.//*[contains(@id,'_outputtext') and "
                         f"normalize-space(text())={_xpath_literal(search_value)}]]")
                matches = driver.find_elements(By.XPATH, xpath)
                if matches:
                    log.info(f"Duplicate detected: '{search_value}' already exists.")
                    return True
            except StaleElementReferenceException:
                # Re-search — page rebuilt while we looked
                pass
            return False
        except (NoSuchElementException, TimeoutException):
            continue
    log.debug("No search box found — duplicate check inconclusive.")
    return False


def _xpath_literal(s: str) -> str:
    """Quote an arbitrary string for use as an XPath string literal."""
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    # Both kinds of quote in string — use concat()
    parts = s.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"
