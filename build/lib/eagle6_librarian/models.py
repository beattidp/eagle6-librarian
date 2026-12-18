"""Data models for CadSoft EAGLE v6.6.0 library (``.lbr``) primitives.

This module defines pure-Python, typed dataclasses representing the XML schema
of CadSoft EAGLE v6.6.0 libraries — both standalone ``.lbr`` files and embedded
``<libraries>`` sections inside ``.sch`` / ``.brd`` files.

All coordinates and dimensions are stored in millimetres (``mm``), matching
EAGLE v6.6.0's internal XML coordinate system.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
import math
from pathlib import Path
from typing import Literal, Optional


# Standard schematic pin grid in EAGLE (0.1 inch = 2.54 mm).
INCH_GRID_MM: float = 2.54

# Valid EAGLE v6.6.0 pin direction attribute values.
VALID_PIN_DIRECTIONS: frozenset[str] = frozenset(
    {"nc", "in", "out", "io", "oc", "pwr", "pas", "hiz", "sup"}
)

# Valid EAGLE v6.6.0 pin length attribute values.
VALID_PIN_LENGTHS: frozenset[str] = frozenset({"point", "short", "middle", "long"})

# Valid EAGLE v6.6.0 pin visibility attribute values.
VALID_PIN_VISIBILITIES: frozenset[str] = frozenset({"off", "pad", "pin", "both"})

# Valid EAGLE v6.6.0 THT pad shape attribute values.
VALID_PAD_SHAPES: frozenset[str] = frozenset(
    {"square", "round", "octagon", "long", "offset"}
)


class Layer(IntEnum):
    """Canonical CadSoft EAGLE v6.6.0 layer numbers used in library authoring."""

    TOP = 1
    BOTTOM = 16
    PADS = 17
    VIAS = 18
    UNROUTED = 19
    DIMENSION = 20
    TPLACE = 21
    BPLACE = 22
    TORIGINS = 23
    BORIGINS = 24
    TNAMES = 25
    BNAMES = 26
    TVALUES = 27
    BVALUES = 28
    TSTOP = 29
    BSTOP = 30
    TCREAM = 31
    BCREAM = 32
    TKEEPOUT = 39
    BKEEPOUT = 40
    TRESTRICT = 41
    BRESTRICT = 42
    VRESTRICT = 43
    DRILLS = 44
    HOLES = 45
    MILLING = 46
    TDOCU = 51
    BDOCU = 52
    NETS = 91
    BUSSES = 92
    PINS = 93
    SYMBOLS = 94
    NAMES = 95
    VALUES = 96
    INFO = 97
    GUIDE = 98


def parse_eagle_rotation(rot: str) -> tuple[float, bool, bool]:
    """Parse an EAGLE rotation string into ``(angle_deg, mirrored, spin)``.

    EAGLE encodes orientation strings with optional prefix flags ``S`` (spin)
    and ``M`` (mirror) followed by ``R<angle>``, for example ``"R0"``,
    ``"R90"``, ``"MR180"``, or ``"SMR270"``.

    Args:
        rot: Raw EAGLE ``rot`` attribute string.

    Returns:
        Tuple of ``(angle_deg_ccw, mirrored, spin)``.
    """
    raw = (rot or "R0").strip().upper()
    spin = "S" in raw
    mirrored = "M" in raw
    idx = raw.find("R")
    if idx == -1:
        return (0.0, mirrored, spin)
    try:
        angle = float(raw[idx + 1 :]) % 360.0
    except ValueError:
        angle = 0.0
    return (angle, mirrored, spin)


@dataclass(frozen=True)
class LayerDef:
    """Definition of a drawing layer from ``<drawing><layers><layer>``."""

    number: int
    name: str
    color: int = 7
    fill: int = 1
    visible: bool = True
    active: bool = True


@dataclass(frozen=True)
class Wire:
    """A straight or curved line segment (``<wire>``) in mm."""

    x1: float
    y1: float
    x2: float
    y2: float
    width: float
    layer: int
    curve: float = 0.0
    style: str = "continuous"
    cap: str = "round"

    def length_mm(self) -> float:
        """Return Euclidean chord length between endpoints in mm."""
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass(frozen=True)
class Circle:
    """A circle primitive (``<circle>``) in mm."""

    x: float
    y: float
    radius: float
    width: float
    layer: int


@dataclass(frozen=True)
class Rectangle:
    """A filled axis-aligned or rotated rectangle primitive (``<rectangle>``)."""

    x1: float
    y1: float
    x2: float
    y2: float
    layer: int
    rot: str = "R0"

    def center_and_extents(self) -> tuple[float, float, float, float, float]:
        """Return ``(cx, cy, half_w, half_h, angle_deg)`` in mm."""
        cx = 0.5 * (self.x1 + self.x2)
        cy = 0.5 * (self.y1 + self.y2)
        half_w = 0.5 * abs(self.x2 - self.x1)
        half_h = 0.5 * abs(self.y2 - self.y1)
        angle_deg, _, _ = parse_eagle_rotation(self.rot)
        return (cx, cy, half_w, half_h, angle_deg)


@dataclass(frozen=True)
class PolygonVertex:
    """A single vertex (``<vertex>``) of an EAGLE ``<polygon>``."""

    x: float
    y: float
    curve: float = 0.0


@dataclass(frozen=True)
class Polygon:
    """A closed polygon primitive (``<polygon>``)."""

    width: float
    layer: int
    vertices: tuple[PolygonVertex, ...] = ()
    pour: str = "solid"
    isolate: float = 0.0


@dataclass(frozen=True)
class Text:
    """A text label (``<text>``), including ``>NAME`` and ``>VALUE`` placeholders."""

    value: str
    x: float
    y: float
    size: float
    layer: int
    font: str = "proportional"
    ratio: int = 8
    rot: str = "R0"
    align: str = "bottom-left"


@dataclass(frozen=True)
class Hole:
    """A non-plated mechanical mounting hole (``<hole>``) in mm."""

    x: float
    y: float
    drill: float


@dataclass(frozen=True)
class Smd:
    """A surface-mount copper pad (``<smd>``) in mm."""

    name: str
    x: float
    y: float
    dx: float
    dy: float
    layer: int = int(Layer.TOP)
    roundness: int = 0
    rot: str = "R0"
    stop: bool = True
    thermals: bool = True
    cream: bool = True

    def oriented_box(self) -> tuple[float, float, float, float, float]:
        """Return ``(cx, cy, half_w, half_h, angle_deg)`` for exact OBB queries.

        The pad's local X extent is ``dx / 2`` and local Y extent is ``dy / 2``,
        rotated counter-clockwise by ``angle_deg`` around ``(x, y)``.
        """
        angle_deg, _, _ = parse_eagle_rotation(self.rot)
        return (self.x, self.y, 0.5 * abs(self.dx), 0.5 * abs(self.dy), angle_deg)


@dataclass(frozen=True)
class Pad:
    """A through-hole plated copper pad (``<pad>``) in mm.

    Note:
        In EAGLE v6.6.0 XML, ``diameter="0"`` (or omitted ``diameter``) means
        EAGLE computes the pad outer diameter automatically from the board DRC
        restring rules. When ``diameter > 0``, the copper annular ring width is
        ``(diameter - drill) / 2.0``.
    """

    name: str
    x: float
    y: float
    drill: float
    diameter: float = 0.0
    shape: str = "round"
    rot: str = "R0"
    stop: bool = True
    thermals: bool = True
    first: bool = False

    def effective_outer_radius_mm(self, default_restring_mm: float = 0.25) -> float:
        """Return the copper outer radius in mm for clearance calculations.

        If ``diameter`` is explicitly specified (``> 0``), returns
        ``diameter / 2``. Otherwise estimates ``drill / 2 + default_restring_mm``.
        """
        if self.diameter > 0.0:
            return 0.5 * self.diameter
        return 0.5 * self.drill + default_restring_mm

    def explicit_annular_ring_mm(self) -> Optional[float]:
        """Return the annular ring width in mm if ``diameter`` is explicit.

        Returns ``None`` when ``diameter == 0`` (EAGLE auto-diameter mode).
        """
        if self.diameter <= 0.0:
            return None
        return 0.5 * (self.diameter - self.drill)


@dataclass(frozen=True)
class Pin:
    """A schematic symbol electrical pin (``<pin>``) in mm."""

    name: str
    x: float
    y: float
    visible: str = "both"
    length: str = "middle"
    direction: str = "io"
    function: str = "none"
    swaplevel: int = 0
    rot: str = "R0"

    def is_on_grid(self, grid_mm: float = INCH_GRID_MM, tol_mm: float = 0.01) -> bool:
        """Return True if ``(x, y)`` lies on multiples of ``grid_mm`` within ``tol_mm``."""
        if grid_mm <= 0.0:
            return True
        rx = abs(self.x - round(self.x / grid_mm) * grid_mm)
        ry = abs(self.y - round(self.y / grid_mm) * grid_mm)
        return rx <= tol_mm and ry <= tol_mm


@dataclass
class Package:
    """A PCB footprint / land pattern (``<package>``)."""

    name: str
    description: str = ""
    wires: list[Wire] = field(default_factory=list)
    circles: list[Circle] = field(default_factory=list)
    rectangles: list[Rectangle] = field(default_factory=list)
    polygons: list[Polygon] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    holes: list[Hole] = field(default_factory=list)
    smds: list[Smd] = field(default_factory=list)
    pads: list[Pad] = field(default_factory=list)

    def pad_names(self) -> set[str]:
        """Return the set of all copper pad and SMD names in this package."""
        return {s.name for s in self.smds} | {p.name for p in self.pads}

    def has_layer_geometry(self, layer: int) -> bool:
        """Return True if any non-text geometric primitive exists on ``layer``."""
        return (
            any(w.layer == layer for w in self.wires)
            or any(c.layer == layer for c in self.circles)
            or any(r.layer == layer for r in self.rectangles)
            or any(p.layer == layer for p in self.polygons)
        )


@dataclass
class Symbol:
    """A schematic symbol (``<symbol>``)."""

    name: str
    description: str = ""
    wires: list[Wire] = field(default_factory=list)
    circles: list[Circle] = field(default_factory=list)
    rectangles: list[Rectangle] = field(default_factory=list)
    polygons: list[Polygon] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    pins: list[Pin] = field(default_factory=list)

    def pin_names(self) -> set[str]:
        """Return the set of all pin names declared on this symbol."""
        return {p.name for p in self.pins}


@dataclass(frozen=True)
class Gate:
    """A symbol gate instance inside a deviceset (``<gate>``)."""

    name: str
    symbol: str
    x: float = 0.0
    y: float = 0.0
    addlevel: str = "next"
    swaplevel: int = 0


@dataclass(frozen=True)
class Connect:
    """A pin-to-pad electrical mapping inside a device variant (``<connect>``)."""

    gate: str
    pin: str
    pad: str
    route: str = "all"


@dataclass(frozen=True)
class Attribute:
    """A BOM or metadata attribute (``<attribute>``) inside a technology."""

    name: str
    value: str = ""
    constant: bool = False


@dataclass
class Technology:
    """A part technology variant (``<technology>``) holding BOM attributes."""

    name: str = ""
    attributes: dict[str, Attribute] = field(default_factory=dict)


@dataclass
class Device:
    """A package variant inside a deviceset (``<device>``)."""

    name: str = ""
    package: Optional[str] = None
    connects: list[Connect] = field(default_factory=list)
    technologies: dict[str, Technology] = field(default_factory=dict)


@dataclass
class Deviceset:
    """A logical part binding symbol gate(s) to package variant(s) (``<deviceset>``)."""

    name: str
    prefix: str = ""
    uservalue: bool = False
    description: str = ""
    gates: list[Gate] = field(default_factory=list)
    devices: list[Device] = field(default_factory=list)


@dataclass
class Library:
    """An EAGLE v6.6.0 library (standalone ``.lbr`` or embedded in ``.sch``/``.brd``)."""

    name: str
    description: str = ""
    packages: dict[str, Package] = field(default_factory=dict)
    symbols: dict[str, Symbol] = field(default_factory=dict)
    devicesets: dict[str, Deviceset] = field(default_factory=dict)


SourceKind = Literal["lbr", "sch", "brd"]


@dataclass
class EagleDocument:
    """Top-level parsed EAGLE v6.6.0 XML document containing one or more libraries."""

    version: str
    source_path: Path
    source_kind: SourceKind
    layers: dict[int, LayerDef] = field(default_factory=dict)
    libraries: dict[str, Library] = field(default_factory=dict)
