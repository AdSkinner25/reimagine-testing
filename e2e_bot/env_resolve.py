"""Resolve environment variables with alias support.

The dashboard's Configuration screen uses certain variable names (e.g.
ORACLE_URL) but the bot was originally written to read different names
(e.g. ORACLE_BASE_URL). Rather than force one side to match the other,
we accept BOTH and resolve them in one place.

Use this everywhere in the bot instead of os.getenv() for any var that
the dashboard's Configuration screen exposes.
"""
from __future__ import annotations

import os

# Each entry: (canonical_name, [acceptable_aliases_in_priority_order])
# First name that has a non-empty value wins.
ENV_ALIASES = {
    "ORACLE_BASE_URL":  ["ORACLE_BASE_URL", "ORACLE_URL"],
    "ORACLE_URL":       ["ORACLE_URL", "ORACLE_BASE_URL"],
    "ORACLE_USERNAME":  ["ORACLE_USERNAME", "ORACLE_USER"],
    "ORACLE_PASSWORD":  ["ORACLE_PASSWORD", "ORACLE_PASS"],
    "CHROMEDRIVER_PATH":["CHROMEDRIVER_PATH"],
    "EXCEL_FILE_PATH":  ["EXCEL_FILE_PATH", "EXCEL_PATH", "WORKBOOK_PATH"],
    "EXCEL_SHEET":      ["EXCEL_SHEET", "SHEET_NAME"],
    "HEADLESS":         ["HEADLESS"],
}


def env(name: str, default: str = "") -> str:
    """Look up an env var by canonical name, checking all known aliases.

    Returns the first non-empty value found, or `default` if none set.
    Falls back to plain os.getenv(name, default) for names not in ENV_ALIASES.
    """
    aliases = ENV_ALIASES.get(name, [name])
    for alias in aliases:
        val = os.getenv(alias, "").strip()
        if val:
            return val
    return default
