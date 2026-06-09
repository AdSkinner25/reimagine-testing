"""Step parser — turns Excel step text into structured Step objects.

Supports TWO syntaxes (auto-detected per line). The parser tries colon-syntax
first, then falls back to bracket-tag syntax, then marks the line unparseable.

============================================================================
PREFERRED: colon-syntax (matches the Master Scenarios workbook format)
============================================================================
    click:button[Create]                → CLICK target=button[Create]
    click:grid-icon                     → CLICK target=grid-icon
    navigate:Payables                   → NAVIGATE target=Payables
    navigate:A → navigate:B → C         → chained NAVIGATE (one step per arrow)
    enter:field[Invoice Number] = X     → ENTER target=Invoice Number, value=X
    enter:field[Lines.Description] = Y  → ENTER on line table, target=Description, value=Y, line=auto
    select:dropdown[ABC Supplies Inc.]  → SELECT target=dropdown, value=ABC Supplies Inc.
    verify:text[Saved] appears          → VERIFY target=Saved
    verify:error-msg[Required] visible  → VERIFY target=Required (treated as text-present)
    verify:status = Validated           → VERIFY target=status, value=Validated
    upload:file[invoice.pdf]            → UPLOAD value=invoice.pdf
    wait:5                              → WAIT 5 seconds
    api-post:/rest/path body{...}       → API-POST
    role-switch:AP Manager              → ROLE SWITCH to AP Manager
    Log in as <Role>.                   → LOGIN (handled separately)
    📋 CAPTURE ... / 📸 SCREENSHOT ... → NOTE (bot skips, shown in UI)
    Leave X field blank                 → NOTE (manual instruction, bot skips)
    If ... → ...                        → NOTE (conditional logic, bot skips)

============================================================================
LEGACY: bracket-tag syntax (kept for backwards compatibility)
============================================================================
    [CLICK] target
    [INPUT] target — type 'value'
    [SELECT] target — pick 'value'
    [EXPAND] target
    [VERIFY] target — appears
    [WAIT] seconds
    [UPLOAD] field — file 'name.pdf'
    [SEARCH] target — text 'query'
    [API-POST] /rest/path — body {...}
    [ROLE SWITCH: RoleName]
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

# All supported tags. NAVIGATE, LOGIN, NOTE are new (colon-syntax additions).
# INPUT is kept as a legacy alias for ENTER.
SUPPORTED_TAGS = (
    "CLICK", "NAVIGATE", "ENTER", "INPUT", "SELECT", "EXPAND", "VERIFY",
    "WAIT", "UPLOAD", "SEARCH", "API-POST", "ROLE SWITCH", "LOGIN", "NOTE",
)


@dataclass
class Step:
    """One parsed step ready for the executor."""
    tag: str                   # "CLICK", "ENTER", "NAVIGATE", etc.
    target: str                # the label / element / API path
    value: str = ""            # value to type / option to pick / file to upload
    raw: str = ""              # original step text from Excel
    line_index: int | None = None  # for line-table fields ("Lines.X" or "on line N")
    arg: str = ""              # tag argument (e.g. role name for ROLE SWITCH)
    is_unparseable: bool = False
    is_note: bool = False      # NOTE rows are shown but bot doesn't execute them

    def to_dict(self) -> dict:
        return {
            "tag": self.tag, "target": self.target, "value": self.value,
            "raw": self.raw, "line_index": self.line_index, "arg": self.arg,
            "is_unparseable": self.is_unparseable, "is_note": self.is_note,
        }


# ─────────────────────────────────────────────────────────────────────────
# Common pre-processing
# ─────────────────────────────────────────────────────────────────────────

_NUMBERING_RE = re.compile(r"^\s*\d+[\.\)]\s*")  # "1. " or "2) "

def _strip_numbering(line: str) -> str:
    return _NUMBERING_RE.sub("", line).strip()


# ─────────────────────────────────────────────────────────────────────────
# Colon-syntax parser (preferred)
# ─────────────────────────────────────────────────────────────────────────

# Matches: verb : subject_kind [ target ] (optional " = value" or trailing clause)
# Captures e.g.  enter:field[Invoice Number] = INV-001
#                enter   field   Invoice Number   INV-001
_COLON_RE = re.compile(
    r"""^(?P<verb>[A-Za-z][A-Za-z\-_]*)         # verb
        \s*:\s*
        (?:(?P<kind>[A-Za-z][A-Za-z\-_]*)       # optional kind (field/button/dropdown/etc)
           \s*\[\s*(?P<target>[^\]]+?)\s*\])?   #   wrapped in [ ]
        (?P<rest>.*)$                           # remaining: " = value" or trailing words
    """,
    re.VERBOSE,
)

# Plain colon form without brackets:  navigate:Payables-Invoices  /  wait:5
_COLON_PLAIN_RE = re.compile(
    r"^(?P<verb>[A-Za-z][A-Za-z\-_]*)\s*:\s*(?P<rest>.+)$"
)

# Verb → Tag mapping
_VERB_TO_TAG = {
    "click":       "CLICK",
    "navigate":    "NAVIGATE",
    "nav":         "NAVIGATE",
    "go":          "NAVIGATE",
    "enter":       "ENTER",
    "type":        "ENTER",
    "fill":        "ENTER",
    "input":       "ENTER",
    "select":      "SELECT",
    "pick":        "SELECT",
    "choose":      "SELECT",
    "verify":      "VERIFY",
    "assert":      "VERIFY",
    "check":       "VERIFY",
    "expand":      "EXPAND",
    "collapse":    "EXPAND",
    "wait":        "WAIT",
    "sleep":       "WAIT",
    "pause":       "WAIT",
    "upload":      "UPLOAD",
    "attach":      "UPLOAD",
    "search":      "SEARCH",
    "find":        "SEARCH",
    "api-post":    "API-POST",
    "post":        "API-POST",
    "role-switch": "ROLE SWITCH",
    "switch":      "ROLE SWITCH",
}


def _parse_colon_step(raw: str) -> Step | None:
    """Try to parse `raw` as a colon-syntax step. Returns None if it doesn't match."""
    text = _strip_numbering(raw)

    # First, identify the verb. If it doesn't match a known verb, give up.
    m_verb = re.match(r"^([A-Za-z][A-Za-z\-_]*)\s*:", text)
    if not m_verb:
        return None
    verb = m_verb.group(1).lower()
    tag = _VERB_TO_TAG.get(verb)
    if not tag:
        return None

    # Everything after "verb:" is the body.
    body = text[m_verb.end():].strip()

    target = ""
    kind = ""
    value = ""
    line_index: int | None = None
    arg = ""

    # Form A: kind[target] — and maybe " = value" or trailing prose
    m_bracket = re.match(r"^([A-Za-z][A-Za-z\-_]*)\s*\[\s*([^\]]+?)\s*\](.*)$", body)
    if m_bracket:
        kind = m_bracket.group(1).strip().lower()
        target = m_bracket.group(2).strip()
        rest = m_bracket.group(3).strip()
    else:
        # Form B: plain identifier or text — body is the target directly
        rest = ""
        target = body

    # Trailing " = value" splits target from value
    eq_match = re.match(r"^\s*=\s*(.+?)\s*$", rest)
    if eq_match:
        value = eq_match.group(1).strip().strip("'\"")
    elif rest:
        # Trailing words like "appears" / "is visible" / "in Lines section" —
        # capture a quoted value if present, otherwise ignore.
        qm = re.search(r"['\"]([^'\"]+)['\"]", rest)
        if qm:
            value = qm.group(1).strip()

    # Handle "Lines.<Field>" line-scoped fields
    if "." in target:
        prefix, _, fname = target.partition(".")
        if prefix.strip().lower() in ("lines", "line", "row"):
            target = fname.strip()
            line_index = 1

    # Handle "on line N" / "in row N" suffix on the target
    line_suffix = re.search(r"\s+(?:on\s+line|in\s+row|line|row)\s+(\d+)\s*$",
                            target, re.IGNORECASE)
    if line_suffix:
        line_index = int(line_suffix.group(1))
        target = target[:line_suffix.start()].strip()

    # ROLE SWITCH: the role is the target (plain form: role-switch:AP Manager)
    if tag == "ROLE SWITCH":
        arg = target
        target = ""

    # SELECT colon-syntax: select:dropdown[X] means pick X. X is the value.
    # The target (field label) is inferred from context — usually the most
    # recent ENTER step. The executor uses the currently focused element.
    if tag == "SELECT" and target and not value:
        value = target
        target = ""

    # WAIT: numeric target/body becomes the value
    if tag == "WAIT" and not value:
        nm = re.match(r"^\s*(\d+(?:\.\d+)?)", target or body)
        if nm:
            value = nm.group(1)
            target = ""

    # If the verb matched but nothing else materialised, unparseable.
    if not target and not value and tag not in ("WAIT", "LOGIN", "NOTE"):
        return Step(tag=tag, target="", value="", raw=raw,
                    line_index=None, arg=arg, is_unparseable=True)

    return Step(
        tag=tag, target=target, value=value, raw=raw,
        line_index=line_index, arg=arg, is_unparseable=False,
    )


