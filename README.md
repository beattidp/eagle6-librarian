# eagle6-librarian

Standalone library management, auditing, and part/land-pattern authoring toolkit for **CadSoft EAGLE v6.6.0** XML library files (`.lbr`).

`eagle6-librarian` helps create, validate, normalize, and manage schematic symbols, IPC-7351B land patterns (packages), and multi-variant devicesets—emitting **human-reviewable EAGLE `.scr` scripts** (and isolated staged `.lbr` files) rather than silently mutating production libraries on disk.

It is designed as a decoupled sibling to [eagle6-mcp](https://github.com/beattidp/eagle6-mcp#readme) (inspection, ERC/DRC, rendering, staged script validation), [eagle6-placer](https://github.com/beattidp/eagle6-placer#readme) (component auto-placement), and [eagle6-freerouting](https://github.com/beattidp/eagle6-freerouting#readme) (autorouting), with zero code coupling between repositories.

> **Status:** Initial repository scaffold & architectural design (`v0.1.0-dev`). See [`doc/specification.md`](doc/specification.md) and [`doc/plans/2026-11-26_eagle6-librarian-roadmap.md`](doc/plans/2026-11-26_eagle6-librarian-roadmap.md) for the planned milestones.

---

## Planned Capabilities
- **Read-Only `.lbr` Parser & Library Auditor (`audit`):** Detects off-grid schematic pins, silkscreen-over-pad collisions, missing `tKeepout` courtyards, missing `>NAME`/`>VALUE` placeholders, unconnected pins/pads, and orphaned symbols/packages.
- **Parametric IPC-7351B Land Pattern Generator (`gen-package`):** Generates compliant SMD/THT footprints (chip passives, SOIC/TSSOP, QFP, QFN/DFN with thermal pad & paste segmentation, SOT, BGA, THT headers/DIPs) with accurate `tKeepout` courtyards and zero-overlap silkscreen.
- **Datasheet-to-Symbol & Multi-Variant Deviceset Authoring (`gen-part`):** Converts structured YAML/JSON/CSV pinout specs into `0.1"`-grid schematic symbols (including multi-gate ICs), multi-package variants, and BOM attribute sets (`MFG`, `MPN`, `VALUE`, vendor SKUs).
- **Library Management & Harvesting (`extract`, `merge`, `diff`, `normalize`):** Harvests embedded `<libraries>` from `.sch`/`.brd` files, cherry-picks devicesets across libraries with collision detection, checks project-vs-master library drift, and enforces house-style formatting.
- **External Importers:** Translates KiCad (`.kicad_mod` / `.kicad_sym`) and vendor footprint/symbol files into clean EAGLE v6.6.0 `.scr` / `.lbr` output.
- **Pure-Python SVG Visual Preview & MCP Server:** Zero-dependency footprint/symbol dimension previews plus a decoupled `eagle6-librarian-mcp` server and Antigravity plugin bundle.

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
