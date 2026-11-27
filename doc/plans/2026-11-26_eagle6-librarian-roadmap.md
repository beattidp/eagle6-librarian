# `eagle6-librarian` Phased Roadmap & Milestone 1 Plan

**Date:** 2026-11-26  
**Status:** Draft (awaiting Milestone 1 prioritization)

## Milestone Overview

| Phase | Milestone | Key Deliverables |
|---|---|---|
| **Phase 1** | Core Model, Parser, Auditor & `.scr` Emitter | Pure-Python `.lbr` data model (`models.py`), read-only `.lbr` & embedded-library XML parser (`parser.py`), `audit` linter with JSON/text reports, and verified EAGLE v6 `.scr` script emitter (`scr_writer.py`). |
| **Phase 2** | Parametric IPC-7351B Land Pattern Generator + SVG Preview | Parametric package generators (Chip, SOIC/TSSOP, QFP, QFN/DFN with thermal pad & paste segmentation, SOT, THT headers/DIP) + zero-dependency SVG dimension preview (`svg_preview.py`). |
| **Phase 3** | Datasheet-to-Symbol & Multi-Variant Deviceset Authoring | Declarative JSON/CSV pinout-to-symbol builder (strict `0.1"` grid, multi-gate support) + multi-variant deviceset/technology/attribute assembly (`gen-part`). |
| **Phase 4** | Library Management & External Importers | `extract` (harvest embedded `.sch`/`.brd` libraries), `merge`/`cherry-pick`, `diff` (project-vs-master drift), `normalize` (house-style), and KiCad `.kicad_mod`/`.kicad_sym` importer. |
| **Phase 5** | Decoupled MCP Server & Antigravity Plugin | `eagle6-librarian-mcp` server exposing structured tools + portable Antigravity plugin bundle (`plugin/`, using existing `plugin/assets/logo.svg`). |

## Proposed Milestone 1 Breakdown
1. **Synthetic Fixtures (`tests/fixtures/`):**
   - `clean_basic.lbr` — Compliant resistor + SOIC-8 IC with `tKeepout`, clean silkscreen, `0.1"` symbol pins, and complete `<connects>`.
   - `flawed_audit.lbr` — Deliberate defects (off-grid pin, silkscreen crossing SMD pad, missing `tKeepout`, missing `>NAME`/`>VALUE`, unconnected pin, orphan package) for regression testing.
2. **Data Model & Read-Only Parser (`models.py`, `parser.py`):**
   - Pure-Python `xml.etree.ElementTree` parser supporting both standalone `.lbr` and embedded `<libraries>` inside `.sch`/`.brd`.
3. **Library Auditor (`auditor.py`):**
   - Structured findings (`error` / `warning` / `info`) with rule IDs, element paths, coordinates, and suggested fixes.
4. **EAGLE v6 `.scr` Emitter (`scr_writer.py`) & CLI (`cli.py`):**
   - `eagle6-librarian audit <path.lbr|.sch|.brd> [--json]`
   - Round-trip verification against real libraries in `~/hdw/` (read-only) and staged dry-runs via `eagle6-mcp`.
