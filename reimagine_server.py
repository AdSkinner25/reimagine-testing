#!/usr/bin/env python3
"""
reimagine_server.py — Unified Flask server for the Reimagine Testing app.

Replaces the original two-server architecture (port 5000 + port 5050) with a
single Flask process. The dashboard is served from / and every API endpoint
lives under /api on the same origin, so the browser never has to know about
ports or CORS.

Endpoints
─────────
GET   /                    Dashboard HTML
GET   /health              Liveness check
GET   /api/tests           All scenarios (from sample_scripts.json or run state)
POST  /api/run/<id>        Execute one scenario
POST  /api/run-batch       Queue many scenarios
GET   /api/logs/<id>       Full JSON log for one scenario
POST  /api/reset/<id>      Clear run state and logs for one scenario
GET   /api/export          CSV export of all results
GET   /screenshots/<file>  Serve screenshot files
GET   /api/config          Read .env values (masked)
POST  /api/config          Write values to .env
GET   /api/meta            Paths, MCP status, Claude desktop snippet
POST  /api/check           Run test_connectivity.py
GET   /api/mcp/status      MCP process status
POST  /api/mcp/restart     Restart MCP server
POST  /api/mcp/stop        Stop MCP server
GET   /api/mcp/log         Tail of MCP log
POST  /api/oracle-call     Proxy a single Oracle REST call
POST  /api/execute         Oracle Assistant chat (Claude with tools)

Usage
─────
  python reimagine_server.py
  → opens http://localhost:5050/

Run via Docker (recommended for teams):
  docker compose up
"""
from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request, send_file, send_from_directory

try:
    import requests as _req
except ImportError:
    _req = None

try:
    import anthropic
except ImportError:
    anthropic = None

# ─────────────────────────────────────────────────────────────────────────────
# Paths and configuration
# ─────────────────────────────────────────────────────────────────────────────
BASE_DIR        = Path(__file__).parent.resolve()
SCRIPTS_FILE    = BASE_DIR / "test_scripts" / "sample_scripts.json"
SCRIPTS_DIR     = BASE_DIR / "test_scripts"
LOGS_DIR        = BASE_DIR / "logs"
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
REPORTS_DIR     = BASE_DIR / "reports"
DASHBOARD_FILE  = BASE_DIR / "reimagine_testing.html"
RUNNER_FILE     = BASE_DIR / "run_test.py"
ENV_FILE        = BASE_DIR / ".env"
MCP_DIR         = BASE_DIR / "oracle-fusion-mcp"
MCP_ENV         = MCP_DIR / ".env"
MCP_LOG_FILE    = LOGS_DIR / "mcp_server.log"

PORT = int(os.environ.get("PORT", "5050"))
HOST = os.environ.get("HOST", "127.0.0.1")

# Ensure required directories exist
for d in (LOGS_DIR, SCREENSHOTS_DIR, BASE_DIR / "test_scripts", MCP_DIR):
    d.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
)
logger = logging.getLogger("reimagine-server")

# Load .env file if present
try:
    from dotenv import load_dotenv
    load_dotenv(str(ENV_FILE))
except ImportError:
    pass

app = Flask(__name__)

# In-memory run state — survives only until the server restarts
run_state: dict[str, dict] = {}
_mcp_proc: subprocess.Popen | None = None


# ═══════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════
def load_scripts() -> list[dict]:
    """Load scripts from the JSON file. Tolerates missing/invalid files."""
    if not SCRIPTS_FILE.exists():
        return []
    try:
        return json.loads(SCRIPTS_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"Could not load scripts: {e}")
        return []


