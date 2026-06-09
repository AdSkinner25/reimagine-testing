"""Prerequisites checker.

Inspects each scenario's steps and returns a list of any blockers BEFORE
the browser opens. The runner uses this to skip cleanly instead of failing
half-way through.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from e2e_bot.workbook import Scenario
from e2e_bot.env_resolve import env

log = logging.getLogger("e2e_bot.prerequisites")


@dataclass
class PrereqIssue:
    """One missing prerequisite for a scenario."""
    kind: str          # "role", "api-cred", "test-data", "dependency"
    detail: str        # Human-readable description
    fix_hint: str      # What the user should do to fix it


def check_scenario(
    scn: Scenario,
    passed_so_far: set[str],
    test_data_dir: Path,
) -> list[PrereqIssue]:
    """Return a list of prerequisite issues for this scenario.

    `passed_so_far` is the set of scenario IDs that have already passed
    in the current run — used for dependency checks.
    `test_data_dir` is the folder where [UPLOAD] files are expected.
    """
    issues: list[PrereqIssue] = []

    # Dependency check disabled — the bot now always tries to run the
    # scenario regardless of whether its dependencies passed first. If
    # the user picked a single scenario, they want it run.

    # ── Role switch: required env vars ───────────────────────────────────
    for step in scn.steps:
        if step.tag == "ROLE SWITCH":
            role = step.arg or step.target
            if not role:
                issues.append(PrereqIssue(
                    kind="role",
                    detail="[ROLE SWITCH:] step is missing a role name.",
                    fix_hint="Fix the step text to include the role, e.g. [ROLE SWITCH: AP Manager].",
                ))
                continue
            # Look for ORACLE_USERNAME_<ROLE_UPPER> and _PASSWORD
            role_key = role.upper().replace(" ", "_").replace("-", "_")
            user_var = f"ORACLE_USERNAME_{role_key}"
            pass_var = f"ORACLE_PASSWORD_{role_key}"
            if not os.getenv(user_var):
                issues.append(PrereqIssue(
                    kind="role",
                    detail=f"Role switch to '{role}' requested but ${user_var} is not set.",
                    fix_hint=f"Add {user_var}=<oracle user> to your .env",
                ))
            if not os.getenv(pass_var):
                issues.append(PrereqIssue(
                    kind="role",
                    detail=f"Role switch to '{role}' requested but ${pass_var} is not set.",
                    fix_hint=f"Add {pass_var}=<oracle password> to your .env",
                ))

        # ── API-POST: requires same Oracle creds + REST base ────────────
        if step.tag == "API-POST":
            if not env("ORACLE_BASE_URL"):
                issues.append(PrereqIssue(
                    kind="api-cred",
                    detail="API-POST step requires $ORACLE_BASE_URL to be set.",
                    fix_hint="Add ORACLE_BASE_URL=https://<pod>.fa.<region>.oraclecloud.com to .env",
                ))
            if not os.getenv("ORACLE_USERNAME"):
                issues.append(PrereqIssue(
                    kind="api-cred",
                    detail="API-POST step requires $ORACLE_USERNAME to be set.",
                    fix_hint="Add ORACLE_USERNAME=... to .env",
                ))

        # ── UPLOAD: file must exist in test_data/ ───────────────────────
        if step.tag == "UPLOAD":
            filename = step.value
            if not filename:
                issues.append(PrereqIssue(
                    kind="test-data",
                    detail="[UPLOAD] step is missing a filename.",
                    fix_hint="Fix step text, e.g. [UPLOAD] Attachment — file 'invoice.pdf'",
                ))
                continue
            file_path = test_data_dir / filename
            if not file_path.exists():
                issues.append(PrereqIssue(
                    kind="test-data",
                    detail=f"Upload file '{filename}' not found.",
                    fix_hint=f"Place the file at: {file_path}",
                ))

    return issues
