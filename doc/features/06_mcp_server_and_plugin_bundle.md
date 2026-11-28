# Feature 06: Decoupled MCP Server (`eagle6-librarian-mcp`) & Antigravity Plugin Bundle

## Overview
Milestone 5 exposes the entire `eagle6-librarian` toolkit over a decoupled stdio MCP server (`eagle6-librarian-mcp`) and packages it into a portable Antigravity plugin bundle (`plugin/`), enabling both interactive agent workflows and zero-coupling integration with `eagle6-capture` and `eagle6-mcp`.

## Architecture
- [`src/eagle6_librarian/mcp_server.py`](../../src/eagle6_librarian/mcp_server.py):
  - Compatible with both `mcp >= 2.0` (`MCPServer`) and `mcp 1.x` (`FastMCP`).
  - Exposes **15 structured JSON-returning MCP tools**:
    - **Auditing:** `audit_library`
    - **Catalog & `eagle6-capture` Part Jobs:** `search_parts`, `recommend_parts`, `create_part_job`, `list_part_jobs`, `get_part_job`, `attach_part_spec`, `run_part_job`
    - **Parametric & Multi-Variant Authoring:** `generate_package`, `generate_part`
    - **Library Management & KiCad Import:** `extract_project_libraries`, `merge_library_items`, `diff_library_files`, `normalize_library_file`, `import_kicad_file`
- [`plugin/`](../../plugin/):
  - `plugin/plugin.json`: Antigravity plugin manifest referencing `assets/logo.svg` and suggested prompts.
  - `plugin/mcp_config.json`: Stdio MCP server registration (`eagle6-librarian-mcp`).
  - `plugin/rules/AGENTS.md`: EAGLE v6 library safety invariants (never mutate production files in place, script-first `.scr` & isolated staged `.lbr`, strict `0.1"` grid & IPC-7351B layers, staged verification via `eagle6-mcp`).
  - `plugin/skills/eagle6-librarian/SKILL.md`: End-to-end librarian workflow skill.
  - `plugin/README.md`: Installation instructions.

## Verification
- Installed `mcp>=1.0` (`mcp 2.3.0`) into the `eagle6-librarian` pyenv virtualenv and refreshed `requirements.txt` with `>=` constraints.
- Added `tests/test_mcp_server.py` covering all MCP tool families (audit, search, recommend, full `eagle6-capture` job lifecycle, package generation, extract/merge/diff/normalize, KiCad import) and plugin bundle manifest/asset integrity.
- `pytest -v`: **60/60 passed** in `1.74s`.