def load_result(test_id: str) -> dict | None:
    """Load the JSON result for one test, or None if not found.
    The e2e_bot writes a list of per-scenario results; normalise to a single dict.
    """
    log_file = LOGS_DIR / f"{test_id}_result.json"
    if not log_file.exists():
        return None
    try:
        data = json.loads(log_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data[0] if data else None
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def read_env(path: Path) -> dict[str, str]:
    """Parse a .env file into a dict."""
    vals: dict[str, str] = {}
    if not path.exists():
        return vals
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            vals[k.strip()] = v.strip()
    return vals


def write_env(path: Path, data: dict[str, str]) -> None:
    """Update a .env file, preserving existing comments and order."""
    existing = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    updated: set[str] = set()
    result: list[str] = []
    for line in existing:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in data:
                result.append(f"{k}={data[k]}")
                updated.add(k)
            else:
                result.append(line)
        else:
            result.append(line)
    for k, v in data.items():
        if k not in updated:
            result.append(f"{k}={v}")
    path.write_text("\n".join(result) + "\n", encoding="utf-8")


def mask_secrets(env: dict[str, str]) -> dict[str, str]:
    """Mask sensitive values for display."""
    out = {}
    for k, v in env.items():
        if v and any(s in k.upper() for s in ("PASSWORD", "KEY", "SECRET", "TOKEN")):
            out[k] = "•" * 8
        else:
            out[k] = v
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Routes — Dashboard + health
# ═══════════════════════════════════════════════════════════════════════════
@app.route("/")
def serve_dashboard():
    """Serve the dashboard HTML."""
    if DASHBOARD_FILE.exists():
        return send_file(str(DASHBOARD_FILE))
    return (
        "<h1>Dashboard not found</h1>"
        f"<p>Expected <code>{DASHBOARD_FILE.name}</code> in <code>{BASE_DIR}</code></p>",
        404,
    )


@app.route("/health")
def health():
    return jsonify({
        "ok":          True,
        "service":     "reimagine-testing",
        "version":     "1.0.0",
        "scripts":     len(load_scripts()),
        "logs":        len(list(LOGS_DIR.glob("*_result.json"))),
        "dashboard":   DASHBOARD_FILE.exists(),
        "anthropic":   bool(os.getenv("ANTHROPIC_API_KEY")),
        "oracle_url":  bool(os.getenv("ORACLE_URL")),
    })


@app.route("/api/mode")
def execution_mode():
    """Report whether the bot is ready to execute or what's still missing.

    The bot uses Selenium + webdriver-manager (NOT Playwright). And the env
    var the bot reads is ORACLE_BASE_URL (not ORACLE_URL). This endpoint
    must check what the bot ACTUALLY uses, not what the original Playwright
    prototype used.
    """
    # 1. Is the e2e_bot package importable?
    try:
        chk = subprocess.run(
            [sys.executable, "-c",
             "import e2e_bot; "
             "from e2e_bot import workbook, steps, runner, executor; "
             "print(e2e_bot.__version__)"],
            capture_output=True, text=True, timeout=10, cwd=str(BASE_DIR),
        )
        bot_ok = chk.returncode == 0
        bot_version = chk.stdout.strip() if bot_ok else ""
    except Exception:
        bot_ok = False
        bot_version = ""

    # 2. Is Selenium installed?
    try:
        chk = subprocess.run(
            [sys.executable, "-c",
             "import importlib.metadata; "
             "print(importlib.metadata.version('selenium'))"],
            capture_output=True, text=True, timeout=5,
        )
        selenium_ok = chk.returncode == 0
        selenium_version = chk.stdout.strip() if selenium_ok else ""
    except Exception:
        selenium_ok = False
        selenium_version = ""

    # 3. Read the Oracle credentials the bot expects (NOT the old names).
    env_vals = read_env(ENV_FILE)
    # Support both ORACLE_BASE_URL (new) and ORACLE_URL (legacy) so older
    # .env files don't break.
    oracle_url = (env_vals.get("ORACLE_BASE_URL", "")
                  or env_vals.get("ORACLE_URL", "")
                  or os.getenv("ORACLE_BASE_URL", "")
                  or os.getenv("ORACLE_URL", ""))
    oracle_user = (env_vals.get("ORACLE_USERNAME", "")
                   or os.getenv("ORACLE_USERNAME", ""))
    oracle_pass = (env_vals.get("ORACLE_PASSWORD", "")
                   or os.getenv("ORACLE_PASSWORD", ""))

    reasons = []
    if not bot_ok:
        reasons.append("e2e_bot package not importable — check installation")
    if not selenium_ok:
        reasons.append("Selenium not installed - run: pip install -r requirements.txt")
    if not oracle_url:
        reasons.append("ORACLE_BASE_URL not set in .env (e.g. https://yourpod.fa.us2.oraclecloud.com)")
    if not oracle_user:
        reasons.append("ORACLE_USERNAME not set in .env")
    if not oracle_pass:
        reasons.append("ORACLE_PASSWORD not set in .env")

    is_real = not reasons
    return jsonify({
        "mode":              "real" if is_real else "simulation",
        "real":              is_real,
        "browser":           "Chrome (Selenium + webdriver-manager)",
        "bot":               bot_ok,
        "bot_version":       bot_version,
        "selenium":          selenium_ok,
        "selenium_version":  selenium_version,
        "oracle_url_set":    bool(oracle_url),
        "oracle_user_set":   bool(oracle_user),
        "oracle_pass_set":   bool(oracle_pass),
        "reasons":           reasons,
        "message": ("Ready: e2e_bot will execute real browser sessions via Selenium."
                    if is_real
                    else "Cannot run real browser sessions. Fix: " + "; ".join(reasons)),
    })


# ═══════════════════════════════════════════════════════════════════════════
# Routes — Test execution
# ═══════════════════════════════════════════════════════════════════════════
def _resolve_workbook_strict() -> tuple[Path | None, list[Path], str, str]:
    """Find the workbook the bot should use, the way the bot itself would.

    Returns (resolved_path_or_None, all_xlsx_candidates, sheet_name, source_label).
    source_label is one of:
      "env"           — taken from EXCEL_FILE_PATH
      "single"        — only one .xlsx in folder
      "ambiguous"     — multiple .xlsx in folder (ambiguous — resolved_path is None)
      "missing"       — no .xlsx at all
      "env-missing"   — env path points at a file that doesn't exist
    """
    env_vals = read_env(ENV_FILE)
    raw = (env_vals.get("EXCEL_FILE_PATH", "")
           or os.getenv("EXCEL_FILE_PATH", "")).strip()
    sheet = (env_vals.get("EXCEL_SHEET", "")
             or os.getenv("EXCEL_SHEET", "Unit Tests")).strip()

    all_xlsx = sorted(p for p in BASE_DIR.glob("*.xlsx")
                       if not p.name.startswith("~$"))

    if raw:
        wb = Path(raw)
        if not wb.is_absolute():
            wb = (BASE_DIR / raw).resolve()
        if wb.exists():
            return wb, all_xlsx, sheet, "env"
        return None, all_xlsx, sheet, "env-missing"

    if len(all_xlsx) == 1:
        return all_xlsx[0], all_xlsx, sheet, "single"
    if len(all_xlsx) > 1:
        return None, all_xlsx, sheet, "ambiguous"
    return None, all_xlsx, sheet, "missing"


@app.route("/api/workbook/upload", methods=["POST"])
def workbook_upload():
    """Receive an Excel file from the dashboard's Browse button and write it
    into the project folder so the bot can read it.

    The browser File API only gives the dashboard the filename, not the full
    path. Without uploading the actual bytes, the bot would never find the
    same file when EXCEL_FILE_PATH=<filename> is set.

    Accepts either:
      - multipart/form-data with field 'file' (preferred)
      - application/json with {filename, content_base64}
    """
    import base64
    saved_path = None
    try:
        if "file" in request.files:
            f = request.files["file"]
            filename = Path(f.filename).name  # strip any path components
            saved_path = BASE_DIR / filename
            f.save(str(saved_path))
        else:
            body = request.get_json(silent=True) or {}
            filename = Path(body.get("filename", "")).name
            content_b64 = body.get("content_base64", "")
            if not filename or not content_b64:
                return jsonify({"success": False,
                                "error": "Provide multipart 'file' OR JSON {filename, content_base64}"}), 400
            saved_path = BASE_DIR / filename
            saved_path.write_bytes(base64.b64decode(content_b64))

        # Persist EXCEL_FILE_PATH and EXCEL_SHEET (if provided) to .env
        sheet = (request.form.get("sheet") if request.files
                 else (request.get_json(silent=True) or {}).get("sheet")) or ""
        env_updates = {"EXCEL_FILE_PATH": saved_path.name}
        if sheet:
            env_updates["EXCEL_SHEET"] = sheet
        write_env(ENV_FILE, env_updates)
        for k, v in env_updates.items():
            os.environ[k] = v

        logger.info(f"Workbook uploaded: {saved_path} (sheet='{sheet}')")
        return jsonify({
            "success":  True,
            "path":     str(saved_path),
            "filename": saved_path.name,
            "size":     saved_path.stat().st_size,
            "sheet":    sheet,
            "message":  f"Saved {saved_path.name} to project folder",
        })
    except Exception as e:
        logger.exception("Workbook upload failed")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/workbook/diagnose")
def workbook_diagnose():
    """Tell the dashboard which workbook is active, what's in it, and whether
    the dashboard's view (sample_scripts.json) matches.

    The dashboard hits this on page load and after Excel sync. If the active
    workbook contains different IDs than the dashboard sees, we flag it.
    That's the most common cause of 'UNIT-001 not found' failures.
    """
    wb, candidates, sheet, source = _resolve_workbook_strict()
    result = {
        "workbook":        str(wb) if wb else None,
        "workbook_name":   wb.name if wb else None,
        "sheet":           sheet,
        "source":          source,
        "candidates":      [{"name": p.name, "path": str(p)} for p in candidates],
        "candidate_count": len(candidates),
        "scenario_ids":    [],
        "id_mismatch":     False,
        "dashboard_ids":   [],
        "message":         "",
    }

    if source == "missing":
        result["message"] = ("No .xlsx file in the project folder. "
                              "Drop your workbook here, or set EXCEL_FILE_PATH in .env.")
        return jsonify(result)
    if source == "ambiguous":
        names = [p.name for p in candidates]
        result["message"] = (f"Multiple .xlsx files found: {', '.join(names)}. "
                              f"Set EXCEL_FILE_PATH=<exact filename> in .env "
                              f"so the bot knows which to use.")
        return jsonify(result)
    if source == "env-missing":
        result["message"] = (f"EXCEL_FILE_PATH points at a file that doesn't exist. "
                              f"Check your .env file.")
        return jsonify(result)

    # Read the workbook and extract IDs (lightweight — first 2 columns only)
    try:
        from openpyxl import load_workbook
        from e2e_bot.workbook import WorkbookReader
        ids = []
        try:
            scenarios = WorkbookReader(wb, sheet).load()
            ids = [s.id for s in scenarios]
        except Exception as e:
            result["message"] = f"Could not read sheet '{sheet}' in {wb.name}: {e}"
            return jsonify(result)
        result["scenario_ids"] = ids

        # Compare with what the dashboard has cached in sample_scripts.json
        dashboard_ids = []
        try:
            if SCRIPTS_FILE.exists():
                dash_data = json.loads(SCRIPTS_FILE.read_text(encoding="utf-8"))
                dashboard_ids = [s.get("id", "") for s in dash_data if isinstance(s, dict)]
        except Exception:
            pass
        result["dashboard_ids"] = dashboard_ids

        ids_set = {i.upper() for i in ids}
        dash_set = {i.upper() for i in dashboard_ids if i}
        if dash_set and ids_set != dash_set:
            missing_from_wb = dash_set - ids_set
            extra_in_wb = ids_set - dash_set
            result["id_mismatch"] = True
            parts = []
            if missing_from_wb:
                parts.append(f"{len(missing_from_wb)} ID(s) the dashboard expects are NOT in the workbook")
            if extra_in_wb:
                parts.append(f"{len(extra_in_wb)} ID(s) in workbook the dashboard doesn't know about")
            result["message"] = (
                f"Workbook in use does NOT match what the dashboard last loaded "
                f"({'; '.join(parts)}). Hit 'Reload Excel' on the dashboard, "
                f"or update EXCEL_FILE_PATH in .env."
            )
        else:
            result["message"] = (f"OK — workbook '{wb.name}' on sheet '{sheet}' "
                                  f"has {len(ids)} scenarios.")
    except Exception as e:
        result["message"] = f"Could not load workbook for diagnosis: {e}"

    return jsonify(result)


@app.route("/api/tests")
def get_tests():
    """Return all scenarios with current status."""
    scripts = load_scripts()
    enriched = []
    for s in scripts:
        sid = s.get("id", "")
        result = load_result(sid)
        enriched.append({
            "id":          sid,
            "name":        s.get("name", ""),
            "module":      s.get("workstream", s.get("module", "")),
            "type":        s.get("type", "positive"),
            "priority":    s.get("priority", "P1"),
            "description": s.get("pre_conditions", []),
            "status":      run_state.get(sid, {}).get("status") or
                           (result.get("status") if result else "PENDING"),
            "last_run":    (result.get("end_time", "—")[:16].replace("T", " ")
                            if result else "—"),
            "assertions":  result.get("assertions", []) if result else [],
            "error":       result.get("error") if result else None,
            "screenshots": result.get("screenshot_paths", []) if result else [],
        })
    return jsonify(enriched)


@app.route("/api/status")
def get_status():
    """Summary metrics across all scenarios."""
    scripts = load_scripts()
    counts = {"PASS": 0, "FAIL": 0, "PENDING": 0, "RUNNING": 0, "BLOCKED": 0}
    for s in scripts:
        sid = s["id"]
        state = run_state.get(sid, {}).get("status")
        if state:
            counts[state] = counts.get(state, 0) + 1
        else:
            result = load_result(sid)
            status = result.get("status", "PENDING") if result else "PENDING"
            counts[status] = counts.get(status, 0) + 1
    return jsonify(counts)


@app.route("/api/generate/<test_id>", methods=["POST"])
def generate_python(test_id: str):
    """Generate a standalone Python wrapper for one scenario.

    Reads the scenario from sample_scripts.json (whichever the dashboard
    most recently synced), writes test_scripts/<test_id>.py that:
      - Imports the e2e_bot package
      - Loads the scenario from the workbook
      - Applies any inline test-data overrides the dashboard captured
      - Calls the runner and writes a result JSON

    Returns the generated file's path + its content (so the modal can show
    a preview without a second fetch).
    """
    test_id = test_id.upper()
    scripts = load_scripts()
    scenario = next((s for s in scripts if s.get("id", "").upper() == test_id), None)
    if not scenario:
        return jsonify({
            "error": f"Scenario '{test_id}' not in sample_scripts.json. "
                     f"Sync scenarios from the dashboard first."
        }), 404

    # Accept inline test-data overrides from the modal (so the .py uses
    # whatever the user edited inline)
    overrides = request.get_json(silent=True) or {}
    if isinstance(overrides, dict) and overrides:
        if isinstance(scenario.get("test_data"), dict):
            scenario["test_data"].update(overrides)
        else:
            scenario["test_data"] = dict(overrides)

    # Resolve the workbook the .py will reference
    env_vals = read_env(ENV_FILE)
    wb_path = env_vals.get("EXCEL_FILE_PATH", "") or os.getenv("EXCEL_FILE_PATH", "")
    sheet = env_vals.get("EXCEL_SHEET", "") or os.getenv("EXCEL_SHEET", "Unit Tests")
    if wb_path and not Path(wb_path).is_absolute():
        cand = BASE_DIR / wb_path
        if cand.exists():
            wb_path = str(cand)
    if not wb_path or not Path(wb_path).exists():
        xlsxs = sorted(p for p in BASE_DIR.glob("*.xlsx") if not p.name.startswith("~$"))
        wb_path = str(xlsxs[0]) if xlsxs else ""

    # Build the Python wrapper. Keep it small and readable: it's a single
    # entry point that reads the workbook, applies the saved overrides,
    # invokes the runner, and writes JSON. The user runs:
    #   python test_scripts/UNIT-001.py
    title = scenario.get("name", test_id)
    overrides_json = json.dumps(scenario.get("test_data", {}), indent=4, ensure_ascii=False)
    wb_repr = repr(wb_path) if wb_path else "None"
    py = f'''"""Standalone runner for scenario {test_id} — {title}.

Generated by the Reimagine Testing dashboard at {datetime.now().isoformat(timespec='seconds')}.
This file is regenerated whenever you click 'Generate Python' in the modal.
Edits made here will be overwritten on regenerate — change scenarios in Excel
or test-data in the modal, then regenerate.

Run from the project folder:
    python test_scripts/{test_id}.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:
    pass  # python-dotenv optional — env vars can be set in the shell

from e2e_bot.workbook import WorkbookReader, WorkbookError
from e2e_bot.runner import Runner
from e2e_bot.report import write_report

# ── Configuration (captured when this file was generated) ─────────────────
TEST_ID    = {test_id!r}
WORKBOOK   = {wb_repr}
SHEET      = {sheet!r}
HEADLESS   = os.getenv("HEADLESS", "true").lower() in ("1", "true", "yes")
OVERRIDES  = {overrides_json}


def main() -> int:
    wb = WORKBOOK
    if not wb or not Path(wb).exists():
        print(f"ERROR: Workbook not found: {{wb}}")
        print("Set EXCEL_FILE_PATH in .env or pass the workbook path explicitly.")
        return 2

    try:
        scenarios = WorkbookReader(wb, SHEET).load()
    except WorkbookError as e:
        print(f"ERROR reading workbook: {{e}}")
        return 2

    target = next((s for s in scenarios if s.id.upper() == TEST_ID.upper()), None)
    if not target:
        print(f"ERROR: Scenario {{TEST_ID}} not found in {{wb}} sheet '{{SHEET}}'.")
        print(f"Available IDs: {{[s.id for s in scenarios]}}")
        return 2

    # Apply the test-data overrides captured at generation time
    if OVERRIDES:
        target.test_data.update(OVERRIDES)

    runner = Runner([target], headless=HEADLESS, default_timeout=30)
    results = runner.run_all()

    # Result JSON next to this script (for dashboard pickup)
    out = PROJECT_ROOT / "logs" / f"{{TEST_ID}}_result.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([r.to_dict() for r in results], indent=2), encoding="utf-8")
    print(f"Result: {{out}}")

    report = write_report(results, run_root=PROJECT_ROOT / "reports")
    print(f"Report: {{report}}")

    return 0 if all(r.status == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
'''
    out_path = SCRIPTS_DIR / f"{test_id}.py"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(py, encoding="utf-8")
    logger.info(f"Generated {out_path}")

    return jsonify({
        "test_id":  test_id,
        "path":     str(out_path.relative_to(BASE_DIR).as_posix()),
        "content":  py,
        "size":     len(py),
        "lines":    py.count("\n") + 1,
        "workbook": wb_path,
        "sheet":    sheet,
        "overrides_applied": len(scenario.get("test_data", {})),
    })


@app.route("/api/run/<test_id>", methods=["POST"])
def run_test(test_id: str):
    """Execute one scenario synchronously (up to 120s)."""
    test_id = test_id.upper()
    if run_state.get(test_id, {}).get("status") == "RUNNING":
        return jsonify({"error": f"{test_id} is already running"}), 409

    # ── Upfront scenario existence check ────────────────────────────────
    # Catch the "scenario not in sample_scripts.json" case before spawning
    # a subprocess. This is the most common source of confused "scenario
    # not found" errors when the dashboard sync hasn't run yet.
    scripts = load_scripts()
    available_ids = [s.get("id", "").upper() for s in scripts]
    if test_id not in available_ids:
        return jsonify({
            "test_id":    test_id,
            "status":     "BLOCKED",
            "error":      (f"Scenario '{test_id}' not in sample_scripts.json — "
                           f"the dashboard needs to sync scenarios first. "
                           f"Currently loaded: {len(available_ids)} scenarios"
                           f"{' (' + ', '.join(available_ids[:5]) + '...)' if available_ids else ' (none)'}."),
            "assertions": [],
            "available":  available_ids,
        }), 404

    form_data = request.get_json(silent=True) or {}
    if form_data:
        for s in scripts:
            if s["id"].upper() == test_id and isinstance(s.get("test_data"), dict):
                s["test_data"].update(form_data)
        if SCRIPTS_FILE.exists():
            SCRIPTS_FILE.write_text(json.dumps(scripts, indent=2), encoding="utf-8")

    run_state[test_id] = {"status": "RUNNING", "started": datetime.now().isoformat()}
    logger.info(f"Executing {test_id}...")
    start = time.time()

    try:
        # Resolve workbook using the same strict rules as /api/workbook/diagnose.
        # If ambiguous (multiple .xlsx), we refuse to guess. This is the single
        # biggest source of "wrong workbook" errors.
        wb, candidates, sheet_name, source = _resolve_workbook_strict()

        if wb is None:
            run_state[test_id]["status"] = "BLOCKED"
            if source == "ambiguous":
                msg = (f"Multiple .xlsx files in project folder: "
                       f"{', '.join(p.name for p in candidates)}. "
                       f"Set EXCEL_FILE_PATH=<exact filename> in .env "
                       f"so the bot knows which to use.")
            elif source == "env-missing":
                msg = "EXCEL_FILE_PATH in .env points at a file that doesn't exist."
            else:
                msg = "No Excel workbook found. Place an .xlsx in the project folder or set EXCEL_FILE_PATH in .env."
            return jsonify({
                "test_id": test_id, "status": "BLOCKED",
                "error": msg, "assertions": [],
            })

        workbook_path = str(wb)

        # Build the e2e_bot command. JSON output goes to logs/<test_id>_result.json
        # for the dashboard to read.
        out_json = LOGS_DIR / f"{test_id}_result.json"
        cmd = [
            # -u forces unbuffered stdout/stderr — critical for live streaming
            sys.executable, "-u", "-m", "e2e_bot",
            "--workbook", workbook_path,
            "--sheet", sheet_name,
            "--tests", test_id,
            "--out-json", str(out_json),
        ]
        # Honour HEADLESS from .env. DEFAULT: false (visible browser) so the
        # user can see Chrome actually doing things. Was true previously which
        # made it look like nothing was happening.
        env_vals_for_headless = read_env(ENV_FILE)
        headless = (env_vals_for_headless.get("HEADLESS", "false")
                    or os.getenv("HEADLESS", "false") or "false").lower() in ("1", "true", "yes")

        # If Oracle credentials aren't configured yet, run in --no-browser mode
        # so the user can see the pipeline work end-to-end before they have
        # creds wired up. Real runs require ORACLE_BASE_URL + USERNAME + PASSWORD.
        has_creds = bool(env_vals_for_headless.get("ORACLE_BASE_URL", "")
                         or env_vals_for_headless.get("ORACLE_URL", "")) \
                    and bool(env_vals_for_headless.get("ORACLE_USERNAME", "")) \
                    and bool(env_vals_for_headless.get("ORACLE_PASSWORD", ""))
        if not has_creds:
            cmd.append("--no-browser")
            logger.info(f"Running in --no-browser mode (Oracle creds not configured)")
        elif headless:
            cmd.append("--headless")

        logger.info(f"Spawning: {' '.join(cmd)}")

        # Live-stream the bot's stdout/stderr to both the server's terminal
        # AND a per-run log file the user can tail. Without this, the user
        # sees nothing for minutes and can't tell what step the bot is on.
        bot_log_path = LOGS_DIR / f"{test_id}_live.log"
        captured_lines = []
        proc = subprocess.Popen(
            cmd, cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # merge stderr into stdout
            text=True, bufsize=1, encoding="utf-8", errors="replace",
        )
        try:
            with open(bot_log_path, "w", encoding="utf-8") as logf:
                while True:
                    line = proc.stdout.readline()
                    if not line and proc.poll() is not None:
                        break
                    if line:
                        line = line.rstrip()
                        # Forward to server terminal so user sees progress live
                        print(f"  [bot] {line}", flush=True)
                        # Persist to log file
                        logf.write(line + "\n")
                        logf.flush()
                        captured_lines.append(line)
                # Wait for process to fully exit
                proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            logger.error(f"Bot subprocess for {test_id} hung — killing")
            proc.kill()
        except Exception as e:
            logger.warning(f"Error while streaming bot output: {e}")

        # Build a faux completed-proc object so the rest of the function can
        # use its .stdout/.stderr/.returncode attributes unchanged.
        proc_stdout = "\n".join(captured_lines)
        class _Proc:
            pass
        proc_compat = _Proc()
        proc_compat.stdout = proc_stdout
        proc_compat.stderr = ""
        proc_compat.returncode = proc.returncode
        proc = proc_compat

        elapsed = round(time.time() - start, 1)

        # e2e_bot writes a list-of-results JSON; pull this scenario's result
        result = {}
        if out_json.exists():
            try:
                all_results = json.loads(out_json.read_text(encoding="utf-8"))
                if isinstance(all_results, list) and all_results:
                    # Single-test run → first entry
                    result = all_results[0]
            except Exception as e:
                logger.warning(f"Could not parse e2e_bot JSON output: {e}")

        if not result:
            # No JSON written → something went wrong before scenario started
            status = "BLOCKED"
            error_msg = (proc.stderr or proc.stdout or "Runner produced no output")[-500:]
            result = {"status": status, "detail": error_msg, "steps": []}
        else:
            status = result.get("status", "BLOCKED")

        # Translate e2e_bot step shape into dashboard's assertions shape
        assertions = []
        screenshots = []
        for step in result.get("steps", []):
            assertions.append({
                "step":        step.get("step_index", 0),
                "description": f"[{step.get('tag','?')}] {step.get('target','')}",
                "pass":        step.get("passed", False),
                "result":      step.get("detail", ""),
                "screenshot":  step.get("screenshot", ""),
                "snapshot":    step.get("snapshot_html", ""),
                "tag":         step.get("tag", ""),
                "target":      step.get("target", ""),
                "value":       step.get("value", ""),
                "elapsed_s":   step.get("elapsed_s", 0),
            })
            if step.get("screenshot"):
                screenshots.append(step["screenshot"])

        run_state[test_id].update({
            "status":   status,
            "finished": datetime.now().isoformat(),
            "elapsed":  elapsed,
        })

        logger.info(f"{test_id}: {status} in {elapsed}s")
        return jsonify({
            "test_id":     test_id,
            "status":      status,
            "elapsed_s":   elapsed,
            "assertions":  assertions,
            "error":       result.get("detail") or result.get("skip_reason"),
            "screenshots": screenshots,
            "mode":        "real",
            "skip_reason": result.get("skip_reason", ""),
            "stdout":      proc.stdout[-2000:] if proc.stdout else "",
            "stderr":      proc.stderr[-500:] if proc.stderr else "",
        })

    except subprocess.TimeoutExpired:
        run_state[test_id]["status"] = "BLOCKED"
        return jsonify({
            "test_id": test_id, "status": "BLOCKED", "error": "Timeout after 120s"
        }), 408

    except Exception as e:
        run_state[test_id]["status"] = "BLOCKED"
        logger.exception(f"Error running {test_id}")
        return jsonify({"test_id": test_id, "status": "BLOCKED", "error": str(e)}), 500


@app.route("/api/run-batch", methods=["POST"])
def run_batch():
    """Queue many scenarios to run in a background thread."""
    data = request.get_json(silent=True) or {}
    test_ids = data.get("test_ids", [])
    if not test_ids:
        scripts = load_scripts()
        test_ids = [
            s["id"] for s in scripts
            if (load_result(s["id"]) or {}).get("status", "PENDING") == "PENDING"
        ]

    def run_queue(ids: list[str]) -> None:
        # Resolve workbook + sheet once for the whole queue
        env_vals = read_env(ENV_FILE)
        wb_path = env_vals.get("EXCEL_FILE_PATH", "") or os.getenv("EXCEL_FILE_PATH", "")
        sheet = env_vals.get("EXCEL_SHEET", "") or os.getenv("EXCEL_SHEET", "Unit Tests")
        if wb_path and not Path(wb_path).is_absolute():
            cand = BASE_DIR / wb_path
            if cand.exists():
                wb_path = str(cand)
        if not wb_path or not Path(wb_path).exists():
            xlsxs = sorted(p for p in BASE_DIR.glob("*.xlsx") if not p.name.startswith("~$"))
            wb_path = str(xlsxs[0]) if xlsxs else ""

        for tid in ids:
            tid_u = tid.upper()
            if run_state.get(tid_u, {}).get("status") == "RUNNING":
                continue
            run_state[tid_u] = {"status": "RUNNING", "started": datetime.now().isoformat()}
            try:
                if not wb_path:
                    raise RuntimeError("No workbook found for batch run")
                out_json = LOGS_DIR / f"{tid_u}_result.json"
                cmd = [
                    sys.executable, "-m", "e2e_bot",
                    "--workbook", wb_path,
                    "--sheet", sheet,
                    "--tests", tid_u,
                    "--out-json", str(out_json),
                    "--headless",
                ]
                subprocess.run(cmd, capture_output=True, text=True,
                               timeout=300, cwd=str(BASE_DIR))
                status = "BLOCKED"
                if out_json.exists():
                    try:
                        all_results = json.loads(out_json.read_text(encoding="utf-8"))
                        if isinstance(all_results, list) and all_results:
                            status = all_results[0].get("status", "BLOCKED")
                    except Exception:
                        pass
                run_state[tid_u]["status"] = status
                run_state[tid_u]["finished"] = datetime.now().isoformat()
                logger.info(f"Batch: {tid_u} -> {status}")
            except Exception as e:
                run_state[tid_u]["status"] = "BLOCKED"
                logger.error(f"Batch error {tid_u}: {e}")
            time.sleep(1)

    threading.Thread(target=run_queue, args=(test_ids,), daemon=True).start()
    return jsonify({"queued": test_ids, "message": f"{len(test_ids)} tests queued"})


@app.route("/api/logs/<test_id>")
def get_log(test_id: str):
    result = load_result(test_id.upper())
    if result:
        return jsonify(result)
    return jsonify({"error": "No log found"}), 404


@app.route("/api/run-log/<test_id>")
def get_live_log(test_id: str):
    """Return the most recent lines of the bot's live log for this test.
    The dashboard polls this while a run is in progress, so the user can
    see step-by-step progress without watching the server terminal.
    """
    log_file = LOGS_DIR / f"{test_id.upper()}_live.log"
    if not log_file.exists():
        return jsonify({"lines": [], "exists": False})
    try:
        text = log_file.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()[-200:]  # last 200 lines
        return jsonify({"lines": lines, "exists": True, "total": len(lines)})
    except Exception as e:
        return jsonify({"lines": [], "exists": True, "error": str(e)})


@app.route("/api/reset/<test_id>", methods=["POST"])
def reset_test(test_id: str):
    tid = test_id.upper()
    run_state.pop(tid, None)
    log_file = LOGS_DIR / f"{tid}_result.json"
    if log_file.exists():
        log_file.unlink()
    return jsonify({"reset": tid})


@app.route("/api/purge-screenshots", methods=["POST"])
def purge_screenshots():
    """Delete all PNG screenshots and HTML DOM snapshots from this run history."""
    deleted = 0
    errors  = []
    for folder, pattern in [
        (SCREENSHOTS_DIR, "*.png"),
        (REPORTS_DIR / "snapshots", "*.html"),
    ]:
        if folder.exists():
            for f in folder.glob(pattern):
                try:
                    f.unlink()
                    deleted += 1
                except Exception as e:
                    errors.append(str(e))
    return jsonify({"deleted": deleted, "errors": errors})


@app.route("/screenshots/<path:filename>")
def serve_screenshot(filename: str):
    return send_from_directory(str(SCREENSHOTS_DIR), filename)


@app.route("/api/export")
def export_csv():
    scripts = load_scripts()
    rows = ["Test ID,Name,Module,Type,Priority,Status,Last Run,Error"]
    for s in scripts:
        result = load_result(s["id"])
        status = result.get("status", "PENDING") if result else "PENDING"
        last   = result.get("end_time", "—")[:16] if result else "—"
        error  = (result.get("error") or "").replace(",", ";")[:80] if result else ""
        rows.append(
            f'{s["id"]},"{s.get("name","")}",{s.get("workstream","")},'
            f'{s.get("type","")},{s.get("priority","")},{status},{last},"{error}"'
        )
    csv = "\n".join(rows)
    return csv, 200, {
        "Content-Type":        "text/csv; charset=utf-8",
        "Content-Disposition": 'attachment; filename="sit_results.csv"',
    }


@app.route("/api/scenarios", methods=["POST"])
def sync_scenarios():
    """Receive scenarios parsed by the dashboard from Excel and persist them.

    The dashboard parses Excel in the browser (SheetJS) and calls this
    endpoint whenever the user clicks Refresh. We persist the parsed
    scenarios to sample_scripts.json so run_test.py can read them.
    """
    body = request.get_json(silent=True)
    if not isinstance(body, list):
        return jsonify({"success": False, "error": "Expected a JSON array of scenarios"}), 400
    if not body:
        return jsonify({"success": False, "error": "Empty scenario list"}), 400
    try:
        SCRIPTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SCRIPTS_FILE.write_text(json.dumps(body, indent=2), encoding="utf-8")
        logger.info(f"Synced {len(body)} scenarios from dashboard → {SCRIPTS_FILE.name}")
        return jsonify({"success": True, "count": len(body), "path": str(SCRIPTS_FILE)})
    except Exception as e:
        logger.exception("Failed to persist scenarios")
        return jsonify({"success": False, "error": str(e)}), 500


# ═══════════════════════════════════════════════════════════════════════════
# Routes — Configuration (.env)
# ═══════════════════════════════════════════════════════════════════════════
@app.route("/api/config", methods=["GET"])
def get_config():
    return jsonify(mask_secrets(read_env(ENV_FILE)))


@app.route("/api/config", methods=["POST"])
def set_config():
    body = request.get_json(silent=True) or {}
    data = {k: v for k, v in body.items() if v and v != "•" * 8}
    if not data:
        return jsonify({"success": False, "message": "No data received"}), 400
    write_env(ENV_FILE, data)
    if MCP_DIR.exists():
        write_env(MCP_ENV, data)
    # Reload into process env so subprocess calls see new values
    for k, v in data.items():
        os.environ[k] = v
    return jsonify({
        "success":      True,
        "message":      f"Saved {len(data)} settings",
        "env_path":     str(ENV_FILE),
        "mcp_env_path": str(MCP_ENV),
    })


@app.route("/api/meta")
def get_meta():
    env_vals = read_env(ENV_FILE)
    claude_entry = {
        "mcpServers": {
            "oracle-fusion": {
                "command": sys.executable,
                "args":    [str(MCP_DIR / "server.py")],
                "env": {
                    "ORACLE_URL":      env_vals.get("ORACLE_URL", ""),
                    "ORACLE_USERNAME": env_vals.get("ORACLE_USERNAME", ""),
                    "ORACLE_PASSWORD": env_vals.get("ORACLE_PASSWORD", ""),
                },
            }
        }
    }
    return jsonify({
        "env_path":         str(ENV_FILE),
        "mcp_env_path":     str(MCP_ENV),
        "mcp_server":       str(MCP_DIR / "server.py"),
        "mcp_installed":    (MCP_DIR / "server.py").exists(),
        "python":           sys.executable,
        "oracle_rest_base": env_vals.get("ORACLE_REST_BASE", "/fscmRestApi/resources/11.13.18.05"),
        "mcp_entry":        json.dumps(claude_entry, indent=2),
    })


@app.route("/api/check", methods=["POST"])
def run_connectivity_check():
    """Run test_connectivity.py if present, else do an inline check."""
    check_script = BASE_DIR / "test_connectivity.py"
    if check_script.exists():
        try:
            r = subprocess.run(
                [sys.executable, str(check_script)],
                capture_output=True, text=True, timeout=90,
            )
            lines = (r.stdout + r.stderr).splitlines()
            passed = sum(1 for l in lines if "✓" in l or "OK" in l)
            failed = sum(1 for l in lines if "✗" in l or "FAIL" in l)
            return jsonify({
                "success": r.returncode == 0,
                "output":  lines,
                "passed":  passed,
                "failed":  failed,
                "total":   passed + failed,
            })
        except subprocess.TimeoutExpired:
            return jsonify({"success": False, "output": ["Timeout"], "passed": 0, "failed": 1, "total": 1})
    # Inline fallback — quick checks against known config
    env_vals = read_env(ENV_FILE)
    output = []
    passed = failed = 0
    if env_vals.get("ANTHROPIC_API_KEY"):
        output.append("✓ ANTHROPIC_API_KEY present")
        passed += 1
    else:
        output.append("✗ ANTHROPIC_API_KEY missing")
        failed += 1
    if env_vals.get("ORACLE_URL"):
        output.append(f"✓ ORACLE_URL: {env_vals['ORACLE_URL']}")
        passed += 1
        if _req:
            try:
                r = _req.get(env_vals["ORACLE_URL"], timeout=8, verify=False)
                output.append(f"✓ Oracle URL reachable (HTTP {r.status_code})")
                passed += 1
            except Exception as e:
                output.append(f"✗ Oracle URL unreachable: {str(e)[:80]}")
                failed += 1
    else:
        output.append("✗ ORACLE_URL missing")
        failed += 1
    return jsonify({
        "success": failed == 0,
        "output":  output,
        "passed":  passed,
        "failed":  failed,
        "total":   passed + failed,
    })


# ═══════════════════════════════════════════════════════════════════════════
# Routes — MCP server lifecycle
# ═══════════════════════════════════════════════════════════════════════════
def _mcp_is_running() -> tuple[bool, list[str]]:
    global _mcp_proc
    if _mcp_proc and _mcp_proc.poll() is None:
        return True, [str(_mcp_proc.pid)]
    return False, []


def _start_mcp() -> tuple[bool, str]:
    global _mcp_proc
    srv = MCP_DIR / "server.py"
    if not srv.exists():
        return False, f"MCP server not installed at {srv}"
    log_file = open(MCP_LOG_FILE, "w", encoding="utf-8")
    child_env = os.environ.copy()
    for k, v in read_env(MCP_ENV).items():
        if v:
            child_env.setdefault(k, v)
    _mcp_proc = subprocess.Popen(
        [sys.executable, str(srv)],
        stdin=subprocess.DEVNULL, stdout=log_file, stderr=log_file,
        cwd=str(MCP_DIR), env=child_env,
    )
    time.sleep(2)
    if _mcp_proc.poll() is not None:
        try:
            err = MCP_LOG_FILE.read_text(encoding="utf-8")[-400:]
        except Exception:
            err = "(log unreadable)"
        return False, f"MCP server exited: {err}"
    return True, f"MCP server started (PID {_mcp_proc.pid})"


def _stop_mcp() -> list[str]:
    global _mcp_proc
    killed: list[str] = []
    if _mcp_proc and _mcp_proc.poll() is None:
        try:
            _mcp_proc.terminate()
            _mcp_proc.wait(timeout=3)
            killed.append(f"PID {_mcp_proc.pid} stopped")
        except Exception:
            pass
    _mcp_proc = None
    return killed


@app.route("/api/mcp/status")
def mcp_status():
    running, pids = _mcp_is_running()
    env_vals = read_env(ENV_FILE)
    mcp_server_file = MCP_DIR / "server.py"
    return jsonify({
        "running":     running,
        "pids":        pids,
        "installed":   mcp_server_file.exists(),
        "oracle_url":  env_vals.get("ORACLE_URL", ""),
        "server_path": str(mcp_server_file),
        "env_path":    str(MCP_ENV),
        "message":     ("MCP server running" if running else
                        "MCP server installed but stopped" if mcp_server_file.exists() else
                        "MCP server not installed — this is OPTIONAL. The MCP feature lets Claude Desktop "
                        "connect to your Oracle Fusion environment directly. The Reimagine Testing "
                        "dashboard works fully without it."),
    })


@app.route("/api/mcp/restart", methods=["POST"])
def mcp_restart():
    _stop_mcp()
    time.sleep(1)
    ok, msg = _start_mcp()
    return jsonify({"success": ok, "message": msg})


@app.route("/api/mcp/stop", methods=["POST"])
def mcp_stop():
    killed = _stop_mcp()
    return jsonify({"success": True, "message": "MCP server stopped", "killed": killed})


@app.route("/api/mcp/log")
def mcp_log():
    lines: list[str] = []
    if MCP_LOG_FILE.exists():
        try:
            lines = MCP_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]
        except Exception as e:
            lines = [f"Could not read log: {e}"]
    return jsonify({"lines": lines, "path": str(MCP_LOG_FILE)})