# ─────────────────────────────────────────────────────────────────────────
# Note / login detection (bot skips notes, executes LOGIN specially)
# ─────────────────────────────────────────────────────────────────────────

_LOGIN_RE = re.compile(r"^\s*(?:log\s*in|sign\s*in|login)\s+as\s+(.+?)\s*\.?\s*$",
                       re.IGNORECASE)

# Lines that match these patterns are documentation/instructions, not bot actions.
_NOTE_PATTERNS = (
    re.compile(r"^\s*[📋📸📷🔔⚠️🚨ℹ️]"),                       # leading emoji marker
    re.compile(r"^\s*CAPTURE\s*:", re.IGNORECASE),
    re.compile(r"^\s*SCREENSHOT\s*:", re.IGNORECASE),
    re.compile(r"^\s*record\s*:", re.IGNORECASE),
    re.compile(r"^\s*run\s*:", re.IGNORECASE),                  # run:report[X] / run:process[X] — batch jobs, not UI
    re.compile(r"^\s*leave\s+.*\s+(?:field\s+)?blank", re.IGNORECASE),
    re.compile(r"^\s*if\s+\w+", re.IGNORECASE),                 # any "If <word>..." line
    re.compile(r"^\s*(?:note|reminder|tip|reminder)\s*:", re.IGNORECASE),
    re.compile(r"^\s*locate\s+", re.IGNORECASE),                # "Locate X in the list"
    re.compile(r"^\s*observe\s+", re.IGNORECASE),
    re.compile(r"^\s*review\s+", re.IGNORECASE),                # "Review Selected Installments"
    re.compile(r"^\s*submit\s+\d", re.IGNORECASE),              # "Submit 3 PDFs"
    re.compile(r"^\s*transmit\s+", re.IGNORECASE),              # "Transmit EFT file"
    re.compile(r"^\s*release\s+", re.IGNORECASE),               # "Release COMPASS holds..."
    re.compile(r"^\s*print\s+", re.IGNORECASE),                 # "Print check..."
    re.compile(r"^\s*wait\s+for\s+", re.IGNORECASE),            # "Wait for processing spinner..."
    re.compile(r"^\s*attempt\s*:", re.IGNORECASE),              # "Attempt: click:button[X]"
    re.compile(r"^\s*create\s+\d", re.IGNORECASE),              # "Create 5 manual invoices..."
    re.compile(r"^\s*create\s+PPR-", re.IGNORECASE),            # "Create PPR-W2W-001 | Method: EFT | ..."
    re.compile(r"^\s*create\s+check\s+batch", re.IGNORECASE),   # "Create check batch..."
    re.compile(r"^\s*approve\s*:\s*all", re.IGNORECASE),        # "approve:all 10 pending invoices" — bulk
    re.compile(r"^\s*INJECTED\s+ERROR", re.IGNORECASE),         # "INJECTED ERROR 1: ..."
    re.compile(r"^\s*(?:morning|afternoon|midday|evening|night|eod|sod)\s*[:\(]", re.IGNORECASE),
    re.compile(r"^\s*[A-Z][A-Z\s]{1,}\s*:\s*$"),                # "GL:" / "AP:" / "PROCUREMENT:" headers (2+ uppercase)
    re.compile(r"^\s*confirm\s+(?!that\s+|the\s+|button|menu|page)", re.IGNORECASE),
)


