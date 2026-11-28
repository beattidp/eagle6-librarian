"""Unit and CLI tests for Milestone 4 (lib_ops: extract/merge/diff/normalize & kicad_import)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.cli import main as cli_main
from eagle6_librarian.kicad_import import parse_kicad_mod_text, parse_kicad_sym_text
from eagle6_librarian.lib_ops import (
    diff_libraries,
    extract_libraries,
    merge_libraries,
    normalize_library,
)
from eagle6_librarian.models import Layer, Library
from eagle6_librarian.parser import parse_eagle_file

FIXTURES_DIR = Path(__file__).parent / "fixtures"

SAMPLE_KICAD_MOD = """(footprint "Resistor_SMD:R_0603_1608Metric" (version 20221018) (generator pcbnew)
  (layer "F.Cu")
  (descr "Resistor SMD 0603 (1608 Metric)")
  (fp_text reference "REF**" (at 0 -1.43) (layer "F.SilkS"))
  (fp_text value "R_0603" (at 0 1.43) (layer "F.Fab"))
  (fp_line (start -0.25 -0.75) (end 0.25 -0.75) (stroke (width 0.15) (type solid)) (layer "F.SilkS"))
  (fp_line (start -0.25 0.75) (end 0.25 0.75) (stroke (width 0.15) (type solid)) (layer "F.SilkS"))
  (fp_rect (start -0.8 -0.4) (end 0.8 0.4) (stroke (width 0.1) (type solid)) (layer "F.Fab"))
  (fp_rect (start -1.48 -0.73) (end 1.48 0.73) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
  (pad "1" smd roundrect (at -0.825 -0.1) (size 0.8 0.95) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))
  (pad "2" smd roundrect (at 0.825 0.1) (size 0.8 0.95) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))
)
"""

SAMPLE_KICAD_SYM = """(kicad_symbol_lib (version 20220914) (generator kicad_symbol_editor)
  (symbol "LDO_3V3" (in_bom yes) (on_board yes)
    (symbol "LDO_3V3_0_1"
      (rectangle (start -5.08 5.08) (end 5.08 -5.08))
    )
    (symbol "LDO_3V3_1_1"
      (pin power_in line (at -7.62 2.54 0) (length 2.54) (name "VIN") (number "1"))
      (pin power_in line (at 0 -7.62 90) (length 2.54) (name "GND") (number "2"))
      (pin power_out line (at 7.62 2.54 180) (length 2.54) (name "VOUT") (number "3"))
    )
  )
)
"""


def test_extract_embedded_and_selective_deviceset(tmp_path: Path) -> None:
    """Harvest embedded library from .sch and selectively extract one deviceset from .lbr."""
    res_sch = extract_libraries(FIXTURES_DIR / "embedded_sample.sch", tmp_path / "from_sch")
    assert len(res_sch["extracted"]) == 1
    ext_lbr = Path(res_sch["extracted"][0]["path"])
    assert ext_lbr.is_file()
    reparsed = parse_eagle_file(ext_lbr)
    assert "C-US" in reparsed.libraries["embedded_rcl"].devicesets

    # Selective extraction: R-US only -> must exclude SOIC8 and IC8
    res_sel = extract_libraries(
        FIXTURES_DIR / "clean_basic.lbr", tmp_path / "sel", devicesets=["R-US"]
    )
    sel_doc = parse_eagle_file(res_sel["extracted"][0]["path"])
    sel_lib = sel_doc.libraries["clean_basic"]
    assert set(sel_lib.devicesets.keys()) == {"R-US"}
    assert set(sel_lib.packages.keys()) == {"R0805"}
    assert set(sel_lib.symbols.keys()) == {"R-US"}


def test_merge_cherry_pick_and_rename_conflict(tmp_path: Path) -> None:
    """Cherry-picking copies transitive deps, and on_conflict='rename' rewires references."""
    base = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr").libraries["clean_basic"]
    donor = parse_eagle_file(FIXTURES_DIR / "embedded_sample.sch").libraries["embedded_rcl"]

    merged, actions = merge_libraries(base, donor, devicesets=["C-US"])
    assert "C-US" in merged.devicesets
    assert "C0603" in merged.packages
    assert "C-US" in merged.symbols
    assert any(a["kind"] == "deviceset" and a["action"] == "added" for a in actions)

    # Self-merge with rename -> R-US_IMPORT must point to R0805_IMPORT and R-US_IMPORT symbol
    renamed, ren_actions = merge_libraries(
        base, base, devicesets=["R-US"], on_conflict="rename"
    )
    assert "R-US_IMPORT" in renamed.devicesets
    ds_imp = renamed.devicesets["R-US_IMPORT"]
    assert ds_imp.gates[0].symbol == "R-US_IMPORT"
    assert ds_imp.devices[0].package == "R0805_IMPORT"
    assert any("renamed->" in a["action"] for a in ren_actions)


def test_diff_and_normalize_library() -> None:
    """diff_libraries detects drift and normalize_library fixes courtyard/width/text warnings."""
    clean = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr").libraries["clean_basic"]
    assert diff_libraries(clean, clean).has_changes is False

    flawed = parse_eagle_file(FIXTURES_DIR / "flawed_audit.lbr").libraries["flawed_audit"]
    norm, changes = normalize_library(flawed)
    assert changes  # courtyard synthesized, silk width raised, ratio fixed, placeholders added
    assert norm.packages["BAD_PKG"].has_layer_geometry(int(Layer.TKEEPOUT))
    assert diff_libraries(flawed, norm).has_changes is True

    # Verify normalized library has strictly fewer warnings than original flawed library
    auditor = LibraryAuditor(AuditConfig(require_vector_font=True))
    before_warns = sum(1 for f in auditor.audit_library(flawed) if f.severity.value == "warning")
    after_warns = sum(1 for f in auditor.audit_library(norm) if f.severity.value == "warning")
    assert after_warns < before_warns


def test_kicad_mod_and_sym_import_passes_audit() -> None:
    """KiCad .kicad_mod (with Y-flip) and .kicad_sym translate into audit-clean EAGLE primitives."""
    pkg = parse_kicad_mod_text(SAMPLE_KICAD_MOD)
    assert pkg.name == "R_0603_1608Metric"
    assert len(pkg.smds) == 2
    # Verify Y-axis negation: KiCad pad 1 at y=-0.1 -> EAGLE y=+0.1
    pad1 = next(s for s in pkg.smds if s.name == "1")
    assert pad1.y == pytest.approx(0.1)
    assert pad1.roundness == 50  # roundrect_rratio 0.25 -> 50%
    assert pkg.has_layer_geometry(int(Layer.TKEEPOUT))
    assert pkg.has_layer_geometry(int(Layer.TDOCU))

    syms = parse_kicad_sym_text(SAMPLE_KICAD_SYM)
    assert len(syms) == 1
    sym = syms[0]
    assert sym.name == "LDO_3V3"
    assert {p.name for p in sym.pins} == {"VIN", "GND", "VOUT"}

    lib = Library(name="kicad_test", packages={pkg.name: pkg}, symbols={sym.name: sym})
    findings = LibraryAuditor(AuditConfig(require_vector_font=True)).audit_library(
        lib, check_hygiene=False
    )
    assert findings == []


def test_cli_milestone4_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Smoke-test CLI extract, merge, diff, normalize, and import-kicad."""
    # extract
    assert cli_main(["extract", str(FIXTURES_DIR / "embedded_sample.sch"), "-o", str(tmp_path / "ext"), "--json"]) == 0
    ext_out = json.loads(capsys.readouterr().out)
    extracted_lbr = Path(ext_out["extracted"][0]["path"])
    assert extracted_lbr.is_file()

    # merge
    merged_lbr = tmp_path / "merged.lbr"
    assert cli_main(["merge", str(FIXTURES_DIR / "clean_basic.lbr"), str(extracted_lbr), "-o", str(merged_lbr), "--json"]) == 0
    capsys.readouterr()
    assert merged_lbr.is_file()

    # diff (clean vs merged -> exit code 1 because changes exist)
    rc_diff = cli_main(["diff", str(FIXTURES_DIR / "clean_basic.lbr"), str(merged_lbr), "--json"])
    assert rc_diff == 1
    diff_out = json.loads(capsys.readouterr().out)
    assert diff_out["has_changes"] is True

    # normalize
    norm_scr = tmp_path / "norm.scr"
    assert cli_main(["normalize", str(FIXTURES_DIR / "flawed_audit.lbr"), "-o", str(norm_scr), "--json"]) == 0
    norm_out = json.loads(capsys.readouterr().out)
    assert norm_out["change_count"] > 0
    assert norm_scr.is_file()

    # import-kicad
    mod_file = tmp_path / "R_0603.kicad_mod"
    mod_file.write_text(SAMPLE_KICAD_MOD, encoding="utf-8")
    kc_scr = tmp_path / "r0603.scr"
    kc_svg = tmp_path / "r0603.svg"
    assert cli_main(["import-kicad", str(mod_file), "-o", str(kc_scr), "--preview", str(kc_svg), "--json"]) == 0
    kc_out = json.loads(capsys.readouterr().out)
    assert kc_out["packages"] == ["R_0603_1608Metric"]
    assert kc_scr.is_file() and kc_svg.is_file()
