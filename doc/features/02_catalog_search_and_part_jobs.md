# Feature 02: Local Library Catalog Search/Recommendation & Part Authoring Job Manifests (`eagle6-capture` Contract)

## Overview
Milestone 2a implements the decoupled part-discovery and on-demand part-creation contract between `eagle6-capture` and `eagle6-librarian` — with zero code coupling between repositories.

1. **Local Library Catalog (`catalog.py`):** Scans `.lbr` directories (and optionally embedded `.sch`/`.brd` project libraries) read-only, pairs each deviceset with its package variants, BOM attributes (`MFG`/`MPN`), and `LibraryAuditor` health score, and serves ranked search/recommendation results.
2. **Part Authoring Job Store (`jobs.py`):** Defines the contract-first JSON manifest schema (`PartAuthoringJob`, `PartJobRequest`, `PartSpec`, `PackageVariantSpec`, `PinSpec`, `DatasheetSource`, `JobArtifact`) and persistent `JobStore` tracking jobs through `queued → researching → spec_ready → generating → verifying → ready_for_review | completed | failed`.

## Architecture
- [`src/eagle6_librarian/catalog.py`](../../src/eagle6_librarian/catalog.py):
  - `LibraryCatalog.from_paths(...)`: Recursively indexes `.lbr` files (and `.sch`/`.brd` with `include_projects=True`), cleanly recording legacy pre-v6 binary or malformed files in `skipped_files` instead of aborting scans.
  - `LibraryCatalog.search(SearchQuery)`: Supports free-text tokens (MPN, deviceset, MFG, package, description, symbol/library), prefix, package substring, package type (`smd`/`tht`/`mixed`), pin-count range, and `only_passing`. Applies an audit-health boost/penalty so vetted parts always outrank defective footprints.
  - `LibraryCatalog.recommend(SearchQuery)`: Returns structured JSON including `passing_count` and `suggest_create_job: bool` (`True` whenever zero audit-passing local parts match).
  - `save_index()` / `load_index()`: JSON index caching with a protected-extension guard refusing `.lbr`/`.sch`/`.brd`/`.dru`.
- [`src/eagle6_librarian/jobs.py`](../../src/eagle6_librarian/jobs.py):
  - `PartSpec`: Multi-gate, multi-variant declarative part schema (`deviceset_name`, `prefix`, `datasheets`, `pins`, `variants` with per-variant `mpn`, `family`, `ipc_density`, `dimensions_mm`, and optional `pin_map`) designed to feed directly into Milestone 2b (`ipc7351.py`) and Milestone 3 (`gen-part`).
  - `JobStore`: Directory-backed JSON store (`create`, `get`, `list`, `update_status`, `attach_spec`, `add_artifact`) with path-traversal protection on `job_id` and full timestamped history.
- [`src/eagle6_librarian/cli.py`](../../src/eagle6_librarian/cli.py):
  - `eagle6-librarian search <paths...> [filters] [--save-index FILE] [--from-index] [--json]`
  - `eagle6-librarian recommend <paths...> --query Q [filters] [--json]`
  - `eagle6-librarian job create|list|status|attach-spec [--jobs-dir DIR] [--json]`

## Usage Examples
```bash
# Search local libraries and cache a JSON index
eagle6-librarian search ~/hdw/libraries/ --query "SOIC8" --only-passing --save-index catalog.json --json

# Ask for recommendations (returns suggest_create_job=true if no vetted part matches)
eagle6-librarian recommend catalog.json --from-index --query "STM32H743" --json

# Submit a Part Authoring Job when a part is missing
eagle6-librarian job create --query "dual op-amp" --mpn LM358 --package SOIC8 --package TSSOP8 --json

# Attach a validated multi-variant PartSpec JSON (advances job to spec_ready)
eagle6-librarian job attach-spec <job_id> lm358_spec.json --json
```

## Verification
- Added `tests/test_catalog.py` (5 tests) and `tests/test_jobs.py` (3 tests).
- `pytest -v`: **23/23 passed** in `0.28s`.
- Verified live CLI output on `tests/fixtures/` for `search` and `recommend`.
