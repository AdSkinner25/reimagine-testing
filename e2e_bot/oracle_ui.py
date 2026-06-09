"""Stateful helper for Oracle Fusion UI.

Wraps the WebDriver with high-level operations (navigate, open Tasks panel,
verify text appears). Used by the executor to keep handler code small.
"""
from __future__ import annotations

import logging
import time

from selenium.webdriver.common.by import By
from selenium.common.exceptions import NoSuchElementException

from e2e_bot import locators as L

log = logging.getLogger("e2e_bot.oracle_ui")


class OracleUI:
    """Stateful UI helper. One per WebDriver."""

    def __init__(self, driver, default_timeout: int = 30):
        self.driver = driver
        self.default_timeout = default_timeout

    # ── Navigation ──────────────────────────────────────────────────────

    def open_navigator(self):
        L.open_navigator(self.driver, timeout=self.default_timeout)

    def open_tasks_panel(self):
        L.open_tasks_panel(self.driver, timeout=self.default_timeout)

    def navigate_to(self, module: str, item: str):
        """Navigate to a module sub-item using direct URL (most reliable method).

        Oracle Fusion's navigator panel renders all items in the DOM but controls
        visibility via CSS height (77px = header only, taller = expanded). Selenium's
        is_displayed() returns False for items in collapsed groups even when the
        parent group's chevron says 'Collapse' — because the height animation hasn't
        completed or the height is JavaScript-controlled at runtime.

        The only 100% reliable method is the direct fndGlobalItemNodeId URL, which
        Oracle uses for all deep-linking. This bypasses the navigator DOM entirely.

        The node ID pattern is:  itemNode_<module_slug>_<module_slug>_<item_slug>
        where slugs are lowercase with spaces replaced by underscores.
        """
        import time as _time

        def _slug(s):
            return s.strip().lower().replace(" ", "_").replace("-", "_")

        mod_slug  = _slug(module)
        item_slug = _slug(item)

        # Known exact node IDs from DOM inspection (highest confidence)
        KNOWN_IDS = {
            ("payables",   "invoices"):        "itemNode_payables_payables_invoices",
            ("payables",   "payments"):        "itemNode_payables_payables_payments",
            ("payables",   "dashboard"):       "itemNode_payables_payables_dashboard",
            ("receivables","billing"):         "itemNode_receivables_billing",
            ("receivables","credit"):          "itemNode_receivables_credit",
            ("receivables","receipts"):        "itemNode_receivables_payment_settlements",
            # General Accounting / General Ledger — both module names used in practice
            ("general_accounting","journals"): "itemNode_general_accounting_journals",
            ("general_accounting","period_close"): "itemNode_general_accounting_period_close",
            ("general_accounting","general_accounting"): "itemNode_general_accounting_general_accounting",
            # "General Ledger" is the RTR scenario display name for the same module
            ("general_ledger","journals"):     "itemNode_general_accounting_journals",
            ("general_ledger","period_close"): "itemNode_general_accounting_period_close",
            ("general_ledger","general_ledger"): "itemNode_general_accounting_general_accounting",
            # bare "General Ledger" navigate step with no sub-item — land on work area
            ("general_ledger",""):             "itemNode_general_accounting_general_accounting",
            ("procurement","purchase_orders"): "itemNode_procurement_PurchaseOrders",
            ("procurement","purchase_requisitions"): "itemNode_my_information_purchase_requisitions",
            ("procurement","suppliers"):       "itemNode_procurement_suppliers",
            ("projects",   "projects"):        "itemNode_projects_projects",
            ("projects",   "costs"):           "itemNode_projects_costs",
        }

        # Look up known ID first
        key = (mod_slug, item_slug)
        node_id = KNOWN_IDS.get(key)

        # Build candidate IDs to try (same logic as before, but used for URL now)
        if not node_id:
            node_id = f"itemNode_{mod_slug}_{mod_slug}_{item_slug}"

        url = (f"{self.driver.current_url.split('/fscmUI')[0]}"
               f"/fscmUI/faces/FndOverview?fndGlobalItemNodeId={node_id}")
        log.info(f"navigate_to: direct URL -> {node_id}")
        self.driver.get(url)
        _time.sleep(0.8)  # let the work area load

    def open_navigator(self):
        L.open_navigator(self.driver, timeout=self.default_timeout)

    # ── Verification helpers ────────────────────────────────────────────

    def text_present(self, text: str) -> bool:
        try:
            body = self.driver.find_element(By.TAG_NAME, "body").text
        except NoSuchElementException:
            return False
        return text.lower() in body.lower()

    def wait_for_text(self, text: str, timeout: int = 15) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.text_present(text):
                return True
            time.sleep(0.5)
        return False

    # ── Read-back helpers (post-INPUT verification) ─────────────────────

    @staticmethod
    def read_back(element) -> str:
        """Read the actual value of an input/select after a fill."""
        tag = element.tag_name.lower()
        if tag in ("input", "textarea"):
            return element.get_attribute("value") or ""
        if tag == "select":
            return element.get_attribute("value") or element.text or ""
        # ADF combo-box (input wrapped in a div)
        return element.text or element.get_attribute("value") or ""
