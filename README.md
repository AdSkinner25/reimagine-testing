# Reimagine Testing

A local web dashboard for Oracle Fusion test automation. Reads your scenarios from Excel, drives Chrome to execute them against Oracle Fusion, captures a screenshot after every step, and shows pass/fail per step in a triage UI.

```
       ┌────────────────────┐         ┌───────────────────┐         ┌─────────────────┐
       │  Excel workbook    │   ──▶   │  Flask dashboard  │   ──▶   │  e2e_bot        │
       │  (your scenarios)  │         │  localhost:5050   │         │  (Selenium)     │
       └────────────────────┘         └───────────────────┘         └────────┬────────┘
                                              ▲                              │
                                              │                              ▼
                                              │                     ┌─────────────────┐
                                              └─────────────────────│  Chrome → Oracle│
                                              screenshots, results  │  Fusion login   │
                                                                    └─────────────────┘
```

## Quick start (Windows)

1. **Place this folder OUTSIDE OneDrive / SharePoint / Dropbox.** Recommended: `C:\dev\reimagine-testing\` or `%USERPROFILE%\projects\reimagine-testing\`. (Sync agents lock files inside the virtual environment and cause random failures.)

2. **Have these installed:**
   - Python 3.11, 3.12, or 3.13 — get from https://www.python.org/downloads/ — during install check "Add python.exe to PATH"
   - Google Chrome — get from https://www.google.com/chrome/

3. **Double-click `setup.bat`.** This creates `.venv\`, installs ~50 MB of Python packages, and creates `.env`. Takes 1-3 minutes the first time. Safe to re-run.

4. **At the prompt at the end, choose Y to start the server.** The dashboard opens at http://localhost:5050.

For subsequent days, just double-click `run.bat` — no setup needed.

## First-time use

1. The dashboard opens at http://localhost:5050
2. Click **Browse Excel** in the top bar, pick your scenarios workbook. The file uploads to the server and the bot can find it.
3. Click any scenario row → modal opens with all the steps
4. Click **Execute** → server writes `test_scripts/<ID>.py`
5. Click **Execute** → bot runs the scenario

### Demo mode (no Oracle credentials yet)

If `ORACLE_BASE_URL`, `ORACLE_USERNAME`, `ORACLE_PASSWORD` aren't set in `.env`, Execute runs in **no-browser mode** — walks every step, marks them PASS based on whether they parsed cleanly, returns a green run. Useful for confirming the dashboard pipeline works end-to-end before you have credentials.

### Real execution

Fill in `.env` (or use the dashboard's Configuration page) with your Oracle pod URL, username, and password. Next Execute opens a real Chrome window, logs into Oracle Fusion, drives each step, takes a screenshot after every step.

## What you'll see during a run

- **Live progress in the terminal**: lines like `[ 3/18] NAVIGATE: Payables` stream in real-time so you can tell where the bot is
- **Visible Chrome window** (default) so you can watch the automation in action
- **Per-step screenshots** in `screenshots/` — also shown inline in the dashboard's modal
- **A full HTML report** in `reports/` after each run
- **Result JSON** in `logs/<ID>_result.json`

## Excel format

Your workbook should have these columns (case-insensitive — order doesn't matter):

| Column | What it is |
|---|---|
| `Scenario ID` | Unique ID like `UNIT-001`. Rows without one are dropped. |
| `Scenario Title` | Display name |
| `Process Area` | PTP / OTC / RTR / etc — used for grouping |
| `Test Data Required` | `key: value` pairs separated by `\|` or new lines |
| `Step-by-Step Execution` | Fallback steps in colon-syntax or plain English (see below) |
| `BOT Action + XML Path` | **Preferred** — structured `verb <xml.path[Target]> = value` format. When this column has content it overrides Step-by-Step entirely. |
| `Expected Result` | Drives final PASS/FAIL via keyword matching |
| `Priority` | P1 / P2 / P3 |
| `Test Type` | Functional / Negative / Boundary / Regression |

Optional columns: `Dependency`, `Preconditions`, `User Story ID`, `Objective`, `Pass/Fail Criteria`.

### Step syntax (colon format — recommended)

```
click:button[Create]
click:grid-icon                          # opens the Navigator (☰)
navigate:Payables                        # click an item in the Navigator panel
navigate:Invoices                        # drill in
enter:field[Invoice Number] = INV-001
enter:field[Lines.Amount] = 5000         # Lines.X targets a line-table field
select:dropdown[ABC Supplies Inc.]
verify:text[Saved] appears
wait:5
upload:file[invoice.pdf]
role-switch:AP Manager
Log in as AP Clerk.                       # plain English login still works
📋 CAPTURE: ...                          # NOTE rows shown but skipped by bot
```

See `SCENARIO_AUTHORING_GUIDE.md` for the full reference.

## Configuration

The Configuration page in the dashboard reads and writes `.env`. Passwords are masked. After saving, the mode banner at the top of the Tests page re-checks whether real execution is now possible.

| Setting | What it is |
|---|---|
| `ORACLE_BASE_URL` *(or `ORACLE_URL`)* | Your pod URL, e.g. `https://yourpod.fa.us6.oraclecloud.com` |
| `ORACLE_USERNAME` | Oracle user |
| `ORACLE_PASSWORD` | Oracle password |
| `HEADLESS` | `false` = show Chrome window (default), `true` = hide it |
| `CHROMEDRIVER_PATH` | Optional — pin a manually-downloaded chromedriver if your corporate network blocks Selenium's auto-download |

