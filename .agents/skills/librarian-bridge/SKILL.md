---
name: librarian-bridge
description: Domain workflow for auditing, authoring, normalizing, and managing CadSoft EAGLE v6.6.0 library files (.lbr), emitting human-reviewable EAGLE .scr scripts and isolated staged .lbr outputs, and verifying results with eagle6-mcp.
---

# EAGLE v6 Librarian Workflow

Follow this safety-first workflow when working with CadSoft EAGLE v6.6.0 `.lbr` files:

1. **Read-Only Inspection First:** Parse and audit the target `.lbr` (or embedded `<libraries>` in `.sch`/`.brd`) before proposing changes. Check for off-grid symbol pins (`0.1"` / `2.54 mm`), missing `tKeepout` courtyards, silkscreen-over-pad collisions, missing `>NAME`/`>VALUE` placeholders, and incomplete `<connects>`.
2. **Script-First Edits for Existing Libraries:** Emit human-reviewable EAGLE `.scr` scripts (`GRID MM;`, `EDIT <name>.pac;`, `EDIT <name>.sym;`, `EDIT <name>.dev;`, `GRID LAST;`) so the user can apply changes inside the EAGLE Library Editor with full **Undo** support.
3. **Isolated Output for New/Harvested Libraries:** When generating a brand-new `.lbr` or extracting embedded libraries from a project, write to a dedicated output/staging path rather than overwriting an existing production `.lbr`.
4. **Verify Before Handoff:** Validate generated `.scr` / `.lbr` artifacts via SVG visual preview, headless EAGLE v6 dry-run (when available), and `eagle6-mcp` (`inspect_library` / `inspect_library_device`) before instructing the user to import or execute in EAGLE GUI.
