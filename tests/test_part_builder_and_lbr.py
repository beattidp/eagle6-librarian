"""Unit, round-trip, and CLI tests for Milestone 3 (part_builder, lbr_writer, job run)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.cli import main as cli_main
from eagle6_librarian.jobs import (
    DatasheetSource,
    JobStatus,
    JobStore,
    PackageVariantSpec,
    PartJobRequest,
    PartSpec,
    PinSpec,
)
from eagle6_librarian.lbr_writer import write_staged_lbr
from eagle6_librarian.models import INCH_GRID_MM
from eagle6_librarian.part_builder import (
    build_library_from_part_spec,
    execute_part_job,
    load_pins_from_csv,
)
from eagle6_librarian.parser import parse_eagle_file


def _lm358_multivariant_spec() -> PartSpec:
    return PartSpec(
        deviceset_name="LM358",
        prefix="U",
        description="Dual General-Purpose Operational Amplifier",
        manufacturer="Texas Instruments",
        base_mpn="LM358",
        datasheets=[
            DatasheetSource(
                url="https://www.ti.com/lit/ds/symlink/lm358.pdf",
                manufacturer="Texas Instruments",
                revision="Rev. AA",
            )
        ],
        pins=[
            PinSpec(name="OUT1", number="1", direction="out", gate="A"),
            PinSpec(name="IN1-", number="2", direction="in", gate="A"),
            PinSpec(name="IN1+", number="3", direction="in", gate="A"),
            PinSpec(name="GND", number="4", direction="pwr", gate="PWR"),
            PinSpec(name="IN2+", number="5", direction="in", gate="B"),
            PinSpec(name="IN2-", number="6", direction="in", gate="B"),
            PinSpec(name="OUT2", number="7", direction="out", gate="B"),
            PinSpec(name="VCC", number="8", direction="pwr", gate="PWR"),
        ],
        variants=[
            PackageVariantSpec(
                variant_name="-SOIC8",
                package_name="SOIC8_3.9X4.9_P1.27",
                family="soic",
                mpn="LM358DR",
                ipc_density="N",
                dimensions_mm={"pin_count": 8, "pitch": 1.27, "span": 6.0, "body_w": 3.9, "body_l": 4.9},
            ),
            PackageVariantSpec(
                variant_name="-TSSOP8",
                package_name="TSSOP8_4.4X3.0_P0.65",
                family="tssop",
                mpn="LM358PWR",
                ipc_density="N",
                dimensions_mm={"pin_count": 8, "pitch": 0.65, "span": 6.4, "body_w": 4.4, "body_l": 3.0, "lead_w": 0.25, "lead_l": 0.60},
            ),
            PackageVariantSpec(
                variant_name="-DIP8",
                package_name="DIP8_7.62",
                family="dip",
                mpn="LM358P",
                ipc_density="N",
                dimensions_mm={"pin_count": 8, "pitch": 2.54, "row_spacing": 7.62, "drill": 0.80},
            ),
        ],
    )


def test_multigate_multivariant_build_and_staged_lbr_roundtrip(tmp_path: Path) -> None:
    """Synthesize multi-gate LM358 with 3 packages, write staged .lbr, re-parse, and strict-audit."""
    spec = _lm358_multivariant_spec()
    lib = build_library_from_part_spec(spec)

    assert set(lib.symbols.keys()) == {"LM358_A", "LM358_B", "LM358_PWR"}
    assert set(lib.packages.keys()) == {"SOIC8_3.9X4.9_P1.27", "TSSOP8_4.4X3.0_P0.65", "DIP8_7.62"}
    assert "LM358" in lib.devicesets

    # Verify every pin on every generated symbol lies on exact 0.1" (2.54 mm) grid.
    for sym in lib.symbols.values():
        for pin in sym.pins:
            assert pin.is_on_grid(INCH_GRID_MM), f"Off-grid pin {sym.name}.{pin.name}"

    # Verify automatic power/ground side placement on PWR gate: VCC on top (y > 0), GND on bottom (y < 0).
    pwr_pins = {p.name: p for p in lib.symbols["LM358_PWR"].pins}
    assert pwr_pins["VCC"].y > 0
    assert pwr_pins["GND"].y < 0

    # Round-trip through isolated staged .lbr XML and strict audit (including BOM attributes).
    staged_lbr = write_staged_lbr(lib, tmp_path / "lm358_staged.lbr")
    doc = parse_eagle_file(staged_lbr)
    report = LibraryAuditor(
        AuditConfig(require_vector_font=True, require_bom_attributes=True)
    ).audit_document(doc)
    assert report.passed is True
    assert report.error_count == 0
    assert report.warning_count == 0


def test_write_staged_lbr_safety_guards(tmp_path: Path) -> None:
    """write_staged_lbr refuses .sch/.brd/.dru and refuses overwrite without opt-in."""
    lib = build_library_from_part_spec(_lm358_multivariant_spec())
    with pytest.raises(ValueError):
        write_staged_lbr(lib, tmp_path / "board.brd")
    with pytest.raises(ValueError):
        write_staged_lbr(lib, tmp_path / "schem.sch")

    out = write_staged_lbr(lib, tmp_path / "part.lbr")
    assert out.is_file()
    with pytest.raises(FileExistsError):
        write_staged_lbr(lib, out)
    write_staged_lbr(lib, out, overwrite=True)


def test_load_pins_from_csv(tmp_path: Path) -> None:
    """Load declarative PinSpec list from a datasheet CSV pinout table."""
    csv_file = tmp_path / "pins.csv"
    csv_file.write_text(
        "name,number,direction,gate,side,description\n"
        "VIN,1,pwr,G$1,top,Input voltage\n"
        "GND,2,pwr,G$1,bottom,Ground\n"
        "VOUT,3,out,G$1,right,Regulated output\n",
        encoding="utf-8",
    )
    pins = load_pins_from_csv(csv_file)
    assert len(pins) == 3
    assert pins[0].name == "VIN" and pins[0].direction == "pwr"
    assert pins[2].name == "VOUT" and pins[2].side == "right"


def test_execute_part_job_end_to_end(tmp_path: Path) -> None:
    """Execute a spec_ready job from queued -> spec_ready -> ready_for_review with all artifacts."""
    store = JobStore(tmp_path / "jobs")
    job = store.create(
        PartJobRequest(query="dual op-amp", mpn="LM358", preferred_packages=("SOIC8", "TSSOP8"))
    )
    store.attach_spec(job.job_id, _lm358_multivariant_spec())

    done = execute_part_job(store, job.job_id, tmp_path / "staging")
    assert done.status is JobStatus.READY_FOR_REVIEW
    kinds = {a.kind for a in done.artifacts}
    assert kinds == {"scr", "staged_lbr", "svg_preview", "audit_report"}
    for art in done.artifacts:
        assert Path(art.path).is_file(), f"Missing artifact: {art.path}"


def test_cli_gen_part_and_job_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI gen-part and job run both emit verified staged artifacts and JSON summaries."""
    spec_path = tmp_path / "lm358_spec.json"
    spec_path.write_text(
        json.dumps(_lm358_multivariant_spec().to_dict(), indent=2), encoding="utf-8"
    )

    # 1. Direct gen-part
    rc_part = cli_main(
        [
            "gen-part",
            str(spec_path),
            "-o",
            str(tmp_path / "direct_out"),
            "--json",
        ]
    )
    assert rc_part == 0
    out_part = json.loads(capsys.readouterr().out)
    assert out_part["audit_passed"] is True
    assert len(out_part["packages"]) == 3
    assert len(out_part["symbols"]) == 3

    # 2. Job workflow: create -> attach-spec -> run
    jobs_dir = tmp_path / "jobs"
    assert cli_main(["job", "create", "--query", "LM358", "--jobs-dir", str(jobs_dir), "--json"]) == 0
    job_id = json.loads(capsys.readouterr().out)["job_id"]
    assert cli_main(["job", "attach-spec", job_id, str(spec_path), "--jobs-dir", str(jobs_dir), "--json"]) == 0
    capsys.readouterr()

    rc_run = cli_main(
        [
            "job",
            "run",
            job_id,
            "-o",
            str(tmp_path / "job_out"),
            "--jobs-dir",
            str(jobs_dir),
            "--json",
        ]
    )
    assert rc_run == 0
    job_json = json.loads(capsys.readouterr().out)
    assert job_json["status"] == "ready_for_review"
    assert any(a["kind"] == "staged_lbr" for a in job_json["artifacts"])
