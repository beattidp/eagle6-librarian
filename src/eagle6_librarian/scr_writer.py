"""CadSoft EAGLE v6.6.0 Library Editor script (``.scr``) emitter.

All modifications or additions to existing ``.lbr`` files are emitted as
human-reviewable EAGLE ``.scr`` scripts so the designer can inspect them and
run ``SCRIPT '<path>';`` inside the EAGLE Library Editor with full Undo support.

Every command emitted here conforms to CadSoft EAGLE v6.6.0 script syntax.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from eagle6_librarian.models import (
    Circle,
    Deviceset,
    Hole,
    Library,
    Package,
    Pad,
    Pin,
    Polygon,
    Rectangle,
    Smd,
    Symbol,
    Text,
    Wire,
)

# Protected design extensions that write_script() must never overwrite.
_PROTECTED_EXTENSIONS: frozenset[str] = frozenset({".lbr", ".sch", ".brd", ".dru"})

# EAGLE v6.6.0 PIN keyword mappings.
_PIN_DIR_MAP: dict[str, str] = {
    "nc": "NC",
    "in": "In",
    "out": "Out",
    "io": "I/O",
    "oc": "OC",
    "pwr": "Pwr",
    "pas": "Pas",
    "hiz": "Hiz",
    "sup": "Sup",
}
_PIN_LEN_MAP: dict[str, str] = {
    "point": "Point",
    "short": "Short",
    "middle": "Middle",
    "long": "Long",
}
_PIN_FUNC_MAP: dict[str, str] = {
    "none": "None",
    "dot": "Dot",
    "clk": "Clk",
    "dotclk": "DotClk",
}
_PIN_VIS_MAP: dict[str, str] = {
    "off": "Off",
    "pad": "Pad",
    "pin": "Pin",
    "both": "Both",
}
_PAD_SHAPE_MAP: dict[str, str] = {
    "square": "Square",
    "round": "Round",
    "octagon": "Octagon",
    "long": "Long",
    "offset": "Offset",
}
_ADDLEVEL_MAP: dict[str, str] = {
    "must": "Must",
    "can": "Can",
    "next": "Next",
    "request": "Request",
    "always": "Always",
}


def _fmt(val: float) -> str:
    """Format a millimetre coordinate cleanly without trailing zeros or ``-0``."""
    rounded = round(val, 4)
    if rounded == 0.0:
        return "0"
    text = f"{rounded:.4f}".rstrip("0").rstrip(".")
    return text if text != "-0" else "0"


def _quote(text: str) -> str:
    """Wrap a string in EAGLE single quotes, escaping embedded single quotes."""
    escaped = text.replace("'", "''")
    return f"'{escaped}'"


class EagleScriptBuilder:
    """Incremental builder for CadSoft EAGLE v6.6.0 Library Editor ``.scr`` files."""

    def __init__(self, header_comment: Optional[str] = None) -> None:
        self._lines: list[str] = []
        self._current_layer: Optional[int] = None
        if header_comment:
            for line in header_comment.splitlines():
                self._lines.append(f"# {line}")
        self._lines.append("GRID MM;")
        self._lines.append("SET WIRE_BEND 2;")

    def comment(self, text: str) -> "EagleScriptBuilder":
        """Append a ``#`` comment line."""
        self._lines.append(f"# {text}")
        return self

    def blank(self) -> "EagleScriptBuilder":
        """Append an empty separator line for readability."""
        self._lines.append("")
        return self

    def raw(self, command: str) -> "EagleScriptBuilder":
        """Append a raw EAGLE command line."""
        self._lines.append(command)
        return self

    def layer(self, layer_num: int) -> "EagleScriptBuilder":
        """Switch active drawing layer if it differs from the current layer."""
        if self._current_layer != layer_num:
            self._lines.append(f"LAYER {layer_num};")
            self._current_layer = layer_num
        return self

    def edit_package(self, name: str) -> "EagleScriptBuilder":
        """Open or create a package in the EAGLE Library Editor."""
        self._current_layer = None
        self._lines.append(f"EDIT {_quote(f'{name}.pac')};")
        return self

    def edit_symbol(self, name: str) -> "EagleScriptBuilder":
        """Open or create a symbol in the EAGLE Library Editor."""
        self._current_layer = None
        self._lines.append(f"EDIT {_quote(f'{name}.sym')};")
        return self

    def edit_deviceset(self, name: str) -> "EagleScriptBuilder":
        """Open or create a deviceset in the EAGLE Library Editor."""
        self._current_layer = None
        self._lines.append(f"EDIT {_quote(f'{name}.dev')};")
        return self

    def description(self, text: str) -> "EagleScriptBuilder":
        """Set the description of the currently open package/symbol/deviceset."""
        if text.strip():
            sanitized = text.replace("\n", " ").strip()
            self._lines.append(f"DESCRIPTION {_quote(sanitized)};")
        return self

    def wire(self, wire: Wire) -> "EagleScriptBuilder":
        """Emit a ``WIRE`` command (straight or curved arc)."""
        self.layer(wire.layer)
        p1 = f"({_fmt(wire.x1)} {_fmt(wire.y1)})"
        p2 = f"({_fmt(wire.x2)} {_fmt(wire.y2)})"
        if abs(wire.curve) > 1e-6:
            sign = "+" if wire.curve > 0 else ""
            self._lines.append(
                f"WIRE {_fmt(wire.width)} {p1} {sign}{_fmt(wire.curve)} {p2};"
            )
        else:
            self._lines.append(f"WIRE {_fmt(wire.width)} {p1} {p2};")
        return self

    def circle(self, circle: Circle) -> "EagleScriptBuilder":
        """Emit a ``CIRCLE`` command."""
        self.layer(circle.layer)
        center = f"({_fmt(circle.x)} {_fmt(circle.y)})"
        edge = f"({_fmt(circle.x + circle.radius)} {_fmt(circle.y)})"
        self._lines.append(f"CIRCLE {_fmt(circle.width)} {center} {edge};")
        return self

    def rectangle(self, rect: Rectangle) -> "EagleScriptBuilder":
        """Emit a ``RECT`` command."""
        self.layer(rect.layer)
        p1 = f"({_fmt(rect.x1)} {_fmt(rect.y1)})"
        p2 = f"({_fmt(rect.x2)} {_fmt(rect.y2)})"
        self._lines.append(f"RECT {rect.rot} {p1} {p2};")
        return self

    def polygon(self, poly: Polygon) -> "EagleScriptBuilder":
        """Emit a closed ``POLYGON`` command."""
        if not poly.vertices:
            return self
        self.layer(poly.layer)
        pts = [f"({_fmt(v.x)} {_fmt(v.y)})" for v in poly.vertices]
        if len(poly.vertices) >= 2 and (
            poly.vertices[0].x != poly.vertices[-1].x
            or poly.vertices[0].y != poly.vertices[-1].y
        ):
            pts.append(pts[0])
        self._lines.append(f"POLYGON {_fmt(poly.width)} {' '.join(pts)};")
        return self

    def hole(self, hole: Hole) -> "EagleScriptBuilder":
        """Emit a non-plated ``HOLE`` command."""
        self._lines.append(f"HOLE {_fmt(hole.drill)} ({_fmt(hole.x)} {_fmt(hole.y)});")
        return self

    def smd(self, smd: Smd) -> "EagleScriptBuilder":
        """Emit an ``SMD`` pad command."""
        self.layer(smd.layer)
        flags: list[str] = []
        if not smd.stop:
            flags.append("NOSTOP")
        if not smd.thermals:
            flags.append("NOTHERMALS")
        if not smd.cream:
            flags.append("NOCREAM")
        flag_str = (" " + " ".join(flags)) if flags else ""
        self._lines.append(
            f"SMD {_fmt(smd.dx)} {_fmt(smd.dy)} -{smd.roundness} {smd.rot}"
            f"{flag_str} {_quote(smd.name)} ({_fmt(smd.x)} {_fmt(smd.y)});"
        )
        return self

    def pad(self, pad: Pad) -> "EagleScriptBuilder":
        """Emit a through-hole ``PAD`` command with explicit drill setting."""
        self._lines.append(f"CHANGE DRILL {_fmt(pad.drill)};")
        diam = _fmt(pad.diameter) if pad.diameter > 0.0 else "AUTO"
        shape = _PAD_SHAPE_MAP.get(pad.shape.lower(), "Round")
        flags: list[str] = []
        if not pad.stop:
            flags.append("NOSTOP")
        if not pad.thermals:
            flags.append("NOTHERMALS")
        flag_str = (" " + " ".join(flags)) if flags else ""
        self._lines.append(
            f"PAD {diam} {shape} {pad.rot}{flag_str} "
            f"{_quote(pad.name)} ({_fmt(pad.x)} {_fmt(pad.y)});"
        )
        return self

    def pin(self, pin: Pin) -> "EagleScriptBuilder":
        """Emit a schematic ``PIN`` command."""
        direction = _PIN_DIR_MAP.get(pin.direction.lower(), "I/O")
        func = _PIN_FUNC_MAP.get(pin.function.lower(), "None")
        length = _PIN_LEN_MAP.get(pin.length.lower(), "Middle")
        vis = _PIN_VIS_MAP.get(pin.visible.lower(), "Both")
        self._lines.append(
            f"PIN {_quote(pin.name)} {direction} {func} {length} {pin.rot} "
            f"{vis} {pin.swaplevel} ({_fmt(pin.x)} {_fmt(pin.y)});"
        )
        return self

    def text(self, text: Text) -> "EagleScriptBuilder":
        """Emit a ``TEXT`` command with size, ratio, font, and alignment."""
        self.layer(text.layer)
        self._lines.append(f"CHANGE SIZE {_fmt(text.size)};")
        self._lines.append(f"CHANGE RATIO {text.ratio};")
        self._lines.append(f"CHANGE FONT {text.font};")
        self._lines.append(f"CHANGE ALIGN {text.align};")
        self._lines.append(
            f"TEXT {_quote(text.value)} {text.rot} ({_fmt(text.x)} {_fmt(text.y)});"
        )
        return self

    def build(self) -> str:
        """Finalize the script with ``GRID LAST;`` and return the complete text."""
        lines = list(self._lines)
        lines.append("GRID LAST;")
        return "\n".join(lines) + "\n"