## Project layout

```
reimagine-testing/
├── setup.bat              # one-time installer
├── run.bat                # daily launcher
├── requirements.txt       # pinned Python deps
├── .env.example           # template; setup.bat copies to .env
├── reimagine_server.py    # Flask server (dashboard + APIs)
├── reimagine_testing.html # the dashboard page itself
├── e2e_bot/               # the Selenium bot package
│   ├── __main__.py        # CLI entry: python -m e2e_bot ...
│   ├── workbook.py        # Excel reader
│   ├── steps.py           # step parser: Column P XML path, colon-syntax, natural language
│   ├── runner.py          # orchestrates per-scenario execution
│   ├── executor.py        # per-step handlers (CLICK, ENTER, etc.)
│   ├── auth.py            # multi-flow Oracle login
│   ├── driver.py          # Chrome WebDriver factory
│   ├── locators.py        # Oracle UI element selectors
│   └── report.py          # HTML report generator
├── test_scripts/          # auto-generated Python scripts per scenario
├── logs/                  # per-run result JSON + live log
├── screenshots/           # per-step PNGs
└── reports/               # HTML reports
```

## Troubleshooting

**"Bot will use ..." banner shows MISMATCH or red error**
The dashboard knows which scenarios it last loaded, and tells you if the workbook the bot will read disagrees. Click Browse Excel again to re-sync.

**"WinError 193 — not a valid Win32 application"**
The cached chromedriver is corrupt. Fix:
```cmd
rmdir /s /q "%USERPROFILE%\.wdm"
```
Then Execute again. The bot re-downloads chromedriver fresh.

**"Permission denied" during setup or runs**
You're in OneDrive / SharePoint / Dropbox. Move the folder to `C:\dev\` or anywhere not synced.

**Login fails — error mentions wrong URL or credentials**
The bot's error now shows masked creds. Compare what's there with what should be — most often a typo in Username.

**Bot opens Chrome but seems stuck**
The terminal shows step-by-step progress. If `[ 3/18] NAVIGATE: Payables` appears and then nothing for 60+ seconds, the bot is hung on Oracle. Watch the Chrome window — Oracle UI may be slow, or a dialog may be blocking. Press Ctrl+C in the terminal to stop the bot.

**Step fails with "could not find X in Navigator panel"**
The bot lists what items WERE visible in the error message. If your label is missing entirely, this Oracle user might not have permissions for that module.

## Sharing this folder

Before zipping for a colleague:

```cmd
rmdir /s /q .venv                          REM their machine needs its own
del .env                                   REM your credentials
rmdir /s /q __pycache__ e2e_bot\__pycache__
rmdir /s /q logs reports\snapshots screenshots
```

Or just re-run setup.bat in your colleague's folder — it skips already-installed steps and creates a fresh `.env` from the template.

## License

Internal use.
