# Worklog: `generate_package` Dimension Aliases & MCP `ToolError` Reporting

- **Date:** 2026-12-22
- **Time:** 12:12 MST (-07:00)
- **Agent:** Antigravity
- **User:** `<username>`

## Bug Summary
Calling `eagle6_librarian__generate_package` with long-form JEDEC dimension keys (for example `body_length`, `body_width`, `lead_span`, `lead_length`, `lead_width` on `SSOP16_IPC` / `family="sop"`) failed with the generic error:
```text
[eagle6-librarian/generate_package] Error executing tool generate_package
```

## Root Cause
1. `generate_package_from_variant()` in `src/eagle6_librarian/ipc7351.py` indexed shorthand keys directly (`d["span"]`, `d["body_w"]`, `d["body_l"]`), raising `KeyError: 'span'` when AI callers supplied long-form names.
2. Under `mcp >= 2.0`, `MCPServer` masks non-`ToolError` exceptions as `"Error executing tool <name>"`, preventing callers from seeing the missing key and self-correcting.

## Fix & Rationale
- **`src/eagle6_librarian/ipc7351.py`:**
  - Added `_DIM_ALIASES` and `_normalize_dimensions()` to map common long-form/JEDEC aliases to canonical keys only when the canonical key is absent (including `dip` `row_spacing` and `header` `pins_per_row` fallbacks).
  - Added `_require_dim()` to raise an actionable `ValueError` listing the missing key, expected keys, and received keys.
- **`src/eagle6_librarian/mcp_server.py`:**
  - Expanded the `generate_package` docstring with supported families, canonical `dimensions_mm` keys, and accepted aliases.
  - Caught `(ValueError, KeyError, FileExistsError)` in `generate_package` and `generate_part` and raised `ToolError(str(exc))` so MCP v2 surfaces clear validation errors.
- **Regression Tests:**
  - Added `test_generate_package_from_variant_long_form_aliases` and `test_generate_package_from_variant_missing_dim_raises_actionable_error` in `tests/test_ipc7351_and_svg.py`.
  - Added the exact `SSOP16_IPC` alias payload and `ToolError` assertions in `tests/test_mcp_server.py`.

## Verification
- `pytest -q` → **71 passed**
