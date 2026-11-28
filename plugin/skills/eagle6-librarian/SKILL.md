---
name: eagle6-librarian
description: End-to-end CadSoft EAGLE v6.6.0 library auditing, part search/recommendation, on-demand Part Authoring Jobs for eagle6-capture, IPC-7351B land-pattern generation, multi-variant part synthesis, library extraction/merge/diff/normalize, and KiCad import via eagle6-librarian-mcp.
---

# EAGLE v6 Librarian Workflow

Use the `eagle6-librarian` MCP tools whenever working with CadSoft EAGLE v6.6.0 `.lbr` files, embedded project libraries, IPC-7351B footprint synthesis, multi-variant part creation, or KiCad `.kicad_mod`/`.kicad_sym` imports.

## 1. Read-Only Library Auditing
- Call `audit_library(path)` on any `.lbr`, `.sch`, or `.brd` file to detect:
  - Symbol defects (`SYM-001` off-grid pins, `SYM-002` duplicate pins, missing `>NAME`/`>VALUE`).
  - Package defects (`PKG-001` silkscreen over pads, missing `tKeepout`/`tDocu`/`>NAME`/`>VALUE`, zero-width silk, bad THT annular rings).
  - Deviceset defects (`DEV-001`/`DEV-002` dangling or bogus `<connects>`, empty prefix, missing BOM attributes).
  - Hygiene issues (`HYG-001`/`HYG-002` orphan symbols/packages).

## 2. Part Search, Recommendation & `eagle6-capture` Authoring Jobs
1. Call `recommend_parts(paths, query=..., prefix=..., package=...)` to find audit-passing parts in local `.lbr` catalogs.
2. If `suggest_create_job` is `true` (no vetted local match exists):
   - Call `create_part_job(query=..., mpn=..., preferred_packages=[...])` to create a persistent `queued` job.
   - Research commercial parts, authoritative datasheet sources, pinouts, and all available package variants.
   - Assemble a `PartSpec` dict (multi-gate pins + all `PackageVariantSpec` entries with IPC-7351B dimensions and per-variant MPNs) and call `attach_part_spec(job_id, part_spec)` to validate and advance to `spec_ready`.
   - Call `run_part_job(job_id, output_dir)` to synthesize `.scr`, isolated staged `.lbr`, SVG previews, and an audit report, advancing the job to `ready_for_review`.
   - Cross-verify the staged `.lbr` with `eagle6-mcp`'s `inspect_library` before handing back to the user or `eagle6-capture`.

## 3. Standalone Footprint, Part, Library Ops & KiCad Import
- **Footprints:** `generate_package(family, name, dimensions_mm=..., preset=..., density="N", output_scr=..., preview_svg=...)` for `chip`, `soic`/`tssop`, `qfp`, `qfn`/`dfn` (with segmented `tCream` thermal paste), `sot`, `dip`, and `header`.
- **Multi-Variant Parts:** `generate_part(part_spec, output_dir)` for direct synthesis without a job manifest.
- **Library Management:** `extract_project_libraries`, `merge_library_items`, `diff_library_files`, and `normalize_library_file`.
- **KiCad Import:** `import_kicad_file(source_path, output_path, preview_svg=...)` for `.kicad_mod` (with automatic Y-down → Y-up conversion) and `.kicad_sym`.
