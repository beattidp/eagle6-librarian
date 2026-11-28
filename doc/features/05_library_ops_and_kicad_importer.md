# Feature 05: Library Management (`extract`, `merge`, `diff`, `normalize`) & KiCad Importer (`.kicad_mod` / `.kicad_sym`)

## Overview
Milestone 4 adds full library lifecycle management and zero-dependency KiCad S-expression importing — all strictly preserving the non-destructive staging / `.scr`-first safety invariant.

## Architecture
- [`src/eagle6_librarian/lib_ops.py`](../../src/eagle6_librarian/lib_ops.py):
  - `extract_libraries(...)` & `subset_library_by_devicesets(...)`: Harvests embedded `<libraries>` from `.sch`/`.brd` files (or selective devicesets with transitive symbol/package closure from `.lbr`) into isolated staged `.lbr` files.
  - `merge_libraries(...)`: Deep-copy merge or selective cherry-pick between libraries with collision policies (`skip`, `rename` with automatic gate/device reference rewiring, `replace`) and structured action logs.
  - `diff_libraries(...)`: Compares two libraries (e.g., embedded project `.sch` vs. master house `.lbr`) across packages, symbols, and devicesets to audit `UPDATE` drift before syncing.
  - `normalize_library(...)`: Enforces house-style minimum `tPlace` (21) silkscreen wire widths, `vector` font & ratio ≥ 12% on `>NAME`/`>VALUE`, synthesizes missing `tKeepout` (39) courtyards, and adds missing `>NAME`/`>VALUE` placeholders.
- [`src/eagle6_librarian/kicad_import.py`](../../src/eagle6_librarian/kicad_import.py):
  - Pure-Python S-expression tokenizer and parser (`parse_sexpr`).
  - `import_kicad_mod(...)` / `parse_kicad_mod_text(...)`: Translates KiCad v5/v6/v7/v8 `.kicad_mod` footprints into EAGLE v6 `Package` objects with proper **Y-down → Y-up coordinate negation**, pad/drill/roundrect mapping, standard EAGLE layer mapping (`F.SilkS` → 21, `F.Fab` → 51, `F.CrtYd` → 39, `F.Paste` → 31, `F.Mask` → 29), and automatic courtyard/placeholder synthesis when absent.
  - `import_kicad_sym(...)` / `parse_kicad_sym_text(...)`: Translates KiCad `.kicad_sym` libraries (including nested unit sub-symbols) into EAGLE v6 `Symbol` objects with full electrical pin-direction mapping.
- [`src/eagle6_librarian/cli.py`](../../src/eagle6_librarian/cli.py):
  - Added `eagle6-librarian extract`, `merge`, `diff`, `normalize`, and `import-kicad` (all supporting `--json`).

## Usage Examples
```bash
# Harvest embedded libraries from a schematic into isolated .lbr files
eagle6-librarian extract project.sch -o staging/extracted/ --json

# Cherry-pick a deviceset into a staged copy of a house library
eagle6-librarian merge house.lbr donor.lbr --deviceset C-US --on-conflict rename -o staging/house_merged.lbr

# Audit drift between embedded project library and master .lbr
eagle6-librarian diff project.sch house.lbr --left-library embedded_rcl --json

# Normalize house style and emit a reviewable .scr script
eagle6-librarian normalize vendor.lbr -o vendor_normalized.scr --json

# Import a KiCad footprint with SVG visual preview
eagle6-librarian import-kicad R_0603.kicad_mod -o r0603.scr --preview r0603.svg --json
```

## Verification
- Added `tests/test_lib_ops_and_kicad.py` (5 comprehensive unit & CLI tests covering `extract`, `merge` with transitive closure and `rename` rewiring, `diff`, `normalize`, `.kicad_mod` Y-flip + audit cleanliness, `.kicad_sym` + audit cleanliness, and all 5 CLI subcommands).
- `pytest -v`: **57/57 passed** in `0.63s`.