# ═══════════════════════════════════════════════════════════════════════════
# Routes — Oracle REST proxy (used by the API explorer page)
# ═══════════════════════════════════════════════════════════════════════════
@app.route("/api/oracle-call", methods=["POST"])
def oracle_call():
    if _req is None:
        return jsonify({"ok": False, "status": 0, "error": "requests library not installed"})
    body     = request.get_json(silent=True) or {}
    endpoint = body.get("endpoint", "")
    method   = body.get("method", "GET").upper()
    params   = body.get("params", {})
    payload  = body.get("payload", None)
    env_vals = read_env(ENV_FILE)

    oracle_url = env_vals.get("ORACLE_URL", "").rstrip("/")
    if not oracle_url:
        return jsonify({"ok": False, "status": 0, "error": "ORACLE_URL not configured"})

    user = env_vals.get("ORACLE_USERNAME", "")
    pw   = env_vals.get("ORACLE_PASSWORD", "")
    rest_base = env_vals.get("ORACLE_REST_BASE", "/fscmRestApi/resources/11.13.18.05").rstrip("/")
    creds = base64.b64encode(f"{user}:{pw}".encode()).decode()
    headers = {
        "Authorization": f"Basic {creds}",
        "Accept":        "application/json",
        "Content-Type":  "application/json",
    }
    url = f"{oracle_url}{rest_base}{endpoint}"
    try:
        if method == "POST":
            r = _req.post(url, headers=headers, json=payload, timeout=30, verify=False)
        else:
            r = _req.get(url, headers=headers, params=params, timeout=30, verify=False)
        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text[:2000] if r.text else "(empty response)"}
        return jsonify({
            "ok":     r.status_code in (200, 201),
            "status": r.status_code,
            "data":   data,
            "error":  None if r.status_code < 400 else (data.get("detail") if isinstance(data, dict) else f"HTTP {r.status_code}"),
        })
    except Exception as e:
        return jsonify({"ok": False, "status": 0, "error": str(e)})


