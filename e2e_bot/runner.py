"""Runner — orchestrates per-test execution.

Responsibilities:
  • Open the browser once
  • Log in via IDCS
  • For each scenario:
      - Check prerequisites (skip cleanly if not met)
      - Check for duplicates (skip cleanly if exists)
      - Execute each step
      - On failure: capture screenshot + DOM snapshot
  • Collect results, hand them to the reporter
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from e2e_bot.workbook import Scenario
from e2e_bot.steps import Step
from e2e_bot.prerequisites import check_scenario
from e2e_bot.executor import ExecCtx, execute_step, StepResult
from e2e_bot.driver import build_driver
from e2e_bot.env_resolve import env
from e2e_bot.oracle_ui import OracleUI

log = logging.getLogger("e2e_bot.runner")

# Delay (in seconds) inserted between consecutive steps of every scenario.
# Override with the STEP_DELAY_SECONDS environment variable if needed.
try:
    STEP_DELAY_SECONDS = float(os.environ.get("STEP_DELAY_SECONDS", "10"))
except (TypeError, ValueError):
    STEP_DELAY_SECONDS = 10.0


@dataclass
class StepOutcome:
    step_index: int
    tag: str
    target: str
    value: str
    raw: str
    passed: bool
    detail: str = ""
    screenshot: str = ""
    snapshot_html: str = ""
    elapsed_s: float = 0.0

    def to_dict(self) -> dict:
        return {
            "step_index":    self.step_index,
            "tag":           self.tag,
            "target":        self.target,
            "value":         self.value,
            "raw":           self.raw,
            "passed":        self.passed,
            "detail":        self.detail,
            "screenshot":    self.screenshot,
            "snapshot_html": self.snapshot_html,
            "elapsed_s":     round(self.elapsed_s, 2),
        }


@dataclass
class ScenarioResult:
    id: str
    title: str
    status: str          # PASS | FAIL | SKIPPED | BLOCKED
    detail: str = ""
    skip_reason: str = ""
    started_at: str = ""
    ended_at: str = ""
    elapsed_s: float = 0.0
    steps: list[StepOutcome] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id":          self.id,
            "title":       self.title,
            "status":      self.status,
            "detail":      self.detail,
            "skip_reason": self.skip_reason,
            "started_at":  self.started_at,
            "ended_at":    self.ended_at,
            "elapsed_s":   round(self.elapsed_s, 2),
            "steps":       [s.to_dict() for s in self.steps],
        }


class Runner:
    def __init__(self, scenarios: list[Scenario], headless: bool = False,
                 default_timeout: int = 30):
        self.scenarios = scenarios
        self.headless = headless
        self.default_timeout = default_timeout
        # Project layout for evidence
        self.project_root = Path(__file__).resolve().parent.parent
        self.reports_dir = self.project_root / "reports"
        # Save screenshots at the project root level so the dashboard's
        # /screenshots/<file> route can serve them directly. The report
        # generator references them with relative paths.
        self.screenshots_dir = self.project_root / "screenshots"
        self.snapshots_dir = self.reports_dir / "snapshots"
        self.test_data_dir = self.project_root / "test_data"
        for d in (self.reports_dir, self.screenshots_dir, self.snapshots_dir,
                  self.test_data_dir):
            d.mkdir(parents=True, exist_ok=True)

    def run_all(self) -> list[ScenarioResult]:
        # 1. Open browser, log in
        try:
            driver = build_driver(
                headless=self.headless,
                download_dir=self.test_data_dir / "downloads",
                page_load_timeout=self.default_timeout * 2,
            )
        except Exception as e:
            # Cannot run anything — return all-BLOCKED
            log.exception("Could not start the browser")
            return [
                ScenarioResult(
                    id=s.id, title=s.title, status="BLOCKED",
                    detail=f"Browser failed to start: {e}",
                )
                for s in self.scenarios
            ]

        ui = OracleUI(driver, default_timeout=self.default_timeout)
        results: list[ScenarioResult] = []
        passed_so_far: set[str] = set()

        try:
            from e2e_bot.auth import login_idcs, AuthError
            base_url = env("ORACLE_BASE_URL")
            user = env("ORACLE_USERNAME")
            pw = env("ORACLE_PASSWORD")
            try:
                login_idcs(driver, base_url, user, pw, timeout=self.default_timeout * 2)
            except AuthError as e:
                # Build a diagnostic block so the user can verify what creds
                # the bot actually loaded. Password masked.
                masked_pw = (pw[0] + "*" * (len(pw) - 2) + pw[-1]) if pw and len(pw) > 2 else "(not set)"
                cred_info = (
                    f"\n\n=== Credentials the bot used ===\n"
                    f"  URL:      {base_url or '(not set)'}\n"
                    f"  Username: {user or '(not set)'}\n"
                    f"  Password: {masked_pw}  ({len(pw) if pw else 0} chars)\n"
                    f"  Source:   .env (ORACLE_BASE_URL / ORACLE_URL alias)\n"
                    f"\nIf any of these is wrong, fix in dashboard Configuration "
                    f"or .env, then re-run.\n"
                )
                log.error(f"Login failed: {e}{cred_info}")
                for s in self.scenarios:
                    results.append(ScenarioResult(
                        id=s.id, title=s.title, status="BLOCKED",
                        detail=f"Login failed: {e}{cred_info}",
                    ))
                return results

            # 2. Each scenario
            for scn in self.scenarios:
                result = self._run_one(scn, driver, ui, passed_so_far)
                results.append(result)
                if result.status == "PASS":
                    passed_so_far.add(scn.id.upper())

            return results
        finally:
            try:
                driver.quit()
            except Exception:
                pass

    def _run_one(self, scn: Scenario, driver, ui: OracleUI,
                 passed_so_far: set[str]) -> ScenarioResult:
        log.info(f"\n────── {scn.id}: {scn.title} ──────")
        started = datetime.now()

        # ── Prerequisites ──────────────────────────────────────────────
        # We DON'T skip the scenario on prereq issues anymore. Just log them
        # as warnings and run anyway. The user picked this scenario; they
        # want it run. The bot will fail naturally if something's truly missing.
        issues = check_scenario(scn, passed_so_far, self.test_data_dir)
        if issues:
            reasons = "; ".join(f"{i.kind}: {i.detail}" for i in issues)
            log.warning(f"{scn.id} has prereq issues but running anyway: {reasons}")

        # ── Execute steps ──────────────────────────────────────────────
        # Build a layered parameter store so field values are parameterised
        # (workbook Test Data + raw cell + any PARAMS_FILE), decoupled from
        # the step text. test_data is still passed for backward compatibility.
        from e2e_bot.parameters import build_store
        param_store = build_store(
            test_data=dict(scn.test_data),
            param_text=getattr(scn, "test_data_raw", "") or "",
        )

        ctx = ExecCtx(
            driver=driver, ui=ui,
            test_data=dict(scn.test_data),
            test_data_dir=self.test_data_dir,
            base_url=env("ORACLE_BASE_URL"),
            timeout=self.default_timeout,
            params=param_store,
        )

        step_outcomes: list[StepOutcome] = []
        scenario_status = "PASS"
        blocker_hit = False

        for i, step in enumerate(scn.steps, start=1):
            if blocker_hit:
                # A blocker stopped the scenario — mark remaining steps as skipped
                step_outcomes.append(StepOutcome(
                    step_index=i, tag=step.tag, target=step.target,
                    value=step.value, raw=step.raw,
                    passed=False,
                    detail="Skipped — earlier blocker stopped the scenario",
                    screenshot="", snapshot_html="", elapsed_s=0.0,
                ))
                continue

            log.info(f"  [{i:2}/{len(scn.steps)}] {step.tag}: {step.target[:80]}"
                     f"{(' = ' + step.value[:40]) if step.value else ''}")
            # Force flush so the user sees progress in the terminal in real time
            for h in logging.getLogger().handlers:
                try: h.flush()
                except Exception: pass
            t0 = time.time()
            result: StepResult = execute_step(step, ctx)
            elapsed = time.time() - t0

            # Capture a screenshot after every step (pass OR fail) so the
            # dashboard can show what happened at each step. Skip for NOTE
            # rows (no browser action taken).
            shot = ""
            snap = ""
            if not step.is_note:
                shot = self._capture_screenshot(driver, scn.id, i)
            # Only save the full DOM snapshot on failure — they're large.
            if not result.passed:
                snap = self._capture_snapshot(driver, scn.id, i)
                scenario_status = "FAIL"

            outcome = StepOutcome(
                step_index=i,
                tag=step.tag,
                target=step.target,
                value=step.value,
                raw=step.raw,
                passed=result.passed,
                detail=result.detail,
                screenshot=shot,
                snapshot_html=snap,
                elapsed_s=elapsed,
            )
            step_outcomes.append(outcome)

            marker = "✓" if result.passed else "✗"
            log.info(f"  {marker} {result.detail}")
            if shot:
                log.info(f"    [shot] {shot}")
            if not result.passed and snap:
                log.info(f"    [dom] {snap}")

            # If this was a blocker (browser dead, session lost), stop trying
            # — all subsequent steps will fail anyway.
            if getattr(result, "blocker", False):
                log.error(f"  BLOCKER hit — stopping scenario {scn.id} early.")
                blocker_hit = True
                scenario_status = "FAIL"

            # Pause between steps so each step is spaced out. Skip the wait
            # after the final step and whenever a blocker has been hit (the
            # remaining steps are skipped, not executed).
            if STEP_DELAY_SECONDS > 0 and not blocker_hit and i < len(scn.steps):
                log.info(f"  … waiting {STEP_DELAY_SECONDS:g}s before next step")
                for h in logging.getLogger().handlers:
                    try: h.flush()
                    except Exception: pass
                time.sleep(STEP_DELAY_SECONDS)

        ended = datetime.now()
        return ScenarioResult(
            id=scn.id, title=scn.title, status=scenario_status,
            started_at=started.isoformat(),
            ended_at=ended.isoformat(),
            elapsed_s=(ended - started).total_seconds(),
            steps=step_outcomes,
        )

    def _capture_screenshot(self, driver, scn_id: str, step_idx: int) -> str:
        """Save a screenshot to project/screenshots/. Returns just the filename
        so the dashboard can serve it via /screenshots/<filename>."""
        ts = int(datetime.now().timestamp() * 1000)
        filename = f"{scn_id}-step{step_idx:02d}-{ts}.png"
        path = self.screenshots_dir / filename
        try:
            driver.save_screenshot(str(path))
            return filename
        except Exception as e:
            log.warning(f"Could not save screenshot: {e}")
            return ""

    def _capture_snapshot(self, driver, scn_id: str, step_idx: int) -> str:
        ts = int(datetime.now().timestamp() * 1000)
        filename = f"{scn_id}-step{step_idx:02d}-{ts}.html"
        path = self.snapshots_dir / filename
        try:
            html = driver.page_source
            path.write_text(html, encoding="utf-8")
            return str(path.relative_to(self.reports_dir).as_posix())
        except Exception as e:
            log.warning(f"Could not save HTML snapshot: {e}")
            return ""
