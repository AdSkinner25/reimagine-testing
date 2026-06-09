# Contributing to Reimagine Testing

## Project structure

```
e2e_bot/
  steps.py      ← Add new step syntax here
  executor.py   ← Add new step HANDLERS here (CLICK, ENTER, etc.)
  locators.py   ← Add Oracle UI element selectors here
  oracle_ui.py  ← High-level Oracle navigation helpers
  workbook.py   ← Excel column mapping
  runner.py     ← Per-scenario orchestration (usually don't touch)
  auth.py       ← Oracle login flows (usually don't touch)
```

## Setting up locally

1. Copy `.env.example` to `.env` and fill in your Oracle pod credentials
2. Run `setup.bat` (Windows) — creates `.venv\` and installs deps
3. Run `run.bat` to start the dashboard at http://localhost:5050
4. Load your Excel workbook (Browse Excel button)

## Adding a new step type

### 1 — Add syntax to `steps.py`

In `_VERB_TO_TAG` map a new verb to a tag name:
```python
"approve": "APPROVE",
```

In `_parse_piece()` add a pattern if needed. For XML Path format, add to `_xml_verb_to_tag`.

### 2 — Add a handler to `executor.py`

```python
def handle_approve(step: Step, ctx: ExecCtx) -> StepResult:
    """Click the Approve button on the current page."""
    try:
        btn = L.find_button(ctx.driver, "Approve", timeout=ctx.timeout)
        btn.click()
        return StepResult(True, "Clicked Approve")
    except L.LocatorError as e:
        return StepResult(False, str(e))
```

Register it in `_HANDLERS` at the bottom of `executor.py`:
```python
"APPROVE": handle_approve,
```

### 3 — Test it

Write a scenario row in Excel with your new step, run it from the dashboard,
check the live step panel and the `logs/<ID>_result.json`.

## BOT Action + XML Path format (Column P)

The preferred column for step authoring. Format:
```
verb <xml.path.notation[Target]> = value
```

Examples:
```
click  <nav.menu.item[Payables]> > click <nav.menu.item[Invoices]>
enter  <form.field[Invoice Number]> = INV-001
verify <form.field[Status]> = Saved
click  <tasks-panel.link[Create Invoice]>
enter  <lines.row[1].field[Amount]> = 5000
```

When Column P has content it is used **exclusively** — Column O (Step-by-Step) is ignored.
When Column P is empty, Column O is parsed in order: colon-syntax → natural language → NOTE.

## Known issues / areas for contribution

- `locators.py` `find_button()` — tried 28+ strategies but some Oracle Redwood
  buttons still escape detection. Adding more CSS selectors here helps.
- `executor.py` `handle_enter()` — ADF inline LOV fields (Supplier, Business Unit)
  need type-then-select sequences; improvements to LOV detection welcome.
- `oracle_ui.py` `navigate_to()` — uses direct `fndGlobalItemNodeId` URL for all
  navigation. The KNOWN_IDS map needs expanding for more modules.
- Dashboard live view — the step progress panel could show a progress bar for
  total steps. JS is in `reimagine_testing.html` around `_startLiveRunView()`.

## Running tests

There are no automated unit tests yet — a good first contribution would be
`tests/test_steps.py` with `parse_steps()` inputs and expected outputs.

## Code style

- Python: PEP 8, type hints on all public functions
- No credentials in source files — always read from `os.environ` or `.env`
- Keep `locators.py` pure Selenium (no business logic)
- Keep `executor.py` handlers short — delegate to `locators.py` or `oracle_ui.py`
