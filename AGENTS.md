# AGENTS.md — `eagle6-librarian`

## Project Overview
`eagle6-librarian` is a standalone Linux library management, auditing, and part-authoring toolkit for **CadSoft EAGLE v6.6.0** XML library files (`.lbr`). It helps create, validate, normalize, and manage schematic symbols, IPC-7351B land patterns (packages), and multi-variant devicesets, emitting human-reviewable EAGLE `.scr` scripts (and optionally isolated new/staged `.lbr` files).

It is designed as a decoupled sibling to `eagle6-mcp` (inspection, ERC/DRC, rendering, staged script validation), `eagle6-placer` (component auto-placement), and `eagle6-freerouting` (autorouting), with zero code coupling between repositories.

## Core Safety Invariants
1. **Never Mutate Production `.lbr`/`.sch`/`.brd` Files In-Place:** Never silently overwrite an existing user `.lbr`, `.sch`, or `.brd` XML file on disk. Direct XML mutation of project files risks breaking CadSoft EAGLE v6 forward/back-annotation, and unreviewed overwrites of shared `.lbr` files can silently break existing designs.
2. **Script-First Edits & Isolated Staging:** Edits to existing `.lbr` libraries must be emitted as human-reviewable EAGLE `.scr` scripts (`EDIT <name>.pac;`, `EDIT <name>.sym;`, `EDIT <name>.dev;`, etc.) so the user can review and execute them in the EAGLE Library Editor with full **Undo** support. Newly generated or harvested `.lbr` files must be written to isolated output/staging paths (never overwriting an existing `.lbr` without explicit opt-in).
3. **Strict EAGLE v6.6.0 Schema & Grid Compliance:**
   - Schematic `<symbol>` pins must lie on the standard `0.1 inch` (`2.54 mm`) grid unless explicitly overridden.
   - Packages must follow EAGLE v6.6.0 layer conventions (`tPlace` 21 silkscreen clear of pads, `tDocu` 51 assembly, `tKeepout` 39 courtyard, `tNames` 25 `>NAME`, `tValues` 27 `>VALUE`).
   - Devicesets must pass 100% pin-to-pad `<connects>` completeness and variant consistency checks before emission.
4. **Staged Verification:** Before recommending GUI execution of a generated `.scr` or adoption of a new `.lbr`, verify it via headless EAGLE v6 dry-run (or `eagle6-mcp`'s `inspect_library` / `inspect_library_device`) and inspect the SVG visual preview.

## Platform & Development Conventions
- **OS:** Linux (not tested on Windows or macOS). Avoid hardcoding user-specific home paths in source code or public docs (use `Path.home()` in code and `<username>` in docs).
- **Python Environment:** Managed via `pyenv` virtualenv named `eagle6-librarian` (see `.python-version`). Keep `requirements.txt` updated with `>=` constraints.
- **Repository Layout:**
  - `src/eagle6_librarian/`: Modular, object-oriented Python package with comprehensive docstrings and engineering rationale comments.
  - `tests/`: `pytest` unit and regression tests, plus synthetic EAGLE v6 `.lbr` fixtures in `tests/fixtures/`.
  - `doc/`: Design specifications (`doc/specification.md`), dated plans (`doc/plans/YYYY-MM-DD_*.md`), numbered feature docs (`doc/features/01_*.md`), dated walkthroughs (`doc/walkthroughs/YYYY-MM-DD_*.md`), and dated worklogs (`doc/worklogs/YYYY-MM-DD_*.md`).
  - `plugin/`: Portable Antigravity plugin bundle assets and manifest (added once MCP server is implemented).
- **Rule:** Never place source code or design-specific documentation in the project root directory.

## Session State Stack (Push / Pop)
- `STATE.md` in the project root holds the primary project context and must **not** be overwritten when temporarily pivoting to an auxiliary task in a dedicated top-level folder (such as `tools/`).
- **Push State:** When pivoting to a self-contained sub-task in a top-level folder, create `<folder>/STATE.md` to track that sub-task while preserving root `STATE.md`.
- **Pop State:** Once complete, mark `<folder>/STATE.md` resolved (or remove/archive it) and resume from root `STATE.md`.
- At session start, follow `.agents/skills/resume-session/SKILL.md`.
- At session end, follow `.agents/skills/session-handoff/SKILL.md`.
