# 08 — DigiKey ProductSearch v4 Client, MCP Tools & CLI

## Overview
Adds live, ToS-compliant part search, parametric lookup, media, and substitution support via the [DigiKey ProductSearch v4 API](https://developer.digikey.com/) (`src/eagle6_librarian/digikey_client.py`).

## Terms & Conditions & Security Guarantees
- **OAuth 2.0 `client_credentials`:** Reads `CLIENT_ID:CLIENT_SECRET` from `~/.digikey-api-key` (never stored in Git), exchanges for a short-lived in-memory Bearer token via `POST /v1/oauth2/token`, and redacts all secrets/tokens from errors.
- **Ephemeral Only:** Responses are returned strictly in memory (`ephemeral_only: true`) and never cached or persisted to disk.
- **Attribution & Non-Aggregation:** Every response carries `"Data provided by DigiKey"` and unmodified `product_url`/`datasheet_url` links. Never blend DigiKey and Mouser data without distinct source attribution.
- **Throttle Protection & Fail-Closed Status:** Enforces a `1.2 s` minimum interval and maps HTTP `403`/`429` to `disabled_throttled` (DigiKey applies a 10-minute `403` lockout on rate-limit violations). Missing/malformed or invalid credentials fail closed with an initial `warning` notice.

## MCP Tools (`eagle6-librarian-mcp`)
- `get_digikey_status(verify_live=False)`
- `search_digikey_parts(query, limit=10, in_stock_only=True, exclude_marketplace=True)`
- `get_digikey_product_details(product_number)`
- `get_digikey_media(product_number)`
- `get_digikey_substitutions(product_number)`

## CLI Commands
```bash
eagle6-librarian digikey-status --verify --json
eagle6-librarian digikey-search LM358DR --limit 2
eagle6-librarian digikey-details LM358DR2G
```

## Verification
- Unit tests: `tests/test_digikey_client.py` (`pytest -q` → **69 passed**).
- Live smoke tests: `digikey-status --verify --json` (`enabled: true, validated: true`) and `digikey-search LM358DR --limit 2`.
