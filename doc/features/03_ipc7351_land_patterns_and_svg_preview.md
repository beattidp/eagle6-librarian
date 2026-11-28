# Feature 03: Parametric IPC-7351B Land Pattern Generator & Zero-Dependency SVG Preview

## Overview
Milestone 2b implements deterministic, pure-Python IPC-7351B / IPC-2222 footprint synthesis and zero-dependency SVG visual previews, wired directly into both the `eagle6-librarian gen-package` CLI and the `PackageVariantSpec` contract from Milestone 2a (`jobs.py`).

## Architecture
- [`src/eagle6_librarian/ipc7351.py`](../../src/eagle6_librarian/ipc7351.py):
  - **IPC-7351B Density Levels & Solder Profiles:** Supports `DensityLevel.MOST` (`M`), `NOMINAL` (`N`), and `LEAST` (`L`), plus `hand_solder=True` extended toe fillets.
  - **Supported Families:**
    - `generate_chip(...)`: 2-pad rectangular passives with built-in imperial presets (`0402`, `0603`, `0805`, `1206`, `1210`, `2512`) or custom dimensions.
    - `generate_soic(...)`: Dual-row gull-wing ICs (`SOIC`, `SOP`, `SSOP`, `TSSOP`, `MSOP`).
    - `generate_qfp(...)`: 4-sided gull-wing ICs (`QFP`, `LQFP`, `TQFP`).
    - `generate_qfn(...)`: 4-sided `QFN` and 2-sided `DFN` with optional exposed thermal pad (`EP` with `cream=False`) and automatic segmented `tCream` (31) solder-paste window grid (~64% coverage).
    - `generate_sot(...)`: 3-, 5-, and 6-pin `SOT-23` / `SC-70` footprints.
    - `generate_dip(...)` & `generate_header(...)`: IPC-2222 THT DIP and 1-/2-row pin headers with square Pin-1 pad and compliant annular rings.
  - **Contract-First Dispatch:** `generate_package_from_variant(PackageVariantSpec)` dispatches directly from Part Authoring Job manifests.
  - **Self-Audit Guarantee:** Every generated package includes `tDocu` (51), pad-clear `tPlace` (21) silkscreen + Pin-1 marker, `tKeepout` (39) IPC courtyard, and `tNames` (25) / `tValues` (27) vector text (ratio 12%), passing `LibraryAuditor(require_vector_font=True)` with 0 findings.
- [`src/eagle6_librarian/svg_preview.py`](../../src/eagle6_librarian/svg_preview.py):
  - `render_package_svg(Package)` & `render_symbol_svg(Symbol)`: Pure-Python, zero-dependency dark-theme CAD SVG renderers with layer color coding, segmented `tCream` apertures, `0.1"` symbol grid dots, and dimension callout bar.
  - `write_svg(...)`: Safe file writer with protected-extension guard.
- [`src/eagle6_librarian/cli.py`](../../src/eagle6_librarian/cli.py):
  - `eagle6-librarian gen-package --family <fam> --name <pkg> [dims] [--density M|N|L] [--hand-solder] [-o out.scr] [--preview out.svg] [--json]`

## Usage Examples
```bash
# Generate a QFN-24 with segmented thermal paste, .scr script, and SVG preview
eagle6-librarian gen-package --family qfn --name QFN24_4X4 \
  --pins 24 --pitch 0.5 --body-w 4.0 --ep-w 2.6 --ep-l 2.6 \
  -o qfn24.scr --preview qfn24.svg --json

# Generate a hand-solder 0805 resistor footprint
eagle6-librarian gen-package --family chip --name R0805_HAND \
  --preset 0805 --density N --hand-solder -o r0805.scr --preview r0805.svg
```

## Verification
- Added `tests/test_ipc7351_and_svg.py` (24 tests covering all 6 chip presets across M/N/L, hand-solder ordering, SOIC, TSSOP, QFP, QFN/DFN with segmented paste coverage verification, SOT-3/5/6, DIP, 1x/2x Headers, `PackageVariantSpec` dispatch, XML-validated SVG output, and CLI `gen-package`).
- `pytest -v`: **47/47 passed** in `0.34s`.