# ═══════════════════════════════════════════════════════════════════════════
# Routes — Oracle Assistant chat (Claude with Oracle tools)
# ═══════════════════════════════════════════════════════════════════════════
@app.route("/api/execute", methods=["POST"])
def execute_assistant():
    if anthropic is None:
        return jsonify({"error": "anthropic library not installed — pip install anthropic"})
    body = request.get_json(silent=True) or {}
    query   = (body.get("query") or "").strip()
    history = body.get("history", [])
    direct  = bool(body.get("direct", False))

    env_vals = read_env(ENV_FILE)
    anth_key   = env_vals.get("ANTHROPIC_API_KEY", "")
    if not anth_key:
        return jsonify({"error": "ANTHROPIC_API_KEY not set. Add it in Configuration first."})
    if not query:
        return jsonify({"error": "No query provided"}), 400

    client = anthropic.Anthropic(api_key=anth_key)

    # Direct chat (no tools)
    if direct:
        try:
            resp = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=1024,
                messages=[{"role": "user", "content": query}],
            )
            text = " ".join(b.text for b in resp.content if hasattr(b, "text"))
            return jsonify({"response": text, "tool_calls": []})
        except Exception as e:
            return jsonify({"error": f"Claude API error: {str(e)[:200]}", "tool_calls": []})

    # Agentic chat with Oracle tools
    oracle_url = env_vals.get("ORACLE_URL", "").rstrip("/")
    if not oracle_url:
        return jsonify({"error": "ORACLE_URL not set. Add it in Configuration first."})

    user = env_vals.get("ORACLE_USERNAME", "")
    pw   = env_vals.get("ORACLE_PASSWORD", "")
    rest_base = env_vals.get("ORACLE_REST_BASE", "/fscmRestApi/resources/11.13.18.05").rstrip("/")
    creds = base64.b64encode(f"{user}:{pw}".encode()).decode()
    hdrs = {"Authorization": f"Basic {creds}", "Accept": "application/json", "Content-Type": "application/json"}
    api_base = f"{oracle_url}{rest_base}"

    def oget(path: str, params: dict | None = None) -> dict:
        try:
            r = _req.get(f"{api_base}{path}", headers=hdrs, params=params, timeout=20, verify=False)
            return r.json() if r.ok else {"error": f"HTTP {r.status_code}", "detail": r.text[:200]}
        except Exception as e:
            return {"error": str(e)}

    def opost(path: str, payload: dict) -> dict:
        try:
            r = _req.post(f"{api_base}{path}", headers=hdrs, json=payload, timeout=20, verify=False)
            return r.json() if r.ok else {"error": f"HTTP {r.status_code}", "detail": r.text[:200]}
        except Exception as e:
            return {"error": str(e)}

    tools = [
        {"name": "get_ap_invoices", "description": "Get AP invoices.",
         "input_schema": {"type": "object", "properties": {"invoice_number": {"type": "string"}, "limit": {"type": "integer", "default": 5}}}},
        {"name": "get_purchase_orders", "description": "Get purchase orders.",
         "input_schema": {"type": "object", "properties": {"status": {"type": "string"}, "limit": {"type": "integer", "default": 5}}}},
        {"name": "get_requisitions", "description": "Get purchase requisitions.",
         "input_schema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 5}}}},
        {"name": "get_gl_journals", "description": "Get GL journal batches.",
         "input_schema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 5}, "status": {"type": "string"}}}},
        {"name": "test_connection", "description": "Test Oracle Fusion connectivity.",
         "input_schema": {"type": "object", "properties": {}}},
    ]

    msgs = []
    for h in (history[-4:] if len(history) > 4 else history):
        content = h.get("content", "")
        if isinstance(content, str) and len(content) > 2000:
            content = content[:2000] + "...[truncated]"
        msgs.append({"role": h.get("role", "user"), "content": content})
    msgs.append({"role": "user", "content": query})

    tool_log: list[dict] = []
    try:
        for _ in range(5):
            resp = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=1024,
                system=(f"You are an Oracle Fusion ERP assistant. The Oracle Fusion URL is {oracle_url}. "
                        "Use the provided tools to query data. Present results clearly with key fields."),
                tools=tools,
                messages=msgs,
            )
            if resp.stop_reason == "end_turn":
                text = " ".join(b.text for b in resp.content if hasattr(b, "text"))
                return jsonify({"response": text, "tool_calls": tool_log})
            if resp.stop_reason != "tool_use":
                break
            msgs.append({"role": "assistant", "content": resp.content})
            tool_results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                name = block.name
                inp = block.input or {}
                if name == "get_ap_invoices":
                    p = {"limit": inp.get("limit", 5)}
                    if inp.get("invoice_number"):
                        p["q"] = f"InvoiceNumber={inp['invoice_number']}"
                    result = oget("/invoices", p)
                elif name == "get_purchase_orders":
                    p = {"limit": inp.get("limit", 5)}
                    if inp.get("status"):
                        p["q"] = f"OrderStatus={inp['status']}"
                    result = oget("/purchaseOrders", p)
                elif name == "get_requisitions":
                    result = oget("/purchaseRequisitions", {"limit": inp.get("limit", 5)})
                elif name == "get_gl_journals":
                    p = {"limit": inp.get("limit", 5)}
                    if inp.get("status"):
                        p["q"] = f"Status={inp['status']}"
                    result = oget("/journalBatches", p)
                elif name == "test_connection":
                    inv = oget("/invoices", {"limit": 1})
                    result = {"status": "ok" if "items" in inv else "error", "url": oracle_url}
                else:
                    result = {"error": f"Unknown tool: {name}"}

                items = result.get("items", []) if isinstance(result, dict) else []
                summary = (f"{len(items)} record(s)" if items
                           else f"Error: {result['error']}" if isinstance(result, dict) and result.get("error")
                           else json.dumps(result)[:120])
                tool_log.append({"tool": name, "input": inp, "summary": summary, "error": result.get("error") if isinstance(result, dict) else None})

                result_str = json.dumps(result)
                if len(result_str) > 8000:
                    if isinstance(result, dict) and "items" in result:
                        trimmed = result.copy()
                        trimmed["items"] = result["items"][:10]
                        trimmed["_truncated"] = True
                        result_str = json.dumps(trimmed)
                    else:
                        result_str = result_str[:8000] + "...[truncated]"
                tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": result_str})
            msgs.append({"role": "user", "content": tool_results})
        return jsonify({"response": "Maximum tool calls reached.", "tool_calls": tool_log})
    except Exception as e:
        return jsonify({"error": f"Execution error: {str(e)[:200]}", "tool_calls": tool_log})


# ═══════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    print()
    print("╔════════════════════════════════════════════════════════════╗")
    print("║  Reimagine Testing — unified server                        ║")
    print("╚════════════════════════════════════════════════════════════╝")
    print(f"  Base dir   : {BASE_DIR}")
    print(f"  Dashboard  : {DASHBOARD_FILE.name} ({'found' if DASHBOARD_FILE.exists() else 'MISSING'})")
    print(f"  Scripts    : {SCRIPTS_FILE.name} ({len(load_scripts())} scenarios)")
    print(f"  Env file   : {ENV_FILE.name} ({'found' if ENV_FILE.exists() else 'MISSING'})")
    print()
    print(f"  → http://{HOST}:{PORT}/")
    print()
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
