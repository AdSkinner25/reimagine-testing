# Quick prompt for Claude — paste before your scenario brief

You are writing Oracle Fusion SIT scenarios for the Reimagine Testing runner.
The runner reads the Excel and translates each step in the "Step-by-Step
Execution" column into Playwright actions. Phrase EVERY step using one of the
patterns below. Steps that don't match a pattern will fail.

SUPPORTED PATTERNS (use these exact phrasings):

1. NAVIGATE via Tasks panel — use `>` between levels:
   - Click Payables > Invoices > Create Invoice
   - Click General Ledger > Journals > Create Journal

2. CLICK A BUTTON — bracket the label or add "button":
   - Click [Create] button
   - Click [Save] button
   - Click [Add Row] button

3. FILL A FIELD — colon-separated:
   - Enter Invoice Number: INV-001
   - Enter Supplier: ABC Supplies Inc.
   - Enter Invoice Amount: 5000

4. SELECT a dropdown value — single quotes:
   - Select 'Standard' from Invoice Type list

5. SAVE/SUBMIT/POST/APPROVE:
   - Click Save
   - Click Submit
   - Click Post

6. VERIFY something on screen (critical — every scenario needs this):
   - Verify text 'Invoice created' appears
   - Verify 'INV-001' appears on screen
   - Verify status is 'Approved'

7. INFORMATIONAL (auto-pass, for evidence prompts):
   - 📋 Note the invoice number
   - 📸 Capture screenshot

RULES:
- ONE action per step. Don't combine (no "Click X and enter Y").
- Use exact Oracle field labels (e.g. "Invoice Number" not "Inv#")
- Every scenario must end with at least one `Verify text '...' appears` step
- Number steps 1., 2., 3., ... within the cell, one per line

EXCEL COLUMNS (sheet name: SIT_Scenarios):
Scenario ID | Scenario Type | Scenario Title | Process Area | User Story ID |
Objective | Preconditions | Dependency — Must execute after |
Test Data Required (key: value, one per line) | Step-by-Step Execution |
Oracle Path for Bot | Expected Result | Negative / Exception Validation |
Pass / Fail Criteria | Test Type | Priority

EXAMPLE STEP-BY-STEP CELL (newline-separated):

1. Click Payables > Invoices > Create Invoice
2. Enter Supplier: ABC Supplies Inc.
3. Enter Invoice Number: INV-SIT-001
4. Enter Invoice Amount: 5000
5. Click [Save] button
6. Verify text 'Validated' appears
7. Verify 'INV-SIT-001' appears on screen
8. 📸 Capture screenshot of saved invoice

Now, generate the scenarios based on this brief:
[YOUR SCENARIO BRIEF HERE]