def _append_package(builder: EagleScriptBuilder, package: Package) -> None:
    builder.blank()
    builder.comment(f"Package: {package.name}")
    builder.edit_package(package.name)
    builder.description(package.description)
    for smd in package.smds:
        builder.smd(smd)
    for pad in package.pads:
        builder.pad(pad)
    for hole in package.holes:
        builder.hole(hole)
    for wire in package.wires:
        builder.wire(wire)
    for circle in package.circles:
        builder.circle(circle)
    for rect in package.rectangles:
        builder.rectangle(rect)
    for poly in package.polygons:
        builder.polygon(poly)
    for txt in package.texts:
        builder.text(txt)


def _append_symbol(builder: EagleScriptBuilder, symbol: Symbol) -> None:
    builder.blank()
    builder.comment(f"Symbol: {symbol.name}")
    builder.edit_symbol(symbol.name)
    builder.description(symbol.description)
    for wire in symbol.wires:
        builder.wire(wire)
    for circle in symbol.circles:
        builder.circle(circle)
    for rect in symbol.rectangles:
        builder.rectangle(rect)
    for poly in symbol.polygons:
        builder.polygon(poly)
    for pin in symbol.pins:
        builder.pin(pin)
    for txt in symbol.texts:
        builder.text(txt)


def _append_deviceset(builder: EagleScriptBuilder, deviceset: Deviceset) -> None:
    builder.blank()
    builder.comment(f"Deviceset: {deviceset.name}")
    builder.edit_deviceset(deviceset.name)
    builder.description(deviceset.description)
    if deviceset.prefix:
        builder.raw(f"PREFIX {_quote(deviceset.prefix)};")
    builder.raw(f"VALUE {'On' if deviceset.uservalue else 'Off'};")
    for gate in deviceset.gates:
        addlevel = _ADDLEVEL_MAP.get(gate.addlevel.lower(), "Next")
        builder.raw(
            f"ADD {_quote(gate.symbol)} {_quote(gate.name)} {addlevel} "
            f"{gate.swaplevel} ({_fmt(gate.x)} {_fmt(gate.y)});"
        )
    for dev in deviceset.devices:
        if dev.package:
            builder.raw(f"PACKAGE {_quote(dev.package)} {_quote(dev.name)};")
        for conn in dev.connects:
            route_kw = ""
            if " " in conn.pad.strip():
                route_kw = f" {conn.route.upper()}"
            builder.raw(
                f"CONNECT{route_kw} {_quote(f'{conn.gate}.{conn.pin}')} "
                f"{_quote(conn.pad)};"
            )
        for tech_name in sorted(dev.technologies.keys()):
            tech = dev.technologies[tech_name]
            builder.raw(f"TECHNOLOGY {_quote(tech.name)};")
            for attr_name in sorted(tech.attributes.keys()):
                attr = tech.attributes[attr_name]
                mode = "CONSTANT" if attr.constant else "VARIABLE"
                builder.raw(
                    f"ATTRIBUTE {_quote(attr.name)} {_quote(attr.value)} {mode};"
                )


