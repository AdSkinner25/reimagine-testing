"""step_rewriter.py — Claude-powered rewriter for unparseable steps.

When the bot encounters steps in Column O (plain English) that it cannot
parse into colon-syntax, this module sends them to Claude and gets back
proper colon-syntax or XML-path-syntax steps that the executor can run.

Usage (called automatically from workbook.py):
    from e2e_bot.step_rewriter import rewrite_unparseable
    steps = rewrite_unparseable(steps, module="Payables")
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from e2e_bot.steps import Step

log = logging.getLogger("e2e_bot.step_rewriter")

SYSTEM_PROMPT = """You convert plain-English Oracle Fusion UI test steps into bot-executable colon-syntax.

## Stable id / HTML-element selectors (PREFER when a stable id is known)
When you know an element's stable DOM id, name, or a robust CSS/XPath, pin it
instead of relying on visible text — this makes execution far more reliable:
    click <button#SaveAndClose>            (id)
    click <#pt1:save>                       (id)
    enter <input[name=InvoiceNumber]> = X   (name attribute)
    click <css=button.AFButton>             (CSS selector)
    click <xpath=//a[@id='create']>         (XPath)
If you do NOT know a stable id, fall back to the label form
`<form.field[Field Name]>` — the bot resolves that by registry/label.

## Parameterising values
Values may reference a named parameter instead of a literal, using `${...}`:
    enter <form.field[Invoice Number]> = ${Invoice Number}
or simply leave the value out entirely and let the parameter store fill it
when the field name matches a parameter key. Prefer `${Param}` references for
data that comes from the Test Data column so the same script re-runs with
different data.

## Output format
Return ONLY a JSON array — no markdown, no explanation, no backticks.
Each element is a string containing one colon-syntax step.

## Colon-syntax rules

| Action | Syntax |
|--------|--------|
| Login | `login <session.user> = ROLE_NAME` |
| Click hamburger/navigator | `click <header.nav.grid-icon>` |
| Navigate menu | `click <nav.menu.item[Module]> > click <nav.menu.item[SubItem]>` |
| Navigate to module sub-item | `navigate:Module>SubItem` — ALWAYS combine module and sub-item with > in ONE step |
| Open Tasks panel | `click <tasks-panel>` |
| Click any button/link | `click <form.toolbar.button[Label]>` or `click <tasks-panel.link[Label]>` |
| Select from LOV dropdown | `enter <form.field[Field Name]> = Value → select <dropdown.item[Value]>` |
| Type in plain field | `enter <form.field[Field Name]> = Value` |
| Select from simple dropdown | `select <form.field[Field Name]> = Value` |
| Enter line table field | `enter <lines.row[1].field[Field Name]> = Value` |
| Click Save | `click <form.toolbar.button[Save]>` |
| Verify field value | `verify <form.field[Field Name]> = Expected Value` |
| Verify text on page | `verify <screen.text[Text to find]>` |
| Verify error message | `verify <screen.error[Error text]>` |
| Take screenshot | `screenshot <screen.full> → file=filename.png` |
| Capture value | `capture <form.field[Field Name]> → evidence[KEY]` |
| Leave field blank | `leave <form.field[Field Name]> = BLANK` |

## Key rules
- CRITICAL: NEVER split navigation into two steps. "Go to Payables > Invoices" or "Navigate to Payables, then Invoices" = ONE step only: `navigate:Payables>Invoices`
- Oracle LOV fields (Supplier, Business Unit, Customer, etc.) always need the `enter ... → select` pattern
- CRITICAL: The LOV selection MUST be a trailing `→ select <dropdown.item[Value]>` on the SAME `enter` line. NEVER emit a standalone `select <dropdown.item[...]>` as its own step or its own array element — the enter+select for one field is always ONE string. A bare `select <dropdown.item[X]>` with no preceding `enter` on the same line is invalid and must never be produced.
- Do NOT emit a separate confirmation/selection step after entering an LOV value. Typing the value and picking it from the dropdown is a single `enter ... → select` action, not two steps.
- Plain text fields (Invoice Number, Amount, Date) use `enter` only
- "Tasks panel" or "right side panel" = `click <tasks-panel>`
- Navigator hamburger = `click <header.nav.grid-icon>`
- When a step says "leave X blank" or "do not fill X", use `leave <form.field[X]> = BLANK`
- Preserve exact field names and values from the original step
- If a step is documentation/observation only (not a UI action), output `note: <original text>`
- Output one array element per executable action — split compound steps if needed

## Example
Input: "Click on the hamburger icon to open the Navigator, then go to Payables > Invoices"
Output: ["click <header.nav.grid-icon>", "navigate:Payables>Invoices"]

Input: "In the Navigator, click on Payables"
Output: []

Input: "Under Payables, click on Invoices"  
Output: []

