# Feature 01: Core `.lbr` Data Model, Read-Only Parser, Auditor & `.scr` Emitter

## Overview
Milestone 1 establishes the foundational pure-Python library model, strictly read-only EAGLE v6.6.0 XML parser, rule-based library auditor, and EAGLE v6.6.0 Library Editor `.scr` script emitter, exposed via the `eagle6-librarian` CLI.

## Architecture
- [`src/eagle6_librarian/models.py`](../../src/eagle6_librarian/models.py): Typed dataclasses for EAGLE v6.6.0 primitives (`Layer`, `LayerDef`, `Wire`, `Circle`, `Rectangle`, `Polygon`, `Text`, `Hole`, `Smd`, `Pad`, `Pin`, `Package`, `Symbol`, `Gate`, `Connect`, `Attribute`, `Technology`, `Device`, `Deviceset`, `Library`, `EagleDocument`), plus rotation parsing (`parse_eagle_rotation`) and copper geometry helpers.
- [`src/eagle6_librarian/parser.py`](../../src/eagle6_librarian/parser.py): Pure-Python `xml.etree.ElementTree` read-only parser supporting standalone `.lbr` files and embedded `<libraries>` inside `.sch` and `.brd` files. Detects pre-v6 binary EAGLE files (`LegacyBinaryEagleError`) and never modifies input files.
- [`src/eagle6_librarian/auditor.py`](../../src/eagle6_librarian/auditor.py): Modular `LibraryAuditor` enforcing:
  - **Symbol rules (`SYM-001`–`SYM-005`):** `0.1"` (`2.54 mm`) pin grid alignment, duplicate pin names, `>NAME` (95) / `>VALUE` (96) presence, valid pin directions.
  - **Package rules (`PKG-001`–`PKG-008`):** Exact 2D OBB/circle `tPlace` (21) silkscreen-to-copper clearance, `tKeepout` (39) courtyard presence, `tDocu` (51) assembly outline presence, `>NAME` (25) / `>VALUE` (27) presence & text ratio/font, minimum silkscreen wire width, explicit THT annular ring sanity, duplicate pad/SMD names.
  - **Deviceset rules (`DEV-001`–`DEV-005`):** 100% pin-to-pad `<connects>` completeness (supporting EAGLE v6 multi-pad space-separated connects and `nc` pins), gate/pin/pad reference integrity, non-empty `prefix`, optional `MFG`/`MPN` BOM attributes.
  - **Hygiene rules (`HYG-001`–`HYG-002`):** Orphan symbols and packages (automatically skipped for `.brd` embedded package-only libraries).
- [`src/eagle6_librarian/scr_writer.py`](../../src/eagle6_librarian/scr_writer.py): `EagleScriptBuilder` and high-level emitters (`emit_package_script`, `emit_symbol_script`, `emit_deviceset_script`, `emit_library_script`) emitting `GRID MM;`, `SET WIRE_BEND 2;`, `EDIT '<name>.(pac|sym|dev)';`, and `GRID LAST;`. `write_script()` enforces a safety guard refusing writes to `.lbr`, `.sch`, `.brd`, or `.dru` files.
- [`src/eagle6_librarian/cli.py`](../../src/eagle6_librarian/cli.py): CLI entry point (`eagle6-librarian audit` and `eagle6-librarian emit-scr`).

## Usage Examples
```bash
# Audit a standalone .lbr or embedded .sch/.brd library (read-only)
eagle6-librarian audit tests/fixtures/clean_basic.lbr
eagle6-librarian audit tests/fixtures/flawed_audit.lbr --json

# Export a human-reviewable EAGLE v6 .scr script for a single package
eagle6-librarian emit-scr tests/fixtures/clean_basic.lbr --package R0805 -o r0805.scr
```

## Verification
- Synthetic fixtures created in `tests/fixtures/` (`clean_basic.lbr`, `flawed_audit.lbr`, `embedded_sample.sch`).
- `pytest -v` passes all 15 unit and regression tests (`tests/test_parser.py`, `tests/test_auditor.py`, `tests/test_scr_writer_and_cli.py`, `tests/test_smoke.py`).
- Cross-verified `tests/fixtures/clean_basic.lbr` with `eagle6-mcp`'s `inspect_library` tool (2 devicesets, 2 packages, 2 symbols parsed cleanly).
