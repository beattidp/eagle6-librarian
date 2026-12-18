# 07 — Mouser Search API & Persistent Datasheet Reference Vault

## Overview
Adds live, ToS-compliant part search via the [Mouser Search API](https://api.mouser.com/api/docs/V1) (`src/eagle6_librarian/mouser_client.py`) and a persistent, content-hashed reference vault for manufacturer datasheets and mechanical drawings (`src/eagle6_librarian/datasheet_store.py`).

## Terms of Service & Security Guarantees
- **Key Storage:** Reads strictly from `~/.mouser-api-key` (never stored in tracked Git sources). Redacts raw and URL-encoded keys from all exception messages.
- **Ephemeral Only:** Mouser search responses are returned strictly in memory (`ephemeral_only: true`) and never cached or persisted to disk.
- **Attribution & Links:** Every response includes `"Data provided by Mouser Electronics"` and unmodified `product_detail_url` / `datasheet_url` fields.
- **Rate Limiting:** Thread-safe minimum-interval limiter defaults to `2.2 s` between consecutive requests.
- **Reference Vault Separation:** `DatasheetStore` stores only manufacturer engineering reference files (datasheets, mechanical drawings, application notes), never Mouser catalog/pricing/stock data.

## Reference Vault Layout
- Default directory: `~/.eagle6-librarian/datasheets/` (overridable via `EAGLE6_LIBRARIAN_DATASHEETS_DIR` or `--store-dir`).
- Files stored under `files/<mfg>__<mpn>__<doc_kind>__<sha256[:8]><ext>` and indexed in `index.json`.
- Duplicate `(mpn, doc_kind, sha256)` entries return the existing record without copying again.
- `StoredDocument.to_datasheet_source_dict()` maps directly to `DatasheetSource` in `jobs.py`.

## MCP Tools (`eagle6-librarian-mcp`)
- `get_mouser_status(verify_live=False)` — Returns `{enabled, configured, validated, status, warning, key_path}` so callers and UIs can hide Mouser controls and show an initial warning notice when the key is missing or invalid.
- `search_mouser_parts(query, mode="keyword", manufacturer=None, in_stock_only=True, rohs_only=False, exact=False, limit=10)` — Fail-closed: when disabled (`disabled_missing_key` / `disabled_invalid_key`), returns `enabled: false`, `parts: []`, and `warning` instead of crashing.
- `store_part_reference(mpn, manufacturer="", doc_kind="datasheet", url=None, local_path=None, notes="", store_dir=None)`
- `list_part_references(mpn=None, manufacturer=None, doc_kind=None, store_dir=None)`

## CLI Commands
```bash
# Check Mouser API key availability / live validity
eagle6-librarian mouser-status --verify --json

# Live ephemeral Mouser search
eagle6-librarian mouser-search LM358DR --mode partnumber --limit 2
eagle6-librarian mouser-search STM32G030 --mfg STMicroelectronics --json

# Persistent reference vault
eagle6-librarian ref add --mpn LM358DR --mfg "Texas Instruments" --kind datasheet --file ~/Downloads/lm358.pdf
eagle6-librarian ref add --mpn U024-V2 --mfg M5Stack --kind datasheet --url https://www.mouser.com/datasheet/3/3804/1/Unit_JoyStick2.pdf
eagle6-librarian ref list --mpn LM358
```

## Verification
- Unit tests: `tests/test_mouser_and_references.py` (mocked HTTP, rate limiter, key redaction, SHA-256 deduplication, MCP tools, CLI).
- Live smoke test: `eagle6-librarian mouser-search LM358DR --mode partnumber --limit 2`.
