"""Unit tests for the read-only EAGLE v6.6.0 XML parser."""

from __future__ import annotations

from pathlib import Path

import pytest

from eagle6_librarian.models import Layer, parse_eagle_rotation
from eagle6_librarian.parser import (
    EagleParseError,
    LegacyBinaryEagleError,
    parse_eagle_file,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_parse_clean_basic_lbr() -> None:
    """Parse standalone clean_basic.lbr and verify packages, symbols, devicesets."""
    doc = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr")
    assert doc.version == "6.6.0"
    assert doc.source_kind == "lbr"
    assert int(Layer.TKEEPOUT) in doc.layers
    assert "clean_basic" in doc.libraries

    lib = doc.libraries["clean_basic"]
    assert set(lib.packages.keys()) == {"R0805", "SOIC8"}
    assert set(lib.symbols.keys()) == {"R-US", "IC8"}
    assert set(lib.devicesets.keys()) == {"R-US", "GENERIC-IC8"}

    r0805 = lib.packages["R0805"]
    assert len(r0805.smds) == 2
    assert r0805.has_layer_geometry(int(Layer.TKEEPOUT))
    assert r0805.has_layer_geometry(int(Layer.TDOCU))

    ds_r = lib.devicesets["R-US"]
    assert ds_r.prefix == "R"
    assert ds_r.uservalue is True
    assert len(ds_r.devices) == 1
    dev = ds_r.devices[0]
    assert dev.package == "R0805"
    assert dev.technologies[""].attributes["MFG"].value == "YAGEO"
    assert dev.technologies[""].attributes["MPN"].value == "RC0805FR-0710KL"


def test_parse_embedded_schematic_library() -> None:
    """Parse embedded <libraries> inside an EAGLE v6 .sch file."""
    doc = parse_eagle_file(FIXTURES_DIR / "embedded_sample.sch")
    assert doc.source_kind == "sch"
    assert list(doc.libraries.keys()) == ["embedded_rcl"]
    lib = doc.libraries["embedded_rcl"]
    assert "C0603" in lib.packages
    assert "C-US" in lib.symbols
    assert "C-US" in lib.devicesets


def test_detects_legacy_binary_eagle_file(tmp_path: Path) -> None:
    """Reject pre-v6 binary EAGLE files with LegacyBinaryEagleError."""
    legacy_file = tmp_path / "legacy_v5.lbr"
    legacy_file.write_bytes(b"\x10\x00\x00\x00\x05\x00binary eagle data")
    with pytest.raises(LegacyBinaryEagleError):
        parse_eagle_file(legacy_file)


def test_rejects_malformed_xml_and_missing_file(tmp_path: Path) -> None:
    """Raise EagleParseError on bad XML and FileNotFoundError on missing paths."""
    bad_xml = tmp_path / "broken.lbr"
    bad_xml.write_text("<not-eagle><foo/></not-eagle>", encoding="utf-8")
    with pytest.raises(EagleParseError):
        parse_eagle_file(bad_xml)

    with pytest.raises(FileNotFoundError):
        parse_eagle_file(tmp_path / "does_not_exist.lbr")


def test_parse_eagle_rotation_variants() -> None:
    """Verify EAGLE rotation string parsing (R, MR, SMR)."""
    assert parse_eagle_rotation("R0") == (0.0, False, False)
    assert parse_eagle_rotation("R90") == (90.0, False, False)
    assert parse_eagle_rotation("MR180") == (180.0, True, False)
    assert parse_eagle_rotation("SMR270") == (270.0, True, True)
