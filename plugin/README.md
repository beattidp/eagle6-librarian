# `eagle6-librarian` Antigravity Plugin

Portable Antigravity plugin bundle exposing the decoupled `eagle6-librarian-mcp` server, safety rules, and librarian workflow skill for CadSoft EAGLE v6.6.0.

## Installation
1. Install the Python package with the `mcp` extra into your `eagle6-librarian` virtualenv:
   ```bash
   pip install -e ".[mcp]"
   ```
2. Ensure `eagle6-librarian-mcp` is on your `PATH` (or update `plugin/mcp_config.json` with the full path to `<pyenv_root>/versions/eagle6-librarian/bin/eagle6-librarian-mcp`).
3. Copy or symlink `plugin/` into `~/.gemini/config/plugins/eagle6-librarian/` and enable it in the Antigravity Plugins Manager.
