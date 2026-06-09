"""Excel workbook reader.

Reads scenarios from an .xlsx file using `openpyxl`. The bot adapts to the
workbook, not the other way around — columns are matched by a forgiving
alias dictionary (case-insensitive, whitespace-tolerant, em-dash/hyphen-tolerant).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from openpyxl import load_workbook
except ImportError as e:
    raise ImportError(
        "openpyxl is required. Install with:  pip install openpyxl==3.1.5"
    ) from e

from e2e_bot.steps import Step, parse_steps
from e2e_bot.step_rewriter import rewrite_unparseable as _rewrite_steps

log = logging.getLogger("e2e_bot.workbook")


class WorkbookError(Exception):
    """Workbook is malformed, missing required columns, or unreadable."""


# Column aliases — first match wins. Comparison is case-insensitive after
# normalisation (lower, strip, collapse whitespace, replace em-dash with hyphen).
COLUMN_ALIASES: dict[str, list[str]] = {
    "id": [
        "scenario id", "test id", "id", "test case id", "scenario#",
        "scenario number", "case id",
    ],
    "title": [
        "scenario title", "title", "scenario name", "test case",
        "test case title", "test name",
    ],
    "module": [
        "process area", "module", "workstream", "functional area",
        "business process", "process",
    ],
    "objective": [
        "objective", "purpose", "test objective", "goal", "description",
    ],
    "preconditions": [
        "preconditions", "prerequisites", "pre-requisites", "pre requisites",
        "setup", "given",
    ],
    "dependency": [
        "dependency - must execute after", "dependency must execute after",
        "depends on", "dependency", "must execute after", "prerequisite test",
    ],
    "test_data_raw": [
        "test data required", "test data", "data", "inputs",
        "test data values", "data required",
    ],
    "xml_path": [
        "BOT Action + XML Path", "bot action", "xml path", "bot_action_xml",
        "bot action xml path", "col p", "xml_path",
    ],
    "steps_raw": [
        "step-by-step navigation", "step by step navigation",
        "step-by-step execution", "step by step execution",
        "steps", "execution steps", "test steps", "navigation",
    ],
    "expected_result": [
        "expected result", "expected outcome", "expected", "then",
    ],
    "negative_validation": [
        "negative / exception validation", "negative validation",
        "exception validation", "negative", "exception",
    ],
    "pass_fail_criteria": [
        "pass / fail criteria", "pass fail criteria", "acceptance criteria",
        "pass criteria", "fail criteria",
    ],
    "test_type": [
        "test type", "type", "category",
    ],
    "priority": [
        "priority", "severity", "rank",
    ],
    "user_story": [
        "user story id", "user story ids", "user story", "story id",
        "us id", "story",
    ],
    "scenario_type": [
        "scenario type", "case type",
    ],
}


@dataclass
class Scenario:
    """A test scenario parsed from a workbook row."""
    id: str
    title: str
    module: str = ""
    objective: str = ""
    preconditions: str = ""
    dependency: str = ""
    test_data_raw: str = ""
    test_data: dict[str, str] = field(default_factory=dict)
    steps_raw: str = ""
    xml_path: str = ""          # Column P: BOT Action + XML Path
    steps: list[Step] = field(default_factory=list)
    expected_result: str = ""
    negative_validation: str = ""
    pass_fail_criteria: str = ""
    test_type: str = "Functional"
    priority: str = "P2"
    user_story: str = ""
    scenario_type: str = "Standard"
    # Reference back to the source row (for error messages)
    row_number: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "module": self.module,
            "objective": self.objective,
            "preconditions": self.preconditions,
            "dependency": self.dependency,
            "test_data_raw": self.test_data_raw,
            "test_data": self.test_data,
            "steps_raw": self.steps_raw,
            "steps": [s.to_dict() for s in self.steps],
            "expected_result": self.expected_result,
            "negative_validation": self.negative_validation,
            "pass_fail_criteria": self.pass_fail_criteria,
            "test_type": self.test_type,
            "priority": self.priority,
            "user_story": self.user_story,
            "scenario_type": self.scenario_type,
            "row_number": self.row_number,
        }


def _norm(text: Any) -> str:
    """Normalise a header cell for matching."""
    if text is None:
        return ""
    s = str(text).strip().lower()
    s = s.replace("—", "-").replace("–", "-")
    s = re.sub(r"\s+", " ", s)
    return s


def _parse_test_data(raw: str) -> dict[str, str]:
    """Parse 'key: value' pairs from the Test Data column.

    Tolerates separators \\n, ;, and | between pairs.
    Lines without ':' are silently ignored (they're notes, not data).
    """
    if not raw:
        return {}
    pairs: dict[str, str] = {}
    for line in re.split(r"[\n;|]+", str(raw)):
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if key:
            pairs[key] = value
    return pairs


class WorkbookReader:
    """Read scenarios from an Excel file with alias-tolerant column mapping."""

    def __init__(self, path: Path | str, sheet_name: str = "Unit Tests"):
        self.path = Path(path)
        self.sheet_name = sheet_name

    def load(self) -> list[Scenario]:
        if not self.path.exists():
            raise WorkbookError(f"Workbook not found: {self.path}")
        # Read all bytes up-front so the OS file handle is released immediately.
        # This is the ONLY reason the Excel file gets locked on Windows: openpyxl
        # keeps a zipfile handle open until the workbook is closed. By loading
        # into BytesIO first we close the OS handle before any parsing starts,
        # so the user can open/edit/save the file in Excel at any time.
        import io
        try:
            raw_bytes = self.path.read_bytes()
        except Exception as e:
            raise WorkbookError(f"Cannot read workbook file: {e}") from e
        try:
            wb = load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
        except Exception as e:
            raise WorkbookError(f"Cannot open workbook: {e}") from e
        # wb.close() is called in the finally block below to free the in-memory
        # zip handles, even though the OS file is already released.

        # Sheet selection — try several strategies before giving up.
        # Real workbooks often use emoji-prefixed names ("📋 Master Scenarios"),
        # so case-insensitive substring matching wins where exact match fails.
        sheet_name = self.sheet_name
        if sheet_name not in wb.sheetnames:
            # 1. Case-insensitive exact
            lc = {n.lower(): n for n in wb.sheetnames}
            if sheet_name.lower() in lc:
                sheet_name = lc[sheet_name.lower()]
            else:
                # 2. Strip leading emoji/symbols from candidates and try again
                import unicodedata
                def _strip_lead(s: str) -> str:
                    # Remove leading non-letter chars (emojis, spaces)
                    for i, ch in enumerate(s):
                        if ch.isalnum():
                            return s[i:].strip().lower()
                    return s.strip().lower()
                stripped = {_strip_lead(n): n for n in wb.sheetnames}
                key = _strip_lead(sheet_name)
                if key in stripped:
                    sheet_name = stripped[key]
                else:
                    # 3. Substring match — "Master Scenarios" finds "📋 Master Scenarios"
                    matches = [n for n in wb.sheetnames
                               if self.sheet_name.lower() in n.lower()]
                    if matches:
                        sheet_name = matches[0]
                        log.info(f"Sheet '{self.sheet_name}' matched via substring → '{sheet_name}'")
                    else:
                        log.warning(
                            f"Sheet '{self.sheet_name}' not found. "
                            f"Available: {wb.sheetnames}. Using first sheet."
                        )
                        sheet_name = wb.sheetnames[0]

        try:
            ws = wb[sheet_name]
            log.info(f"Reading sheet '{sheet_name}' from {self.path.name}")

            rows_iter = ws.iter_rows(values_only=True)
            try:
                headers = next(rows_iter)
            except StopIteration:
                raise WorkbookError("Sheet is empty.")

            # Build header → column-index map
            header_map = self._map_headers(headers)
            if "id" not in header_map:
                raise WorkbookError(
                    f"Cannot find a Scenario ID column. Header row: {list(headers)}. "
                    f"Recognised aliases: {COLUMN_ALIASES['id']}"
                )
            if "steps_raw" not in header_map:
                raise WorkbookError(
                    f"Cannot find a Step-by-Step column. Header row: {list(headers)}. "
                    f"Recognised aliases: {COLUMN_ALIASES['steps_raw']}"
                )

            scenarios: list[Scenario] = []
            for row_idx, row in enumerate(rows_iter, start=2):
                sid_raw = self._cell(row, header_map, "id")
                if not sid_raw:
                    continue  # blank rows OK
                sid = str(sid_raw).strip()
                if not sid:
                    continue

                steps_raw = self._cell(row, header_map, "steps_raw") or ""
                steps_raw_str = str(steps_raw)
                xml_path_raw = self._cell(row, header_map, "xml_path") or ""
                xml_path_str = str(xml_path_raw) if xml_path_raw else ""
                # Log which column drives the steps for the first scenario
                if row_idx == 2:
                    if xml_path_str.strip():
                        log.info("Step source: Column P (BOT Action + XML Path) — "
                                 "colon-syntax and natural language in Column O are ignored")
                    else:
                        log.info("Step source: Column O (Step-by-Step Execution) — "
                                 "Column P (BOT Action + XML Path) is empty")
                test_data_raw = self._cell(row, header_map, "test_data_raw") or ""
                test_data_str = str(test_data_raw)

                scn = Scenario(
                    id=sid,
                    title=str(self._cell(row, header_map, "title") or sid),
                    module=str(self._cell(row, header_map, "module") or ""),
                    objective=str(self._cell(row, header_map, "objective") or ""),
                    preconditions=str(self._cell(row, header_map, "preconditions") or ""),
                    dependency=str(self._cell(row, header_map, "dependency") or ""),
                    test_data_raw=test_data_str,
                    test_data=_parse_test_data(test_data_str),
                    steps_raw=steps_raw_str,
                    xml_path=xml_path_str,
                    steps=_rewrite_steps(
                        parse_steps(steps_raw_str, xml_path_str),
                        module=str(self._cell(row, header_map, "module") or ""),
                    ),
                    expected_result=str(self._cell(row, header_map, "expected_result") or ""),
                    negative_validation=str(self._cell(row, header_map, "negative_validation") or ""),
                    pass_fail_criteria=str(self._cell(row, header_map, "pass_fail_criteria") or ""),
                    test_type=str(self._cell(row, header_map, "test_type") or "Functional"),
                    priority=str(self._cell(row, header_map, "priority") or "P2"),
                    user_story=str(self._cell(row, header_map, "user_story") or ""),
                    scenario_type=str(self._cell(row, header_map, "scenario_type") or "Standard"),
                    row_number=row_idx,
                )
                scenarios.append(scn)

        finally:
            # Always close — releases in-memory zip handles (OS handle already
            # freed because we loaded via BytesIO above).
            try:
                wb.close()
            except Exception:
                pass

        log.info(f"Parsed {len(scenarios)} scenario(s) from sheet '{sheet_name}'")
        return scenarios

    def _map_headers(self, headers: tuple) -> dict[str, int]:
        """Match each header cell against COLUMN_ALIASES, return field→col-idx."""
        result: dict[str, int] = {}
        norm_headers = [_norm(h) for h in headers]
        for field_name, aliases in COLUMN_ALIASES.items():
            for alias in aliases:
                alias_n = _norm(alias)
                if alias_n in norm_headers:
                    result[field_name] = norm_headers.index(alias_n)
                    break
        # Log what we matched/missed
        matched = sorted(result.keys())
        missing = sorted(set(COLUMN_ALIASES.keys()) - set(matched))
        log.debug(f"Matched columns: {matched}")
        if missing:
            log.debug(f"Unmatched (optional) columns: {missing}")
        return result

    def _cell(self, row: tuple, header_map: dict[str, int], field_name: str):
        idx = header_map.get(field_name)
        if idx is None or idx >= len(row):
            return None
        v = row[idx]
        if v is None:
            return None
        if isinstance(v, str):
            return v.strip()
        return v
