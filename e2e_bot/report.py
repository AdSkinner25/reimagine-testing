"""HTML report generator.

Produces a single self-contained file in reports/run-<timestamp>.html. The
report shows per-scenario pass/fail, step-by-step detail, and links to
screenshots + DOM snapshots for failures.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from html import escape
from pathlib import Path

log = logging.getLogger("e2e_bot.report")


REPORT_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>E2E Bot — Run Report — {ts}</title>
<style>
*,*::before,*::after{box-sizing:border-box}
body{margin:0;font-family:-apple-system,Segoe UI,Inter,system-ui,Arial,sans-serif;background:#f6f7f9;color:#222;}
.hero{background:#fff;border-bottom:4px solid #86BC25;padding:18px 26px;}
.hero h1{margin:0 0 6px;font-size:20px;}
.hero .meta{font-size:12px;color:#666;}
.summary{display:flex;gap:14px;padding:16px 26px;flex-wrap:wrap;}
.kpi{background:#fff;border:1px solid #e5e5e5;border-radius:6px;padding:10px 16px;min-width:90px;}
.kpi-label{font-size:10px;font-weight:700;text-transform:uppercase;color:#888;letter-spacing:1px;}
.kpi-value{font-size:24px;font-weight:700;margin-top:2px;}
.kpi.pass .kpi-value{color:#3d6b11;}
.kpi.fail .kpi-value{color:#9a1c14;}
.kpi.skip .kpi-value{color:#7a5500;}
.kpi.block .kpi-value{color:#444;}
.scn{background:#fff;border:1px solid #e5e5e5;border-radius:6px;margin:0 26px 16px;}
.scn-head{padding:14px 18px;display:flex;align-items:center;gap:14px;border-bottom:1px solid #eee;cursor:pointer;}
.scn-head .scn-id{font-family:Menlo,Consolas,monospace;font-size:12px;color:#666;}
.scn-head .scn-title{font-weight:600;flex:1;}
.scn-head .pill{padding:3px 10px;border-radius:12px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.5px;}
.pill.pass{background:#dbf0c0;color:#3d6b11;}
.pill.fail{background:#fbd5d2;color:#9a1c14;}
.pill.skip{background:#fdebbc;color:#7a5500;}
.pill.block{background:#dedede;color:#333;}
.scn-body{padding:0 18px 14px;display:none;}
.scn.open .scn-body{display:block;}
.scn-meta{font-size:12px;color:#555;margin-top:8px;}
.scn-meta b{font-weight:600;color:#222;}
.steps{margin-top:10px;border-collapse:collapse;width:100%;font-size:12px;}
.steps th{text-align:left;padding:6px 8px;background:#f7f7f9;border-bottom:1px solid #e5e5e5;font-weight:700;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:#777;}
.steps td{padding:6px 8px;border-bottom:1px solid #f0f0f0;vertical-align:top;}
.steps tr.row-fail{background:#fff8f7;}
.tag{display:inline-block;padding:1px 6px;border-radius:3px;font-family:Menlo,Consolas,monospace;font-size:10px;background:#eef;color:#335;}
.target{font-family:Menlo,Consolas,monospace;font-size:11px;color:#222;}
.val{font-family:Menlo,Consolas,monospace;font-size:11px;color:#666;}
.outcome.pass{color:#3d6b11;font-weight:600;}
.outcome.fail{color:#9a1c14;font-weight:600;}
.detail{color:#666;font-size:11px;}
.shot-link{color:#0066cc;font-family:Menlo,Consolas,monospace;font-size:10px;text-decoration:none;border:1px solid #cfdcef;padding:1px 5px;border-radius:3px;margin-right:4px;}
.shot-link:hover{background:#f3f7fb;}
.skip-detail{font-size:12px;color:#7a5500;padding:8px;background:#fff8e6;border-radius:4px;margin-top:8px;}
.fail-summary{font-size:12px;color:#9a1c14;padding:8px;background:#fdecea;border-radius:4px;margin-top:8px;}
</style>
</head>
<body>

<div class="hero">
  <h1>E2E Bot — Run Report</h1>
  <div class="meta">Generated: {ts} · {n_scenarios} scenarios · {n_steps} steps</div>
</div>

<div class="summary">
  <div class="kpi pass"><div class="kpi-label">Passed</div><div class="kpi-value">{n_pass}</div></div>
  <div class="kpi fail"><div class="kpi-label">Failed</div><div class="kpi-value">{n_fail}</div></div>
  <div class="kpi skip"><div class="kpi-label">Skipped</div><div class="kpi-value">{n_skip}</div></div>
  <div class="kpi block"><div class="kpi-label">Blocked</div><div class="kpi-value">{n_block}</div></div>
  <div class="kpi"><div class="kpi-label">Pass rate</div><div class="kpi-value">{pass_rate}%</div></div>
</div>

{scenarios_html}

<script>
document.querySelectorAll('.scn-head').forEach(h => {{
  h.addEventListener('click', () => h.parentElement.classList.toggle('open'));
}});
// Auto-expand failed scenarios so the user sees them first
document.querySelectorAll('.scn').forEach(s => {{
  if (s.dataset.status === 'FAIL' || s.dataset.status === 'BLOCKED') s.classList.add('open');
}});
</script>
</body>
</html>
"""


