# Feature 04: Datasheet-to-Symbol, Multi-Variant Deviceset Authoring, Staged `.lbr` Writer & Job Execution Runner

## Overview
Milestone 3 completes the end-to-end declarative part-authoring pipeline: converting a `PartSpec` (from JSON, CSV pinout tables, or a `spec_ready` `PartAuthoringJob` submitted by `eagle6-capture`) into strict `0.1"`-grid multi-gate symbols, parametric IPC-7351B footprints for every package variant, a verified multi-variant `<deviceset>`, a reviewable `.scr` script, an isolated staged EAGLE v6.6.0 `.lbr` XML file, SVG previews, and an automated `LibraryAuditor` verification report.

## Architecture
- [`src/eagle6_librarian/part_builder.py`](../../src/eagle6_librarian/part_builder.py):
  - `build_symbol_for_gate(...)`: Places all pins on exact `0.1"` (`2.54 mm`) grid points with automatic side grouping (`pwr`/`sup` → top for supplies, bottom for ground/EP; `in` → left; `out`/`oc`/`hiz`/`io` → right; `pas`/`nc` → balanced left/right), `Symbols` (94) body rectangle, and `>NAME` (95) / `>VALUE` (96) text.
  - `build_library_from_part_spec(PartSpec)`: Splits pins by `gate` (producing single-gate `<deviceset>` or multi-gate `<deviceset>_<gate>` symbols), synthesizes every `PackageVariantSpec` via `ipc7351.generate_package_from_variant()`, verifies 100% pin-to-pad `<connects>` (including per-variant `pin_map` overrides), and attaches `MFG`, `MPN`, `PACKAGE`, and `DATASHEET` technology attributes.
  - `load_pins_from_csv(csv_path)`: Loads declarative `PinSpec` lists from datasheet CSV pinout tables.
  - `materialize_part_spec(...)`: Writes `.scr`, staged `.lbr`, per-package/symbol `.svg` previews, and re-parses the staged `.lbr` from disk to run strict `LibraryAuditor(require_vector_font=True)`.
  - `execute_part_job(store, job_id, output_dir)`: Drives a `spec_ready` job through `generating → verifying → ready_for_review | failed`, recording all generated `JobArtifact` entries on the job manifest.
- [`src/eagle6_librarian/lbr_writer.py`](../../src/eagle6_librarian/lbr_writer.py):
  - `serialize_library_xml(Library)`: Emits strictly compliant CadSoft EAGLE v6.6.0 XML (`<eagle version="6.6.0">` with canonical layer table).
  - `write_staged_lbr(Library, path)`: Refuses `.sch`/`.brd`/`.dru` targets and refuses overwriting existing `.lbr` files without explicit `overwrite=True`.
- [`src/eagle6_librarian/cli.py`](../../src/eagle6_librarian/cli.py):
  - `eagle6-librarian gen-part <spec.json> -o <staging_dir> [--hand-solder] [--overwrite] [--json]`
  - `eagle6-librarian job run <job_id> -o <staging_dir> [--jobs-dir DIR] [--hand-solder] [--overwrite] [--json]`

## Usage Examples
```bash
# Direct synthesis from a declarative PartSpec JSON
eagle6-librarian gen-part lm358_spec.json -o staging/lm358 --json

# Execute an eagle6-capture Part Authoring Job end-to-end
eagle6-librarian job run job-20261128-a1b2c3d4 -o staging/lm358 --json
```

## Verification
- Added `tests/test_part_builder_and_lbr.py` (5 tests covering multi-gate/3-variant LM358 synthesis, `0.1"` grid compliance, staged `.lbr` round-trip + strict audit with BOM checks, safety guards, CSV pinout loader, `execute_part_job`, and CLI `gen-part` / `job run`).
- `pytest -v`: **52/52 passed** in `0.45s`.
- Cross-verified a synthesized 3-gate, 3-variant (`-SOIC8`, `-TSSOP8`, `-DIP8`) `LM358.lbr` with `eagle6-mcp`'s `inspect_library` tool (parsed cleanly with 1 deviceset, 3 packages, 3 symbols).
