"""Unit, self-audit, SVG rendering, and CLI tests for IPC-7351B land pattern generation."""

from __future__ import annotations

import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.cli import main as cli_main
from eagle6_librarian.ipc7351 import (
    CHIP_PRESETS_MM,
    DensityLevel,
    generate_chip,
    generate_dip,
    generate_header,
    generate_package_from_variant,
    generate_qfn,
    generate_qfp,
    generate_soic,
    generate_sot,
)
from eagle6_librarian.jobs import PackageVariantSpec
from eagle6_librarian.models import Layer, Library, Package
from eagle6_librarian.parser import parse_eagle_file
from eagle6_librarian.scr_writer import emit_package_script
from eagle6_librarian.svg_preview import render_package_svg, render_symbol_svg, write_svg

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _assert_audit_clean(pkg: Package) -> None:
    """Assert that a generated package passes strict LibraryAuditor with zero findings."""
    auditor = LibraryAuditor(AuditConfig(require_vector_font=True))
    findings = auditor.audit_library(
        Library(name="gen_test", packages={pkg.name: pkg}), check_hygiene=False
    )
    assert findings == [], (
        f"Generated package '{pkg.name}' failed self-audit: "
        + "; ".join(f"{f.rule_id}: {f.message}" for f in findings)
    )


@pytest.mark.parametrize("preset", sorted(CHIP_PRESETS_MM.keys()))
@pytest.mark.parametrize("density", [DensityLevel.MOST, DensityLevel.NOMINAL, DensityLevel.LEAST])
def test_chip_presets_pass_strict_audit(preset: str, density: DensityLevel) -> None:
    """All imperial chip presets (0402–2512) across M/N/L densities pass strict audit."""
    pkg = generate_chip(f"R{preset}_{density.value}", preset=preset, density=density)
    assert len(pkg.smds) == 2
    _assert_audit_clean(pkg)


def test_density_and_hand_solder_ordering() -> None:
    """Most > Nominal > Least outer span, and hand_solder extends toe fillet."""
    p_l = generate_chip("R0805_L", preset="0805", density=DensityLevel.LEAST)
    p_n = generate_chip("R0805_N", preset="0805", density=DensityLevel.NOMINAL)
    p_m = generate_chip("R0805_M", preset="0805", density=DensityLevel.MOST)
    p_h = generate_chip("R0805_H", preset="0805", density=DensityLevel.NOMINAL, hand_solder=True)

    outer = lambda p: max(abs(s.x) + 0.5 * s.dx for s in p.smds)
    assert outer(p_m) > outer(p_n) > outer(p_l)
    assert outer(p_h) > outer(p_n)
    _assert_audit_clean(p_h)


def test_all_ic_and_tht_families_pass_strict_audit() -> None:
    """SOIC, TSSOP, QFP, QFN (with EP + paste), DFN, SOT-3/5/6, DIP, and Headers pass strict audit."""
    packages = [
        generate_soic("SOIC8", pin_count=8, pitch=1.27, span=6.0, body_w=3.9, body_l=4.9),
        generate_soic("TSSOP16", pin_count=16, pitch=0.65, span=6.4, body_w=4.4, body_l=5.0, lead_w=0.25, lead_l=0.60),
        generate_qfp("LQFP32", pin_count=32, pitch=0.80, span_x=9.0, body_w=7.0),
        generate_qfn("QFN24_EP", pin_count=24, pitch=0.50, body_w=4.0, ep_w=2.6, ep_l=2.6),
        generate_qfn("DFN8_EP", pin_count=8, pitch=0.50, body_w=2.0, body_l=3.0, ep_w=1.2, ep_l=2.0, dual_row=True),
        generate_sot("SOT23_3", pin_count=3),
        generate_sot("SOT23_5", pin_count=5),
        generate_sot("SOT23_6", pin_count=6),
        generate_dip("DIP8", pin_count=8),
        generate_header("HDR_1X6", pins_per_row=6, rows=1),
        generate_header("HDR_2X5", pins_per_row=5, rows=2),
    ]
    for pkg in packages:
        _assert_audit_clean(pkg)
        scr = emit_package_script(pkg)
        assert f"EDIT '{pkg.name}.pac';" in scr
        assert "GRID LAST;" in scr


