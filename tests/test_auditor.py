"""Unit and regression tests for the EAGLE v6.6.0 LibraryAuditor."""

from __future__ import annotations

import json
from pathlib import Path

from eagle6_librarian.auditor import AuditConfig, LibraryAuditor, Severity
from eagle6_librarian.models import (
    Connect,
    Device,
    Deviceset,
    Gate,
    Layer,
    Library,
    Package,
    Pin,
    Smd,
    Symbol,
    Text,
    Wire,
)
from eagle6_librarian.parser import parse_eagle_file

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_clean_fixture_passes_strict_audit() -> None:
    """clean_basic.lbr should pass with zero findings even with BOM/vector checks on."""
    doc = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr")
    auditor = LibraryAuditor(
        AuditConfig(require_vector_font=True, require_bom_attributes=True)
    )
    report = auditor.audit_document(doc)
    assert report.passed is True
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.info_count == 0
    assert "PASS" in report.format_text()


def test_embedded_schematic_fixture_passes_audit() -> None:
    """embedded_sample.sch should pass default audit with zero findings."""
    doc = parse_eagle_file(FIXTURES_DIR / "embedded_sample.sch")
    report = LibraryAuditor().audit_document(doc)
    assert report.passed is True
    assert report.findings == []


def test_flawed_fixture_triggers_all_expected_rules() -> None:
    """flawed_audit.lbr must trigger every deliberate symbol, package, deviceset, and hygiene rule."""
    doc = parse_eagle_file(FIXTURES_DIR / "flawed_audit.lbr")
    report = LibraryAuditor().audit_document(doc)

    assert report.passed is False
    rule_ids = {f.rule_id for f in report.findings}

    expected_rules = {
        "SYM-001",  # off-grid pin
        "SYM-002",  # duplicate pin name
        "SYM-003",  # missing >NAME on symbol
        "SYM-004",  # missing >VALUE on symbol
        "PKG-001",  # silkscreen crossing SMD pads
        "PKG-002",  # missing tKeepout courtyard
        "PKG-003",  # missing tDocu assembly outline
        "PKG-004",  # missing >VALUE on package
        "PKG-005",  # low text ratio (4% < 8%)
        "PKG-006",  # zero-width silkscreen wire
        "PKG-007",  # annular ring 0.05 mm < 0.15 mm
        "PKG-008",  # duplicate pad name '3'
        "DEV-001",  # dangling pin 'OUT'
        "DEV-002",  # bogus pin 'GHOST_PIN' / pad '99'
        "DEV-003",  # empty prefix
        "HYG-001",  # orphan symbol ORPHAN_SYM
        "HYG-002",  # orphan package ORPHAN_PKG
    }
    missing = expected_rules - rule_ids
    assert not missing, f"Expected rules not triggered: {sorted(missing)}"

    # Verify JSON serialization round-trips cleanly.
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["passed"] is False
    assert payload["summary"]["errors"] == report.error_count
    assert len(payload["findings"]) == len(report.findings)


def test_rotated_smd_exact_obb_clearance() -> None:
    """Regression test: rotated SMD (R90) swaps dx/dy extents for silkscreen clearance."""
    # Pad centered at (0, 0) with dx=2.0, dy=0.5 rotated R90 -> spans x in [-0.25, 0.25], y in [-1.0, 1.0].
    # A horizontal silkscreen wire at y=1.05 encroaches on the rotated pad (clearance < 0.15),
    # whereas a vertical wire at x=0.60 is clear (0.60 - 0.25 - 0.075 = 0.275 >= 0.15).
    pkg = Package(
        name="ROT_TEST",
        smds=[Smd(name="1", x=0.0, y=0.0, dx=2.0, dy=0.5, layer=1, rot="R90")],
        wires=[
            Wire(x1=0.60, y1=-0.5, x2=0.60, y2=0.5, width=0.15, layer=int(Layer.TPLACE)),
            Wire(x1=-0.5, y1=1.05, x2=0.5, y2=1.05, width=0.15, layer=int(Layer.TPLACE)),
            Wire(x1=-1.5, y1=1.5, x2=1.5, y2=1.5, width=0.05, layer=int(Layer.TKEEPOUT)),
            Wire(x1=-0.5, y1=0.5, x2=0.5, y2=0.5, width=0.127, layer=int(Layer.TDOCU)),
        ],
        texts=[
            Text(value=">NAME", x=0.0, y=2.0, size=0.8, layer=int(Layer.TNAMES), ratio=10),
            Text(value=">VALUE", x=0.0, y=-2.0, size=0.8, layer=int(Layer.TVALUES), ratio=10),
        ],
    )
    lib = Library(name="rot_lib", packages={"ROT_TEST": pkg})
    findings = LibraryAuditor().audit_library(lib, check_hygiene=False)
    pkg001 = [f for f in findings if f.rule_id == "PKG-001"]
    assert len(pkg001) == 1
    assert pkg001[0].severity is Severity.ERROR


def test_multipad_connect_accepted_without_false_positive() -> None:
    """EAGLE v6 allows space-separated multi-pad connects (e.g. pad='1 2')."""
    pkg = Package(
        name="DUAL_GND",
        smds=[
            Smd(name="1", x=-1.0, y=0.0, dx=0.8, dy=0.8, layer=1),
            Smd(name="2", x=1.0, y=0.0, dx=0.8, dy=0.8, layer=1),
        ],
        wires=[
            Wire(x1=-2.0, y1=1.0, x2=2.0, y2=1.0, width=0.05, layer=int(Layer.TKEEPOUT)),
            Wire(x1=-1.0, y1=0.5, x2=1.0, y2=0.5, width=0.127, layer=int(Layer.TDOCU)),
        ],
        texts=[
            Text(value=">NAME", x=0.0, y=1.5, size=0.8, layer=int(Layer.TNAMES), ratio=10),
            Text(value=">VALUE", x=0.0, y=-1.5, size=0.8, layer=int(Layer.TVALUES), ratio=10),
        ],
    )
    sym = Symbol(
        name="GND_SYM",
        pins=[Pin(name="GND", x=0.0, y=0.0, direction="pwr")],
        texts=[
            Text(value=">NAME", x=0.0, y=2.54, size=1.778, layer=int(Layer.NAMES)),
            Text(value=">VALUE", x=0.0, y=-2.54, size=1.778, layer=int(Layer.VALUES)),
        ],
    )
    ds = Deviceset(
        name="GND_PART",
        prefix="J",
        gates=[Gate(name="G$1", symbol="GND_SYM")],
        devices=[
            Device(
                name="",
                package="DUAL_GND",
                connects=[Connect(gate="G$1", pin="GND", pad="1 2", route="all")],
            )
        ],
    )
    lib = Library(
        name="multi_lib",
        packages={"DUAL_GND": pkg},
        symbols={"GND_SYM": sym},
        devicesets={"GND_PART": ds},
    )
    findings = LibraryAuditor().audit_library(lib)
    assert findings == []
