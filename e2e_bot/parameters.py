"""parameters.py — parameterised data-entry values.

PURPOSE
=======
Previously the value to type into a field lived inside the step string
(``enter <form.field[Invoice Number]> = INV-SIT-001``) or was pulled from the
free-text "Test Data" cell by exact-key match. That coupled *what* to enter
to *where* it appears in the script, and made the same scenario hard to re-run
with different data.

This module provides a single, layered parameter store that the executor uses
to resolve the value for any ENTER / SELECT / SEARCH / UPLOAD step. A field is
addressed by a **parameter key** (its logical name, e.g. ``Invoice Number``,
or a dotted line key, e.g. ``Lines.1.Description``). Resolution order, highest
priority first:

    1. Explicit step value that is a literal (not itself a key) ......... inline
    2. ``${param}`` placeholders inside the step value ................. templated
    3. Per-run overrides (e.g. the dashboard "Overrides" dict) ......... overrides
    4. Parameters parsed from the workbook "Test Data" cell ............ workbook
    5. Parameters loaded from an external JSON/.env params file ........ file
    6. The step value as-is (literal) .................................. default

The store understands the workbook's compact "Key: value | Key: value"
notation *and* a structured form, so existing scenarios keep working while new
ones can supply a clean parameter map.

Nothing about the UI changes: the executor simply asks the store for the value
of a field instead of reading it straight out of the step string.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Mapping

log = logging.getLogger("e2e_bot.parameters")


_PLACEHOLDER_RE = re.compile(r"\$\{([^}]+)\}")


def _norm(key: str) -> str:
    return re.sub(r"\s+", " ", str(key or "").strip()).lower()


def parse_param_text(raw: str) -> dict[str, str]:
    """Parse the workbook 'Test Data' style cell into a flat param map.

    Accepts pairs separated by newline, ';' or '|', each 'Key: value'.
    Lines without ':' are ignored. This mirrors the old workbook behaviour
    but is reused as one *layer* of the store rather than the only source.
    """
    out: dict[str, str] = {}
    if not raw:
        return out
    for chunk in re.split(r"[\n;|]+", str(raw)):
        chunk = chunk.strip()
        if not chunk or ":" not in chunk:
            continue
        key, _, val = chunk.partition(":")
        key = key.strip()
        if key:
            out[key] = val.strip()
    return out


class ParameterStore:
    """Layered, case-insensitive resolver for field values.

    Layers are dicts checked in priority order. Later-added layers win.
    Keys are matched case-insensitively and whitespace-normalised.
    """

    def __init__(self):
        # Ordered low → high priority. Lookup walks high → low.
        self._layers: list[tuple[str, dict[str, str]]] = []

    # ── Layer construction ─────────────────────────────────────────

    def add_layer(self, name: str, mapping: Mapping[str, str] | None):
        if not mapping:
            return
        norm = {_norm(k): ("" if v is None else str(v)) for k, v in mapping.items()}
        self._layers.append((name, norm))
        log.debug(f"param layer '{name}' added with {len(norm)} key(s)")

    def add_param_text(self, name: str, raw: str):
        self.add_layer(name, parse_param_text(raw))

    def add_param_file(self, path: str | os.PathLike):
        p = Path(path)
        if not p.exists():
            return
        try:
            if p.suffix.lower() == ".json":
                data = json.loads(p.read_text(encoding="utf-8"))
            else:
                data = parse_param_text(p.read_text(encoding="utf-8"))
            self.add_layer(f"file:{p.name}", data)
            log.info(f"Loaded parameters from {p}")
        except Exception as e:
            log.warning(f"Could not load parameter file {p}: {e}")

    # ── Lookup ──────────────────────────────────────────────────────

    def has(self, key: str) -> bool:
        nk = _norm(key)
        return any(nk in layer for _, layer in self._layers)

    def get(self, key: str, default: str | None = None) -> str | None:
        nk = _norm(key)
        for _, layer in reversed(self._layers):
            if nk in layer:
                return layer[nk]
        return default

    def as_flat(self) -> dict[str, str]:
        """Flatten all layers (high priority wins) — for ${} substitution."""
        flat: dict[str, str] = {}
        for _, layer in self._layers:          # low → high so high overwrites
            flat.update(layer)
        return flat

    # ── The resolver the executor calls ────────────────────────────

    def resolve_field_value(self, field_label: str, step_value: str,
                            line_index: int | None = None) -> str:
        """Return the value to enter for a field.

        Priority:
          1. ${...} placeholders in step_value are expanded from the store.
          2. If step_value names a parameter key exactly, use that param.
          3. A structured key (field label, or "Lines.<n>.<label>") in the store.
          4. step_value as a literal.
          5. "" if nothing supplies a value.
        """
        flat = self.as_flat()

        # 1. Expand ${param} placeholders inside the step value.
        def _sub(m):
            return flat.get(_norm(m.group(1)), m.group(0))
        sv = _PLACEHOLDER_RE.sub(_sub, str(step_value or "").strip())

        # 2. step_value is itself a parameter key → substitute.
        if sv and self.has(sv):
            return self.get(sv, sv) or ""

        # If the step already carries a concrete literal, prefer it
        # (keeps existing scenarios that embed values working unchanged),
        # but still allow the structured param store to *fill in blanks*.
        if sv:
            return sv

        # 3. Structured keys: try line-scoped, then plain label.
        if line_index is not None:
            for k in (f"Lines.{line_index}.{field_label}",
                      f"Line.{line_index}.{field_label}",
                      f"Row.{line_index}.{field_label}"):
                if self.has(k):
                    return self.get(k) or ""
        if field_label and self.has(field_label):
            return self.get(field_label) or ""

        # 4/5. nothing to enter.
        return ""


def build_store(test_data: Mapping[str, str] | None = None,
                overrides: Mapping[str, str] | None = None,
                param_text: str = "",
                param_file: str | None = None) -> ParameterStore:
    """Convenience builder wiring the standard layers in priority order."""
    store = ParameterStore()
    # low → high priority
    if param_file:
        store.add_param_file(param_file)
    env_file = os.getenv("PARAMS_FILE", "").strip()
    if env_file:
        store.add_param_file(env_file)
    if param_text:
        store.add_param_text("workbook", param_text)
    if test_data:
        store.add_layer("test_data", dict(test_data))
    if overrides:
        store.add_layer("overrides", dict(overrides))
    return store