def _is_note(line: str) -> bool:
    s = _strip_numbering(line).strip()
    if not s:
        return False
    for pat in _NOTE_PATTERNS:
        if pat.match(s):
            return True
    return False


def _parse_login(raw: str) -> Step | None:
    m = _LOGIN_RE.match(_strip_numbering(raw))
    if not m:
        return None
    role = m.group(1).strip().strip("'\"")
    # Clean up parenthetical asides / em-dash descriptions:
    # "AP Clerk — the user who created X"  → "AP Clerk"
    # "SI-3 (AP Clerk — invoice creator)"  → "SI-3"
    role = re.split(r"\s*[\(\u2014\u2013]\s*", role)[0].strip()
    # Trim a single trailing ' - ' description too (different from em-dash)
    role = re.split(r"\s+-\s+", role)[0].strip()
    return Step(tag="LOGIN", target=role, value="", raw=raw, arg=role, is_unparseable=False)


# ─────────────────────────────────────────────────────────────────────────
# Bracket-tag parser (legacy fallback)
# ─────────────────────────────────────────────────────────────────────────

_TAG_RE = re.compile(
    r"^\s*(?:\d+[\.\)]\s+)?"
    r"\[(?P<tag>[A-Z][A-Z\- ]*?)"
    r"(?:\s*:\s*(?P<arg>[^\]]+))?"
    r"\]\s*"
    r"(?P<rest>.*)$",
    re.DOTALL,
)
_VALUE_SEP_RE = re.compile(r"\s*[—–-]\s+")


def _split_target_value_legacy(text: str) -> tuple[str, str]:
    m = re.match(
        r"^\s*['\"]([^'\"]+)['\"]\s+(?:appears?|is\s+visible|is\s+shown|shown|exists?|present)\b",
        text, re.IGNORECASE,
    )
    if m:
        return m.group(1).strip(), m.group(1).strip()

    parts = _VALUE_SEP_RE.split(text, maxsplit=1)
    if len(parts) == 1:
        return text.strip(), ""
    target = parts[0].strip()
    rest = parts[1].strip()
    m = re.search(r"['\"]([^'\"]+)['\"]", rest)
    if m:
        return target, m.group(1).strip()
    m = re.match(r"^\s*[=:]\s*(.+)$", rest)
    if m:
        return target, m.group(1).strip()
    m = re.match(r"^\s*(?:seconds?\s+)?(\d+(?:\.\d+)?)\s*(?:seconds?|s)?\s*$",
                 rest, re.IGNORECASE)
    if m:
        return target, m.group(1)
    if re.match(r"^\s*(appears?|is\s+visible|is\s+shown|shown|exists?|present)\s*$",
                rest, re.IGNORECASE):
        return target, ""
    return target, rest


