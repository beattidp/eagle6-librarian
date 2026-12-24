"""Tests for the decoupled eagle6-librarian-mcp server and Antigravity plugin bundle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eagle6_librarian import mcp_server

FIXTURES_DIR = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).parent.parent


def test_mcp_audit_and_recommend_workflow(tmp_path: Path) -> None:
    """Verify MCP audit_library, search_parts, recommend_parts, and full part-job lifecycle."""
    clean_res = mcp_server.audit_library(str(FIXTURES_DIR / "clean_basic.lbr"))
    assert clean_res["passed"] is True
    assert clean_res["summary"]["errors"] == 0

    flawed_res = mcp_server.audit_library(str(FIXTURES_DIR / "flawed_audit.lbr"))
    assert flawed_res["passed"] is False

    search_res = mcp_server.search_parts([str(FIXTURES_DIR)], query="LM358DR")
    assert search_res["count"] == 1

    rec_missing = mcp_server.recommend_parts([str(FIXTURES_DIR)], query="MCP2515")
    assert rec_missing["suggest_create_job"] is True

    # Full eagle6-capture job lifecycle over MCP tools
    jobs_dir = str(tmp_path / "jobs")
    job = mcp_server.create_part_job(
        query="CAN controller",
        mpn="MCP2515",
        preferred_packages=["SOIC18"],
        jobs_dir=jobs_dir,
    )
    job_id = job["job_id"]
    assert job["status"] == "queued"

    listed = mcp_server.list_part_jobs(status="queued", jobs_dir=jobs_dir)
    assert listed["count"] == 1

    spec_dict = {
        "deviceset_name": "DEMO_LDO",
        "prefix": "U",
        "description": "3.3V LDO Regulator",
        "manufacturer": "TI",
        "base_mpn": "TLV70033",
        "datasheets": [{"url": "https://www.ti.com/lit/ds/symlink/tlv700.pdf"}],
        "pins": [
            {"name": "VIN", "number": "1", "direction": "pwr", "gate": "G$1"},
            {"name": "GND", "number": "2", "direction": "pwr", "gate": "G$1"},
            {"name": "EN", "number": "3", "direction": "in", "gate": "G$1"},
            {"name": "NC", "number": "4", "direction": "nc", "gate": "G$1"},
            {"name": "VOUT", "number": "5", "direction": "out", "gate": "G$1"},
        ],
        "variants": [
            {
                "variant_name": "-SOT23-5",
                "package_name": "SOT23_5",
                "family": "sot",
                "mpn": "TLV70033DDCR",
                "ipc_density": "N",
                "dimensions_mm": {"pin_count": 5, "pitch": 0.95, "span": 2.8, "body_w": 1.6, "body_l": 2.9},
            }
        ],
    }
    attached = mcp_server.attach_part_spec(job_id, spec_dict, jobs_dir=jobs_dir)
    assert attached["status"] == "spec_ready"

    finished = mcp_server.run_part_job(job_id, str(tmp_path / "staging"), jobs_dir=jobs_dir)
    assert finished["status"] == "ready_for_review"
    fetched = mcp_server.get_part_job(job_id, jobs_dir=jobs_dir)
    assert fetched["status"] == "ready_for_review"
    assert any(a["kind"] == "staged_lbr" for a in fetched["artifacts"])


def test_mcp_generate_extract_diff_normalize_and_kicad(tmp_path: Path) -> None:
    """Verify MCP package generation, library ops, and KiCad import tools."""
    pkg_res = mcp_server.generate_package(
        family="chip",
        name="R0805_MCP",
        preset="0805",
        output_scr=str(tmp_path / "r0805.scr"),
        preview_svg=str(tmp_path / "r0805.svg"),
    )
    assert pkg_res["audit_findings"] == 0
    assert Path(pkg_res["scr_path"]).is_file()
    assert Path(pkg_res["svg_path"]).is_file()

    ext_res = mcp_server.extract_project_libraries(
        str(FIXTURES_DIR / "embedded_sample.sch"), str(tmp_path / "ext")
    )
    ext_lbr = ext_res["extracted"][0]["path"]
    assert Path(ext_lbr).is_file()

    merged_res = mcp_server.merge_library_items(
        str(FIXTURES_DIR / "clean_basic.lbr"),
        ext_lbr,
        str(tmp_path / "merged.lbr"),
    )
    assert Path(merged_res["output"]).is_file()

    diff_res = mcp_server.diff_library_files(
        str(FIXTURES_DIR / "clean_basic.lbr"), merged_res["output"]
    )
    assert diff_res["has_changes"] is True

    norm_res = mcp_server.normalize_library_file(
        str(FIXTURES_DIR / "flawed_audit.lbr"), str(tmp_path / "norm.scr")
    )
    assert norm_res["change_count"] > 0

    mod_file = tmp_path / "test.kicad_mod"
    mod_file.write_text(
        '(footprint "TEST_PAD" (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu" "F.Mask" "F.Paste")))',
        encoding="utf-8",
    )
    kc_res = mcp_server.import_kicad_file(str(mod_file), str(tmp_path / "kc.scr"))
    assert kc_res["packages"] == ["TEST_PAD"]

    # Regression test: long-form dimension aliases (exact AI payload)
    ssop_res = mcp_server.generate_package(
        family="sop",
        name="SSOP16_IPC",
        density="N",
        dimensions_mm={
            "body_length": 4.9,
            "body_width": 3.9,
            "lead_length": 0.65,
            "lead_span": 6,
            "lead_width": 0.25,
            "pin_count": 16,
            "pitch": 0.635,
        },
        overwrite=True,
    )
    assert ssop_res["package"] == "SSOP16_IPC"
    assert ssop_res["smd_count"] == 16
    assert ssop_res["audit_findings"] == 0

    # Missing required dimension surfaces actionable ToolError instead of silent generic error
    with pytest.raises(mcp_server._ToolError, match="Missing required dimension 'span'"):
        mcp_server.generate_package(
            family="sop",
            name="BAD_SOP",
            density="N",
            dimensions_mm={"pin_count": 16, "pitch": 0.635},
        )


def test_plugin_bundle_manifest_and_assets_valid() -> None:
    """Verify portable Antigravity plugin bundle in plugin/ is complete and valid JSON."""
    plugin_dir = REPO_ROOT / "plugin"
    plugin_json = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    mcp_json = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))

    assert plugin_json["name"] == "eagle6-librarian"
    assert (plugin_dir / plugin_json["logo"]).is_file()
    assert "eagle6-librarian" in mcp_json["mcpServers"]
    assert (plugin_dir / "rules" / "AGENTS.md").is_file()
    assert (plugin_dir / "skills" / "eagle6-librarian" / "SKILL.md").is_file()
    assert (plugin_dir / "README.md").is_file()


def test_generate_part_bom_only_and_nested_gates(tmp_path: Path) -> None:
    """PartSpec supports bom-only package-less parts and nested gates payloads."""
    # 1. Zero-pin bom-only variant
    bom_res = mcp_server.generate_part(
        part_spec={
            "deviceset_name": "HEATSINK_TO220",
            "prefix": "HS",
            "description": "Clip-on heatsink for TO-220",
            "manufacturer": "Aavid",
            "base_mpn": "577102B00000G",
            "variants": [
                {"variant_name": "", "package_name": "", "family": "bom-only"}
            ],
        },
        output_dir=str(tmp_path / "bom_out"),
        overwrite=True,
    )
    assert bom_res["audit_passed"] is True
    assert bom_res["audit_errors"] == 0
    assert bom_res["packages"] == []
    lbr_path = Path(bom_res["staged_lbr_path"])
    assert lbr_path.is_file()
    lbr_xml = lbr_path.read_text(encoding="utf-8")
    assert 'name="BOM_ONLY" value="YES"' in lbr_xml
    assert "BOM ONLY" in lbr_xml

    # 2. bom_only=True with empty variants + empty pins
    bom_empty_res = mcp_server.generate_part(
        part_spec={
            "deviceset_name": "MATING_HOUSING_4P",
            "prefix": "J",
            "bom_only": True,
            "base_mpn": "1-640440-4",
        },
        output_dir=str(tmp_path / "bom_empty_out"),
        overwrite=True,
    )
    assert bom_empty_res["audit_passed"] is True
    assert bom_empty_res["audit_errors"] == 0
    assert bom_empty_res["packages"] == []

    # 3. Nested gates: [{"name": "...", "pins": [...]}] flattens cleanly
    nested_res = mcp_server.generate_part(
        part_spec={
            "deviceset_name": "DUAL_BOM_TEST",
            "prefix": "U",
            "gates": [
                {
                    "name": "G$1",
                    "pins": [
                        {"name": "VCC", "number": "1", "direction": "pwr"},
                        {"name": "GND", "number": "2", "direction": "pwr"},
                    ],
                }
            ],
            "variants": [{"family": "bom-only", "mpn": "TEST-1"}],
        },
        output_dir=str(tmp_path / "nested_out"),
        overwrite=True,
    )
    assert nested_res["audit_passed"] is True
    assert nested_res["audit_errors"] == 0
