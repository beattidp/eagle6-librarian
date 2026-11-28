# `eagle6-librarian` Phased Roadmap & Milestone 1 Plan

**Date:** 2026-11-26 (updated 2026-11-28)  
**Status:** Active — Phase 1 (`v0.1.0-m1`), Phase 2a (`v0.1.0-m2a`), Phase 2b (`v0.1.0-m2b`) & Phase 3 Complete, Phase 4 Next

## Milestone Overview

| Phase | Milestone | Key Deliverables |
|---|---|---|
| **Phase 1** ✅ | Core Model, Parser, Auditor & `.scr` Emitter (`v0.1.0-m1`) | Pure-Python `.lbr` data model (`models.py`), read-only `.lbr` & embedded-library XML parser (`parser.py`), `audit` linter with JSON/text reports, and verified EAGLE v6 `.scr` script emitter (`scr_writer.py`). |
| **Phase 2a** ✅ | Local Library Search/Index & Part Authoring Job Schema (`v0.1.0-m2a`) | Audit-aware `.lbr` catalog index (`catalog.py`: `search`, `recommend` with `suggest_create_job`) + contract-first Part Authoring Job manifest schema & JSON store (`jobs.py`: `job create/list/status/attach-spec`) for decoupled `eagle6-capture` integration. |
| **Phase 2b** ✅ | Parametric IPC-7351B Land Pattern Generator + SVG Preview (`v0.1.0-m2b`) | Parametric package generators (Chip, SOIC/TSSOP, QFP, QFN/DFN with thermal pad & paste segmentation, SOT, THT headers/DIP) consuming `PackageVariantSpec` + zero-dependency SVG dimension preview (`svg_preview.py`). |
| **Phase 3** ✅ | Datasheet-to-Symbol & Multi-Variant Deviceset Authoring | Declarative `PartSpec`/JSON/CSV pinout-to-symbol builder (strict `0.1"` grid, multi-gate support) + multi-variant deviceset/technology/attribute assembly (`gen-part`) + isolated staged `.lbr` writer (`lbr_writer.py`) + job execution runner (`job run`). |
| **Phase 4** | Library Management & External Importers | `extract` (harvest embedded `.sch`/`.brd` libraries), `merge`/`cherry-pick`, `diff` (project-vs-master drift), `normalize` (house-style), and KiCad `.kicad_mod`/`.kicad_sym` importer. |
| **Phase 5** | Decoupled MCP Server & Antigravity Plugin | `eagle6-librarian-mcp` server exposing audit, search/recommend, part-creation jobs, generation, extraction, diff, and import tools + portable Antigravity plugin bundle (`plugin/`, using existing `plugin/assets/logo.svg`). |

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
