"""Rule-based auditor for CadSoft EAGLE v6.6.0 libraries.

Inspects parsed :class:`~eagle6_librarian.models.EagleDocument` or
:class:`~eagle6_librarian.models.Library` objects against schematic symbol,
PCB package/land-pattern, deviceset connectivity, and library hygiene rules.

All checks are strictly read-only and emit structured :class:`AuditFinding`
records with rule IDs, severities, coordinates, and actionable fix hints.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
import math
from pathlib import Path
from typing import Any, Optional

from eagle6_librarian.models import (
    INCH_GRID_MM,
    VALID_PIN_DIRECTIONS,
    Circle,
    Deviceset,
    EagleDocument,
    Layer,
    Library,
    Package,
    Pad,
    Smd,
    SourceKind,
    Symbol,
    Wire,
)


class Severity(str, Enum):
    """Severity level of an audit finding."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class AuditConfig:
    """Configurable thresholds and policy switches for :class:`LibraryAuditor`."""

    grid_mm: float = INCH_GRID_MM
    grid_tol_mm: float = 0.01
    silkscreen_pad_clearance_mm: float = 0.15
    min_annular_ring_mm: float = 0.15
    min_silkscreen_width_mm: float = 0.10
    min_text_ratio: int = 8
    require_vector_font: bool = False
    require_bom_attributes: bool = False
    required_bom_attributes: tuple[str, ...] = ("MFG", "MPN")


@dataclass(frozen=True)
class AuditFinding:
    """A single structured rule violation or hygiene observation."""

    rule_id: str
    severity: Severity
    library: str
    element_type: str  # "symbol" | "package" | "deviceset" | "library"
    element_name: str
    message: str
    location: Optional[tuple[float, float]] = None
    suggestion: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize finding into a JSON-compatible dictionary."""
        data: dict[str, Any] = {
            "rule_id": self.rule_id,
            "severity": self.severity.value,
            "library": self.library,
            "element_type": self.element_type,
            "element_name": self.element_name,
            "message": self.message,
        }
        if self.location is not None:
            data["location_mm"] = [round(self.location[0], 4), round(self.location[1], 4)]
        if self.suggestion:
            data["suggestion"] = self.suggestion
        return data


@dataclass
class AuditReport:
    """Aggregated audit report across one or more libraries in an EAGLE file."""

    source_path: Path
    source_kind: SourceKind
    libraries_audited: list[str] = field(default_factory=list)
    findings: list[AuditFinding] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity is Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity is Severity.WARNING)

    @property
    def info_count(self) -> int:
        return sum(1 for f in self.findings if f.severity is Severity.INFO)

    @property
    def passed(self) -> bool:
        """Return True if zero ERROR findings were reported."""
        return self.error_count == 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full report into a JSON-compatible dictionary."""
        return {
            "source_path": str(self.source_path),
            "source_kind": self.source_kind,
            "libraries_audited": list(self.libraries_audited),
            "passed": self.passed,
            "summary": {
                "errors": self.error_count,
                "warnings": self.warning_count,
                "infos": self.info_count,
                "total": len(self.findings),
            },
            "findings": [f.to_dict() for f in self.findings],
        }

    def format_text(self) -> str:
        """Format a human-readable multi-line audit report."""
        lines: list[str] = [
            f"Audit Report: {self.source_path} ({self.source_kind})",
            f"Libraries: {', '.join(self.libraries_audited) if self.libraries_audited else '(none)'}",
            (
                f"Summary: {self.error_count} error(s), "
                f"{self.warning_count} warning(s), {self.info_count} info(s)"
            ),
        ]
        if not self.findings:
            lines.append("Result: PASS (no issues found)")
            return "\n".join(lines)

        lines.append("")
        for f in self.findings:
            loc = f" @ ({f.location[0]:.3f}, {f.location[1]:.3f}) mm" if f.location else ""
            lines.append(
                f"[{f.severity.value.upper():7s}] {f.rule_id} "
                f"{f.library}/{f.element_type}:{f.element_name}{loc} — {f.message}"
            )
            if f.suggestion:
                lines.append(f"          Hint: {f.suggestion}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Exact 2D Euclidean Geometry Helpers (mm)
# ---------------------------------------------------------------------------


def _point_to_segment_distance(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    """Return shortest Euclidean distance from point ``(px, py)`` to segment."""
    dx = x2 - x1
    dy = y2 - y1
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_len_sq))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _point_to_aabb_distance(px: float, py: float, half_w: float, half_h: float) -> float:
    """Return shortest distance from ``(px, py)`` to centered AABB ``[-hw, hw] x [-hh, hh]``."""
    dx = max(abs(px) - half_w, 0.0)
    dy = max(abs(py) - half_h, 0.0)
    return math.hypot(dx, dy)