Input: "In the Navigator, click on Payables" followed by "Under Payables, click on Invoices"
Output: ["navigate:Payables>Invoices"]

Input: "In the Supplier field, type 'ABC Corp' and select it from the dropdown"
Output: ["enter <form.field[Supplier]> = ABC Corp → select <dropdown.item[ABC Corp]>"]

Input: "Note the Invoice Number for later reference"
Output: ["note: Note the Invoice Number for later reference"]
"""


def rewrite_unparseable(steps: list["Step"], module: str = "") -> list["Step"]:
    """Find unparseable steps, send them to Claude, splice in the fixed versions.

    If ANTHROPIC_API_KEY is not set, or the API call fails, returns steps unchanged.
    """
    from e2e_bot.steps import Step, parse_xml_path_step

    unparseable_indices = [
        i for i, s in enumerate(steps)
        if s.is_unparseable or (s.tag == "NOTE" and s.is_note and _looks_actionable(s.raw))
    ]

    if not unparseable_indices:
        return steps

    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        log.warning("ANTHROPIC_API_KEY not set — skipping step rewriter.")
        return steps

    log.info(f"Found {len(unparseable_indices)} unparseable/plain-English step(s) "
             f"— sending to Claude for rewrite.")

    # Build the prompt
    lines_to_rewrite = []
    for i in unparseable_indices:
        lines_to_rewrite.append({"index": i, "text": steps[i].raw or steps[i].target})

    user_prompt = (
        f"Module: {module}\n\n"
        f"Convert these {len(lines_to_rewrite)} test steps to colon-syntax.\n"
        f"Return a JSON array with one sub-array per input step "
        f"(each sub-array contains the 1-or-more colon-syntax strings for that step).\n\n"
        f"IMPORTANT: If consecutive steps navigate into a module then a sub-item "
        f"(e.g. step A = 'click Payables', step B = 'click Invoices under Payables'), "
        f"merge them into a SINGLE navigate:Payables>Invoices in step A's sub-array "
        f"and return an EMPTY array [] for step B.\n\n"
        + "\n".join(f"{i+1}. {item['text']}" for i, item in enumerate(lines_to_rewrite))
    )

    try:
        import urllib.request

        payload = json.dumps({
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 2000,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }).encode()

        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())

        raw_response = data["content"][0]["text"].strip()

        # Strip markdown fences if present
        raw_response = re.sub(r"^```(?:json)?\s*", "", raw_response)
        raw_response = re.sub(r"\s*```$", "", raw_response)

        converted: list[list[str]] = json.loads(raw_response)

        # Splice converted steps back in (in reverse order to preserve indices)
        result = list(steps)
        for entry, idx in zip(reversed(list(zip(converted, unparseable_indices))),
                              reversed(unparseable_indices)):
            converted_list, orig_idx = entry
            if not isinstance(converted_list, list):
                converted_list = [converted_list]

            new_steps: list[Step] = []
            for colon_str in converted_list:
                colon_str = str(colon_str).strip()
                parsed = parse_xml_path_step(colon_str)
                if parsed:
                    for s in parsed:
                        s.raw = steps[orig_idx].raw  # preserve original text
                    new_steps.extend(parsed)
                else:
                    # Keep as NOTE if still unparseable
                    new_steps.append(Step(
                        tag="NOTE", target=colon_str,
                        raw=steps[orig_idx].raw, is_note=True,
                    ))

            # Log the conversion
            original_text = steps[orig_idx].raw or steps[orig_idx].target
            for s in new_steps:
                if not s.is_note:
                    log.info(f"  Rewrote: '{original_text[:60]}' → '{s.tag}: {s.target}"
                             f"{' = ' + s.value if s.value else ''}'")

            result[orig_idx:orig_idx + 1] = new_steps

        # Final pass: collapse any standalone/redundant LOV SELECT steps that
        # Claude may have emitted as separate array elements (e.g. a bare
        # "select <dropdown.item[A US Supplier]>" right after an ENTER), which
        # would otherwise execute as "[SELECT] ...: no value provided".
        try:
            from e2e_bot.steps import _clean_lov_selects
            result = _clean_lov_selects(result)
        except Exception:
            pass

        return result

    except Exception as e:
        log.warning(f"Step rewriter failed ({type(e).__name__}: {e}) — using original steps.")
        return steps


def _looks_actionable(text: str) -> bool:
    """Return True if a NOTE step looks like it might be a real UI action."""
    if not text:
        return False
    text = text.strip().lower()
    action_words = (
        "click", "select", "enter", "type", "fill", "navigate", "go to",
        "open", "save", "submit", "verify", "check", "confirm", "search",
        "login", "log in", "sign in",
    )
    return any(text.startswith(w) or f" {w} " in text for w in action_words)