def _extract_line_index(target: str) -> tuple[str, int | None]:
    m = re.search(r"\s+(?:on\s+line|in\s+row|row|line)\s+(\d+)\s*$",
                  target, re.IGNORECASE)
    if m:
        return target[:m.start()].strip(), int(m.group(1))
    return target, None


def _parse_bracket_step(raw: str) -> Step | None:
    """Legacy bracket-tag parser. Returns None if no [TAG] at the start."""
    m = _TAG_RE.match(raw)
    if not m:
        return None

    tag_text = m.group("tag").strip().upper()
    arg = (m.group("arg") or "").strip()
    rest = m.group("rest").strip()

    tag = tag_text
    if tag == "API POST": tag = "API-POST"
    if tag.startswith("ROLE"): tag = "ROLE SWITCH"
    if tag == "INPUT": tag = "ENTER"  # normalise to canonical

    if tag not in SUPPORTED_TAGS:
        return Step(tag=tag, target=rest, raw=raw, is_unparseable=True)

    # API-POST: body is verbatim
    if tag == "API-POST":
        parts = _VALUE_SEP_RE.split(rest, maxsplit=1)
        target = parts[0].strip().strip("'\"")
        value = ""
        if len(parts) > 1:
            body = parts[1].strip()
            body = re.sub(r"^\s*(?:body|json|payload)\s*[:=]?\s*", "", body,
                          flags=re.IGNORECASE)
            value = body
        return Step(tag=tag, target=target, value=value, raw=raw, arg=arg)

    target, value = _split_target_value_legacy(rest)
    target = target.strip().strip("'\"")
    value = value.strip().strip("'\"")
    target, line_idx = _extract_line_index(target)

    return Step(tag=tag, target=target, value=value, raw=raw,
                line_index=line_idx, arg=arg)


# ─────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────

def parse_one(raw_step: str) -> Step:
    """Parse a single line of step text into a Step.

    Order: NOTE → LOGIN → bracket-tag → colon-syntax → unparseable.
    """
    if not raw_step or not str(raw_step).strip():
        return Step(tag="", target="", raw="", is_unparseable=True)
    raw = str(raw_step).strip()

    # Notes (📋 CAPTURE, 📸 SCREENSHOT, "Leave X blank", "If X → Y", etc.)
    if _is_note(raw):
        return Step(tag="NOTE", target=_strip_numbering(raw), value="",
                    raw=raw, is_note=True, is_unparseable=False)

    # Plain-English login
    login = _parse_login(raw)
    if login:
        return login

    # Bracket-tag first (more specific — starts with [)
    if re.match(r"^\s*(?:\d+[\.\)]\s+)?\[", raw):
        result = _parse_bracket_step(raw)
        if result is not None:
            return result

    # Colon-syntax (preferred for new workbooks)
    result = _parse_colon_step(raw)
    if result is not None:
        return result

    # Nothing matched — unparseable
    return Step(tag="", target=raw, raw=raw, is_unparseable=True)


def parse_steps(raw_text: str, xml_path_text: str = "") -> list[Step]:
    """Parse step text into Steps.

    Priority order:
      1. Column P  (BOT Action + XML Path)  -- if provided and non-empty, use exclusively.
      2. Column O  (Step-by-Step Execution) -- colon-syntax lines parsed directly.
      3. Natural language fallback -- plain English falls through to NL parser.
         If still unparseable, step is marked is_note=True (shown, not executed).
    """
    # Priority 1: Column P (BOT Action + XML Path)
    if xml_path_text and str(xml_path_text).strip() not in ("", "None", "nan"):
        import logging as _logging
        _logging.getLogger("e2e_bot.steps").debug(
            "parse_steps: using Column P (BOT Action + XML Path)")
        return parse_xml_path_block(xml_path_text)
    import logging as _logging
    _logging.getLogger("e2e_bot.steps").debug(
        "parse_steps: Column P empty, falling back to Column O / NL parser")

    # Priority 2 + 3: Column O with NL fallback
    if not raw_text:
        return []
    text = str(raw_text)
    raw_lines = text.split("\n") if "\n" in text else [text]
    out: list[Step] = []
    _CHAIN_SPLIT_RE = re.compile(r"\s*(?:\u2192|->|\u00bb)\s*(?=(?:[A-Za-z][A-Za-z\-_]*\s*:))")

    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        pieces = _CHAIN_SPLIT_RE.split(line)
        for piece in pieces:
            step = _parse_piece(piece)
            if step.is_unparseable or step.tag == "":
                nl_step = _parse_natural_language(piece)
                if nl_step:
                    out.append(nl_step)
                else:
                    out.append(Step(tag="NOTE", target=piece, raw=piece, is_note=True))
            else:
                out.append(step)
    return out


