"""Command-line entry point for the E2E Bot.

Usage:
    python -m e2e_bot                          # interactive: prompts for tests
    python -m e2e_bot --tests UNIT-001         # one test
    python -m e2e_bot --tests UNIT-001,UNIT-002
    python -m e2e_bot --dry-run                # show plan, no browser
    python -m e2e_bot --headless               # invisible browser
    python -m e2e_bot --workbook custom.xlsx --sheet "My Tests"
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

# .env loader — optional, only if python-dotenv is installed
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from e2e_bot import __version__
from e2e_bot.runner import Runner
from e2e_bot.workbook import WorkbookReader, WorkbookError
from e2e_bot.report import write_report

DEFAULT_SHEET = "Unit Tests"
HERE = Path(__file__).resolve().parent.parent  # project root


def _setup_logging(verbose: bool):
    """Configure logging to never crash on unicode, AND deliver every line
    immediately to the parent process (no buffering).

    Why this matters: when the dashboard spawns this bot as a subprocess,
    Python's default block-buffered stdout means log lines pile up until
    the buffer fills (often megabytes) before flushing. The user sees
    nothing for minutes even though the bot is working. We force line
    buffering + per-line flush so each '[ N/M ] step' line appears
    immediately in the parent's output.
    """
    # Force line-buffered stdout for live streaming to the dashboard. This
    # is the single most important line in this function — without it, the
    # parent process won't see any log output until the bot finishes.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, TypeError):
        # Older Python — try without line_buffering
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    # SafeStreamHandler — unicode-safe + flushes after every line
    class SafeStreamHandler(logging.StreamHandler):
        def emit(self, record):
            try:
                super().emit(record)
            except UnicodeEncodeError:
                try:
                    msg = self.format(record)
                    enc = getattr(self.stream, "encoding", "ascii") or "ascii"
                    safe = msg.encode(enc, errors="replace").decode(enc, errors="replace")
                    self.stream.write(safe + self.terminator)
                except Exception:
                    self.handleError(record)
            # ALWAYS flush — without this, log lines stick in the buffer
            # while the bot runs and the dashboard sees nothing.
            try:
                self.flush()
            except Exception:
                pass

    handler = SafeStreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s"))

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(handler)


def _parse_args():
    p = argparse.ArgumentParser(
        prog="e2e_bot",
        description="Oracle ERP Fusion E2E test automation.",
    )
    p.add_argument("--workbook", default=None,
                   help="Path to Excel workbook (default: auto-detect in current folder)")
    p.add_argument("--sheet", default=DEFAULT_SHEET,
                   help=f"Worksheet name (default: '{DEFAULT_SHEET}')")
    p.add_argument("--tests", default=None,
                   help="Comma-separated test IDs to run (e.g. UNIT-001,UNIT-002). "
                        "If omitted, runs ALL tests in the sheet.")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the execution plan but don't open a browser")
    p.add_argument("--headless", action="store_true",
                   help="Run browser without a visible window (default: visible)")
    p.add_argument("--no-browser", action="store_true",
                   help="Walk through all parseable steps and mark them PASS without "
                        "opening a browser. Useful for confirming the dashboard pipeline "
                        "end-to-end before you have Oracle credentials wired up. "
                        "Note: NOTE rows still skip; unparseable rows still FAIL.")
    p.add_argument("--timeout", type=int, default=30,
                   help="Default per-step timeout in seconds (default: 30)")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Enable debug-level logging")
    p.add_argument("--out-json", default=None,
                   help="Also write per-test results as JSON to this path "
                        "(for dashboard integration)")
    p.add_argument("--version", action="version", version=f"e2e_bot {__version__}")
    return p.parse_args()


def _autodetect_workbook() -> tuple[Path | None, list[Path]]:
    """Find .xlsx files in CWD. Returns (selected, all_candidates).

    Rules:
      - One .xlsx file → use it
      - Multiple .xlsx files → return None for selected, list all candidates
        (caller will fail loud with the list, not pick arbitrarily)
      - No .xlsx files → return None for both
    """
    cwd = Path.cwd()
    matches = sorted(cwd.glob("*.xlsx"))
    matches = [m for m in matches if not m.name.startswith("~$")]
    if len(matches) == 1:
        return matches[0], matches
    return None, matches


def _resolve_workbook(arg_path: str | None) -> Path:
    if arg_path:
        wb = Path(arg_path).resolve()
        if not wb.exists():
            raise SystemExit(
                f"ERROR: Workbook not found: {wb}\n"
                f"       Pass --workbook with a path that actually exists, "
                f"or set EXCEL_FILE_PATH in your .env file."
            )
        return wb
    auto, all_candidates = _autodetect_workbook()
    if auto is not None:
        print(f"Using workbook (auto-detected, one .xlsx found): {auto.name}")
        return auto
    if len(all_candidates) > 1:
        # Multiple .xlsx files in the folder — refuse to guess. List them so
        # the user can pick. This is the most common cause of "wrong workbook"
        # errors that send people in circles.
        names = "\n".join(f"         - {p.name}" for p in all_candidates)
        raise SystemExit(
            f"ERROR: Multiple .xlsx files in {Path.cwd()}:\n"
            f"{names}\n\n"
            f"       The bot will not guess which one to use. Either:\n"
            f"         1. Delete the ones you don't want, OR\n"
            f"         2. Pass --workbook \"<exact filename>\", OR\n"
            f"         3. Set EXCEL_FILE_PATH=<exact path> in .env\n"
            f"\n"
            f"       (If this came from the dashboard's Execute button, the\n"
            f"        dashboard's banner now shows which workbook is active —\n"
            f"        update EXCEL_FILE_PATH in your .env to match.)"
        )
    raise SystemExit(
        f"ERROR: No .xlsx file found in {Path.cwd()}\n"
        f"       Place your Excel workbook in this folder, or pass "
        f"--workbook \"<path>\"."
    )


def _simulate_run(scenarios):
    """No-browser simulation. Walks each scenario, marks each parseable step
    as PASS, NOTE rows as SKIPPED, unparseable rows as FAIL. Produces the
    same ScenarioResult shape as the real Runner so the report + dashboard
    pickup work identically.
    """
    from datetime import datetime
    from e2e_bot.runner import ScenarioResult, StepOutcome

    results = []
    for scn in scenarios:
        started = datetime.now()
        step_outcomes = []
        all_passed = True
        for i, step in enumerate(scn.steps, start=1):
            if step.is_note:
                passed = True
                detail = f"NOTE row — bot skips: {step.target[:60]}"
            elif step.is_unparseable:
                passed = False
                detail = f"Step not recognised: {step.raw[:80]}"
                all_passed = False
            else:
                passed = True
                detail = (f"[{step.tag}] parsed: target='{step.target or step.arg}'"
                          f"{', value=' + repr(step.value) if step.value else ''}"
                          f"{', line=' + str(step.line_index) if step.line_index else ''}"
                          f" (no-browser simulation)")
            step_outcomes.append(StepOutcome(
                step_index=i, tag=step.tag, target=step.target,
                value=step.value, raw=step.raw, passed=passed,
                detail=detail, elapsed_s=0.01,
            ))
        ended = datetime.now()
        results.append(ScenarioResult(
            id=scn.id, title=scn.title,
            status="PASS" if all_passed else "FAIL",
            detail="No-browser walkthrough" + ("" if all_passed else " (some steps unrecognised)"),
            started_at=started.isoformat(), ended_at=ended.isoformat(),
            elapsed_s=(ended - started).total_seconds(),
            steps=step_outcomes,
        ))
    return results


def main() -> int:
    args = _parse_args()
    _setup_logging(args.verbose)
    log = logging.getLogger("e2e_bot.cli")

    log.info(f"E2E Bot v{__version__}")

    # 1. Load workbook
    wb_path = _resolve_workbook(args.workbook)
    try:
        reader = WorkbookReader(wb_path, args.sheet)
        scenarios = reader.load()
    except WorkbookError as e:
        log.error(f"Workbook error: {e}")
        return 2

    log.info(f"Loaded {len(scenarios)} scenarios from sheet '{args.sheet}'")
    available_ids = [s.id for s in scenarios]

    # 2. Filter test IDs if requested
    if args.tests:
        wanted = {tid.strip().upper() for tid in args.tests.split(",")}
        scenarios = [s for s in scenarios if s.id.upper() in wanted]
        missing = wanted - {s.id.upper() for s in scenarios}
        if missing:
            log.warning(f"Test IDs not found in workbook: {', '.join(sorted(missing))}")
            log.warning(f"Available IDs in '{wb_path.name}' / sheet '{args.sheet}':")
            for chunk_start in range(0, len(available_ids), 8):
                chunk = available_ids[chunk_start:chunk_start + 8]
                log.warning(f"    {', '.join(chunk)}")
            log.warning("--> You're probably pointing at the wrong workbook OR the wrong sheet.")
            log.warning(f"  Workbook in use: {wb_path}")
            log.warning(f"  Sheet in use:    '{args.sheet}'")
        if not scenarios:
            log.error("No matching test IDs to run. See available IDs above.")
            return 2

    log.info(f"Will execute {len(scenarios)} scenario(s): "
             f"{', '.join(s.id for s in scenarios)}")

    # 3. Dry-run path
    if args.dry_run:
        print("\n" + "=" * 70)
        print("DRY RUN — execution plan only, no browser")
        print("=" * 70)
        for scn in scenarios:
            print(f"\nScenario {scn.id}: {scn.title}")
            print(f"  Module:      {scn.module}")
            print(f"  Steps:       {len(scn.steps)}")
            for i, step in enumerate(scn.steps, 1):
                marker = "?" if step.is_unparseable else "✓"
                display_target = step.target or step.arg or "(empty)"
                print(f"    {marker} {i:2}. [{step.tag}] {display_target[:80]}"
                      f"{(' = ' + step.value[:30]) if step.value else ''}")
            if scn.test_data:
                print(f"  Test data:   {len(scn.test_data)} keys: "
                      f"{', '.join(list(scn.test_data.keys())[:5])}"
                      f"{'...' if len(scn.test_data) > 5 else ''}")
        total_steps = sum(len(s.steps) for s in scenarios)
        print(f"\nTotal: {len(scenarios)} scenario(s), {total_steps} step(s).")
        print("Dry run complete. Re-run without --dry-run to execute.\n")
        return 0

    # 4. Real run — or simulated walkthrough if --no-browser
    if args.no_browser:
        log.info("Running in --no-browser mode: parsing steps only, no Selenium.")
        results = _simulate_run(scenarios)
    else:
        runner = Runner(
            scenarios=scenarios,
            headless=args.headless,
            default_timeout=args.timeout,
        )
        results = runner.run_all()

    # 5. Write HTML report
    report_path = write_report(results, run_root=HERE / "reports")
    log.info(f"Report written: {report_path}")

    # 6. Optional JSON output (dashboard integration)
    if args.out_json:
        out = Path(args.out_json).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps([r.to_dict() for r in results], indent=2),
                       encoding="utf-8")
        log.info(f"JSON results written: {out}")

    # 7. Summary
    passed = sum(1 for r in results if r.status == "PASS")
    failed = sum(1 for r in results if r.status == "FAIL")
    skipped = sum(1 for r in results if r.status == "SKIPPED")
    blocked = sum(1 for r in results if r.status == "BLOCKED")
    total = len(results)
    print()
    print("=" * 70)
    print(f"RESULT: {passed}/{total} passed, {failed} failed, "
          f"{skipped} skipped, {blocked} blocked")
    print(f"Report: file:///{report_path.as_posix()}")
    print("=" * 70)
    return 0 if failed == 0 and blocked == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
