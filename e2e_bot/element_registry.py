"""element_registry.py — id / HTML-tag-first object identification.

PURPOSE
=======
Historically the executor located every UI object by its *visible label*
(XPath on ``normalize-space(.)``, ``aria-label``, ``title`` or ``<label for>``).
Text-based matching is fragile: Oracle renders duplicate labels, localises
captions, and re-flows text between releases.

This module adds a stable, id/HTML-element-tag-first lookup layer that the
executor consults *before* falling back to the old label strategies. A step's
``target`` is treated as a logical *object key*; the registry maps that key to
one or more concrete locators expressed as ``(By, selector)`` pairs that
prefer:

    1. DOM ``id``  (By.ID / partial-id XPath)         ← most stable
    2. ``data-*`` / ``name`` attributes               ← stable
    3. ARIA role + accessible name                    ← semi-stable
    4. HTML element tag + attribute                   ← structural
    5. visible-label XPath                             ← legacy fallback

Locators can be supplied three ways (highest priority first):

    • An explicit selector embedded in the step path, e.g.
          click <button#savaAndClose>            → By.ID "savaAndClose"
          enter <input[name=InvoiceNumber]>      → By.NAME "InvoiceNumber"
          click <css=button.x2h>                 → By.CSS_SELECTOR
          click <xpath=//a[@id="foo"]>           → By.XPATH
      (i.e. the author can pin an exact element when they know it)

    • A registry entry keyed by the logical object name (see DEFAULT_REGISTRY
      / a JSON file pointed to by ELEMENT_REGISTRY_PATH). This is where Oracle
      Fusion's known stable IDs live.

    • Nothing — the executor falls back to the existing label-based locators
      in ``locators.py`` exactly as before (so behaviour is unchanged for any
      object not yet registered).

The net effect: where an id/tag is known, execution binds to it; where it
isn't, the old logic still works. No UI change is required.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.common.exceptions import NoSuchElementException

log = logging.getLogger("e2e_bot.element_registry")


# ──────────────────────────────────────────────────────────────────────────
# Locator value object
# ──────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Locator:
    """A single concrete way to find an element."""
    by: str          # one of selenium.webdriver.common.by.By.* constants
    selector: str
    note: str = ""   # human-readable description for diagnostics

    def find_all(self, scope) -> list[WebElement]:
        try:
            return scope.find_elements(self.by, self.selector)
        except Exception:
            return []


# ──────────────────────────────────────────────────────────────────────────
# Inline selector syntax — author pins an exact element in the step path
# ──────────────────────────────────────────────────────────────────────────
#
#   tag#id                  → By.ID
#   #id                     → By.ID
#   tag[name=Foo]           → By.NAME
#   tag[data-id=foo]        → By.CSS_SELECTOR on that data attr
#   css=<selector>          → By.CSS_SELECTOR
#   xpath=<selector>        → By.XPATH
#   id=<value>              → By.ID
#   name=<value>            → By.NAME
#
# Anything that does NOT look like one of the above is treated as a *logical
# label* and handed to the registry / legacy locators.

_PREFIXED_RE = re.compile(r"^(css|xpath|id|name)\s*=\s*(.+)$", re.IGNORECASE)
_TAG_ID_RE = re.compile(r"^([a-zA-Z][\w-]*)?#([\w:\-]+)$")
_TAG_ATTR_RE = re.compile(r"^([a-zA-Z][\w-]*)?\[\s*([\w-]+)\s*=\s*([^\]]+?)\s*\]$")


def parse_inline_locator(raw_target: str) -> Locator | None:
    """If ``raw_target`` is an explicit id/tag/attr/selector, return a Locator.

    Returns None when the target is a plain logical label (the common case),
    signalling the caller to use the registry / legacy label lookup.
    """
    if not raw_target:
        return None
    t = raw_target.strip()

    m = _PREFIXED_RE.match(t)
    if m:
        kind, value = m.group(1).lower(), m.group(2).strip()
        mapping = {
            "css": By.CSS_SELECTOR,
            "xpath": By.XPATH,
            "id": By.ID,
            "name": By.NAME,
        }
        return Locator(mapping[kind], value, note=f"inline {kind}=")

    m = _TAG_ID_RE.match(t)
    if m:
        tag, el_id = m.group(1), m.group(2)
        # id is globally unique → By.ID is enough; tag (if given) is advisory.
        return Locator(By.ID, el_id, note=f"inline {t}")

    m = _TAG_ATTR_RE.match(t)
    if m:
        tag, attr, val = m.group(1) or "*", m.group(2), m.group(3).strip("'\"")
        if attr.lower() == "name":
            return Locator(By.NAME, val, note=f"inline {t}")
        css = f"{tag}[{attr}='{val}']"
        return Locator(By.CSS_SELECTOR, css, note=f"inline {t}")

    return None


# ──────────────────────────────────────────────────────────────────────────
# Logical-object registry
# ──────────────────────────────────────────────────────────────────────────
#
# Maps a normalised logical key → ordered list of Locators (id/tag first).
# Keys are matched case-insensitively after collapsing whitespace and
# stripping role suffixes, so "Save and Close button" and "save and close"
# resolve to the same entry.
#
# These IDs are the stable Oracle Fusion ADF identifiers gathered from the
# pod's DOM. Add to this dict (or to the external JSON file) as more stable
# IDs are confirmed — every entry added here moves one more object off
# fragile text matching and onto id/tag matching.

DEFAULT_REGISTRY: dict[str, list[tuple[str, str]]] = {
    # ── Global chrome ──────────────────────────────────────────────
    "navigator": [
        (By.CSS_SELECTOR, "a[id*='pt1:agdi'][title='Navigator']"),
        (By.CSS_SELECTOR, "[id*='globalNavigation']"),
        (By.XPATH, "//*[@aria-label='Navigator' or @title='Navigator']"),
    ],
    "tasks-panel": [
        (By.CSS_SELECTOR, "[id*='FndTasksList::ti']"),
        (By.CSS_SELECTOR, "[id*='FndTasksList']"),
        (By.XPATH, "//img[@title='Tasks']/ancestor::a"),
    ],
    # ── Common toolbar buttons (ADF stable id fragments) ───────────
    "save and close": [
        (By.CSS_SELECTOR, "button[id$='SaveAndClose'], a[id$='SaveAndClose']"),
        (By.XPATH, "//*[@id[contains(.,'SaveAndClose')]][self::button or @role='button']"),
    ],
    "save": [
        (By.CSS_SELECTOR, "button[id$=':save'], a[id$=':save']"),
        (By.XPATH, "//*[@id[contains(.,'commandSave') or substring(.,string-length(.)-4)=':save']]"),
    ],
    "create": [
        (By.CSS_SELECTOR, "[id$='createInvoice'], [id$='Create']"),
    ],
    "add row": [
        (By.CSS_SELECTOR, "[id$='addRow'], [id*='AddRow']"),
    ],
    # ── Common form fields — by stable id fragment / name ──────────
    "invoice number": [
        (By.CSS_SELECTOR, "input[id$='InvoiceNumber'], input[name$='InvoiceNumber']"),
    ],
    "invoice amount": [
        (By.CSS_SELECTOR, "input[id$='InvoiceAmount'], input[name$='InvoiceAmount']"),
    ],
    "invoice date": [
        (By.CSS_SELECTOR, "input[id$='InvoiceDate'], input[name$='InvoiceDate']"),
    ],
    "business unit": [
        (By.CSS_SELECTOR, "input[id$='BusinessUnit'], input[id*='BusinessUnit']"),
    ],
    "supplier": [
        (By.CSS_SELECTOR, "input[id$='Supplier'], input[id*='SupplierName']"),
    ],
}


def _norm_key(label: str) -> str:
    """Normalise a logical key for registry lookup."""
    s = (label or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    # strip a small set of trailing role words so "Save button" == "Save"
    for suffix in (" button", " field", " icon", " link", " menu item",
                   " panel", " section", " dropdown", " combobox"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
            break
    return s


class ElementRegistry:
    """Resolves logical object names → stable id/tag locators.

    Loads DEFAULT_REGISTRY plus, if present, a JSON file whose path is given
    by the ELEMENT_REGISTRY_PATH env var. JSON format:

        { "save and close": [["id", "pt1:...:SaveAndClose"], ["css", "..."]],
          "invoice number": [["css", "input[id$='InvoiceNumber']"]] }
    """

    def __init__(self, extra: dict | None = None):
        self._table: dict[str, list[Locator]] = {}
        self._load(DEFAULT_REGISTRY)
        # External JSON overrides / extends the defaults.
        path = os.getenv("ELEMENT_REGISTRY_PATH", "").strip()
        if path and Path(path).exists():
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                self._load(data)
                log.info(f"Loaded element registry overrides from {path}")
            except Exception as e:
                log.warning(f"Could not load ELEMENT_REGISTRY_PATH ({path}): {e}")
        if extra:
            self._load(extra)

    def _load(self, table: dict):
        for key, locs in table.items():
            nk = _norm_key(key)
            bucket = self._table.setdefault(nk, [])
            for entry in locs:
                if isinstance(entry, Locator):
                    bucket.append(entry)
                else:
                    by, selector = entry[0], entry[1]
                    note = entry[2] if len(entry) > 2 else "registry"
                    bucket.append(Locator(by, selector, note))

    def lookup(self, label: str) -> list[Locator]:
        """Return registered locators for a logical label (may be empty)."""
        return list(self._table.get(_norm_key(label), []))

    # ──────────────────────────────────────────────────────────────
    # Resolution: inline selector → registry → (caller does legacy)
    # ──────────────────────────────────────────────────────────────

    def resolve(self, driver, target: str, *, scope=None,
                timeout: int = 10, require_enabled: bool = False
                ) -> WebElement | None:
        """Try to find an element for ``target`` using id/tag strategies only.

        Returns the WebElement on success, or None if no id/tag strategy
        matched — in which case the caller should fall back to the legacy
        label-based locator. Never raises for "not found"; only stable-locator
        attempts are made here.
        """
        scope = scope if scope is not None else driver
        candidates: list[Locator] = []

        inline = parse_inline_locator(target)
        if inline is not None:
            candidates.append(inline)
        candidates.extend(self.lookup(target))

        if not candidates:
            return None

        deadline = time.time() + timeout
        while time.time() < deadline:
            for loc in candidates:
                for el in loc.find_all(scope):
                    try:
                        if el.is_displayed() and (not require_enabled or el.is_enabled()):
                            log.debug(f"registry resolved {target!r} via {loc.by}={loc.selector!r}")
                            return el
                    except Exception:
                        continue
            time.sleep(0.3)
        return None


# Module-level singleton so handlers share one loaded registry.
_REGISTRY_SINGLETON: ElementRegistry | None = None


def get_registry() -> ElementRegistry:
    global _REGISTRY_SINGLETON
    if _REGISTRY_SINGLETON is None:
        _REGISTRY_SINGLETON = ElementRegistry()
    return _REGISTRY_SINGLETON
