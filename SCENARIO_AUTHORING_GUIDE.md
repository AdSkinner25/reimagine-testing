# Scenario Authoring Guide

How to write Excel test scenarios that the e2e_bot can execute.

## Quick reference

Each scenario is one row in your Excel workbook. The `Step-by-Step Execution` column holds the actions, **one step per line**, using the colon syntax below.

```
click:button[Create]                       # click a button by its label
click:grid-icon                            # click the Navigator (☰) icon
navigate:Payables                          # open a module in the Navigator
navigate:Invoices                          # drill into a sub-item
enter:field[Invoice Number] = INV-001      # type a value into a labelled field
enter:field[Lines.Amount] = 5000           # field in a line/row table
select:dropdown[ABC Supplies Inc.]         # pick an option from the focused dropdown
verify:text[Saved] appears                 # assert text is visible on the page
wait:5                                     # pause 5 seconds
upload:file[invoice.pdf]                   # attach a file (must be in test_data/)
role-switch:AP Manager                     # log out, log in as different role
Log in as AP Clerk.                        # plain-English login (alternative)
```

## Full action list

| Verb | What it does | Example |
|---|---|---|
| `click:button[X]` | Click button labelled X | `click:button[Save]` |
| `click:link[X]` | Click link X | `click:link[Forgot Password]` |
| `click:menu[X]` | Click menu item X | `click:menu[Tools]` |
| `click:grid-icon` | Open the Navigator (☰) | `click:grid-icon` |
| `navigate:X` | Click X in the Navigator panel (auto-scrolls) | `navigate:Payables` |
| `enter:field[Label] = value` | Type into a labelled input | `enter:field[Amount] = 5000` |
| `enter:field[Lines.Field] = X` | Type into a line-table cell | `enter:field[Lines.Description] = Office supplies` |
| `select:dropdown[Value]` | Pick an option from a dropdown | `select:dropdown[USD]` |
| `verify:text[X] appears` | Assert X is visible | `verify:text[Invoice Saved] appears` |
| `verify:field[Label] = X` | Assert field has value X | `verify:field[Status] = Approved` |
| `wait:N` | Pause N seconds | `wait:3` |
| `wait:text[X]` | Wait until X appears (up to 30s) | `wait:text[Validation complete]` |
| `upload:file[name.pdf]` | Attach a file from `test_data/` | `upload:file[invoice.pdf]` |
| `role-switch:RoleName` | Log out, log in as different role | `role-switch:AP Manager` |
| `Log in as X.` | Plain English alternative | `Log in as AP Clerk.` |
| `📋 CAPTURE: ...` / `📸 SCREENSHOT: ...` | Documentation only — bot skips these | |
| Lines starting with `If`, `Leave X blank`, `Review`, `Submit N` | Treated as notes — bot skips | |

## Column reference

| Column | Required? | What it is |
|---|---|---|
| `Scenario ID` | yes | Unique, e.g. `UNIT-001`, `STR-005`, `E2E-001` |
| `Scenario Title` | yes | Display name |
| `Process Area` | recommended | PTP / OTC / RTR / etc — used for grouping in dashboard |
| `Test Data Required` | optional | `key: value` pairs separated by `\|` or newlines |
| `Step-by-Step Execution` | yes | The actions, one per line, using the syntax above |
| `Expected Result` | recommended | What success looks like (plain English) |
| `Priority` | recommended | P1 / P2 / P3 |
| `Test Type` | recommended | Functional / Negative / Boundary / Regression |
| `Dependency` | optional | Other scenario IDs this depends on (no longer blocks execution; informational) |
| `Preconditions` | optional | Required setup |
| `User Story ID` | optional | Link to user stories |
| `Objective` | optional | What this scenario validates |
| `Pass/Fail Criteria` | optional | Overall outcome statement |

The first row should be the header row. Rows without a `Scenario ID` are dropped.

## Test Data column

Pipe-separated single line, or one `key: value` per line:

```
Supplier: ABC Supplies Inc. | Invoice#: INV-SIT-001 | Amount: $5,000.00 | Currency: USD
```

```
Supplier: ABC Supplies Inc.
Invoice#: INV-SIT-001
Amount: $5,000.00
```

The dashboard surfaces each key as an editable field next to the matching step in the modal. So `Invoice#: INV-SIT-001` lights up the `enter:field[Invoice Number] = INV-SIT-001` step with a pre-filled value the user can override before running.

## Chained navigation

Save typing with `→`:

```
navigate:Payables → navigate:Invoices → navigate:Manage-Invoices
```

The bot splits this into three steps. Don't mix chains and other verbs on the same line.

## Line-table fields

For grid-like editable tables (invoice lines, distribution lines, etc.) prefix with `Lines.`:

```
click:button[Add Row] in Lines section
enter:field[Lines.Description] = Office Supplies Q2
enter:field[Lines.Amount] = 5000
enter:field[Lines.Account] = 7100-000-0000
```

Or pass an explicit row number:

```
enter:field[Description] on line 2 = Travel
enter:field[Amount] on line 2 = 1200
```

## When steps are skipped

The bot SKIPS (treats as documentation) any step that:

- Starts with `📋`, `📸`, `📷`, or similar emoji
- Matches `CAPTURE:`, `SCREENSHOT:`, `record:`, `run:report[...]`, `run:process[...]`
- Starts with `If `, `Leave X blank`, `Locate `, `Observe `, `Review `, `Submit N`, `Transmit`, `Release `, `Print `, `Attempt:`, `Create N`, `Create PPR-`, `INJECTED ERROR`
- Is an all-caps section header like `PROCUREMENT:`, `MORNING (08:00):`, `GL:`

These appear faded in the modal so you know they exist but won't be executed.

## What makes a good scenario for the bot

1. **One concrete action per line.** Don't combine "navigate to X and click Y" into one step.
2. **Use the exact field labels Oracle shows.** `enter:field[Invoice Number]` not `enter:field[Inv Num]`.
3. **Provide test data in the Test Data column.** Steps with placeholder values like `enter:field[Amount] = X` work better when X is set in test data.
4. **Group related steps.** Login → navigate → fill → save → verify. The bot will continue past failures and collect screenshots, so don't be afraid to put many steps in one scenario.
5. **End with a verify.** `verify:text[Saved] appears` tells the bot how to call PASS vs FAIL.

## Prompt for Claude (or any LLM)

If you want an LLM to generate scenarios for you, paste this:

> You are writing Oracle Fusion test scenarios for the e2e_bot runner. Phrase EVERY step using one of these patterns:
>
> - `click:button[Label]` / `click:link[Label]` / `click:menu[Label]` / `click:grid-icon`
> - `navigate:ModuleOrItem` (drill in with subsequent navigates)
> - `enter:field[Label] = value` (use `field[Lines.X]` for line-table cells)
> - `select:dropdown[Option]`
> - `verify:text[X] appears` or `verify:field[Label] = value`
> - `wait:N` (seconds) or `wait:text[X]`
> - `upload:file[name.pdf]`
> - `role-switch:RoleName` or `Log in as X.`
>
> Steps that don't match a pattern get skipped. Documentation/notes can use `📋 CAPTURE:` or `If X then Y` and they'll be shown but not executed.
>
> Produce an Excel with columns: `Scenario ID`, `Scenario Title`, `Process Area`, `Test Data Required`, `Step-by-Step Execution`, `Expected Result`, `Priority`, `Test Type`. Each row is one scenario; the Step column holds one action per line.