# Prose "In <Label> field type 'X'" / "In <Label> field enter 'X'"
_PROSE_FILL_RE = re.compile(
    r"""^\s*(?:\d+[\.\)]\s+)?              # optional step numbering
        In\s+(?:the\s+)?(.+?)\s+field      # "In <Label> field"
        \s+(?:type|enter|input|fill)\s+    # the action verb
        ['"]([^'"]+)['"]                   # the quoted value
        \s*$                               # nothing more (chains are pre-split)
    """,
    re.VERBOSE | re.IGNORECASE,
)


def _parse_piece(piece: str) -> Step:
    """Parse one piece of a (possibly-chained) step line."""
    piece = piece.strip()
    if not piece:
        return Step(tag="", target="", raw="", is_unparseable=True)

    # Handle "Log out X. Log in as Y." patterns — treat as a ROLE SWITCH to Y.
    # The "Log out" half is implicit in the switch.
    m_logout = re.match(
        r"^\s*(?:\d+[\.\)]\s+)?Log\s*out\s+.+?\.\s*Log\s*in\s+as\s+(.+?)\s*\.?\s*$",
        piece, re.IGNORECASE,
    )
    if m_logout:
        role = m_logout.group(1).strip()
        role = re.split(r"\s*[\(\u2014\u2013]\s*", role)[0].strip()
        return Step(tag="ROLE SWITCH", target="", value="", raw=piece,
                    arg=role, is_unparseable=False)

    # Legacy prose fill: "In <Label> field type 'X'"
    m = _PROSE_FILL_RE.match(piece)
    if m:
        label = m.group(1).strip()
        value = m.group(2).strip()
        return Step(tag="ENTER", target=label, value=value, raw=piece,
                    is_unparseable=False)

    # "navigate back to X" — treat as NAVIGATE target=X
    m_back = re.match(r"^\s*(?:\d+[\.\)]\s+)?navigate\s+back\s+to\s+(.+?)\s*$",
                      piece, re.IGNORECASE)
    if m_back:
        return Step(tag="NAVIGATE", target=m_back.group(1).strip(),
                    raw=piece, is_unparseable=False)

    return parse_one(piece)


# =============================================================================
# NEW: Column P  "BOT Action + XML Path" parser
# =============================================================================
#
# Format:  verb <xml.path.notation[target]> = value
#
# Examples from the workbook:
#   login <session.user> = YOUR_USERNAME
#   click <header.nav.grid-icon>
#   click <nav.menu.item[Payables]> > click <nav.menu.item[Invoices]>
#   click <tasks-panel.link[Create Invoice]>
#   select <form.field[Business Unit]> = RS_Business_Unit
#   type <form.field[Supplier]> = Mango Stationary → select <dropdown.item[Mango Stationary]>
#   enter <form.field[Invoice Number]> = INV-SIT-001
#   enter <lines.row[1].field[Description]> = Office Supplies Q2
#   verify <form.field[Invoice Status]> = Needs Revalidation
#   wait <form.field[Invoice Status]> != Needs Revalidation
#   leave <form.field[Supplier]> = BLANK
#   capture <form.field[Invoice Number]> → evidence[UNIT-001.InvoiceNumber]
#   screenshot <screen.full> → file=UNIT-001_Step14_PASS.png
#   if-visible: click <worklist.task.button[Approve]>
#   locate <worklist.task[Subject contains INV-SIT-001]>
#   check <po-search.results.checkbox[row=1]>

_XML_PATH_RE = re.compile(
    r"""^(?P<verb>[A-Za-z][A-Za-z\-_]*)   # verb: click/enter/verify/etc
        \s*
        <(?P<path>[^>]+)>                  # <xml.path.notation[target]>
        (?P<rest>.*)$                      # = value  or  → ...  etc
    """,
    re.VERBOSE,
)

# verb → tag  (extended for new verbs)
_XML_VERB_TO_TAG = {
    **_VERB_TO_TAG,
    "login":      "LOGIN",
    "leave":      "ENTER",   # leave field BLANK → ENTER value=""
    "locate":     "SEARCH",
    "capture":    "NOTE",
    "screenshot": "NOTE",
    "if-visible": "CLICK",
    "check":      "CLICK",
    "note":       "NOTE",
    "raise":      "NOTE",
}


