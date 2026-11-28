"""Unit and CLI tests for the local EAGLE v6 library catalog, search & recommend engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eagle6_librarian.catalog import LibraryCatalog, SearchQuery
from eagle6_librarian.cli import main as cli_main

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_catalog_indexes_directory_and_skips_legacy_binary(tmp_path: Path) -> None:
    """Scanning a directory indexes valid .lbr files and records legacy binaries in skipped_files."""
    # Copy clean_basic.lbr and flawed_audit.lbr into tmp_path alongside a legacy binary .lbr.
    for name in ("clean_basic.lbr", "flawed_audit.lbr"):
        (tmp_path / name).write_text((FIXTURES_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "legacy_v5.lbr").write_bytes(b"\x10\x00\x00\x00binary")

    cat = LibraryCatalog.from_paths([tmp_path])
    deviceset_names = {e.deviceset for e in cat.entries}
    assert deviceset_names == {"R-US", "GENERIC-IC8", "BAD_DEV"}
    assert len(cat.skipped_files) == 1
    assert "legacy_v5.lbr" in cat.skipped_files[0]["path"]

    by_name = {e.deviceset: e for e in cat.entries}
    assert by_name["GENERIC-IC8"].audit_passed is True
    assert by_name["BAD_DEV"].audit_passed is False
    assert by_name["BAD_DEV"].audit_errors > 0


def test_catalog_search_by_mpn_package_and_pins() -> None:
    """Search supports MPN, prefix, package, package_type, and pin-count filters."""
    cat = LibraryCatalog.from_paths([FIXTURES_DIR], include_projects=True)

    # Exact MPN lookup
    mpn_hits = cat.search(SearchQuery(query="LM358DR"))
    assert len(mpn_hits) == 1
    assert mpn_hits[0].entry.deviceset == "GENERIC-IC8"
    assert any("MPN" in r for r in mpn_hits[0].matched_reasons)

    # Filter by prefix + package_type + min_pins
    ic_hits = cat.search(SearchQuery(prefix="U", package_type="smd", min_pins=8))
    assert [h.entry.deviceset for h in ic_hits] == ["GENERIC-IC8"]

    # Embedded .sch library included when include_projects=True
    cap_hits = cat.search(SearchQuery(prefix="C", package="0603"))
    assert [h.entry.deviceset for h in cap_hits] == ["C-US"]


def test_recommend_signals_suggest_create_job_when_missing_or_failing() -> None:
    """recommend() returns suggest_create_job=False for vetted hits and True when missing/failing."""
    cat = LibraryCatalog.from_paths([FIXTURES_DIR])

    rec_found = cat.recommend(SearchQuery(query="SOIC8"))
    assert rec_found["found"] is True
    assert rec_found["passing_count"] == 1
    assert rec_found["suggest_create_job"] is False

    rec_missing = cat.recommend(SearchQuery(query="STM32H743"))
    assert rec_missing["found"] is False
    assert rec_missing["passing_count"] == 0
    assert rec_missing["suggest_create_job"] is True

    # BAD_DEV exists, but fails audit -> suggest_create_job must still be True!
    rec_bad = cat.recommend(SearchQuery(query="BAD_DEV"))
    assert rec_bad["found"] is True
    assert rec_bad["passing_count"] == 0
    assert rec_bad["suggest_create_job"] is True


def test_catalog_index_save_load_and_safety_guard(tmp_path: Path) -> None:
    """JSON index round-trips cleanly and refuses protected EAGLE extensions."""
    cat = LibraryCatalog.from_paths([FIXTURES_DIR])
    with pytest.raises(ValueError):
        cat.save_index(tmp_path / "forbidden.lbr")

    idx_path = tmp_path / "catalog.json"
    cat.save_index(idx_path)
    reloaded = LibraryCatalog.load_index(idx_path)
    assert len(reloaded.entries) == len(cat.entries)
    assert {e.deviceset for e in reloaded.entries} == {e.deviceset for e in cat.entries}


def test_cli_search_and_recommend_roundtrip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI search/recommend emit valid JSON and support --save-index / --from-index."""
    idx_path = tmp_path / "idx.json"
    rc1 = cli_main(
        [
            "search",
            str(FIXTURES_DIR),
            "--query",
            "0805",
            "--only-passing",
            "--save-index",
            str(idx_path),
            "--json",
        ]
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["count"] == 1
    assert out1["matches"][0]["entry"]["deviceset"] == "R-US"

    rc2 = cli_main(
        [
            "recommend",
            str(idx_path),
            "--from-index",
            "--query",
            "TPS54302",
            "--json",
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["suggest_create_job"] is True