def _segment_intersects_aabb(
    x1: float, y1: float, x2: float, y2: float, half_w: float, half_h: float
) -> bool:
    """Return True if segment ``(x1, y1)-(x2, y2)`` intersects centered AABB (Liang-Barsky)."""
    dx = x2 - x1
    dy = y2 - y1
    t0 = 0.0
    t1 = 1.0
    for p, q in (
        (-dx, x1 + half_w),
        (dx, half_w - x1),
        (-dy, y1 + half_h),
        (dy, half_h - y1),
    ):
        if abs(p) <= 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _segment_to_aabb_distance(
    x1: float, y1: float, x2: float, y2: float, half_w: float, half_h: float
) -> float:
    """Return exact shortest distance between a line segment and a centered AABB."""
    if _segment_intersects_aabb(x1, y1, x2, y2, half_w, half_h):
        return 0.0
    best = min(
        _point_to_aabb_distance(x1, y1, half_w, half_h),
        _point_to_aabb_distance(x2, y2, half_w, half_h),
    )
    for cx, cy in (
        (-half_w, -half_h),
        (half_w, -half_h),
        (half_w, half_h),
        (-half_w, half_h),
    ):
        d = _point_to_segment_distance(cx, cy, x1, y1, x2, y2)
        if d < best:
            best = d
    return best