def _extract_xml_bracket_target(path: str) -> tuple[str, int | None]:
    """
    From 'nav.menu.item[Payables]'  → target='Payables', line=None
    From 'lines.row[1].field[Description]' → target='Description', line=1
    From 'form.toolbar.button[Save]'  → target='Save', line=None
    From 'header.nav.grid-icon'       → target='grid-icon', line=None

    Inline id/HTML-tag selectors are passed through verbatim so execution can
    bind to a stable element instead of visible text:
        'button#SaveAndClose'        → target='button#SaveAndClose'
        'input[name=InvoiceNumber]'  → target='input[name=InvoiceNumber]'
        'css=button.x2h'             → target='css=button.x2h'
        'xpath=//a[@id="foo"]'       → target='xpath=//a[@id="foo"]'
        'id=pt1:..:save'             → target='id=pt1:..:save'
    These are detected by element_registry.parse_inline_locator and resolved
    by id/tag rather than label.
    """
    line_index: int | None = None

    # Pass-through for explicit selectors (prefixed or tag#id / tag[attr=v]).
    _stripped = path.strip()
    if (re.match(r"^(css|xpath|id|name)\s*=", _stripped, re.IGNORECASE)
            or re.match(r"^[a-zA-Z][\w-]*?#[\w:\-]+$", _stripped)
            or re.match(r"^[a-zA-Z][\w-]*?\[[\w-]+\s*=", _stripped)
            or _stripped.startswith("#")):
        # A row index may still prefix a pinned line selector, but keep it simple:
        row_m = re.search(r"row\[(\d+)\]", _stripped)
        if row_m:
            line_index = int(row_m.group(1))
        return _stripped, line_index

    # Check for lines.row[N].field[X] pattern
    row_m = re.search(r"row\[(\d+)\]", path)
    if row_m:
        line_index = int(row_m.group(1))

    # Extract the last [bracketed] content as the target
    bracket_m = re.findall(r"\[([^\]]+)\]", path)
    if bracket_m:
        # If row-indexed and there's a field bracket after, use the last bracket
        target = bracket_m[-1].strip()
        # If the only bracket was row[N], use the path suffix
        if re.fullmatch(r"\d+", target):
            # e.g. lines.row[1] with no .field — use the path leaf
            target = path.rsplit(".", 1)[-1].split("[")[0].strip()
            line_index = int(bracket_m[-1])
    else:
        # No brackets — use last segment after last dot
        target = path.rsplit(".", 1)[-1].strip()
        # Map known aliases
        aliases = {
            "grid-icon": "grid-icon",
            "grid_icon": "grid-icon",
        }
        target = aliases.get(target, target)

    return target, line_index


def _xml_path_to_tag_and_target(verb: str, path: str) -> tuple[str, str, int | None]:
    """Map verb + xml path → (tag, target, line_index)."""
    tag = _XML_VERB_TO_TAG.get(verb.lower().replace(" ", "-"), "NOTE")
    target, line_index = _extract_xml_bracket_target(path.strip())

    # Special mappings based on path patterns
    path_l = path.lower()

    # Navigation chains: nav.menu.item[X] → NAVIGATE with target=X
    if any(p in path_l for p in ("nav.menu", "menu.item", "navigator")):
        tag = "NAVIGATE"

    # Task panel links: tasks-panel.link[X] → CLICK on tasks-panel
    if "tasks-panel" in path_l:
        tag = "CLICK"
        target = f"tasks-panel:{target}"  # executor will recognise this pattern

    # Login: session.user / session.role → LOGIN
    # target should be the user/role NAME (comes from = value), not 'user'
    if "session.user" in path_l or "session.role" in path_l:
        tag = "LOGIN"
        target = "LOGIN"  # executor uses value as the username/role name

    # Form fields: form.field[X] → keep tag from verb
    # Lines fields: lines.row[N].field[X] → ENTER with line_index

    # Toolbar buttons: form.toolbar.button[X] → CLICK
    if "toolbar.button" in path_l or "toolbar.link" in path_l:
        if verb.lower() in ("click", "submit"):
            tag = "CLICK"

    # Actions menu items: actions.menu.item[X] → CLICK
    if "actions.menu" in path_l or "menu.item" in path_l and "nav" not in path_l:
        if "nav" not in path_l:
            tag = "CLICK"

    # List row lookup: manage-invoices.list.row[...] or worklist.task[...] → SEARCH
    if any(p in path_l for p in ("list.row", "worklist.task", "list.record", "grid.row")):
        tag = "SEARCH"
        # Extract search criteria from bracket: "Invoice Number=INV-SIT-001"
        # target becomes the search term

    # Dropdown: dropdown.item[X] → SELECT value=X
    if "dropdown.item" in path_l or "dropdown.option" in path_l:
        tag = "SELECT"

    # Verify / wait patterns
    if verb.lower() in ("verify", "assert", "check", "wait"):
        tag = "VERIFY"

    # Capture / screenshot / note → NOTE
    if verb.lower() in ("capture", "screenshot", "note", "raise", "if-visible"):
        tag = "NOTE"

    # Locate → SEARCH
    if verb.lower() == "locate":
        tag = "SEARCH"

    return tag, target, line_index


