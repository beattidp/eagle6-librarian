# EAGLE v6 Library Safety Rules (`eagle6-librarian`)

- Never directly mutate production `.lbr`, `.sch`, or `.brd` XML files in place.
- Emit edits to existing `.lbr` files as human-reviewable EAGLE v6.6.0 `.scr` scripts (`GRID MM;`, `EDIT '<name>.(pac|sym|dev)';`, `GRID LAST;`) so the designer can review and run `SCRIPT '<path>';` inside the EAGLE Library Editor with full Undo support.
- Write newly generated, harvested, or normalized `.lbr` files to isolated staging paths (`write_staged_lbr` / `--output-dir`) and verify them via `audit_library` and `eagle6-mcp` (`inspect_library`) before recommending adoption.
- Enforce strict EAGLE v6.6.0 standards: schematic symbol pins on the `0.1"` (`2.54 mm`) grid, `tPlace` (21) silkscreen clear of copper pads, `tKeepout` (39) IPC courtyards, `tDocu` (51) assembly outlines, `>NAME`/`>VALUE` vector labels, and 100% `<connects>` completeness.
