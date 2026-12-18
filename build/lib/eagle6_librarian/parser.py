"""Read-only XML parser for CadSoft EAGLE v6.6.0 ``.lbr``, ``.sch``, and ``.brd`` files.

This module parses standalone EAGLE v6.6.0 XML libraries as well as embedded
``<libraries>`` sections inside schematic (``.sch``) and board (``.brd``)
documents without ever modifying files on disk.

Legacy pre-v6 binary EAGLE files are detected cleanly and rejected with
:class:`LegacyBinaryEagleError` so callers can direct the user to convert them
into an isolated v6 XML copy first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional
import xml.etree.ElementTree as ET

from eagle6_librarian.models import (
    Attribute,
    Circle,
    Connect,
    Device,
    Deviceset,
    EagleDocument,
    Gate,
    Hole,
    LayerDef,
    Library,
    Package,
    Pad,
    Pin,
    Polygon,
    PolygonVertex,
    Rectangle,
    Smd,
    SourceKind,
    Symbol,
    Technology,
    Text,
    Wire,
)


class EagleParseError(ValueError):
    """Raised when an EAGLE file cannot be parsed as a valid v6 XML document."""


class LegacyBinaryEagleError(EagleParseError):
    """Raised when a pre-v6 binary EAGLE file is encountered."""


def _parse_bool(raw: Optional[str], default: bool) -> bool:
    """Parse an EAGLE XML ``yes``/``no`` boolean attribute."""
    if raw is None:
        return default
    return raw.strip().lower() == "yes"


def _parse_float(raw: Optional[str], default: float = 0.0) -> float:
    """Parse a floating-point XML attribute with a fallback default."""
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _parse_int(raw: Optional[str], default: int = 0) -> int:
    """Parse an integer XML attribute with a fallback default."""
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _detect_legacy_binary(path: Path) -> bool:
    """Return True if ``path`` starts with pre-v6 EAGLE binary magic or non-XML bytes.

    CadSoft EAGLE v4/v5 binary files begin with ``0x10 0x00`` (or contain NUL
    bytes in the header) rather than UTF-8 XML text starting with ``<``.
    """
    with path.open("rb") as fh:
        head = fh.read(64)
    if not head:
        return False
    # Strip optional UTF-8 BOM and leading ASCII whitespace.
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<"):
        return False
    if head[:2] in (b"\x10\x00", b"\x10\x80") or b"\x00" in head:
        return True
    return False


def _parse_layers(drawing_el: ET.Element) -> dict[int, LayerDef]:
    """Parse ``<drawing><layers>`` into a mapping keyed by layer number."""
    layers: dict[int, LayerDef] = {}
    layers_el = drawing_el.find("layers")
    if layers_el is None:
        return layers
    for el in layers_el.findall("layer"):
        number = _parse_int(el.get("number"))
        layers[number] = LayerDef(
            number=number,
            name=el.get("name", ""),
            color=_parse_int(el.get("color"), 7),
            fill=_parse_int(el.get("fill"), 1),
            visible=_parse_bool(el.get("visible"), True),
            active=_parse_bool(el.get("active"), True),
        )
    return layers


def _parse_wire(el: ET.Element) -> Wire:
    return Wire(
        x1=_parse_float(el.get("x1")),
        y1=_parse_float(el.get("y1")),
        x2=_parse_float(el.get("x2")),
        y2=_parse_float(el.get("y2")),
        width=_parse_float(el.get("width")),
        layer=_parse_int(el.get("layer")),
        curve=_parse_float(el.get("curve"), 0.0),
        style=el.get("style", "continuous"),
        cap=el.get("cap", "round"),
    )


def _parse_circle(el: ET.Element) -> Circle:
    return Circle(
        x=_parse_float(el.get("x")),
        y=_parse_float(el.get("y")),
        radius=_parse_float(el.get("radius")),
        width=_parse_float(el.get("width")),
        layer=_parse_int(el.get("layer")),
    )


def _parse_rectangle(el: ET.Element) -> Rectangle:
    return Rectangle(
        x1=_parse_float(el.get("x1")),
        y1=_parse_float(el.get("y1")),
        x2=_parse_float(el.get("x2")),
        y2=_parse_float(el.get("y2")),
        layer=_parse_int(el.get("layer")),
        rot=el.get("rot", "R0"),
    )


def _parse_polygon(el: ET.Element) -> Polygon:
    vertices = tuple(
        PolygonVertex(
            x=_parse_float(v.get("x")),
            y=_parse_float(v.get("y")),
            curve=_parse_float(v.get("curve"), 0.0),
        )
        for v in el.findall("vertex")
    )
    return Polygon(
        width=_parse_float(el.get("width")),
        layer=_parse_int(el.get("layer")),
        vertices=vertices,
        pour=el.get("pour", "solid"),
        isolate=_parse_float(el.get("isolate"), 0.0),
    )


def _parse_text(el: ET.Element) -> Text:
    return Text(
        value=el.text or "",
        x=_parse_float(el.get("x")),
        y=_parse_float(el.get("y")),
        size=_parse_float(el.get("size")),
        layer=_parse_int(el.get("layer")),
        font=el.get("font", "proportional"),
        ratio=_parse_int(el.get("ratio"), 8),
        rot=el.get("rot", "R0"),
        align=el.get("align", "bottom-left"),
    )


def _parse_hole(el: ET.Element) -> Hole:
    return Hole(
        x=_parse_float(el.get("x")),
        y=_parse_float(el.get("y")),
        drill=_parse_float(el.get("drill")),
    )


def _parse_smd(el: ET.Element) -> Smd:
    return Smd(
        name=el.get("name", ""),
        x=_parse_float(el.get("x")),
        y=_parse_float(el.get("y")),
        dx=_parse_float(el.get("dx")),
        dy=_parse_float(el.get("dy")),
        layer=_parse_int(el.get("layer"), 1),
        roundness=_parse_int(el.get("roundness"), 0),
        rot=el.get("rot", "R0"),
        stop=_parse_bool(el.get("stop"), True),
        thermals=_parse_bool(el.get("thermals"), True),
        cream=_parse_bool(el.get("cream"), True),
    )


def _parse_pad(el: ET.Element) -> Pad:
    return Pad(
        name=el.get("name", ""),
        x=_parse_float(el.get("x")),
        y=_parse_float(el.get("y")),
        drill=_parse_float(el.get("drill")),
        diameter=_parse_float(el.get("diameter"), 0.0),
        shape=el.get("shape", "round"),
        rot=el.get("rot", "R0"),
        stop=_parse_bool(el.get("stop"), True),
        thermals=_parse_bool(el.get("thermals"), True),
        first=_parse_bool(el.get("first"), False),
    )


def _parse_pin(el: ET.Element) -> Pin:
    return Pin(
        name=el.get("name", ""),
        x=_parse_float(el.get("x")),
        y=_parse_float(el.get("y")),
        visible=el.get("visible", "both"),
        length=el.get("length", "middle"),
        direction=el.get("direction", "io"),
        function=el.get("function", "none"),
        swaplevel=_parse_int(el.get("swaplevel"), 0),
        rot=el.get("rot", "R0"),
    )


def _parse_package(el: ET.Element) -> Package:
    desc_el = el.find("description")
    return Package(
        name=el.get("name", ""),
        description=(desc_el.text or "") if desc_el is not None else "",
        wires=[_parse_wire(w) for w in el.findall("wire")],
        circles=[_parse_circle(c) for c in el.findall("circle")],
        rectangles=[_parse_rectangle(r) for r in el.findall("rectangle")],
        polygons=[_parse_polygon(p) for p in el.findall("polygon")],
        texts=[_parse_text(t) for t in el.findall("text")],
        holes=[_parse_hole(h) for h in el.findall("hole")],
        smds=[_parse_smd(s) for s in el.findall("smd")],
        pads=[_parse_pad(p) for p in el.findall("pad")],
    )


def _parse_symbol(el: ET.Element) -> Symbol:
    desc_el = el.find("description")
    return Symbol(
        name=el.get("name", ""),
        description=(desc_el.text or "") if desc_el is not None else "",
        wires=[_parse_wire(w) for w in el.findall("wire")],
        circles=[_parse_circle(c) for c in el.findall("circle")],
        rectangles=[_parse_rectangle(r) for r in el.findall("rectangle")],
        polygons=[_parse_polygon(p) for p in el.findall("polygon")],
        texts=[_parse_text(t) for t in el.findall("text")],
        pins=[_parse_pin(p) for p in el.findall("pin")],
    )


def _parse_deviceset(el: ET.Element) -> Deviceset:
    desc_el = el.find("description")
    gates: list[Gate] = []
    gates_el = el.find("gates")
    if gates_el is not None:
        for g in gates_el.findall("gate"):
            gates.append(
                Gate(
                    name=g.get("name", ""),
                    symbol=g.get("symbol", ""),
                    x=_parse_float(g.get("x"), 0.0),
                    y=_parse_float(g.get("y"), 0.0),
                    addlevel=g.get("addlevel", "next"),
                    swaplevel=_parse_int(g.get("swaplevel"), 0),
                )
            )

    devices: list[Device] = []
    devices_el = el.find("devices")
    if devices_el is not None:
        for d in devices_el.findall("device"):
            connects: list[Connect] = []
            connects_el = d.find("connects")
            if connects_el is not None:
                for c in connects_el.findall("connect"):
                    connects.append(
                        Connect(
                            gate=c.get("gate", ""),
                            pin=c.get("pin", ""),
                            pad=c.get("pad", ""),
                            route=c.get("route", "all"),
                        )
                    )
            technologies: dict[str, Technology] = {}
            techs_el = d.find("technologies")
            if techs_el is not None:
                for t in techs_el.findall("technology"):
                    t_name = t.get("name", "")
                    attrs: dict[str, Attribute] = {}
                    for a in t.findall("attribute"):
                        a_name = a.get("name", "")
                        attrs[a_name] = Attribute(
                            name=a_name,
                            value=a.get("value", ""),
                            constant=_parse_bool(a.get("constant"), False),
                        )
                    technologies[t_name] = Technology(name=t_name, attributes=attrs)
            devices.append(
                Device(
                    name=d.get("name", ""),
                    package=d.get("package"),
                    connects=connects,
                    technologies=technologies,
                )
            )

    return Deviceset(
        name=el.get("name", ""),
        prefix=el.get("prefix", ""),
        uservalue=_parse_bool(el.get("uservalue"), False),
        description=(desc_el.text or "") if desc_el is not None else "",
        gates=gates,
        devices=devices,
    )


def _parse_library_element(el: ET.Element, default_name: str) -> Library:
    """Parse a single ``<library>`` XML element into a :class:`Library`."""
    name = el.get("name") or default_name
    desc_el = el.find("description")
    lib = Library(
        name=name,
        description=(desc_el.text or "") if desc_el is not None else "",
    )

    packages_el = el.find("packages")
    if packages_el is not None:
        for p_el in packages_el.findall("package"):
            pkg = _parse_package(p_el)
            lib.packages[pkg.name] = pkg

    symbols_el = el.find("symbols")
    if symbols_el is not None:
        for s_el in symbols_el.findall("symbol"):
            sym = _parse_symbol(s_el)
            lib.symbols[sym.name] = sym

    devicesets_el = el.find("devicesets")
    if devicesets_el is not None:
        for ds_el in devicesets_el.findall("deviceset"):
            ds = _parse_deviceset(ds_el)
            lib.devicesets[ds.name] = ds

    return lib


def parse_eagle_file(path: str | Path) -> EagleDocument:
    """Parse an EAGLE v6.6.0 ``.lbr``, ``.sch``, or ``.brd`` XML file (read-only).

    Args:
        path: Path to the ``.lbr``, ``.sch``, or ``.brd`` file.

    Returns:
        An :class:`EagleDocument` containing parsed layer definitions and one
        (for ``.lbr``) or more (for ``.sch`` / ``.brd``) :class:`Library` objects.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        LegacyBinaryEagleError: If ``path`` is a pre-v6 binary EAGLE file.
        EagleParseError: If ``path`` is malformed XML or missing required EAGLE
            root elements.
    """
    file_path = Path(path).expanduser().resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"EAGLE file not found: {file_path}")

    if _detect_legacy_binary(file_path):
        raise LegacyBinaryEagleError(
            f"'{file_path.name}' appears to be a legacy pre-v6 binary EAGLE file. "
            "Convert it to an isolated v6 XML copy (e.g. via eagle6-mcp's "
            "convert_legacy_project) before auditing or importing."
        )

    try:
        tree = ET.parse(file_path)
    except ET.ParseError as exc:
        raise EagleParseError(f"Failed to parse XML in '{file_path}': {exc}") from exc

    root = tree.getroot()
    if root.tag != "eagle":
        raise EagleParseError(
            f"Expected root element <eagle> in '{file_path}', found <{root.tag}>."
        )

    version = root.get("version", "")
    drawing_el = root.find("drawing")
    if drawing_el is None:
        raise EagleParseError(f"Missing <drawing> element in '{file_path}'.")

    layers = _parse_layers(drawing_el)
    libraries: dict[str, Library] = {}
    source_kind: SourceKind

    standalone_lib = drawing_el.find("library")
    schematic_el = drawing_el.find("schematic")
    board_el = drawing_el.find("board")

    if standalone_lib is not None:
        source_kind = "lbr"
        lib = _parse_library_element(standalone_lib, default_name=file_path.stem)
        libraries[lib.name] = lib
    elif schematic_el is not None:
        source_kind = "sch"
        libs_el = schematic_el.find("libraries")
        if libs_el is not None:
            for lib_el in libs_el.findall("library"):
                lib = _parse_library_element(lib_el, default_name=file_path.stem)
                libraries[lib.name] = lib
    elif board_el is not None:
        source_kind = "brd"
        libs_el = board_el.find("libraries")
        if libs_el is not None:
            for lib_el in libs_el.findall("library"):
                lib = _parse_library_element(lib_el, default_name=file_path.stem)
                libraries[lib.name] = lib
    else:
        raise EagleParseError(
            f"Unrecognized EAGLE document in '{file_path}': expected <library>, "
            "<schematic>, or <board> under <drawing>."
        )

    return EagleDocument(
        version=version,
        source_path=file_path,
        source_kind=source_kind,
        layers=layers,
        libraries=libraries,
    )