def parse_xml_path_step(raw: str) -> list[Step]:
    """
    Parse one line from Column P  (BOT Action + XML Path format).

    A single line may contain a chain separated by  '>'  or  '→':
      click <nav.menu.item[Payables]> > click <nav.menu.item[Invoices]>
    This emits TWO Steps with tag NAVIGATE (chained navigator drill-down),
    which the executor handles via navigate_to(module, item).

    Returns a list of Steps (usually 1, but may be 2 for chains).
    """
    text = _strip_numbering(raw).strip()
    if not text:
        return []

    # Natural language / note lines → NOTE
    note_prefixes = ("log ", "log in", "navigate to ", "ensure ", "confirm ",
                     "open ", "wait for ", "leave the", "if ", "note:", "📋", "📸")
    if any(text.lower().startswith(p) for p in note_prefixes) and "<" not in text:
        return [Step(tag="NOTE", target="", raw=raw, is_note=True)]

    # Split on chain separators ' > ' or ' → ' but NOT inside < >
    # Simple approach: split on ' > ' when not preceded by '<' content
    def _split_chain(s: str) -> list[str]:
        parts = []
        depth = 0
        current = []
        i = 0
        while i < len(s):
            c = s[i]
            if c == "<":
                depth += 1
                current.append(c)
            elif c == ">":
                if depth > 0:
                    depth -= 1
                    current.append(c)
                else:
                    # This is a chain separator
                    parts.append("".join(current).strip())
                    current = []
            elif c == "\u2192":  # →
                parts.append("".join(current).strip())
                current = []
            else:
                current.append(c)
            i += 1
        if current:
            parts.append("".join(current).strip())
        return [p for p in parts if p]

    parts = _split_chain(text)

    # If we have 2+ nav.menu parts, combine as a NAVIGATE chain
    nav_parts = [p for p in parts if re.search(r"nav\.menu|menu\.item", p, re.I)]
    if len(nav_parts) >= 2:
        # Extract targets from each nav part
        targets = []
        for part in nav_parts:
            m = re.search(r"\[([^\]]+)\]", part)
            if m:
                targets.append(m.group(1).strip())
        if len(targets) >= 2:
            module, item = targets[0], targets[1]
            return [Step(
                tag="NAVIGATE",
                target=f"{module}>{item}",
                raw=raw,
            )]

    steps = []
    for part in parts:
        part = part.strip()
        if not part:
            continue

        # Handle "if-visible: verb <path>" prefix
        part = re.sub(r"^if-visible\s*:\s*", "", part, flags=re.I)

        m = _XML_PATH_RE.match(part)
        if not m:
            # Try as natural language / fallback to NOTE
            steps.append(Step(tag="NOTE", target=part, raw=raw, is_note=True))
            continue

        verb = m.group("verb").lower()
        path = m.group("path").strip()
        rest = m.group("rest").strip()

        tag, target, line_index = _xml_path_to_tag_and_target(verb, path)

        # Extract value from rest:  = value  or  → note text
        value = ""
        if rest:
            # "= value" pattern
            eq_m = re.match(r"^=\s*(.+?)(?:\s*→.*)?$", rest)
            if eq_m:
                value = eq_m.group(1).strip().strip("'\"")
                # BLANK → empty string
                if value.upper() == "BLANK":
                    value = ""
                    tag = "NOTE"  # "leave blank" is not actionable — skip

            # "→ select <dropdown.item[X]>" trailing select after type
            dropdown_m = re.search(r"→\s*select\s*<dropdown\.(?:item|option)\[([^\]]+)\]>",
                                   rest, re.I)
            if dropdown_m and tag == "ENTER":
                # We'll emit an ENTER then a SELECT
                steps.append(Step(
                    tag=tag, target=target, value=value or dropdown_m.group(1),
                    raw=raw, line_index=line_index,
                ))
                steps.append(Step(
                    tag="SELECT", target=target,
                    value=dropdown_m.group(1).strip(),
                    raw=raw,
                ))
                continue

            # "!= X" for wait-until-not patterns
            ne_m = re.match(r"^!=\s*(.+)$", rest)
            if ne_m and tag == "VERIFY":
                tag = "WAIT"
                value = f"!= {ne_m.group(1).strip()}"

        # tasks-panel:link target → CLICK tasks-panel, then the link text is the action
        if target.startswith("tasks-panel:"):
            link_text = target[len("tasks-panel:"):]
            steps.append(Step(tag="CLICK", target="tasks-panel", raw=raw))
            if link_text:
                steps.append(Step(tag="CLICK", target=link_text, raw=raw))
            continue

        # For LOGIN steps, make target = the username/role (from value)
        if tag == "LOGIN" and value:
            target = value

        steps.append(Step(
            tag=tag,
            target=target,
            value=value,
            raw=raw,
            line_index=line_index,
            arg=value if tag == "LOGIN" else "",
            is_note=(tag == "NOTE"),
        ))

    # Post-process within this line's steps (handles the inline
    # `enter ... → select` and any same-line standalone select).
    return _clean_lov_selects(steps)


