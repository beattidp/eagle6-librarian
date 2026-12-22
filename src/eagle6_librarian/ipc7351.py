"""Parametric IPC-7351B / IPC-2222 land-pattern generator for CadSoft EAGLE v6.6.0.

Synthesizes deterministic, audit-clean :class:`~eagle6_librarian.models.Package`
objects across standard SMD and THT families with configurable IPC-7351B
density level (``M`` Most / ``N`` Nominal / ``L`` Least) and solder profile
(``reflow`` vs ``hand``).

Every generated package adheres to EAGLE v6.6.0 layer conventions:
- Copper on ``Top`` (1) ``<smd>`` or plated ``<pad>``
- ``tCream`` (31) segmented solder-paste apertures for QFN/DFN thermal pads
- ``tDocu`` (51) physical component body outline (0.127 mm)
- ``tPlace`` (21) silkscreen (0.15 mm) automatically offset clear of copper pads
- ``tKeepout`` (39) closed IPC-7351B courtyard outline (0.05 mm)
- ``tNames`` (25) ``>NAME`` and ``tValues`` (27) ``>VALUE`` (vector font, ratio 12%)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Mapping, Optional

from eagle6_librarian.jobs import PackageVariantSpec
from eagle6_librarian.models import (
    Circle,
    Layer,
    Package,
    Pad,
    Rectangle,
    Smd,
    Text,
    Wire,
)


class DensityLevel(str, Enum):
    """IPC-7351B land-pattern density level."""

    MOST = "M"     # Level A — maximum land protrusion (hand/high-reliability)
    NOMINAL = "N"  # Level B — nominal general-purpose reflow
    LEAST = "L"    # Level C — high-density / compact assemblies


@dataclass(frozen=True)
class FilletGoals:
    """IPC-7351B solder joint fillet goals and courtyard excess (mm)."""

    toe: float
    heel: float
    side: float
    courtyard_excess: float


# IPC-7351B Table 3-2: Gull-wing leads (pitch > 0.625 mm vs fine pitch <= 0.625 mm)
_GULL_WING_COARSE: dict[DensityLevel, FilletGoals] = {
    DensityLevel.MOST: FilletGoals(toe=0.55, heel=0.45, side=0.05, courtyard_excess=0.50),
    DensityLevel.NOMINAL: FilletGoals(toe=0.35, heel=0.35, side=0.03, courtyard_excess=0.25),
    DensityLevel.LEAST: FilletGoals(toe=0.15, heel=0.25, side=0.01, courtyard_excess=0.10),
}
_GULL_WING_FINE: dict[DensityLevel, FilletGoals] = {
    DensityLevel.MOST: FilletGoals(toe=0.55, heel=0.45, side=0.01, courtyard_excess=0.50),
    DensityLevel.NOMINAL: FilletGoals(toe=0.35, heel=0.35, side=-0.02, courtyard_excess=0.25),
    DensityLevel.LEAST: FilletGoals(toe=0.15, heel=0.25, side=-0.04, courtyard_excess=0.10),
}

# IPC-7351B Table 3-5: Rectangular chip passives (>= 0603)
_CHIP_GOALS: dict[DensityLevel, FilletGoals] = {
    DensityLevel.MOST: FilletGoals(toe=0.55, heel=0.00, side=0.05, courtyard_excess=0.50),
    DensityLevel.NOMINAL: FilletGoals(toe=0.35, heel=0.00, side=0.00, courtyard_excess=0.25),
    DensityLevel.LEAST: FilletGoals(toe=0.15, heel=0.00, side=-0.05, courtyard_excess=0.10),
}

# IPC-7351B Table 3-13: No-lead QFN / DFN
_QFN_GOALS: dict[DensityLevel, FilletGoals] = {
    DensityLevel.MOST: FilletGoals(toe=0.40, heel=0.00, side=-0.04, courtyard_excess=0.50),
    DensityLevel.NOMINAL: FilletGoals(toe=0.30, heel=0.00, side=-0.04, courtyard_excess=0.25),
    DensityLevel.LEAST: FilletGoals(toe=0.20, heel=0.00, side=-0.04, courtyard_excess=0.10),
}

# Standard imperial chip passive body dimensions (mm): (body_l, body_w, term_l)
CHIP_PRESETS_MM: dict[str, tuple[float, float, float]] = {
    "0402": (1.00, 0.50, 0.25),
    "0603": (1.60, 0.80, 0.35),
    "0805": (2.00, 1.25, 0.45),
    "1206": (3.20, 1.60, 0.50),
    "1210": (3.20, 2.50, 0.50),
    "2512": (6.30, 3.20, 0.60),
}

_SILK_WIDTH_MM: float = 0.15
_DOCU_WIDTH_MM: float = 0.127
_COURTYARD_WIDTH_MM: float = 0.05
_SILK_CLEARANCE_MM: float = 0.25  # Comfortably exceeds auditor default 0.15 mm
_TEXT_SIZE_MM: float = 0.8128
_TEXT_RATIO: int = 12


def _round_grid(val: float, step: float = 0.05) -> float:
    """Round a millimetre dimension to the nearest ``step`` (default 0.05 mm)."""
    return round(round(val / step) * step, 4)


def _rect_wires(
    x1: float, y1: float, x2: float, y2: float, *, width: float, layer: int
) -> list[Wire]:
    """Build 4 closed rectangle wires on ``layer``."""
    return [
        Wire(x1=x1, y1=y2, x2=x2, y2=y2, width=width, layer=layer),
        Wire(x1=x2, y1=y2, x2=x2, y2=y1, width=width, layer=layer),
        Wire(x1=x2, y1=y1, x2=x1, y2=y1, width=width, layer=layer),
        Wire(x1=x1, y1=y1, x2=x1, y2=y2, width=width, layer=layer),
    ]


def _add_standard_labels(pkg: Package, cy_half_w: float, cy_half_h: float) -> None:
    """Place ``>NAME`` (tNames 25) above and ``>VALUE`` (tValues 27) below courtyard."""
    x_pos = round(-min(cy_half_w, 2.5), 4)
    pkg.texts.append(
        Text(
            value=">NAME",
            x=x_pos,
            y=round(cy_half_h + 0.45, 4),
            size=_TEXT_SIZE_MM,
            layer=int(Layer.TNAMES),
            font="vector",
            ratio=_TEXT_RATIO,
        )
    )
    pkg.texts.append(
        Text(
            value=">VALUE",
            x=x_pos,
            y=round(-(cy_half_h + 0.45 + _TEXT_SIZE_MM), 4),
            size=_TEXT_SIZE_MM,
            layer=int(Layer.TVALUES),
            font="vector",
            ratio=_TEXT_RATIO,
        )
    )


def _copper_extents(pkg: Package) -> tuple[float, float, float, float]:
    """Return ``(min_x, min_y, max_x, max_y)`` across all SMDs and THT pads."""
    xs: list[float] = []
    ys: list[float] = []
    for smd in pkg.smds:
        cx, cy, hw, hh, angle = smd.oriented_box()
        if abs(angle % 180.0 - 90.0) < 1e-3:
            hw, hh = hh, hw
        xs.extend([cx - hw, cx + hw])
        ys.extend([cy - hh, cy + hh])
    for pad in pkg.pads:
        r = pad.effective_outer_radius_mm()
        xs.extend([pad.x - r, pad.x + r])
        ys.extend([pad.y - r, pad.y + r])
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def _resolve_density(density: DensityLevel | str) -> DensityLevel:
    if isinstance(density, DensityLevel):
        return density
    return DensityLevel(density.strip().upper())


# ---------------------------------------------------------------------------
# Family Generators
# ---------------------------------------------------------------------------


def generate_chip(
    name: str,
    *,
    body_l: Optional[float] = None,
    body_w: Optional[float] = None,
    term_l: Optional[float] = None,
    preset: Optional[str] = None,
    density: DensityLevel | str = DensityLevel.NOMINAL,
    hand_solder: bool = False,
) -> Package:
    """Generate an IPC-7351B 2-pad chip passive footprint (R/C/L 0402–2512 or custom)."""
    if preset is not None:
        if preset not in CHIP_PRESETS_MM:
            raise ValueError(
                f"Unknown chip preset '{preset}'. Supported: {sorted(CHIP_PRESETS_MM)}"
            )
        pl, pw, pt = CHIP_PRESETS_MM[preset]
        body_l = pl if body_l is None else body_l
        body_w = pw if body_w is None else body_w
        term_l = pt if term_l is None else term_l

    if body_l is None or body_w is None or term_l is None:
        raise ValueError("Specify either 'preset' or all of 'body_l', 'body_w', 'term_l'.")

    dl = _resolve_density(density)
    goals = _CHIP_GOALS[dl]
    toe = goals.toe + (0.40 if hand_solder else 0.0)

    # IPC-7351B outer span Z, inner gap G, pad length X, pad width Y
    z_max = body_l + 2.0 * toe
    g_min = max(0.20, body_l - 2.0 * term_l - 2.0 * goals.heel)
    pad_dx = _round_grid(0.5 * (z_max - g_min))
    pad_dy = _round_grid(body_w + 2.0 * goals.side)
    pad_cx = _round_grid(0.5 * (g_min + pad_dx))

    pkg = Package(
        name=name,
        description=(
            f"IPC-7351B ({dl.value}) 2-pad chip passive "
            f"{body_l:.2f}x{body_w:.2f} mm"
            + (" [hand-solder]" if hand_solder else "")
        ),
    )
    pkg.smds.append(Smd(name="1", x=-pad_cx, y=0.0, dx=pad_dx, dy=pad_dy, layer=int(Layer.TOP)))
    pkg.smds.append(Smd(name="2", x=pad_cx, y=0.0, dx=pad_dx, dy=pad_dy, layer=int(Layer.TOP)))

    # Assembly outline on tDocu (51)
    pkg.wires.extend(
        _rect_wires(
            -0.5 * body_l,
            -0.5 * body_w,
            0.5 * body_l,
            0.5 * body_w,
            width=_DOCU_WIDTH_MM,
            layer=int(Layer.TDOCU),
        )
    )

    # Silkscreen on tPlace (21): top & bottom bars centered between the two pads
    silk_y = round(max(0.5 * body_w, 0.5 * pad_dy) + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM, 4)
    inner_x = pad_cx - 0.5 * pad_dx
    silk_half_x = round(max(0.15, inner_x - 0.10), 4)
    if silk_half_x > 0.05:
        pkg.wires.append(
            Wire(x1=-silk_half_x, y1=silk_y, x2=silk_half_x, y2=silk_y, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE))
        )
        pkg.wires.append(
            Wire(x1=-silk_half_x, y1=-silk_y, x2=silk_half_x, y2=-silk_y, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE))
        )

    # Courtyard on tKeepout (39)
    cy_hw = _round_grid(max(pad_cx + 0.5 * pad_dx, 0.5 * body_l) + goals.courtyard_excess)
    cy_hh = _round_grid(max(0.5 * pad_dy, 0.5 * body_w) + goals.courtyard_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


def generate_soic(
    name: str,
    *,
    pin_count: int,
    pitch: float,
    span: float,
    body_w: float,
    body_l: float,
    lead_w: float = 0.42,
    lead_l: float = 0.70,
    density: DensityLevel | str = DensityLevel.NOMINAL,
    hand_solder: bool = False,
) -> Package:
    """Generate an IPC-7351B dual-row gull-wing footprint (SOIC, SOP, SSOP, TSSOP, MSOP)."""
    if pin_count < 2 or pin_count % 2 != 0:
        raise ValueError(f"SOIC/TSSOP pin_count must be an even integer >= 2 (got {pin_count}).")

    dl = _resolve_density(density)
    table = _GULL_WING_FINE if pitch <= 0.625 else _GULL_WING_COARSE
    goals = table[dl]
    toe = goals.toe + (0.40 if hand_solder else 0.0)

    z_max = span + 2.0 * toe
    g_min = max(0.30, span - 2.0 * lead_l - 2.0 * goals.heel)
    pad_dx = _round_grid(0.5 * (z_max - g_min))
    pad_dy = _round_grid(max(0.20, min(pitch - 0.15, lead_w + 2.0 * goals.side)))
    pad_cx = _round_grid(0.5 * (g_min + pad_dx))

    per_side = pin_count // 2
    y_top = 0.5 * (per_side - 1) * pitch

    pkg = Package(
        name=name,
        description=(
            f"IPC-7351B ({dl.value}) {pin_count}-pin dual-row gull-wing, "
            f"{pitch:.2f} mm pitch, {body_w:.2f}x{body_l:.2f} mm body"
        ),
    )

    # Pin 1 at top-left, counter-clockwise down left side then up right side.
    for i in range(per_side):
        y = round(y_top - i * pitch, 4)
        pkg.smds.append(Smd(name=str(i + 1), x=-pad_cx, y=y, dx=pad_dx, dy=pad_dy, layer=int(Layer.TOP)))
    for i in range(per_side):
        y = round(-y_top + i * pitch, 4)
        pkg.smds.append(
            Smd(name=str(per_side + i + 1), x=pad_cx, y=y, dx=pad_dx, dy=pad_dy, layer=int(Layer.TOP))
        )

    # Assembly outline on tDocu (51) + Pin-1 chamfer
    bw = 0.5 * body_w
    bl = 0.5 * body_l
    pkg.wires.extend(_rect_wires(-bw, -bl, bw, bl, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU)))
    chamfer = min(0.5, 0.25 * body_w)
    pkg.wires.append(
        Wire(x1=-bw, y1=bl - chamfer, x2=-bw + chamfer, y2=bl, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU))
    )

    # Silkscreen on tPlace (21): top & bottom bars strictly clear of pad columns
    pad_inner_x = pad_cx - 0.5 * pad_dx
    silk_hw = round(max(0.20, min(bw, pad_inner_x - _SILK_CLEARANCE_MM - 0.5 * _SILK_WIDTH_MM)), 4)
    silk_y = round(max(bl, y_top + 0.5 * pad_dy + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
    pkg.wires.append(
        Wire(x1=-silk_hw, y1=silk_y, x2=silk_hw, y2=silk_y, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE))
    )
    pkg.wires.append(
        Wire(x1=-silk_hw, y1=-silk_y, x2=silk_hw, y2=-silk_y, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE))
    )
    # Pin-1 dot above pad 1, strictly clear of pad 1
    dot_r = 0.15
    dot_y = round(y_top + 0.5 * pad_dy + _SILK_CLEARANCE_MM + dot_r + 0.5 * _SILK_WIDTH_MM, 4)
    pkg.circles.append(Circle(x=-pad_cx, y=dot_y, radius=dot_r, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))

    # Courtyard on tKeepout (39)
    cy_hw = _round_grid(max(pad_cx + 0.5 * pad_dx, bw) + goals.courtyard_excess)
    cy_hh = _round_grid(max(bl, y_top + 0.5 * pad_dy) + goals.courtyard_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


def generate_qfp(
    name: str,
    *,
    pin_count: int,
    pitch: float,
    span_x: float,
    span_y: Optional[float] = None,
    body_w: float,
    body_l: Optional[float] = None,
    lead_w: float = 0.22,
    lead_l: float = 0.60,
    density: DensityLevel | str = DensityLevel.NOMINAL,
    hand_solder: bool = False,
) -> Package:
    """Generate an IPC-7351B 4-sided gull-wing footprint (QFP, LQFP, TQFP)."""
    if pin_count < 4 or pin_count % 4 != 0:
        raise ValueError(f"QFP pin_count must be a multiple of 4 (got {pin_count}).")

    span_y = span_x if span_y is None else span_y
    body_l = body_w if body_l is None else body_l
    dl = _resolve_density(density)
    table = _GULL_WING_FINE if pitch <= 0.625 else _GULL_WING_COARSE
    goals = table[dl]
    toe = goals.toe + (0.35 if hand_solder else 0.0)

    per_side = pin_count // 4
    pad_w = _round_grid(max(0.18, min(pitch - 0.14, lead_w + 2.0 * goals.side)))

    zx = span_x + 2.0 * toe
    gx = max(0.30, span_x - 2.0 * lead_l - 2.0 * goals.heel)
    pad_lx = _round_grid(0.5 * (zx - gx))
    cx = _round_grid(0.5 * (gx + pad_lx))

    zy = span_y + 2.0 * toe
    gy = max(0.30, span_y - 2.0 * lead_l - 2.0 * goals.heel)
    pad_ly = _round_grid(0.5 * (zy - gy))
    cy = _round_grid(0.5 * (gy + pad_ly))

    pkg = Package(
        name=name,
        description=(
            f"IPC-7351B ({dl.value}) {pin_count}-pin QFP, "
            f"{pitch:.2f} mm pitch, {body_w:.2f}x{body_l:.2f} mm body"
        ),
    )

    edge_half = 0.5 * (per_side - 1) * pitch
    pin_idx = 1
    # Left side (top to bottom)
    for i in range(per_side):
        pkg.smds.append(Smd(name=str(pin_idx), x=-cx, y=round(edge_half - i * pitch, 4), dx=pad_lx, dy=pad_w))
        pin_idx += 1
    # Bottom side (left to right)
    for i in range(per_side):
        pkg.smds.append(Smd(name=str(pin_idx), x=round(-edge_half + i * pitch, 4), y=-cy, dx=pad_w, dy=pad_ly))
        pin_idx += 1
    # Right side (bottom to top)
    for i in range(per_side):
        pkg.smds.append(Smd(name=str(pin_idx), x=cx, y=round(-edge_half + i * pitch, 4), dx=pad_lx, dy=pad_w))
        pin_idx += 1
    # Top side (right to left)
    for i in range(per_side):
        pkg.smds.append(Smd(name=str(pin_idx), x=round(edge_half - i * pitch, 4), y=cy, dx=pad_w, dy=pad_ly))
        pin_idx += 1

    # Assembly outline on tDocu (51)
    bw = 0.5 * body_w
    bl = 0.5 * body_l
    pkg.wires.extend(_rect_wires(-bw, -bl, bw, bl, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU)))

    # Corner L-brackets on tPlace (21) strictly outside the pad array corners
    outer_pad_x = cx + 0.5 * pad_lx
    outer_pad_y = cy + 0.5 * pad_ly
    corner_x = round(max(bw, edge_half + 0.5 * pad_w + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
    corner_y = round(max(bl, edge_half + 0.5 * pad_w + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
    # Pin-1 dot in upper-left corner, safely clear of both top and left pad rows
    dot_r = 0.18
    dot_x = round(-(outer_pad_x + _SILK_CLEARANCE_MM + dot_r + 0.5 * _SILK_WIDTH_MM), 4)
    dot_y = round(edge_half + 0.5 * pad_w + _SILK_CLEARANCE_MM + dot_r, 4)
    pkg.circles.append(Circle(x=dot_x, y=dot_y, radius=dot_r, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))

    # Small corner ticks on the other 3 corners clear of pads
    tick = 0.40
    for sx, sy in ((1, -1), (1, 1), (-1, -1)):
        tx = round(sx * (outer_pad_x + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
        ty = round(sy * (outer_pad_y + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
        pkg.wires.append(Wire(x1=tx, y1=ty, x2=round(tx - sx * tick, 4), y2=ty, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))
        pkg.wires.append(Wire(x1=tx, y1=ty, x2=tx, y2=round(ty - sy * tick, 4), width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))

    # Courtyard on tKeepout (39)
    cy_hw = _round_grid(max(outer_pad_x, corner_x) + goals.courtyard_excess)
    cy_hh = _round_grid(max(outer_pad_y, corner_y) + goals.courtyard_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


def generate_qfn(
    name: str,
    *,
    pin_count: int,
    pitch: float,
    body_w: float,
    body_l: Optional[float] = None,
    lead_w: float = 0.25,
    lead_l: float = 0.40,
    ep_w: float = 0.0,
    ep_l: float = 0.0,
    dual_row: bool = False,
    density: DensityLevel | str = DensityLevel.NOMINAL,
) -> Package:
    """Generate an IPC-7351B QFN (4-sided) or DFN (2-sided) with segmented thermal paste."""
    body_l = body_w if body_l is None else body_l
    dl = _resolve_density(density)
    goals = _QFN_GOALS[dl]

    if dual_row:
        if pin_count < 2 or pin_count % 2 != 0:
            raise ValueError(f"DFN pin_count must be even >= 2 (got {pin_count}).")
    else:
        if pin_count < 4 or pin_count % 4 != 0:
            raise ValueError(f"QFN pin_count must be a multiple of 4 (got {pin_count}).")

    pad_w = _round_grid(max(0.18, min(pitch - 0.14, lead_w + 2.0 * goals.side)))
    pad_l = _round_grid(lead_l + goals.toe + goals.heel)
    cx = _round_grid(0.5 * body_w + goals.toe - 0.5 * pad_l)
    cy = _round_grid(0.5 * body_l + goals.toe - 0.5 * pad_l)

    pkg = Package(
        name=name,
        description=(
            f"IPC-7351B ({dl.value}) {pin_count}-pin {'DFN' if dual_row else 'QFN'}, "
            f"{pitch:.2f} mm pitch, {body_w:.2f}x{body_l:.2f} mm body"
            + (f", EP {ep_w:.2f}x{ep_l:.2f} mm" if ep_w > 0 and ep_l > 0 else "")
        ),
    )

    if dual_row:
        per_side = pin_count // 2
        edge_half = 0.5 * (per_side - 1) * pitch
        for i in range(per_side):
            pkg.smds.append(Smd(name=str(i + 1), x=-cx, y=round(edge_half - i * pitch, 4), dx=pad_l, dy=pad_w))
        for i in range(per_side):
            pkg.smds.append(
                Smd(name=str(per_side + i + 1), x=cx, y=round(-edge_half + i * pitch, 4), dx=pad_l, dy=pad_w)
            )
    else:
        per_side = pin_count // 4
        edge_half = 0.5 * (per_side - 1) * pitch
        pin_idx = 1
        for i in range(per_side):
            pkg.smds.append(Smd(name=str(pin_idx), x=-cx, y=round(edge_half - i * pitch, 4), dx=pad_l, dy=pad_w))
            pin_idx += 1
        for i in range(per_side):
            pkg.smds.append(Smd(name=str(pin_idx), x=round(-edge_half + i * pitch, 4), y=-cy, dx=pad_w, dy=pad_l))
            pin_idx += 1
        for i in range(per_side):
            pkg.smds.append(Smd(name=str(pin_idx), x=cx, y=round(-edge_half + i * pitch, 4), dx=pad_l, dy=pad_w))
            pin_idx += 1
        for i in range(per_side):
            pkg.smds.append(Smd(name=str(pin_idx), x=round(edge_half - i * pitch, 4), y=cy, dx=pad_w, dy=pad_l))
            pin_idx += 1

    # Exposed thermal pad with cream=False + segmented tCream (31) paste windows (~64% coverage)
    if ep_w > 0.0 and ep_l > 0.0:
        pkg.smds.append(
            Smd(name="EP", x=0.0, y=0.0, dx=_round_grid(ep_w), dy=_round_grid(ep_l), cream=False)
        )
        nx = max(1, int(math.ceil(ep_w / 1.4)))
        ny = max(1, int(math.ceil(ep_l / 1.4)))
        cell_w = ep_w / nx
        cell_l = ep_l / ny
        # Scale each aperture by 0.80 in X and Y -> 0.80 * 0.80 = 64% paste area coverage.
        ap_w = round(cell_w * 0.80, 4)
        ap_l = round(cell_l * 0.80, 4)
        for ix in range(nx):
            for iy in range(ny):
                ax = -0.5 * ep_w + (ix + 0.5) * cell_w
                ay = -0.5 * ep_l + (iy + 0.5) * cell_l
                pkg.rectangles.append(
                    Rectangle(
                        x1=round(ax - 0.5 * ap_w, 4),
                        y1=round(ay - 0.5 * ap_l, 4),
                        x2=round(ax + 0.5 * ap_w, 4),
                        y2=round(ay + 0.5 * ap_l, 4),
                        layer=int(Layer.TCREAM),
                    )
                )

    # Assembly outline on tDocu (51)
    bw = 0.5 * body_w
    bl = 0.5 * body_l
    pkg.wires.extend(_rect_wires(-bw, -bl, bw, bl, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU)))

    # Pin-1 dot on tPlace (21) outside top-left corner, strictly clear of pads
    min_x, min_y, max_x, max_y = _copper_extents(pkg)
    dot_r = 0.15
    dot_x = round(min_x - _SILK_CLEARANCE_MM - dot_r - 0.5 * _SILK_WIDTH_MM, 4)
    dot_y = round(max_y + _SILK_CLEARANCE_MM + dot_r + 0.5 * _SILK_WIDTH_MM, 4)
    pkg.circles.append(Circle(x=dot_x, y=dot_y, radius=dot_r, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))

    # Courtyard on tKeepout (39)
    cy_hw = _round_grid(max(abs(min_x), abs(max_x), bw) + goals.courtyard_excess)
    cy_hh = _round_grid(max(abs(min_y), abs(max_y), bl) + goals.courtyard_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


def generate_sot(
    name: str,
    *,
    pin_count: int = 3,
    pitch: float = 0.95,
    span: float = 2.40,
    body_w: float = 1.30,
    body_l: float = 2.90,
    lead_w: float = 0.40,
    lead_l: float = 0.50,
    density: DensityLevel | str = DensityLevel.NOMINAL,
    hand_solder: bool = False,
) -> Package:
    """Generate an IPC-7351B SOT-23-3 / SOT-23-5 / SOT-23-6 / SC-70 footprint."""
    if pin_count not in (3, 5, 6):
        raise ValueError(f"SOT pin_count must be 3, 5, or 6 (got {pin_count}).")

    dl = _resolve_density(density)
    table = _GULL_WING_FINE if pitch <= 0.625 else _GULL_WING_COARSE
    goals = table[dl]
    toe = goals.toe + (0.35 if hand_solder else 0.0)

    z_max = span + 2.0 * toe
    g_min = max(0.30, span - 2.0 * lead_l - 2.0 * goals.heel)
    pad_dx = _round_grid(0.5 * (z_max - g_min))
    pad_dy = _round_grid(max(0.25, min(pitch - 0.15, lead_w + 2.0 * goals.side)))
    pad_cx = _round_grid(0.5 * (g_min + pad_dx))

    pkg = Package(
        name=name,
        description=f"IPC-7351B ({dl.value}) SOT-{pin_count}, {pitch:.2f} mm pitch",
    )

    if pin_count == 3:
        pkg.smds.append(Smd(name="1", x=-pad_cx, y=round(pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="2", x=-pad_cx, y=round(-pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="3", x=pad_cx, y=0.0, dx=pad_dx, dy=pad_dy))
    elif pin_count == 5:
        pkg.smds.append(Smd(name="1", x=-pad_cx, y=round(pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="2", x=-pad_cx, y=0.0, dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="3", x=-pad_cx, y=round(-pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="4", x=pad_cx, y=round(-pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="5", x=pad_cx, y=round(pitch, 4), dx=pad_dx, dy=pad_dy))
    else:  # 6
        pkg.smds.append(Smd(name="1", x=-pad_cx, y=round(pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="2", x=-pad_cx, y=0.0, dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="3", x=-pad_cx, y=round(-pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="4", x=pad_cx, y=round(-pitch, 4), dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="5", x=pad_cx, y=0.0, dx=pad_dx, dy=pad_dy))
        pkg.smds.append(Smd(name="6", x=pad_cx, y=round(pitch, 4), dx=pad_dx, dy=pad_dy))

    bw = 0.5 * body_w
    bl = 0.5 * body_l
    pkg.wires.extend(_rect_wires(-bw, -bl, bw, bl, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU)))

    # Silkscreen bars top/bottom clear of pads + Pin-1 dot
    min_x, min_y, max_x, max_y = _copper_extents(pkg)
    silk_y = round(max(bl, max_y + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
    silk_hw = round(max(0.20, min(bw, pad_cx - 0.5 * pad_dx - _SILK_CLEARANCE_MM)), 4)
    pkg.wires.append(Wire(x1=-silk_hw, y1=silk_y, x2=silk_hw, y2=silk_y, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))
    pkg.wires.append(Wire(x1=-silk_hw, y1=-silk_y, x2=silk_hw, y2=-silk_y, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))
    dot_r = 0.15
    pkg.circles.append(
        Circle(
            x=-pad_cx,
            y=round(max_y + _SILK_CLEARANCE_MM + dot_r + 0.5 * _SILK_WIDTH_MM, 4),
            radius=dot_r,
            width=_SILK_WIDTH_MM,
            layer=int(Layer.TPLACE),
        )
    )

    cy_hw = _round_grid(max(abs(min_x), abs(max_x), bw) + goals.courtyard_excess)
    cy_hh = _round_grid(max(abs(min_y), abs(max_y), bl) + goals.courtyard_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


def generate_dip(
    name: str,
    *,
    pin_count: int,
    pitch: float = 2.54,
    row_spacing: float = 7.62,
    drill: float = 0.80,
    pad_diameter: Optional[float] = None,
    density: DensityLevel | str = DensityLevel.NOMINAL,
) -> Package:
    """Generate an IPC-2222 through-hole DIP footprint."""
    if pin_count < 2 or pin_count % 2 != 0:
        raise ValueError(f"DIP pin_count must be an even integer >= 2 (got {pin_count}).")

    dl = _resolve_density(density)
    cy_excess = {DensityLevel.MOST: 0.50, DensityLevel.NOMINAL: 0.25, DensityLevel.LEAST: 0.15}[dl]
    diam = _round_grid(pad_diameter if pad_diameter is not None else max(drill + 0.60, drill * 1.65))
    per_side = pin_count // 2
    y_top = 0.5 * (per_side - 1) * pitch
    half_row = 0.5 * row_spacing

    pkg = Package(
        name=name,
        description=f"DIP-{pin_count}, {pitch:.2f} mm pitch, {row_spacing:.2f} mm row spacing",
    )

    for i in range(per_side):
        y = round(y_top - i * pitch, 4)
        pkg.pads.append(
            Pad(
                name=str(i + 1),
                x=-half_row,
                y=y,
                drill=drill,
                diameter=diam,
                shape="square" if i == 0 else "round",
            )
        )
    for i in range(per_side):
        y = round(-y_top + i * pitch, 4)
        pkg.pads.append(
            Pad(
                name=str(per_side + i + 1),
                x=half_row,
                y=y,
                drill=drill,
                diameter=diam,
                shape="round",
            )
        )

    body_hw = round(max(0.5 * row_spacing - 0.5 * diam - _SILK_CLEARANCE_MM - 0.5 * _SILK_WIDTH_MM, 0.5), 4)
    body_hh = round(y_top + 0.5 * pitch, 4)
    pkg.wires.extend(_rect_wires(-body_hw, -body_hh, body_hw, body_hh, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU)))
    # Silkscreen outline centered between the two pad columns (strictly clear of pads)
    pkg.wires.extend(_rect_wires(-body_hw, -body_hh, body_hw, body_hh, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))

    cy_hw = _round_grid(half_row + 0.5 * diam + cy_excess)
    cy_hh = _round_grid(max(body_hh, y_top + 0.5 * diam) + cy_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


def generate_header(
    name: str,
    *,
    pins_per_row: int,
    rows: int = 1,
    pitch: float = 2.54,
    drill: float = 1.00,
    pad_diameter: Optional[float] = None,
    density: DensityLevel | str = DensityLevel.NOMINAL,
) -> Package:
    """Generate an IPC-2222 through-hole single- or dual-row pin header footprint."""
    if pins_per_row < 1 or rows not in (1, 2):
        raise ValueError("Header requires pins_per_row >= 1 and rows in (1, 2).")

    dl = _resolve_density(density)
    cy_excess = {DensityLevel.MOST: 0.50, DensityLevel.NOMINAL: 0.25, DensityLevel.LEAST: 0.15}[dl]
    diam = _round_grid(pad_diameter if pad_diameter is not None else max(drill + 0.60, drill * 1.65))

    pkg = Package(
        name=name,
        description=f"{rows}x{pins_per_row} Pin Header, {pitch:.2f} mm pitch",
    )

    x_start = -0.5 * (pins_per_row - 1) * pitch
    y_start = -0.5 * (rows - 1) * pitch
    pin_num = 1
    for c in range(pins_per_row):
        for r in range(rows):
            px = round(x_start + c * pitch, 4)
            py = round(y_start + r * pitch, 4)
            pkg.pads.append(
                Pad(
                    name=str(pin_num),
                    x=px,
                    y=py,
                    drill=drill,
                    diameter=diam,
                    shape="square" if pin_num == 1 else "round",
                )
            )
            pin_num += 1

    body_hw = round(0.5 * pins_per_row * pitch, 4)
    body_hh = round(0.5 * rows * pitch, 4)
    pkg.wires.extend(_rect_wires(-body_hw, -body_hh, body_hw, body_hh, width=_DOCU_WIDTH_MM, layer=int(Layer.TDOCU)))

    # Silkscreen outline offset outside all pad rings
    min_x, min_y, max_x, max_y = _copper_extents(pkg)
    silk_hw = round(max(body_hw, abs(max_x) + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
    silk_hh = round(max(body_hh, abs(max_y) + _SILK_CLEARANCE_MM + 0.5 * _SILK_WIDTH_MM), 4)
    pkg.wires.extend(_rect_wires(-silk_hw, -silk_hh, silk_hw, silk_hh, width=_SILK_WIDTH_MM, layer=int(Layer.TPLACE)))

    cy_hw = _round_grid(silk_hw + cy_excess)
    cy_hh = _round_grid(silk_hh + cy_excess)
    pkg.wires.extend(
        _rect_wires(-cy_hw, -cy_hh, cy_hw, cy_hh, width=_COURTYARD_WIDTH_MM, layer=int(Layer.TKEEPOUT))
    )
    _add_standard_labels(pkg, cy_hw, cy_hh)
    return pkg


# ---------------------------------------------------------------------------
# Contract-First Dispatcher from PackageVariantSpec (jobs.py)
# ---------------------------------------------------------------------------


_DIM_ALIASES: dict[str, tuple[str, ...]] = {
    "body_l": ("body_length", "length", "pkg_length"),
    "body_w": ("body_width", "width", "pkg_width"),
    "span": ("lead_span", "total_width", "overall_width", "pin_span"),
    "span_x": ("lead_span_x", "total_width_x"),
    "span_y": ("lead_span_y", "total_width_y"),
    "lead_l": ("lead_length", "foot_length"),
    "lead_w": ("lead_width", "pin_width"),
    "term_l": ("terminal_length", "termination_length", "end_cap_length"),
    "ep_w": ("exposed_pad_width", "thermal_pad_width", "ep_width"),
    "ep_l": ("exposed_pad_length", "thermal_pad_length", "ep_length"),
    "pin_count": ("pins", "num_pins", "n_pins", "pad_count"),
    "pitch": ("lead_pitch", "pin_pitch", "pad_pitch"),
    "drill": ("drill_diameter", "hole_diameter"),
    "pad_diameter": ("pad_dia", "outer_diameter"),
}


def _normalize_dimensions(raw: Mapping[str, float], family: str) -> dict[str, float]:
    """Copy ``raw`` and fill canonical dimension keys from common aliases when absent."""
    d: dict[str, float] = dict(raw)
    for canonical, aliases in _DIM_ALIASES.items():
        if canonical not in d:
            for alias in aliases:
                if alias in d:
                    d[canonical] = d[alias]
                    break

    if family == "dip" and "row_spacing" not in d:
        for alias in ("row_pitch", "lead_span", "span"):
            if alias in d:
                d["row_spacing"] = d[alias]
                break

    if family == "header" and "pins_per_row" not in d:
        rows = int(d.get("rows", 1))
        if "pins" in d:
            total = int(d["pins"])
            if rows > 1 and total % rows == 0:
                d["pins_per_row"] = float(total // rows)
            elif rows == 1:
                d["pins_per_row"] = float(total)
        elif "pin_count" in d:
            total = int(d["pin_count"])
            if rows > 1 and total % rows == 0:
                d["pins_per_row"] = float(total // rows)
            elif rows == 1:
                d["pins_per_row"] = float(total)

    return d


def _require_dim(d: Mapping[str, float], key: str, family: str, expected: str) -> float:
    """Return required dimension ``key`` or raise an actionable ``ValueError``."""
    if key not in d:
        raise ValueError(
            f"Missing required dimension '{key}' for family '{family}'. "
            f"Expected keys: {expected}. Received keys: {sorted(d.keys())}"
        )
    return float(d[key])


def generate_package_from_variant(
    variant: PackageVariantSpec, *, hand_solder: bool = False
) -> Package:
    """Synthesize a :class:`Package` directly from a :class:`PackageVariantSpec`.

    Supports families: ``chip``, ``soic``/``sop``/``ssop``/``tssop``/``msop``,
    ``qfp``/``lqfp``/``tqfp``, ``qfn``/``dfn``, ``sot``, ``dip``, and ``header``.
    """
    fam = variant.family.strip().lower()
    d = _normalize_dimensions(variant.dimensions_mm, fam)
    density = _resolve_density(variant.ipc_density)

    if fam == "chip":
        return generate_chip(
            variant.package_name,
            body_l=d.get("body_l"),
            body_w=d.get("body_w"),
            term_l=d.get("term_l"),
            density=density,
            hand_solder=hand_solder,
        )
    if fam in ("soic", "sop", "ssop", "tssop", "msop"):
        expected = "pin_count, pitch, span, body_w, body_l, [lead_w, lead_l]"
        return generate_soic(
            variant.package_name,
            pin_count=int(_require_dim(d, "pin_count", fam, expected)),
            pitch=_require_dim(d, "pitch", fam, expected),
            span=_require_dim(d, "span", fam, expected),
            body_w=_require_dim(d, "body_w", fam, expected),
            body_l=_require_dim(d, "body_l", fam, expected),
            lead_w=float(d.get("lead_w", 0.42)),
            lead_l=float(d.get("lead_l", 0.70)),
            density=density,
            hand_solder=hand_solder,
        )
    if fam in ("qfp", "lqfp", "tqfp"):
        expected = "pin_count, pitch, body_w, [span_x/span, span_y, body_l, lead_w, lead_l]"
        return generate_qfp(
            variant.package_name,
            pin_count=int(_require_dim(d, "pin_count", fam, expected)),
            pitch=_require_dim(d, "pitch", fam, expected),
            span_x=float(d.get("span_x", d.get("span", 0.0))),
            span_y=d.get("span_y"),
            body_w=_require_dim(d, "body_w", fam, expected),
            body_l=d.get("body_l"),
            lead_w=float(d.get("lead_w", 0.22)),
            lead_l=float(d.get("lead_l", 0.60)),
            density=density,
            hand_solder=hand_solder,
        )
    if fam in ("qfn", "dfn"):
        expected = "pin_count, pitch, body_w, [body_l, lead_w, lead_l, ep_w, ep_l]"
        return generate_qfn(
            variant.package_name,
            pin_count=int(_require_dim(d, "pin_count", fam, expected)),
            pitch=_require_dim(d, "pitch", fam, expected),
            body_w=_require_dim(d, "body_w", fam, expected),
            body_l=d.get("body_l"),
            lead_w=float(d.get("lead_w", 0.25)),
            lead_l=float(d.get("lead_l", 0.40)),
            ep_w=float(d.get("ep_w", 0.0)),
            ep_l=float(d.get("ep_l", 0.0)),
            dual_row=(fam == "dfn"),
            density=density,
        )
    if fam in ("sot", "sot23", "sc70"):
        return generate_sot(
            variant.package_name,
            pin_count=int(d.get("pin_count", 3)),
            pitch=float(d.get("pitch", 0.95)),
            span=float(d.get("span", 2.40)),
            body_w=float(d.get("body_w", 1.30)),
            body_l=float(d.get("body_l", 2.90)),
            lead_w=float(d.get("lead_w", 0.40)),
            lead_l=float(d.get("lead_l", 0.50)),
            density=density,
            hand_solder=hand_solder,
        )
    if fam == "dip":
        expected = "pin_count, [pitch, row_spacing, drill, pad_diameter]"
        return generate_dip(
            variant.package_name,
            pin_count=int(_require_dim(d, "pin_count", fam, expected)),
            pitch=float(d.get("pitch", 2.54)),
            row_spacing=float(d.get("row_spacing", 7.62)),
            drill=float(d.get("drill", 0.80)),
            pad_diameter=d.get("pad_diameter"),
            density=density,
        )
    if fam == "header":
        expected = "pins_per_row, [rows, pitch, drill, pad_diameter]"
        return generate_header(
            variant.package_name,
            pins_per_row=int(_require_dim(d, "pins_per_row", fam, expected)),
            rows=int(d.get("rows", 1)),
            pitch=float(d.get("pitch", 2.54)),
            drill=float(d.get("drill", 1.00)),
            pad_diameter=d.get("pad_diameter"),
            density=density,
        )

    raise ValueError(
        f"Unsupported package family '{variant.family}'. "
        "Supported: chip, soic/sop/ssop/tssop/msop, qfp/lqfp/tqfp, qfn/dfn, sot, dip, header."
    )
