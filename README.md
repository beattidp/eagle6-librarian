# eagle6-librarian

Standalone library management, auditing, and part/land-pattern authoring toolkit for **CadSoft EAGLE v6.6.0** XML library files (`.lbr`).

`eagle6-librarian` helps create, validate, normalize, and manage schematic symbols, IPC-7351B land patterns (packages), and multi-variant devicesets—emitting **human-reviewable EAGLE `.scr` scripts** (and isolated staged `.lbr` files) rather than silently mutating production libraries on disk.

It is designed as a decoupled sibling to `eagle6-capture` (schematic capture & part requests), [eagle6-mcp](https://github.com/beattidp/eagle6-mcp#readme) (inspection, ERC/DRC, rendering, staged script validation), [eagle6-placer](https://github.com/beattidp/eagle6-placer#readme) (component auto-placement), and [eagle6-freerouting](https://github.com/beattidp/eagle6-freerouting#readme) (autorouting), with zero code coupling between repositories.

> **Status:** `v0.1.0` — All 5 roadmap milestones implemented and verified (60/60 tests passing). See the **[User Manual](doc/user-manual.md)**, [`doc/specification.md`](doc/specification.md), and [`doc/plans/2026-11-26_eagle6-librarian-roadmap.md`](doc/plans/2026-11-26_eagle6-librarian-roadmap.md).

---

## Capabilities
- **Read-Only `.lbr` Parser & Library Auditor (`audit`):** Detects off-grid schematic pins, silkscreen-over-pad collisions, missing `tKeepout` courtyards, missing `>NAME`/`>VALUE` placeholders, unconnected pins/pads, bad THT annular rings, and orphaned symbols/packages.
- **Local Library Search, Recommendation & Part Authoring Jobs (`search`, `recommend`, `job`):** Audit-health-ranked local `.lbr` catalog search plus persistent on-demand Part Authoring Jobs for decoupled `eagle6-capture` integration.
- **Parametric IPC-7351B Land Pattern Generator (`gen-package`):** Generates compliant SMD/THT footprints (chip passives, SOIC/TSSOP, QFP, QFN/DFN with thermal pad & segmented paste mask, SOT, THT headers/DIPs) with accurate `tKeepout` courtyards, pad-clear silkscreen, and zero-dependency SVG previews.
- **Datasheet-to-Symbol & Multi-Variant Deviceset Authoring (`gen-part`):** Converts declarative JSON/CSV pinout specs into `0.1"`-grid schematic symbols (including multi-gate ICs), multi-package variants, BOM attributes (`MFG`, `MPN`, `PACKAGE`, `DATASHEET`), reviewable `.scr` scripts, and isolated staged `.lbr` files.
- **Library Management & Harvesting (`extract`, `merge`, `diff`, `normalize`):** Harvests embedded `<libraries>` from `.sch`/`.brd` files, cherry-picks devicesets across libraries with collision detection, checks project-vs-master library drift, and enforces house-style formatting.
- **External KiCad Importer (`import-kicad`):** Translates KiCad `.kicad_mod` (with Y-down → Y-up conversion) and `.kicad_sym` files into clean EAGLE v6.6.0 `.scr` / `.lbr` output.
- **Decoupled MCP Server & Antigravity Plugin (`eagle6-librarian-mcp`, `plugin/`):** Exposes 15 structured JSON-returning MCP tools plus a portable Antigravity plugin bundle.

---

## Development Setup (Linux)

```bash
# Activate the pyenv virtualenv defined in .python-version
pyenv activate eagle6-librarian

# Install in editable mode with test dependencies
pip install -e ".[dev]"

# Run test suite
pytest
```

---

### Credit where Credit is Due:
The code for this application was developed with [Google Antigravity](https://antigravity.google/).  _Thank you!_