def emit_package_script(package: Package) -> str:
    """Emit a standalone EAGLE v6.6.0 ``.scr`` script defining ``package``."""
    builder = EagleScriptBuilder(
        header_comment=f"Generated by eagle6-librarian — Package '{package.name}'"
    )
    _append_package(builder, package)
    return builder.build()


def emit_symbol_script(symbol: Symbol) -> str:
    """Emit a standalone EAGLE v6.6.0 ``.scr`` script defining ``symbol``."""
    builder = EagleScriptBuilder(
        header_comment=f"Generated by eagle6-librarian — Symbol '{symbol.name}'"
    )
    _append_symbol(builder, symbol)
    return builder.build()


def emit_deviceset_script(deviceset: Deviceset) -> str:
    """Emit a standalone EAGLE v6.6.0 ``.scr`` script defining ``deviceset``."""
    builder = EagleScriptBuilder(
        header_comment=f"Generated by eagle6-librarian — Deviceset '{deviceset.name}'"
    )
    _append_deviceset(builder, deviceset)
    return builder.build()


def emit_library_script(
    library: Library,
    *,
    packages: Optional[Iterable[str]] = None,
    symbols: Optional[Iterable[str]] = None,
    devicesets: Optional[Iterable[str]] = None,
) -> str:
    """Emit an EAGLE v6.6.0 ``.scr`` script for all or selected items in ``library``.

    Items are emitted in dependency order: packages, then symbols, then devicesets.
    """
    builder = EagleScriptBuilder(
        header_comment=f"Generated by eagle6-librarian — Library '{library.name}'"
    )

    pkg_names = sorted(library.packages.keys()) if packages is None else list(packages)
    sym_names = sorted(library.symbols.keys()) if symbols is None else list(symbols)
    ds_names = (
        sorted(library.devicesets.keys()) if devicesets is None else list(devicesets)
    )

    for name in pkg_names:
        _append_package(builder, library.packages[name])
    for name in sym_names:
        _append_symbol(builder, library.symbols[name])
    for name in ds_names:
        _append_deviceset(builder, library.devicesets[name])

    return builder.build()


def write_script(content: str, output_path: str | Path, *, overwrite: bool = False) -> Path:
    """Safely write an EAGLE ``.scr`` script to disk.

    Refuses to write to protected EAGLE design file extensions (``.lbr``,
    ``.sch``, ``.brd``, ``.dru``) and refuses to overwrite an existing file
    unless ``overwrite=True``.
    """
    dest = Path(output_path).expanduser().resolve()
    if dest.suffix.lower() in _PROTECTED_EXTENSIONS:
        raise ValueError(
            f"Refusing to write script to protected EAGLE file '{dest}'. "
            "Use a '.scr' output path instead."
        )
    if dest.exists() and not overwrite:
        raise FileExistsError(
            f"Output script already exists: {dest}. Pass overwrite=True to replace it."
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    return dest
