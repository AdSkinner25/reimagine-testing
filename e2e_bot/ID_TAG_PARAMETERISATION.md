# ID/Tag-Based Execution & Field Parameterisation

This change makes the bot's **execution logic identify UI objects by stable
DOM `id`s and HTML element tags/attributes** (instead of fragile visible text)
and **parameterises the data-entry fields** so values are supplied from a clean
layered store rather than baked into step strings. The UI is unchanged.

## What changed (and what didn't)

Two new modules were added and four existing handlers were re-pointed at them.
Nothing in the dashboard UI, the workbook format, or the step syntax was
removed — every existing scenario parses and runs exactly as before. The new
behaviour only *activates* when an id/tag is known or a parameter is supplied;
otherwise the original label-based path runs untouched.

### New modules

- **`e2e_bot/element_registry.py`** — an id/HTML-tag-first locator layer.
  - Detects **inline selectors** written directly in a step, so an author can
    pin an exact element:
    - `click <button#SaveAndClose>` → `By.ID`
    - `enter <input[name=InvoiceNumber]> = X` → `By.NAME`
    - `click <div[data-id=foo]>` → CSS on the data attribute
    - `click <css=button.AFButton>` / `click <xpath=//a[@id='create']>` / `id=…` / `name=…`
  - Holds a **registry** of known stable Oracle Fusion ids (by id-suffix /
    `data-*` / role), keyed by logical object name. Extend it inline in
    `DEFAULT_REGISTRY` or via an external JSON file pointed to by the
    `ELEMENT_REGISTRY_PATH` env var.
  - Resolution order: **inline selector → registry id/tag → (caller falls back
    to the legacy label locator).**

- **`e2e_bot/parameters.py`** — a layered parameter store for field values.
  - Layers, highest priority first: per-run **overrides** → **workbook Test
    Data** → external **params file** (`PARAMS_FILE` / JSON / `Key: value`).
  - Resolves a field's value by: `${param}` expansion → step value that *names*
    a key → structured key (`Field`, or `Lines.<n>.<Field>`) → literal step
    value. A field can be left blank in the step and filled purely from params,
    so the same script re-runs with different data.

### Edited (surgically)

- **`e2e_bot/executor.py`**
  - Added `resolve_element(...)` — id/tag-first, label-fallback element finder.
  - Added `resolve_param_value(...)` — parameter-store-aware value resolver
    (falls back to the old `resolve_value` when no store is present).
  - `handle_click`, `handle_input`, `handle_select`, `handle_verify`,
    `handle_upload`, `handle_search` now call these helpers. `ExecCtx` gained an
    optional `params` field.
- **`e2e_bot/steps.py`** — the XML-path target extractor now **passes inline
  id/tag selectors through verbatim** (instead of reducing everything to a
  label), so `<button#id>` / `<input[name=…]>` / `css=…` reach the executor.
- **`e2e_bot/runner.py`** — builds a `ParameterStore` per scenario from the
  workbook Test Data and wires it into `ExecCtx`.
- **`e2e_bot/step_rewriter.py`** — the rewrite prompt now tells Claude to prefer
  stable id/tag selectors and `${param}` references when known.

## Authoring examples

```
# Pin a stable id (most reliable):
click  <button#pt1:r1:save>
enter  <input[name=InvoiceNumber]> = ${Invoice Number}

# Or keep using labels — registry resolves known ones by id, the rest by text:
click  <form.toolbar.button[Save and Close]>
enter  <form.field[Invoice Number]> =            # value filled from params

# Parameters (Test Data cell, params file, or overrides):
Invoice Number: INV-SIT-001 | Invoice Amount: 5000 | Lines.1.Description: Office Supplies Q2
```

## Backward compatibility

- Objects not in the registry and steps with embedded literals behave exactly
  as before (label locators, embedded values).
- No workbook column, sheet, or syntax was changed.
