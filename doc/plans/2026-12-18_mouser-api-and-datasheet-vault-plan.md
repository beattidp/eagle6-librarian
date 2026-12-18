# Plan: Mouser Search API & Persistent Datasheet Reference Vault

*Date: 2026-12-18*

## Goal
Integrate the [Mouser Search API](https://api.mouser.com/api/docs/V1) into `eagle6-librarian` for live, ToS-compliant part search and selection, paired with a persistent local reference vault for manufacturer datasheets and mechanical drawings.

## Terms of Service Guardrails
- **Zero caching / storage of Mouser data:** No Mouser pricing, stock, or catalog JSON is ever written to disk, SQLite, or AI memory ledgers.
- **Attribution & unmodified links:** Every response carries `Data provided by Mouser Electronics` and unmodified `ProductDetailUrl` / `DataSheetUrl` links.
- **API key hygiene:** Loaded strictly from `~/.mouser-api-key` and redacted from all error messages and logs.
- **Rate limiting:** Client-side minimum interval of `2.2 s` between consecutive requests.
- **Fail-closed availability:** If `~/.mouser-api-key` is missing, empty, invalid/unauthorized (`MouserAuthError`), or unreachable, Mouser API features disable themselves cleanly and emit an initial warning notice; in `Eagle6-Maker` UI (Phases 2–3), Mouser controls are hidden while the warning banner is shown.

## Phased Rollout
1. **Phase 1 (`eagle6-librarian`) — Complete:**
   - `mouser_client.py`: Zero-dependency stdlib client wrapping `v1/search/keyword`, `v1/search/partnumber`, `v2/search/keywordandmanufacturer`, and `v2/search/partnumberandmanufacturer`.
   - `datasheet_store.py`: Persistent, content-hashed vault (`~/.eagle6-librarian/datasheets/`) for manufacturer datasheets, mechanical drawings, and application notes supplied via URL or local file.
   - MCP tools: `search_mouser_parts`, `store_part_reference`, `list_part_references`.
   - CLI commands: `mouser-search`, `ref add`, `ref list`.
2. **Phase 2 (`Eagle6-Maker` AI Drawer):**
   - Update AI Drawer system prompts to follow local-first search → `search_mouser_parts` → user confirmation → `store_part_reference` (with URL or local file fallback when `datasheet_available` is `false`) → `create_part_job` / `attach_part_spec` / `run_part_job`.
   - Explicitly forbid persisting Mouser pricing/stock/catalog data into `MemoryLedger` or `KnowledgeStore`.
3. **Phase 3 (`Eagle6-Maker` UI & Drag/Drop Delivery):**
   - Add ephemeral Mouser Search UI panel with attribution and unmodified links.
   - Add URL input and drag-and-drop upload from the system file browser into `DatasheetStore` when a datasheet or mechanical drawing is missing.