def _clean_lov_selects(steps: list[Step]) -> list[Step]:
    """Normalise / de-duplicate LOV SELECT steps.

    A standalone ``select <dropdown.item[X]>`` parses with the picked value in
    the *target* and an empty value (e.g. target='A US Supplier', value=''),
    which makes the executor report "no value provided".

    This fixes two situations:
      1. A redundant confirmation SELECT immediately after an ENTER/INPUT that
         already typed-and-picked the same value into the same field — dropped,
         since the ENTER already performed the LOV pick.
      2. A genuine standalone SELECT — the picked text is moved into ``value``
         and the field label is inherited from the preceding ENTER/INPUT so the
         executor knows which field to act on.
    """
    cleaned: list[Step] = []
    for s in steps:
        if s.tag == "SELECT" and s.target and not s.value:
            prev = cleaned[-1] if cleaned else None
            prev_is_entry = prev is not None and prev.tag in ("ENTER", "INPUT")
            if (prev_is_entry
                    and (prev.value or "").strip().lower() == s.target.strip().lower()):
                # Redundant — the ENTER already picked this value from the LOV.
                continue
            picked = s.target
            s.target = prev.target if prev_is_entry else ""
            s.value = picked
            cleaned.append(s)
            continue

        # Already-normalised standalone select (target empty, value set): if it
        # merely repeats the value just typed into the same LOV field, it's the
        # same redundant confirmation step and should be dropped.
        if s.tag == "SELECT" and not s.target and s.value:
            prev = cleaned[-1] if cleaned else None
            prev_is_entry = prev is not None and prev.tag in ("ENTER", "INPUT")
            if (prev_is_entry
                    and (prev.value or "").strip().lower() == s.value.strip().lower()):
                continue

        cleaned.append(s)
    return cleaned


def parse_xml_path_block(text: str) -> list[Step]:
    """Parse a full Column P cell (multi-line) into Steps."""
    if not text or str(text).strip() in ("None", "nan", ""):
        return []
    steps = []
    for line in str(text).splitlines():
        line = line.strip()
        if line:
            steps.extend(parse_xml_path_step(line))
    # Re-run the LOV cleanup across line boundaries — a standalone select on
    # its own line should still be merged with the ENTER on the line above.
    return _clean_lov_selects(steps)


# =============================================================================
# NEW: Natural language fallback parser
# Handles Column O plain English lines that don't match colon-syntax.
# =============================================================================

_NL_PATTERNS = [
    # "Log in as AP Clerk" / "Login as FIN_BOOTCAMP"
    (re.compile(r"(?:log(?:\s+in)?|login)\s+as\s+(.+)", re.I),
     lambda m: Step(tag="LOGIN", target=m.group(1).strip(), raw="")),

    # "Click the Save button" / "Click Save"
    (re.compile(r"click(?:\s+the)?\s+['\"]?([A-Za-z0-9 _\-]+?)['\"]?\s*(?:button|link|icon|tab)?$", re.I),
     lambda m: Step(tag="CLICK", target=m.group(1).strip(), raw="")),

    # "Navigate to Payables" / "Go to Invoices"
    (re.compile(r"(?:navigate|go)\s+to\s+(.+)", re.I),
     lambda m: Step(tag="NAVIGATE", target=m.group(1).strip(), raw="")),

    # "Enter/Type/Fill X = Y" / "Enter X as Y"
    (re.compile(r"(?:enter|type|fill|input)\s+['\"]?([^=]+?)['\"]?\s*(?:=|as|:)\s*['\"]?(.+?)['\"]?$", re.I),
     lambda m: Step(tag="ENTER", target=m.group(1).strip(), value=m.group(2).strip(), raw="")),

    # "Select X" / "Choose X from dropdown"
    (re.compile(r"(?:select|choose|pick)\s+['\"]?(.+?)['\"]?\s*(?:from\s+(?:the\s+)?(?:dropdown|list))?$", re.I),
     lambda m: Step(tag="SELECT", target=m.group(1).strip(), raw="")),

    # "Verify/Check that X = Y" / "Verify X appears"
    (re.compile(r"(?:verify|check|assert|confirm)\s+(?:that\s+)?(.+?)(?:\s*=\s*(.+))?$", re.I),
     lambda m: Step(tag="VERIFY", target=m.group(1).strip(),
                    value=(m.group(2) or "").strip(), raw="")),

    # "Wait N seconds" / "Wait for X"
    (re.compile(r"wait(?:\s+for)?\s+(.+)", re.I),
     lambda m: Step(tag="WAIT", target=m.group(1).strip(), raw="")),
]


def _parse_natural_language(raw: str) -> Step | None:
    """Try to match a plain English instruction to a Step. Returns None if no match."""
    text = _strip_numbering(raw).strip()
    for pattern, builder in _NL_PATTERNS:
        m = pattern.match(text)
        if m:
            step = builder(m)
            step.raw = raw
            return step
    return None


