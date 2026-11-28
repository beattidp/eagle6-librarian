"""Unit and CLI tests for the Part Authoring Job manifest schema and JobStore."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eagle6_librarian.cli import main as cli_main
from eagle6_librarian.jobs import (
    DatasheetSource,
    JobArtifact,
    JobStatus,
    JobStore,
    PackageVariantSpec,
    PartJobRequest,
    PartSpec,
    PinSpec,
)


def _sample_part_spec() -> PartSpec:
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
            PinSpec(name="OUT1", number="1", direction="out", gate="A", side="right"),
            PinSpec(name="IN1-", number="2", direction="in", gate="A", side="left"),
            PinSpec(name="IN1+", number="3", direction="in", gate="A", side="left"),
            PinSpec(name="GND", number="4", direction="pwr", gate="PWR", side="bottom"),
            PinSpec(name="IN2+", number="5", direction="in", gate="B", side="left"),
            PinSpec(name="IN2-", number="6", direction="in", gate="B", side="left"),
            PinSpec(name="OUT2", number="7", direction="out", gate="B", side="right"),
            PinSpec(name="VCC", number="8", direction="pwr", gate="PWR", side="top"),
        ],
        variants=[
            PackageVariantSpec(
                variant_name="-SOIC8",
                package_name="SOIC8_3.9X4.9_P1.27",
                family="soic",
                mpn="LM358DR",
                ipc_density="N",
                dimensions_mm={"pitch": 1.27, "span": 6.0, "body_w": 3.9, "body_l": 4.9},
            ),
            PackageVariantSpec(
                variant_name="-TSSOP8",
                package_name="TSSOP8_3.0X3.0_P0.65",
                family="tssop",
                mpn="LM358PWR",
                ipc_density="N",
                dimensions_mm={"pitch": 0.65, "span": 4.4, "body_w": 3.0, "body_l": 3.0},
            ),
        ],
    )


def test_job_store_lifecycle_and_persistence(tmp_path: Path) -> None:
    """Create, list, transition, attach a multi-variant PartSpec, and record artifacts."""
    store = JobStore(tmp_path / "jobs")
    req = PartJobRequest(
        query="dual op-amp rail-to-rail",
        mpn="LM358",
        manufacturer="TI",
        prefix="U",
        preferred_packages=("SOIC8", "TSSOP8"),
        requester="eagle6-capture",
    )
    job = store.create(req)
    assert job.status is JobStatus.QUEUED
    assert job.job_id.startswith("job-")
    assert len(job.history) == 1

    # Reload from disk and verify list filter
    fetched = store.get(job.job_id)
    assert fetched.request.mpn == "LM358"
    assert len(store.list(status=JobStatus.QUEUED)) == 1
    assert len(store.list(status=JobStatus.SPEC_READY)) == 0

    # Transition to researching, attach validated spec -> spec_ready
    store.update_status(job.job_id, JobStatus.RESEARCHING, note="Fetching TI datasheet")
    updated = store.attach_spec(job.job_id, _sample_part_spec())
    assert updated.status is JobStatus.SPEC_READY
    assert updated.part_spec is not None
    assert len(updated.part_spec.variants) == 2

    # Record an artifact and transition to ready_for_review
    updated = store.add_artifact(
        job.job_id,
        JobArtifact(kind="scr", path="/tmp/lm358.scr", summary="Generated multi-variant script"),
    )
    updated = store.update_status(job.job_id, JobStatus.READY_FOR_REVIEW)
    assert updated.status is JobStatus.READY_FOR_REVIEW
    assert len(updated.artifacts) == 1
    assert len(updated.history) == 5


def test_part_spec_validation_and_job_id_safety(tmp_path: Path) -> None:
    """Reject malformed PartSpec payloads and path-traversal job IDs."""
    store = JobStore(tmp_path / "jobs")
    job = store.create(PartJobRequest(query="test part"))

    bad_spec = PartSpec(
        deviceset_name="",
        prefix="",
        pins=[PinSpec(name="P1", number="1", direction="bogus_dir")],
        variants=[
            PackageVariantSpec(
                variant_name="-A", package_name="PKG", family="soic", ipc_density="Z"
            ),
            PackageVariantSpec(
                variant_name="-A", package_name="PKG", family="soic", ipc_density="N"
            ),
        ],
    )
    errors = bad_spec.validate()
    assert len(errors) >= 5
    with pytest.raises(ValueError):
        store.attach_spec(job.job_id, bad_spec)

    with pytest.raises(ValueError):
        store.get("../escape")


def test_cli_job_workflow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Exercise CLI job create, list, status, and attach-spec end-to-end."""
    jobs_dir = tmp_path / "jobs"
    rc_create = cli_main(
        [
            "job",
            "create",
            "--query",
            "dual op-amp",
            "--mpn",
            "LM358",
            "--package",
            "SOIC8",
            "--package",
            "TSSOP8",
            "--jobs-dir",
            str(jobs_dir),
            "--json",
        ]
    )
    assert rc_create == 0
    created = json.loads(capsys.readouterr().out)
    job_id = created["job_id"]
    assert created["status"] == "queued"

    spec_file = tmp_path / "lm358_spec.json"
    spec_file.write_text(json.dumps(_sample_part_spec().to_dict(), indent=2), encoding="utf-8")

    rc_attach = cli_main(
        [
            "job",
            "attach-spec",
            job_id,
            str(spec_file),
            "--jobs-dir",
            str(jobs_dir),
            "--json",
        ]
    )
    assert rc_attach == 0
    attached = json.loads(capsys.readouterr().out)
    assert attached["status"] == "spec_ready"
    assert len(attached["part_spec"]["variants"]) == 2

    rc_list = cli_main(
        ["job", "list", "--status", "spec_ready", "--jobs-dir", str(jobs_dir), "--json"]
    )
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1
    assert listed["jobs"][0]["job_id"] == job_id