def test_qfn_exposed_pad_has_segmented_paste_mask() -> None:
    """QFN with thermal pad sets cream=False on EP and emits ~64% segmented tCream rectangles."""
    qfn = generate_qfn("QFN16_EP", pin_count=16, pitch=0.50, body_w=3.0, ep_w=1.7, ep_l=1.7)
    ep_smds = [s for s in qfn.smds if s.name == "EP"]
    assert len(ep_smds) == 1
    assert ep_smds[0].cream is False

    cream_rects = [r for r in qfn.rectangles if r.layer == int(Layer.TCREAM)]
    assert len(cream_rects) == 4  # 2x2 grid for 1.7x1.7 mm EP
    paste_area = sum(abs(r.x2 - r.x1) * abs(r.y2 - r.y1) for r in cream_rects)
    ep_area = 1.7 * 1.7
    assert 0.55 <= (paste_area / ep_area) <= 0.72


def test_generate_package_from_variant_dispatch() -> None:
    """PackageVariantSpec from jobs.py dispatches cleanly to IPC-7351B generators."""
    var = PackageVariantSpec(
        variant_name="-SOIC8",
        package_name="SOIC8_3.9X4.9_P1.27",
        family="soic",
        mpn="LM358DR",
        ipc_density="N",
        dimensions_mm={"pin_count": 8, "pitch": 1.27, "span": 6.0, "body_w": 3.9, "body_l": 4.9},
    )
    pkg = generate_package_from_variant(var)
    assert pkg.name == "SOIC8_3.9X4.9_P1.27"
    assert len(pkg.smds) == 8
    _assert_audit_clean(pkg)


def test_generate_package_from_variant_long_form_aliases() -> None:
    """Long-form dimension aliases from AI callers normalize cleanly to canonical keys."""
    var = PackageVariantSpec(
        variant_name="",
        package_name="SSOP16_IPC",
        family="sop",
        ipc_density="N",
        dimensions_mm={
            "body_length": 4.9,
            "body_width": 3.9,
            "lead_length": 0.65,
            "lead_span": 6.0,
            "lead_width": 0.25,
            "pin_count": 16,
            "pitch": 0.635,
        },
    )
    pkg = generate_package_from_variant(var)
    assert pkg.name == "SSOP16_IPC"
    assert len(pkg.smds) == 16
    _assert_audit_clean(pkg)


def test_generate_package_from_variant_missing_dim_raises_actionable_error() -> None:
    """Missing required dimensions raise a descriptive ValueError listing expected keys."""
    var = PackageVariantSpec(
        variant_name="",
        package_name="BAD_SOP",
        family="sop",
        ipc_density="N",
        dimensions_mm={"pin_count": 16, "pitch": 0.635},
    )
    with pytest.raises(ValueError, match="Missing required dimension 'span'"):
        generate_package_from_variant(var)


def test_svg_preview_renders_valid_xml_and_protects_eagle_files(tmp_path: Path) -> None:
    """render_package_svg and render_symbol_svg output parseable SVG XML."""
    qfn = generate_qfn("QFN16_EP", pin_count=16, pitch=0.50, body_w=3.0, ep_w=1.7, ep_l=1.7)
    pkg_svg = render_package_svg(qfn)
    root = ET.fromstring(pkg_svg)
    assert root.tag.endswith("svg")
    assert "QFN16_EP" in pkg_svg

    doc = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr")
    sym_svg = render_symbol_svg(doc.libraries["clean_basic"].symbols["IC8"])
    sym_root = ET.fromstring(sym_svg)
    assert sym_root.tag.endswith("svg")
    assert "VCC [pwr]" in sym_svg

    with pytest.raises(ValueError):
        write_svg(pkg_svg, tmp_path / "nope.lbr")
    out_svg = write_svg(pkg_svg, tmp_path / "qfn16.svg")
    assert out_svg.is_file()


def test_cli_gen_package_writes_scr_and_svg(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI gen-package produces audit-clean .scr, .svg preview, and JSON summary."""
    scr_out = tmp_path / "qfn24.scr"
    svg_out = tmp_path / "qfn24.svg"
    rc = cli_main(
        [
            "gen-package",
            "--family",
            "qfn",
            "--name",
            "QFN24_4X4",
            "--pins",
            "24",
            "--pitch",
            "0.5",
            "--body-w",
            "4.0",
            "--ep-w",
            "2.6",
            "--ep-l",
            "2.6",
            "-o",
            str(scr_out),
            "--preview",
            str(svg_out),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["package"] == "QFN24_4X4"
    assert payload["smd_count"] == 25  # 24 perimeter + 1 EP
    assert payload["audit_findings"] == 0
    assert scr_out.is_file()
    assert svg_out.is_file()
    assert "NOCREAM 'EP'" in scr_out.read_text(encoding="utf-8")
