# E2E Bot

Oracle ERP Fusion test automation for SIT scenarios. Drives Selenium against
an IDCS-authenticated Oracle Fusion pod (Classic ADF UI). Reads tagged-step
scenarios from Excel, executes them with verification on every input,
captures evidence on failure, produces a self-contained HTML report.

## Install

```cmd
pip install -r requirements.txt
```

Python 3.11+ is required. Selenium 4.21.0 and webdriver-manager 4.0.1 are
pinned — these versions handle IDCS keystroke events correctly. Don't bump them
unless you've verified IDCS still accepts the form.

## Configure

Copy `.env.example` to `.env` (or create one) and fill in:

```
ORACLE_BASE_URL=https://<your-pod>.fa.<region>.oraclecloud.com
ORACLE_USERNAME=<your-fusion-user>
ORACLE_PASSWORD=<your-fusion-password>
HEADLESS=true                # optional — default true for dashboard runs

# Per-role credentials for [ROLE SWITCH:] steps
ORACLE_USERNAME_AP_MANAGER=<manager-user>
ORACLE_PASSWORD_AP_MANAGER=<manager-password>
ORACLE_USERNAME_GL_ACCOUNTANT=<accountant-user>
ORACLE_PASSWORD_GL_ACCOUNTANT=<accountant-password>

EXCEL_FILE_PATH=UNIT_Tests_sample.xlsx     # optional — bot auto-detects an .xlsx
EXCEL_SHEET=Unit Tests                     # optional — defaults to 'Unit Tests'
```

## Run

```cmd
# Dry-run — no browser, just shows what would happen
python -m e2e_bot --dry-run

# Run all scenarios in the default sheet
python -m e2e_bot

# Run specific scenarios
python -m e2e_bot --tests UNIT-001,UNIT-002

# Run headless (no browser window)
python -m e2e_bot --headless

# Different workbook / sheet
python -m e2e_bot --workbook other.xlsx --sheet "Smoke Tests"
```

Results land in `reports/run-<timestamp>.html`. Failures include
screenshots in `reports/screenshots/` and DOM snapshots in
`reports/snapshots/`.

## Tagged step syntax

The bot reads the **"Step-by-Step Navigation"** column of your Excel sheet
(column aliases tolerated). Each line is a tagged step:

| Tag             | Example                                            |
| --------------- | -------------------------------------------------- |
| `[CLICK]`       | `[CLICK] Payables > Invoices > Create Invoice`    |
| `[INPUT]`       | `[INPUT] Number — type 'INV-001'`                  |
| `[INPUT]` line  | `[INPUT] Amount on line 1 — type '5000'`           |
| `[SELECT]`      | `[SELECT] Distribution Set — pick 'Office'`         |
| `[EXPAND]`      | `[EXPAND] Lines section`                            |
| `[VERIFY]`      | `[VERIFY] 'Validated' appears`                      |
| `[WAIT]`        | `[WAIT] 3 seconds`                                  |
| `[UPLOAD]`      | `[UPLOAD] Attachment — file 'invoice.pdf'`          |
| `[SEARCH]`      | `[SEARCH] Invoice Number — text 'INV-001'`          |
| `[API-POST]`    | `[API-POST] /fscmRestApi/... — body {"a":1}`        |
| `[ROLE SWITCH]` | `[ROLE SWITCH: AP Manager]`                         |

Quoted strings (`'value'` or `"value"`) are values. Em-dash, hyphen, colon, or
equals all work as separators. Leading step numbers (`1.`, `2)`) are stripped.

## What it does well

- **IDCS-only auth.** Two-step new-UX (Next + Sign In). External IdPs (Okta,
  Microsoft, Ping, SAML on non-Oracle hosts) are blocked with a clear error.
- **Classic ADF locators first.** Progressive label fallback, `@for`-anchored
  label matching (Oracle has duplicate labels — the no-`for` one wins XPath
  race and breaks unreliable strategies). Container-scoped Navigator XPath
  for sub-items. Idempotent expand chevrons.
- **`<select>` vs ADF LOV branching.** Native HTML `<select>` uses Selenium's
  `Select` API. ADF combo-box LOVs use type-and-pick.
- **Per-character `send_keys` + TAB + read-back verification** on every
  `[INPUT]`. No silent passes.
- **Action menu items** matched via `//*[@role='menuitem' and
  .//td[normalize-space(text())=LABEL]]` so Oracle's multi-cell rows
  (label + keyboard shortcut) don't break the locator.
- **Graceful skips** for missing prerequisites: role creds, API creds, upload
  files, dependencies — none of these crash the run.
- **Duplicate detection.** Where a scenario creates a record with a uniqueness
  rule (invoice number, journal name, etc.), the bot searches first and skips
  if it exists.
- **Evidence on every failure.** PNG screenshot + full DOM HTML snapshot.
  Snapshots are FAR more valuable than screenshots for fixing locator drift.

## What it doesn't try to do

- **No Redwood-first locators.** Redwood selectors exist as fallbacks but
  this pod is Classic ADF. Targeting Redwood as primary would fail more often.
- **No global XPath fallback for Navigator sub-items.** "Invoices" exists
  under both Payables and Project Billing. Global XPath would silently pick
  the wrong one. We fail loud instead.
- **No LLM fix-up.** Some setups ask Claude when locators fail. This one
  doesn't — deterministic strategies only. Fix locators with a code change
  based on the snapshot HTML.
- **No retry on flaky locators.** If a step fails, the bot captures evidence
  and moves on. Retries hide flakiness; better to fix the locator.

## Package layout

```
e2e_bot/
  __init__.py        # version
  __main__.py        # argparse CLI
  workbook.py        # alias-tolerant Excel reader
  steps.py           # tag parser
  prerequisites.py   # role/cred/file/dependency checks
  duplicates.py      # uniqueness detection
  auth.py            # IDCS login (two-step new UX)
  driver.py          # Chrome / webdriver-manager
  locators.py        # all the ADF locator strategies
  oracle_ui.py       # stateful UI helper
  executor.py        # one handler per tag
  runner.py          # per-scenario orchestration + evidence capture
  report.py          # self-contained HTML report
reports/             # written here
test_data/           # [UPLOAD] reads from here
```
