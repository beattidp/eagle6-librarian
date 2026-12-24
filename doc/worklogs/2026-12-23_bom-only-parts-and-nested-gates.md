# Worklog: `bom-only` Package-Less Parts & Nested `gates` Support in `PartSpec`

- **Date:** 2026-12-23
- **Time:** 23:18 MST (-07:00)
- **Agent:** Antigravity
- **User:** `<username>`

## Summary
- Added `BOM_ONLY_FAMILIES = frozenset({"bom-only", "bom_only", "none", "mechanical"})` and `PartSpec.bom_only: bool = False` (plus `PartSpec.is_bom_only`) in `src/eagle6_librarian/jobs.py`.
- Allowed zero-pin / package-less `bom-only` parts in `PartSpec.validate()` and `PackageVariantSpec.from_dict()`.
- Updated `PartSpec.from_dict()` to flatten nested `gates: [{"name": "...", "pins": [...]}]` payloads in addition to top-level `pins`.
- Updated `build_library_from_part_spec()` in `src/eagle6_librarian/part_builder.py` to synthesize a clean zero-pin `BOM ONLY` symbol (still strictly one `>NAME` on layer 95 and one `>VALUE` on layer 96) and emit `Device(..., package=None, connects=[])` with `BOM_ONLY="YES"` for `bom-only` variants.
- Updated `generate_part` docstring in `src/eagle6_librarian/mcp_server.py`.
- Added `test_generate_part_bom_only_and_nested_gates` in `tests/test_mcp_server.py`.

## Verification
- `pytest -q` → **72 passed**