def _to_local_frame(
    px: float, py: float, cx: float, cy: float, angle_deg: float
) -> tuple[float, float]:
    """Transform world point ``(px, py)`` into a frame centered at ``(cx, cy)`` rotated by ``angle_deg``."""
    tx = px - cx
    ty = py - cy
    if abs(angle_deg) <= 1e-9:
        return (tx, ty)
    rad = math.radians(-angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    return (tx * cos_a - ty * sin_a, tx * sin_a + ty * cos_a)


def _wire_to_smd_clearance_mm(wire: Wire, smd: Smd) -> float:
    """Compute edge-to-edge clearance (mm) between a straight wire and an SMD pad."""
    cx, cy, half_w, half_h, angle_deg = smd.oriented_box()
    lx1, ly1 = _to_local_frame(wire.x1, wire.y1, cx, cy, angle_deg)
    lx2, ly2 = _to_local_frame(wire.x2, wire.y2, cx, cy, angle_deg)
    center_dist = _segment_to_aabb_distance(lx1, ly1, lx2, ly2, half_w, half_h)
    return center_dist - 0.5 * wire.width


def _wire_to_pad_clearance_mm(wire: Wire, pad: Pad) -> float:
    """Compute edge-to-edge clearance (mm) between a straight wire and a THT pad."""
    center_dist = _point_to_segment_distance(
        pad.x, pad.y, wire.x1, wire.y1, wire.x2, wire.y2
    )
    return center_dist - pad.effective_outer_radius_mm() - 0.5 * wire.width


def _circle_to_smd_clearance_mm(circle: Circle, smd: Smd) -> float:
    """Compute conservative edge-to-edge clearance (mm) between a silkscreen circle and an SMD pad."""
    cx, cy, half_w, half_h, angle_deg = smd.oriented_box()
    lx, ly = _to_local_frame(circle.x, circle.y, cx, cy, angle_deg)
    center_dist = _point_to_aabb_distance(lx, ly, half_w, half_h)
    return center_dist - (circle.radius + 0.5 * circle.width)


def _circle_to_pad_clearance_mm(circle: Circle, pad: Pad) -> float:
    """Compute conservative edge-to-edge clearance (mm) between a silkscreen circle and a THT pad."""
    center_dist = math.hypot(circle.x - pad.x, circle.y - pad.y)
    return center_dist - pad.effective_outer_radius_mm() - (circle.radius + 0.5 * circle.width)


# ---------------------------------------------------------------------------
# Library Auditor
# ---------------------------------------------------------------------------


class LibraryAuditor:
    """Audits EAGLE v6.6.0 libraries for schematic, footprint, and deviceset defects."""

    def __init__(self, config: Optional[AuditConfig] = None) -> None:
        self.config = config or AuditConfig()

    def audit_document(self, doc: EagleDocument) -> AuditReport:
        """Audit all libraries contained in ``doc``."""
        report = AuditReport(
            source_path=doc.source_path,
            source_kind=doc.source_kind,
            libraries_audited=sorted(doc.libraries.keys()),
        )
        check_hygiene = doc.source_kind != "brd"
        for lib_name in sorted(doc.libraries.keys()):
            lib = doc.libraries[lib_name]
            report.findings.extend(
                self.audit_library(lib, check_hygiene=check_hygiene)
            )
        return report

    def audit_library(
        self, library: Library, *, check_hygiene: bool = True
    ) -> list[AuditFinding]:
        """Audit a single :class:`Library` and return all findings."""
        findings: list[AuditFinding] = []
        for sym_name in sorted(library.symbols.keys()):
            findings.extend(self._audit_symbol(library.name, library.symbols[sym_name]))
        for pkg_name in sorted(library.packages.keys()):
            findings.extend(self._audit_package(library.name, library.packages[pkg_name]))
        for ds_name in sorted(library.devicesets.keys()):
            findings.extend(
                self._audit_deviceset(library, library.devicesets[ds_name])
            )
        if check_hygiene:
            findings.extend(self._audit_hygiene(library))
        return findings

    # -- Symbol Rules --------------------------------------------------------

    def _audit_symbol(self, lib_name: str, symbol: Symbol) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        cfg = self.config

        # SYM-001: Pin 0.1" (2.54 mm) grid compliance
        for pin in symbol.pins:
            if not pin.is_on_grid(grid_mm=cfg.grid_mm, tol_mm=cfg.grid_tol_mm):
                findings.append(
                    AuditFinding(
                        rule_id="SYM-001",
                        severity=Severity.ERROR,
                        library=lib_name,
                        element_type="symbol",
                        element_name=symbol.name,
                        message=(
                            f"Pin '{pin.name}' at ({pin.x:.4f}, {pin.y:.4f}) mm is off "
                            f"the {cfg.grid_mm:.2f} mm (0.1\") schematic grid."
                        ),
                        location=(pin.x, pin.y),
                        suggestion=(
                            f"Snap pin '{pin.name}' to the nearest {cfg.grid_mm:.2f} mm grid point."
                        ),
                    )
                )
            # SYM-005: Valid pin direction
            if pin.direction not in VALID_PIN_DIRECTIONS:
                findings.append(
                    AuditFinding(
                        rule_id="SYM-005",
                        severity=Severity.WARNING,
                        library=lib_name,
                        element_type="symbol",
                        element_name=symbol.name,
                        message=(
                            f"Pin '{pin.name}' has unrecognized direction '{pin.direction}'."
                        ),
                        location=(pin.x, pin.y),
                        suggestion="Use a standard EAGLE pin direction (in, out, io, pwr, pas, nc, oc, hiz, sup).",
                    )
                )

        # SYM-002: Duplicate pin names
        pin_counts = Counter(p.name for p in symbol.pins)
        for pin_name, count in sorted(pin_counts.items()):
            if count > 1:
                findings.append(
                    AuditFinding(
                        rule_id="SYM-002",
                        severity=Severity.ERROR,
                        library=lib_name,
                        element_type="symbol",
                        element_name=symbol.name,
                        message=f"Duplicate pin name '{pin_name}' appears {count} times.",
                        suggestion="Give each pin in the symbol a unique name (e.g., GND@1, GND@2).",
                    )
                )

        # SYM-003 / SYM-004: >NAME on layer 95 (Names) and >VALUE on layer 96 (Values)
        has_name = any(
            t.layer == int(Layer.NAMES) and t.value.strip().upper() == ">NAME"
            for t in symbol.texts
        )
        has_value = any(
            t.layer == int(Layer.VALUES) and t.value.strip().upper() == ">VALUE"
            for t in symbol.texts
        )
        if not has_name:
            findings.append(
                AuditFinding(
                    rule_id="SYM-003",
                    severity=Severity.WARNING,
                    library=lib_name,
                    element_type="symbol",
                    element_name=symbol.name,
                    message="Missing '>NAME' placeholder text on layer 95 (Names).",
                    suggestion="Add '>NAME' on layer 95 (Names) with size 1.778 mm (0.07\").",
                )
            )
        if not has_value:
            findings.append(
                AuditFinding(
                    rule_id="SYM-004",
                    severity=Severity.WARNING,
                    library=lib_name,
                    element_type="symbol",
                    element_name=symbol.name,
                    message="Missing '>VALUE' placeholder text on layer 96 (Values).",
                    suggestion="Add '>VALUE' on layer 96 (Values) with size 1.778 mm (0.07\").",
                )
            )

        return findings

    # -- Package Rules -------------------------------------------------------

    def _audit_package(self, lib_name: str, package: Package) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        cfg = self.config

        # PKG-008: Duplicate pad / SMD names
        copper_names = [s.name for s in package.smds] + [p.name for p in package.pads]
        for pad_name, count in sorted(Counter(copper_names).items()):
            if count > 1:
                findings.append(
                    AuditFinding(
                        rule_id="PKG-008",
                        severity=Severity.ERROR,
                        library=lib_name,
                        element_type="package",
                        element_name=package.name,
                        message=f"Duplicate pad/SMD name '{pad_name}' appears {count} times.",
                        suggestion="Ensure every pad and SMD in a package has a unique name.",
                    )
                )

        # PKG-007: THT pad annular ring check (when explicit diameter is specified)
        for pad in package.pads:
            ring = pad.explicit_annular_ring_mm()
            if ring is not None and ring < cfg.min_annular_ring_mm - 1e-9:
                findings.append(
                    AuditFinding(
                        rule_id="PKG-007",
                        severity=Severity.ERROR,
                        library=lib_name,
                        element_type="package",
                        element_name=package.name,
                        message=(
                            f"THT pad '{pad.name}' has annular ring {ring:.3f} mm "
                            f"(drill={pad.drill:.3f} mm, diameter={pad.diameter:.3f} mm), "
                            f"below minimum {cfg.min_annular_ring_mm:.3f} mm."
                        ),
                        location=(pad.x, pad.y),
                        suggestion=(
                            f"Increase pad diameter to at least "
                            f"{pad.drill + 2.0 * cfg.min_annular_ring_mm:.3f} mm or set diameter=0 (auto)."
                        ),
                    )
                )

        # PKG-001 & PKG-006: tPlace (21) silkscreen width & clearance from copper
        tplace_wires = [w for w in package.wires if w.layer == int(Layer.TPLACE)]
        for wire in tplace_wires:
            if wire.width < cfg.min_silkscreen_width_mm - 1e-9:
                findings.append(
                    AuditFinding(
                        rule_id="PKG-006",
                        severity=Severity.WARNING,
                        library=lib_name,
                        element_type="package",
                        element_name=package.name,
                        message=(
                            f"tPlace (21) silkscreen wire has width {wire.width:.3f} mm "
                            f"(below minimum {cfg.min_silkscreen_width_mm:.3f} mm)."
                        ),
                        location=(0.5 * (wire.x1 + wire.x2), 0.5 * (wire.y1 + wire.y2)),
                        suggestion=f"Increase tPlace wire width to at least {cfg.min_silkscreen_width_mm:.2f} mm (typically 0.15 mm).",
                    )
                )
            for smd in package.smds:
                clearance = _wire_to_smd_clearance_mm(wire, smd)
                if clearance < cfg.silkscreen_pad_clearance_mm - 1e-6:
                    findings.append(
                        AuditFinding(
                            rule_id="PKG-001",
                            severity=Severity.ERROR,
                            library=lib_name,
                            element_type="package",
                            element_name=package.name,
                            message=(
                                f"tPlace (21) silkscreen wire encroaches on SMD pad '{smd.name}' "
                                f"(clearance {clearance:.3f} mm < {cfg.silkscreen_pad_clearance_mm:.3f} mm)."
                            ),
                            location=(smd.x, smd.y),
                            suggestion="Clip or offset tPlace silkscreen clear of SMD pads, or move body outline to tDocu (51).",
                        )
                    )
            for pad in package.pads:
                clearance = _wire_to_pad_clearance_mm(wire, pad)
                if clearance < cfg.silkscreen_pad_clearance_mm - 1e-6:
                    findings.append(
                        AuditFinding(
                            rule_id="PKG-001",
                            severity=Severity.ERROR,
                            library=lib_name,
                            element_type="package",
                            element_name=package.name,
                            message=(
                                f"tPlace (21) silkscreen wire encroaches on THT pad '{pad.name}' "
                                f"(clearance {clearance:.3f} mm < {cfg.silkscreen_pad_clearance_mm:.3f} mm)."
                            ),
                            location=(pad.x, pad.y),
                            suggestion="Clip or offset tPlace silkscreen clear of THT pads, or move body outline to tDocu (51).",
                        )
                    )

        tplace_circles = [c for c in package.circles if c.layer == int(Layer.TPLACE)]
        for circle in tplace_circles:
            for smd in package.smds:
                clearance = _circle_to_smd_clearance_mm(circle, smd)
                if clearance < cfg.silkscreen_pad_clearance_mm - 1e-6:
                    findings.append(
                        AuditFinding(
                            rule_id="PKG-001",
                            severity=Severity.ERROR,
                            library=lib_name,
                            element_type="package",
                            element_name=package.name,
                            message=(
                                f"tPlace (21) silkscreen circle encroaches on SMD pad '{smd.name}' "
                                f"(clearance {clearance:.3f} mm < {cfg.silkscreen_pad_clearance_mm:.3f} mm)."
                            ),
                            location=(circle.x, circle.y),
                            suggestion="Offset silkscreen marker clear of copper pads.",
                        )
                    )
            for pad in package.pads:
                clearance = _circle_to_pad_clearance_mm(circle, pad)
                if clearance < cfg.silkscreen_pad_clearance_mm - 1e-6:
                    findings.append(
                        AuditFinding(
                            rule_id="PKG-001",
                            severity=Severity.ERROR,
                            library=lib_name,
                            element_type="package",
                            element_name=package.name,
                            message=(
                                f"tPlace (21) silkscreen circle encroaches on THT pad '{pad.name}' "
                                f"(clearance {clearance:.3f} mm < {cfg.silkscreen_pad_clearance_mm:.3f} mm)."
                            ),
                            location=(circle.x, circle.y),
                            suggestion="Offset silkscreen marker clear of copper pads.",
                        )
                    )

        # PKG-002: tKeepout (39) courtyard presence
        if not package.has_layer_geometry(int(Layer.TKEEPOUT)):
            findings.append(
                AuditFinding(
                    rule_id="PKG-002",
                    severity=Severity.WARNING,
                    library=lib_name,
                    element_type="package",
                    element_name=package.name,
                    message="Missing courtyard geometry on layer 39 (tKeepout).",
                    suggestion="Add a closed IPC-7351B courtyard outline on layer 39 (tKeepout) for placement/DRC.",
                )
            )

        # PKG-003: tDocu (51) assembly body outline presence
        if not package.has_layer_geometry(int(Layer.TDOCU)):
            findings.append(
                AuditFinding(
                    rule_id="PKG-003",
                    severity=Severity.WARNING,
                    library=lib_name,
                    element_type="package",
                    element_name=package.name,
                    message="Missing assembly body outline on layer 51 (tDocu).",
                    suggestion="Draw the physical component body outline on layer 51 (tDocu).",
                )
            )

        # PKG-004 & PKG-005: >NAME (tNames 25) and >VALUE (tValues 27) presence & ratio
        name_texts = [
            t
            for t in package.texts
            if t.layer == int(Layer.TNAMES) and t.value.strip().upper() == ">NAME"
        ]
        value_texts = [
            t
            for t in package.texts
            if t.layer == int(Layer.TVALUES) and t.value.strip().upper() == ">VALUE"
        ]
        if not name_texts:
            findings.append(
                AuditFinding(
                    rule_id="PKG-004",
                    severity=Severity.WARNING,
                    library=lib_name,
                    element_type="package",
                    element_name=package.name,
                    message="Missing '>NAME' placeholder text on layer 25 (tNames).",
                    suggestion="Add '>NAME' on layer 25 (tNames) with vector font and ratio >= 10%.",
                )
            )
        if not value_texts:
            findings.append(
                AuditFinding(
                    rule_id="PKG-004",
                    severity=Severity.WARNING,
                    library=lib_name,
                    element_type="package",
                    element_name=package.name,
                    message="Missing '>VALUE' placeholder text on layer 27 (tValues).",
                    suggestion="Add '>VALUE' on layer 27 (tValues) with vector font and ratio >= 10%.",
                )
            )

        for txt in name_texts + value_texts:
            if txt.ratio < cfg.min_text_ratio:
                findings.append(
                    AuditFinding(
                        rule_id="PKG-005",
                        severity=Severity.WARNING,
                        library=lib_name,
                        element_type="package",
                        element_name=package.name,
                        message=(
                            f"Text '{txt.value}' on layer {txt.layer} has ratio {txt.ratio}% "
                            f"(below minimum {cfg.min_text_ratio}%)."
                        ),
                        location=(txt.x, txt.y),
                        suggestion=f"Set text ratio to at least {cfg.min_text_ratio}% (10–15% recommended for silkscreen legibility).",
                    )
                )
            if cfg.require_vector_font and txt.font != "vector":
                findings.append(
                    AuditFinding(
                        rule_id="PKG-005",
                        severity=Severity.WARNING,
                        library=lib_name,
                        element_type="package",
                        element_name=package.name,
                        message=(
                            f"Text '{txt.value}' on layer {txt.layer} uses '{txt.font}' font instead of 'vector'."
                        ),
                        location=(txt.x, txt.y),
                        suggestion="Change font to 'vector' so Gerber silkscreen matches the EAGLE editor.",
                    )
                )

        return findings

    # -- Deviceset Rules -----------------------------------------------------

    def _audit_deviceset(
        self, library: Library, deviceset: Deviceset
    ) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        cfg = self.config

        # DEV-003: Non-empty prefix
        if not deviceset.prefix.strip():
            findings.append(
                AuditFinding(
                    rule_id="DEV-003",
                    severity=Severity.WARNING,
                    library=library.name,
                    element_type="deviceset",
                    element_name=deviceset.name,
                    message="Deviceset has an empty reference designator prefix.",
                    suggestion="Set a standard prefix (e.g., R, C, L, U, J, D, Q).",
                )
            )

        # DEV-004: Gate symbol references
        gates_by_name = {g.name: g for g in deviceset.gates}
        for gate in deviceset.gates:
            if gate.symbol not in library.symbols:
                findings.append(
                    AuditFinding(
                        rule_id="DEV-004",
                        severity=Severity.ERROR,
                        library=library.name,
                        element_type="deviceset",
                        element_name=deviceset.name,
                        message=(
                            f"Gate '{gate.name}' references missing symbol '{gate.symbol}'."
                        ),
                        suggestion="Add the missing symbol to the library or fix the gate reference.",
                    )
                )

        for device in deviceset.devices:
            variant_label = device.name if device.name else "<default>"
            # Devices without a package (e.g. supply symbols / frames) have no connects.
            if not device.package:
                continue

            pkg = library.packages.get(device.package)
            if pkg is None:
                findings.append(
                    AuditFinding(
                        rule_id="DEV-004",
                        severity=Severity.ERROR,
                        library=library.name,
                        element_type="deviceset",
                        element_name=deviceset.name,
                        message=(
                            f"Device variant '{variant_label}' references missing package '{device.package}'."
                        ),
                        suggestion="Add the missing package or update the device variant.",
                    )
                )
                continue

            pkg_pads = pkg.pad_names()
            connected_gate_pins: set[tuple[str, str]] = set()

            # DEV-002: Verify every <connect> references a real gate, pin, and pad(s)
            for conn in device.connects:
                gate = gates_by_name.get(conn.gate)
                if gate is None:
                    findings.append(
                        AuditFinding(
                            rule_id="DEV-002",
                            severity=Severity.ERROR,
                            library=library.name,
                            element_type="deviceset",
                            element_name=deviceset.name,
                            message=(
                                f"Variant '{variant_label}' connect references unknown gate '{conn.gate}'."
                            ),
                        )
                    )
                    continue

                sym = library.symbols.get(gate.symbol)
                if sym is not None and conn.pin not in sym.pin_names():
                    findings.append(
                        AuditFinding(
                            rule_id="DEV-002",
                            severity=Severity.ERROR,
                            library=library.name,
                            element_type="deviceset",
                            element_name=deviceset.name,
                            message=(
                                f"Variant '{variant_label}' connect references unknown pin "
                                f"'{conn.pin}' on gate '{conn.gate}' (symbol '{gate.symbol}')."
                            ),
                        )
                    )
                else:
                    connected_gate_pins.add((conn.gate, conn.pin))

                # EAGLE v6 allows space-separated multi-pad connects (e.g. pad="1 2 3").
                pad_tokens = conn.pad.split()
                if not pad_tokens:
                    findings.append(
                        AuditFinding(
                            rule_id="DEV-002",
                            severity=Severity.ERROR,
                            library=library.name,
                            element_type="deviceset",
                            element_name=deviceset.name,
                            message=(
                                f"Variant '{variant_label}' connect for {conn.gate}.{conn.pin} has empty pad name."
                            ),
                        )
                    )
                else:
                    for pad_name in pad_tokens:
                        if pad_name not in pkg_pads:
                            findings.append(
                                AuditFinding(
                                    rule_id="DEV-002",
                                    severity=Severity.ERROR,
                                    library=library.name,
                                    element_type="deviceset",
                                    element_name=deviceset.name,
                                    message=(
                                        f"Variant '{variant_label}' connect maps {conn.gate}.{conn.pin} "
                                        f"to unknown pad '{pad_name}' in package '{pkg.name}'."
                                    ),
                                )
                            )

            # DEV-001: Every symbol pin on every gate must be connected (unless direction == "nc")
            for gate in deviceset.gates:
                sym = library.symbols.get(gate.symbol)
                if sym is None:
                    continue
                for pin in sym.pins:
                    if (gate.name, pin.name) not in connected_gate_pins and pin.direction != "nc":
                        findings.append(
                            AuditFinding(
                                rule_id="DEV-001",
                                severity=Severity.ERROR,
                                library=library.name,
                                element_type="deviceset",
                                element_name=deviceset.name,
                                message=(
                                    f"Variant '{variant_label}' leaves pin '{pin.name}' on gate "
                                    f"'{gate.name}' (symbol '{sym.name}') unconnected."
                                ),
                                suggestion=(
                                    f"Connect {gate.name}.{pin.name} to a pad in package '{pkg.name}' "
                                    "or mark the pin direction as 'nc' if intentionally unconnected."
                                ),
                            )
                        )

            # DEV-005: Optional BOM attribute schema enforcement
            if cfg.require_bom_attributes:
                techs = list(device.technologies.values())
                if not techs:
                    findings.append(
                        AuditFinding(
                            rule_id="DEV-005",
                            severity=Severity.WARNING,
                            library=library.name,
                            element_type="deviceset",
                            element_name=deviceset.name,
                            message=(
                                f"Variant '{variant_label}' has no technologies defining required BOM "
                                f"attributes ({', '.join(cfg.required_bom_attributes)})."
                            ),
                        )
                    )
                else:
                    for tech in techs:
                        missing = [
                            attr
                            for attr in cfg.required_bom_attributes
                            if attr not in tech.attributes or not tech.attributes[attr].value.strip()
                        ]
                        if missing:
                            tech_label = tech.name if tech.name else "<default>"
                            findings.append(
                                AuditFinding(
                                    rule_id="DEV-005",
                                    severity=Severity.WARNING,
                                    library=library.name,
                                    element_type="deviceset",
                                    element_name=deviceset.name,
                                    message=(
                                        f"Variant '{variant_label}' technology '{tech_label}' is missing "
                                        f"BOM attribute(s): {', '.join(missing)}."
                                    ),
                                )
                            )

        return findings

    # -- Library Hygiene Rules -----------------------------------------------

    def _audit_hygiene(self, library: Library) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        used_symbols: set[str] = set()
        used_packages: set[str] = set()

        for ds in library.devicesets.values():
            for gate in ds.gates:
                used_symbols.add(gate.symbol)
            for dev in ds.devices:
                if dev.package:
                    used_packages.add(dev.package)

        for sym_name in sorted(library.symbols.keys()):
            if sym_name not in used_symbols:
                findings.append(
                    AuditFinding(
                        rule_id="HYG-001",
                        severity=Severity.INFO,
                        library=library.name,
                        element_type="symbol",
                        element_name=sym_name,
                        message=f"Orphan symbol '{sym_name}' is not referenced by any deviceset.",
                        suggestion="Remove if unused or bind it to a deviceset.",
                    )
                )

        for pkg_name in sorted(library.packages.keys()):
            if pkg_name not in used_packages:
                findings.append(
                    AuditFinding(
                        rule_id="HYG-002",
                        severity=Severity.INFO,
                        library=library.name,
                        element_type="package",
                        element_name=pkg_name,
                        message=f"Orphan package '{pkg_name}' is not referenced by any deviceset.",
                        suggestion="Remove if unused or bind it to a deviceset.",
                    )
                )

        return findings
