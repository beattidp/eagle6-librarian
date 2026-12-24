"""Part Authoring Job manifest schema and persistent JSON store.

When ``eagle6-capture`` (or a designer) searches local libraries and does not
find a suitable vetted symbol/footprint, it submits a :class:`PartJobRequest`
to ``eagle6-librarian``.  This module defines the declarative, contract-first
manifest schema (:class:`PartAuthoringJob`, :class:`PartSpec`,
:class:`PackageVariantSpec`, :class:`PinSpec`) that tracks the job lifecycle:

``queued -> researching -> spec_ready -> generating -> verifying -> ready_for_review | completed | failed``

Downstream generators — Milestone 2b (IPC-7351B parametric footprints) and
Milestone 3 (multi-variant symbol & deviceset authoring) — consume
:class:`PartSpec` directly with zero schema translation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
from pathlib import Path
from typing import Any, Optional
import uuid

from eagle6_librarian.models import VALID_PIN_DIRECTIONS

JOB_SCHEMA_VERSION: str = "1.0"

VALID_IPC_DENSITIES: frozenset[str] = frozenset({"M", "N", "L"})
VALID_PIN_SIDES: frozenset[str] = frozenset({"left", "right", "top", "bottom", "auto"})
BOM_ONLY_FAMILIES: frozenset[str] = frozenset({"bom-only", "bom_only", "none", "mechanical"})


def _utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class JobStatus(str, Enum):
    """Lifecycle states of a Part Authoring Job."""

    QUEUED = "queued"
    RESEARCHING = "researching"
    SPEC_READY = "spec_ready"
    GENERATING = "generating"
    VERIFYING = "verifying"
    READY_FOR_REVIEW = "ready_for_review"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class DatasheetSource:
    """Reference to an authoritative part datasheet (URL or local PDF/doc)."""

    url: str = ""
    local_path: str = ""
    manufacturer: str = ""
    revision: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "local_path": self.local_path,
            "manufacturer": self.manufacturer,
            "revision": self.revision,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DatasheetSource":
        return cls(
            url=str(data.get("url", "")),
            local_path=str(data.get("local_path", "")),
            manufacturer=str(data.get("manufacturer", "")),
            revision=str(data.get("revision", "")),
            notes=str(data.get("notes", "")),
        )


@dataclass(frozen=True)
class PinSpec:
    """Declarative schematic pin specification extracted from a datasheet."""

    name: str
    number: str
    direction: str = "io"
    gate: str = "G$1"
    side: str = "auto"  # "left" | "right" | "top" | "bottom" | "auto"
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "number": self.number,
            "direction": self.direction,
            "gate": self.gate,
            "side": self.side,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PinSpec":
        return cls(
            name=str(data["name"]),
            number=str(data["number"]),
            direction=str(data.get("direction", "io")),
            gate=str(data.get("gate", "G$1")),
            side=str(data.get("side", "auto")),
            description=str(data.get("description", "")),
        )


@dataclass(frozen=True)
class PackageVariantSpec:
    """Declarative specification for one physical package variant of a part.

    A single logical part (e.g. ``LM358``) commonly ships in multiple packages
    (``-SOIC8``, ``-TSSOP8``, ``-DIP8``), sometimes with package-specific pad
    pinouts (captured via ``pin_map``) and ordering MPNs.
    """

    variant_name: str
    package_name: str
    family: str  # e.g. "soic", "tssop", "qfn", "qfp", "sot", "chip", "dip", "header"
    mpn: str = ""
    ipc_density: str = "N"  # "M" (Most) | "N" (Nominal) | "L" (Least)
    dimensions_mm: dict[str, float] = field(default_factory=dict)
    pin_map: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "variant_name": self.variant_name,
            "package_name": self.package_name,
            "family": self.family,
            "mpn": self.mpn,
            "ipc_density": self.ipc_density,
            "dimensions_mm": {k: float(v) for k, v in self.dimensions_mm.items()},
            "pin_map": {str(k): str(v) for k, v in self.pin_map.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PackageVariantSpec":
        family = str(data.get("family", "")).strip()
        is_bom = family.lower() in BOM_ONLY_FAMILIES
        return cls(
            variant_name=str(data.get("variant_name", "") if is_bom else data["variant_name"]),
            package_name=str(data.get("package_name", "") if is_bom else data["package_name"]),
            family=family,
            mpn=str(data.get("mpn", "")),
            ipc_density=str(data.get("ipc_density", "N")),
            dimensions_mm={
                str(k): float(v) for k, v in dict(data.get("dimensions_mm", {})).items()
            },
            pin_map={
                str(k): str(v) for k, v in dict(data.get("pin_map", {})).items()
            },
        )


@dataclass
class PartSpec:
    """Complete declarative part specification ready for Phase 2/3 synthesis."""

    deviceset_name: str
    prefix: str = "U"
    description: str = ""
    manufacturer: str = ""
    base_mpn: str = ""
    uservalue: bool = False
    bom_only: bool = False
    datasheets: list[DatasheetSource] = field(default_factory=list)
    pins: list[PinSpec] = field(default_factory=list)
    variants: list[PackageVariantSpec] = field(default_factory=list)

    @property
    def is_bom_only(self) -> bool:
        """Return True for package-less BOM-only mechanical/mating parts."""
        if self.bom_only:
            return True
        return bool(self.variants) and all(
            v.family.strip().lower() in BOM_ONLY_FAMILIES for v in self.variants
        )

    def validate(self) -> list[str]:
        """Return a list of schema validation errors (empty if valid)."""
        errors: list[str] = []
        if not self.deviceset_name.strip():
            errors.append("deviceset_name must be non-empty.")
        if not self.prefix.strip():
            errors.append("prefix must be non-empty.")
        if not self.pins and not self.is_bom_only:
            errors.append("PartSpec must define at least one pin.")

        seen_gate_pins: set[tuple[str, str]] = set()
        for pin in self.pins:
            if not pin.name.strip():
                errors.append("Pin name must be non-empty.")
            if pin.direction not in VALID_PIN_DIRECTIONS:
                errors.append(
                    f"Pin '{pin.name}' has invalid direction '{pin.direction}'."
                )
            if pin.side not in VALID_PIN_SIDES:
                errors.append(f"Pin '{pin.name}' has invalid side '{pin.side}'.")
            key = (pin.gate, pin.name)
            if key in seen_gate_pins:
                errors.append(
                    f"Duplicate pin '{pin.name}' in gate '{pin.gate}'."
                )
            seen_gate_pins.add(key)

        if not self.variants and not self.is_bom_only:
            errors.append("PartSpec must define at least one package variant.")

        seen_variants: set[str] = set()
        for var in self.variants:
            var_is_bom = var.family.strip().lower() in BOM_ONLY_FAMILIES
            if not var.package_name.strip() and not var_is_bom:
                errors.append(
                    f"Variant '{var.variant_name}' must specify package_name."
                )
            if not var.family.strip():
                errors.append(f"Variant '{var.variant_name}' must specify family.")
            if var.ipc_density not in VALID_IPC_DENSITIES:
                errors.append(
                    f"Variant '{var.variant_name}' has invalid ipc_density '{var.ipc_density}' (expected M, N, or L)."
                )
            if var.variant_name in seen_variants:
                errors.append(f"Duplicate variant_name '{var.variant_name}'.")
            seen_variants.add(var.variant_name)

        return errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "deviceset_name": self.deviceset_name,
            "prefix": self.prefix,
            "description": self.description,
            "manufacturer": self.manufacturer,
            "base_mpn": self.base_mpn,
            "uservalue": self.uservalue,
            "bom_only": self.bom_only,
            "datasheets": [d.to_dict() for d in self.datasheets],
            "pins": [p.to_dict() for p in self.pins],
            "variants": [v.to_dict() for v in self.variants],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PartSpec":
        pins: list[PinSpec] = [PinSpec.from_dict(p) for p in data.get("pins", [])]
        # Also accept nested `gates: [{"name": "G$1", "pins": [...]}]` payloads.
        for gate_obj in data.get("gates", []):
            if not isinstance(gate_obj, dict):
                continue
            gate_name = str(gate_obj.get("name") or gate_obj.get("gate") or "G$1")
            for p_raw in gate_obj.get("pins", []):
                if not isinstance(p_raw, dict):
                    continue
                p_copy = dict(p_raw)
                p_copy.setdefault("gate", gate_name)
                pins.append(PinSpec.from_dict(p_copy))
        return cls(
            deviceset_name=str(data["deviceset_name"]),
            prefix=str(data.get("prefix", "U")),
            description=str(data.get("description", "")),
            manufacturer=str(data.get("manufacturer", "")),
            base_mpn=str(data.get("base_mpn", "")),
            uservalue=bool(data.get("uservalue", False)),
            bom_only=bool(data.get("bom_only", False)),
            datasheets=[
                DatasheetSource.from_dict(d) for d in data.get("datasheets", [])
            ],
            pins=pins,
            variants=[
                PackageVariantSpec.from_dict(v) for v in data.get("variants", [])
            ],
        )


@dataclass(frozen=True)
class PartJobRequest:
    """Initial part-creation request submitted by ``eagle6-capture`` or a user."""

    query: str
    mpn: str = ""
    manufacturer: str = ""
    prefix: str = ""
    preferred_packages: tuple[str, ...] = ()
    target_library: str = ""
    requester: str = "eagle6-capture"
    datasheet_url: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "mpn": self.mpn,
            "manufacturer": self.manufacturer,
            "prefix": self.prefix,
            "preferred_packages": list(self.preferred_packages),
            "target_library": self.target_library,
            "requester": self.requester,
            "datasheet_url": self.datasheet_url,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PartJobRequest":
        return cls(
            query=str(data["query"]),
            mpn=str(data.get("mpn", "")),
            manufacturer=str(data.get("manufacturer", "")),
            prefix=str(data.get("prefix", "")),
            preferred_packages=tuple(
                str(p) for p in data.get("preferred_packages", [])
            ),
            target_library=str(data.get("target_library", "")),
            requester=str(data.get("requester", "eagle6-capture")),
            datasheet_url=str(data.get("datasheet_url", "")),
            notes=str(data.get("notes", "")),
        )


@dataclass(frozen=True)
class JobArtifact:
    """An output artifact produced by a Part Authoring Job (never in-place)."""

    kind: str  # "scr" | "staged_lbr" | "svg_preview" | "audit_report"
    path: str
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobArtifact":
        return cls(
            kind=str(data["kind"]),
            path=str(data["path"]),
            summary=str(data.get("summary", "")),
        )


@dataclass
class PartAuthoringJob:
    """Persistent manifest tracking an on-demand part authoring job."""

    job_id: str
    request: PartJobRequest
    status: JobStatus = JobStatus.QUEUED
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    part_spec: Optional[PartSpec] = None
    artifacts: list[JobArtifact] = field(default_factory=list)
    history: list[dict[str, str]] = field(default_factory=list)
    error: Optional[str] = None
    schema_version: str = JOB_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "job_id": self.job_id,
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "request": self.request.to_dict(),
            "part_spec": self.part_spec.to_dict() if self.part_spec else None,
            "artifacts": [a.to_dict() for a in self.artifacts],
            "history": list(self.history),
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PartAuthoringJob":
        raw_spec = data.get("part_spec")
        return cls(
            schema_version=str(data.get("schema_version", JOB_SCHEMA_VERSION)),
            job_id=str(data["job_id"]),
            status=JobStatus(str(data["status"])),
            created_at=str(data["created_at"]),
            updated_at=str(data["updated_at"]),
            request=PartJobRequest.from_dict(data["request"]),
            part_spec=PartSpec.from_dict(raw_spec) if raw_spec else None,
            artifacts=[JobArtifact.from_dict(a) for a in data.get("artifacts", [])],
            history=list(data.get("history", [])),
            error=data.get("error"),
        )


class JobStore:
    """Directory-backed JSON manifest store for :class:`PartAuthoringJob` items."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir).expanduser().resolve()

    def _manifest_path(self, job_id: str) -> Path:
        # Guard against path traversal in job_id.
        if "/" in job_id or "\\" in job_id or ".." in job_id or not job_id.strip():
            raise ValueError(f"Invalid job_id: {job_id!r}")
        return self.root_dir / f"{job_id}.json"

    def _save(self, job: PartAuthoringJob) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        path = self._manifest_path(job.job_id)
        path.write_text(json.dumps(job.to_dict(), indent=2) + "\n", encoding="utf-8")
        return path

    def create(self, request: PartJobRequest) -> PartAuthoringJob:
        """Create and persist a new ``queued`` :class:`PartAuthoringJob`."""
        if not request.query.strip() and not request.mpn.strip():
            raise ValueError("PartJobRequest must provide at least 'query' or 'mpn'.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        job_id = f"job-{stamp}-{uuid.uuid4().hex[:8]}"
        now = _utc_now_iso()
        job = PartAuthoringJob(
            job_id=job_id,
            request=request,
            status=JobStatus.QUEUED,
            created_at=now,
            updated_at=now,
            history=[
                {
                    "timestamp": now,
                    "status": JobStatus.QUEUED.value,
                    "note": f"Created by {request.requester}",
                }
            ],
        )
        self._save(job)
        return job

    def get(self, job_id: str) -> PartAuthoringJob:
        """Load a job manifest by ``job_id``."""
        path = self._manifest_path(job_id)
        if not path.is_file():
            raise FileNotFoundError(f"Part authoring job not found: {job_id}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return PartAuthoringJob.from_dict(data)

    def list(self, *, status: Optional[JobStatus] = None) -> list[PartAuthoringJob]:
        """List all persisted jobs, optionally filtered by ``status``."""
        if not self.root_dir.is_dir():
            return []
        jobs: list[PartAuthoringJob] = []
        for path in sorted(self.root_dir.glob("job-*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            job = PartAuthoringJob.from_dict(data)
            if status is None or job.status is status:
                jobs.append(job)
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def update_status(
        self,
        job_id: str,
        status: JobStatus,
        *,
        note: str = "",
        error: Optional[str] = None,
    ) -> PartAuthoringJob:
        """Transition a job to ``status`` and append an audit trail entry."""
        job = self.get(job_id)
        now = _utc_now_iso()
        job.status = status
        job.updated_at = now
        if error is not None:
            job.error = error
        elif status is not JobStatus.FAILED:
            job.error = None
        job.history.append(
            {
                "timestamp": now,
                "status": status.value,
                "note": note or f"Transitioned to {status.value}",
            }
        )
        self._save(job)
        return job

    def attach_spec(
        self, job_id: str, spec: PartSpec, *, note: str = ""
    ) -> PartAuthoringJob:
        """Validate and attach a :class:`PartSpec`, advancing the job to ``spec_ready``."""
        errors = spec.validate()
        if errors:
            raise ValueError("Invalid PartSpec: " + "; ".join(errors))
        job = self.get(job_id)
        now = _utc_now_iso()
        job.part_spec = spec
        job.status = JobStatus.SPEC_READY
        job.updated_at = now
        job.error = None
        job.history.append(
            {
                "timestamp": now,
                "status": JobStatus.SPEC_READY.value,
                "note": note
                or (
                    f"Attached spec for '{spec.deviceset_name}' "
                    f"({len(spec.pins)} pins, {len(spec.variants)} variant(s))"
                ),
            }
        )
        self._save(job)
        return job

    def add_artifact(self, job_id: str, artifact: JobArtifact) -> PartAuthoringJob:
        """Record a generated artifact (``.scr``, staged ``.lbr``, SVG, audit report)."""
        job = self.get(job_id)
        now = _utc_now_iso()
        job.artifacts.append(artifact)
        job.updated_at = now
        job.history.append(
            {
                "timestamp": now,
                "status": job.status.value,
                "note": f"Recorded {artifact.kind} artifact: {artifact.path}",
            }
        )
        self._save(job)
        return job