def write_report(results: list, run_root: Path) -> Path:
    """Generate the HTML report and return its path."""
    run_root = Path(run_root)
    run_root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = run_root / f"run-{ts}.html"

    n_pass = sum(1 for r in results if r.status == "PASS")
    n_fail = sum(1 for r in results if r.status == "FAIL")
    n_skip = sum(1 for r in results if r.status == "SKIPPED")
    n_block = sum(1 for r in results if r.status == "BLOCKED")
    n_total = len(results)
    n_steps = sum(len(r.steps) for r in results)
    pass_rate = round(100 * n_pass / n_total) if n_total else 0

    scenarios_html = "\n".join(_render_scenario(r) for r in results)

    html = REPORT_TEMPLATE \
        .replace("{ts}", escape(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))) \
        .replace("{n_scenarios}", str(n_total)) \
        .replace("{n_steps}", str(n_steps)) \
        .replace("{n_pass}", str(n_pass)) \
        .replace("{n_fail}", str(n_fail)) \
        .replace("{n_skip}", str(n_skip)) \
        .replace("{n_block}", str(n_block)) \
        .replace("{pass_rate}", str(pass_rate)) \
        .replace("{scenarios_html}", scenarios_html)

    out.write_text(html, encoding="utf-8")
    return out


def _render_scenario(r) -> str:
    status_class = {"PASS": "pass", "FAIL": "fail", "SKIPPED": "skip", "BLOCKED": "block"}.get(r.status, "block")
    head = f'''
    <div class="scn" data-status="{escape(r.status)}">
      <div class="scn-head">
        <span class="scn-id">{escape(r.id)}</span>
        <span class="scn-title">{escape(r.title)}</span>
        <span class="pill {status_class}">{escape(r.status)}</span>
      </div>
      <div class="scn-body">'''

    body_parts = [head]

    if r.elapsed_s:
        body_parts.append(f'<div class="scn-meta"><b>Duration:</b> {r.elapsed_s:.1f}s · '
                          f'<b>Steps:</b> {len(r.steps)}</div>')

    if r.status == "SKIPPED":
        body_parts.append(f'<div class="skip-detail">{escape(r.skip_reason)}</div>')

    if r.status == "BLOCKED":
        body_parts.append(f'<div class="fail-summary">{escape(r.detail or "Blocked")}</div>')

    if r.steps:
        body_parts.append('<table class="steps">'
                          '<tr><th>#</th><th>Tag</th><th>Target</th><th>Value</th>'
                          '<th>Outcome</th><th>Detail</th><th>Evidence</th></tr>')
        for s in r.steps:
            row_class = "row-fail" if not s.passed else ""
            shots = ""
            if s.screenshot:
                shots += f'<a class="shot-link" href="{escape(s.screenshot)}" target="_blank">📸 png</a>'
            if s.snapshot_html:
                shots += f'<a class="shot-link" href="{escape(s.snapshot_html)}" target="_blank">📄 html</a>'
            body_parts.append(
                f'<tr class="{row_class}">'
                f'<td>{s.step_index:02d}</td>'
                f'<td><span class="tag">{escape(s.tag)}</span></td>'
                f'<td><span class="target">{escape(s.target)}</span></td>'
                f'<td><span class="val">{escape(s.value)}</span></td>'
                f'<td class="outcome {"pass" if s.passed else "fail"}">'
                f'{"✓ PASS" if s.passed else "✗ FAIL"}</td>'
                f'<td><span class="detail">{escape(s.detail)}</span></td>'
                f'<td>{shots}</td>'
                f'</tr>'
            )
        body_parts.append('</table>')

    body_parts.append('</div></div>')
    return "\n".join(body_parts)
