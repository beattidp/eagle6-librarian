"""Isolated CadSoft EAGLE v6.6.0 ``.lbr`` XML serializer and staged writer.

Produces strictly compliant EAGLE v6.6.0 XML (``<eagle version="6.6.0">``) for
brand-new or staged libraries.  Enforces the core safety invariant: never
silently overwrite an existing ``.lbr`` file without explicit opt-in, and
never write to ``.sch``, ``.brd``, or ``.dru`` files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional
import xml.etree.ElementTree as ET

from eagle6_librarian.models import (
    Circle,
    Deviceset,
    Hole,
    LayerDef,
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

_FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset({".sch", ".brd", ".dru"})

# Canonical CadSoft EAGLE v6.6.0 layer table for standalone .lbr files.
DEFAULT_EAGLE6_LAYERS: tuple[LayerDef, ...] = (
    LayerDef(1, "Top", 4, 1, True, True),
    LayerDef(16, "Bottom", 1, 1, True, True),
    LayerDef(17, "Pads", 2, 1, True, True),
    LayerDef(18, "Vias", 2, 1, True, True),
    LayerDef(19, "Unrouted", 6, 1, True, True),
    LayerDef(20, "Dimension", 15, 1, True, True),
    LayerDef(21, "tPlace", 7, 1, True, True),
    LayerDef(22, "bPlace", 7, 1, True, True),
    LayerDef(23, "tOrigins", 15, 1, True, True),
    LayerDef(24, "bOrigins", 15, 1, True, True),
    LayerDef(25, "tNames", 7, 1, True, True),
    LayerDef(26, "bNames", 7, 1, True, True),
    LayerDef(27, "tValues", 7, 1, True, True),
    LayerDef(28, "bValues", 7, 1, True, True),
    LayerDef(29, "tStop", 7, 3, False, True),
    LayerDef(30, "bStop", 7, 6, False, True),
    LayerDef(31, "tCream", 7, 4, False, True),
    LayerDef(32, "bCream", 7, 5, False, True),
    LayerDef(39, "tKeepout", 4, 11, True, True),
    LayerDef(40, "bKeepout", 1, 11, True, True),
    LayerDef(41, "tRestrict", 4, 10, True, True),
    LayerDef(42, "bRestrict", 1, 10, True, True),
    LayerDef(43, "vRestrict", 2, 10, True, True),
    LayerDef(44, "Drills", 7, 1, False, True),
    LayerDef(45, "Holes", 7, 1, False, True),
    LayerDef(46, "Milling", 3, 1, False, True),
    LayerDef(51, "tDocu", 7, 1, True, True),
    LayerDef(52, "bDocu", 7, 1, True, True),
    LayerDef(91, "Nets", 2, 1, True, True),
    LayerDef(92, "Busses", 1, 1, True, True),
    LayerDef(93, "Pins", 2, 1, True, True),
    LayerDef(94, "Symbols", 4, 1, True, True),
    LayerDef(95, "Names", 7, 1, True, True),
    LayerDef(96, "Values", 7, 1, True, True),
    LayerDef(97, "Info", 7, 1, True, True),
    LayerDef(98, "Guide", 6, 1, True, True),
)


def _fmt(val: float) -> str:
    rounded = round(val, 4)
    if rounded == 0.0:
        return "0"
    text = f"{rounded:.4f}".rstrip("0").rstrip(".")
    return text if text != "-0" else "0"


def _yes_no(val: bool) -> str:
    return "yes" if val else "no"


def _emit_wire(parent: ET.Element, w: Wire) -> None:
    attrs = {
        "x1": _fmt(w.x1),
        "y1": _fmt(w.y1),
        "x2": _fmt(w.x2),
        "y2": _fmt(w.y2),
        "width": _fmt(w.width),
        "layer": str(w.layer),
    }
    if abs(w.curve) > 1e-6:
        attrs["curve"] = _fmt(w.curve)
    if w.style != "continuous":
        attrs["style"] = w.style
    if w.cap != "round":
        attrs["cap"] = w.cap
    ET.SubElement(parent, "wire", attrs)


def _emit_circle(parent: ET.Element, c: Circle) -> None:
    ET.SubElement(
        parent,
        "circle",
        {
            "x": _fmt(c.x),
            "y": _fmt(c.y),
            "radius": _fmt(c.radius),
            "width": _fmt(c.width),
            "layer": str(c.layer),
        },
    )


def _emit_rectangle(parent: ET.Element, r: Rectangle) -> None:
    attrs = {
        "x1": _fmt(r.x1),
        "y1": _fmt(r.y1),
        "x2": _fmt(r.x2),
        "y2": _fmt(r.y2),
        "layer": str(r.layer),
    }
    if r.rot != "R0":
        attrs["rot"] = r.rot
    ET.SubElement(parent, "rectangle", attrs)


def _emit_polygon(parent: ET.Element, p: Polygon) -> None:
    attrs = {"width": _fmt(p.width), "layer": str(p.layer)}
    if p.pour != "solid":
        attrs["pour"] = p.pour
    if p.isolate > 0.0:
        attrs["isolate"] = _fmt(p.isolate)
    poly_el = ET.SubElement(parent, "polygon", attrs)
    for v in p.vertices:
        v_attrs = {"x": _fmt(v.x), "y": _fmt(v.y)}
        if abs(v.curve) > 1e-6:
            v_attrs["curve"] = _fmt(v.curve)
        ET.SubElement(poly_el, "vertex", v_attrs)


def _emit_text(parent: ET.Element, t: Text) -> None:
    attrs = {
        "x": _fmt(t.x),
        "y": _fmt(t.y),
        "size": _fmt(t.size),
        "layer": str(t.layer),
    }
    if t.font != "proportional":
        attrs["font"] = t.font
    if t.ratio != 8:
        attrs["ratio"] = str(t.ratio)
    if t.rot != "R0":
        attrs["rot"] = t.rot
    if t.align != "bottom-left":
        attrs["align"] = t.align
    el = ET.SubElement(parent, "text", attrs)
    el.text = t.value


def _emit_hole(parent: ET.Element, h: Hole) -> None:
    ET.SubElement(parent, "hole", {"x": _fmt(h.x), "y": _fmt(h.y), "drill": _fmt(h.drill)})


def _emit_smd(parent: ET.Element, s: Smd) -> None:
    attrs = {
        "name": s.name,
        "x": _fmt(s.x),
        "y": _fmt(s.y),
        "dx": _fmt(s.dx),
        "dy": _fmt(s.dy),
        "layer": str(s.layer),
    }
    if s.roundness:
        attrs["roundness"] = str(s.roundness)
    if s.rot != "R0":
        attrs["rot"] = s.rot
    if not s.stop:
        attrs["stop"] = "no"
    if not s.thermals:
        attrs["thermals"] = "no"
    if not s.cream:
        attrs["cream"] = "no"
    ET.SubElement(parent, "smd", attrs)


def _emit_pad(parent: ET.Element, p: Pad) -> None:
    attrs = {
        "name": p.name,
        "x": _fmt(p.x),
        "y": _fmt(p.y),
        "drill": _fmt(p.drill),
    }
    if p.diameter > 0.0:
        attrs["diameter"] = _fmt(p.diameter)
    if p.shape != "round":
        attrs["shape"] = p.shape
    if p.rot != "R0":
        attrs["rot"] = p.rot
    if not p.stop:
        attrs["stop"] = "no"
    if not p.thermals:
        attrs["thermals"] = "no"
    if p.first:
        attrs["first"] = "yes"
    ET.SubElement(parent, "pad", attrs)


def _emit_pin(parent: ET.Element, pin: Pin) -> None:
    attrs = {
        "name": pin.name,
        "x": _fmt(pin.x),
        "y": _fmt(pin.y),
        "length": pin.length,
        "direction": pin.direction,
    }
    if pin.visible != "both":
        attrs["visible"] = pin.visible
    if pin.function != "none":
        attrs["function"] = pin.function
    if pin.swaplevel != 0:
        attrs["swaplevel"] = str(pin.swaplevel)
    if pin.rot != "R0":
        attrs["rot"] = pin.rot
    ET.SubElement(parent, "pin", attrs)


def _emit_package(parent: ET.Element, pkg: Package) -> None:
    pkg_el = ET.SubElement(parent, "package", {"name": pkg.name})
    if pkg.description.strip():
        d_el = ET.SubElement(pkg_el, "description")
        d_el.text = pkg.description.strip()
    for w in pkg.wires:
        _emit_wire(pkg_el, w)
    for c in pkg.circles:
        _emit_circle(pkg_el, c)
    for r in pkg.rectangles:
        _emit_rectangle(pkg_el, r)
    for poly in pkg.polygons:
        _emit_polygon(pkg_el, poly)
    for smd in pkg.smds:
        _emit_smd(pkg_el, smd)
    for pad in pkg.pads:
        _emit_pad(pkg_el, pad)
    for hole in pkg.holes:
        _emit_hole(pkg_el, hole)
    for t in pkg.texts:
        _emit_text(pkg_el, t)


def _emit_symbol(parent: ET.Element, sym: Symbol) -> None:
    sym_el = ET.SubElement(parent, "symbol", {"name": sym.name})
    if sym.description.strip():
        d_el = ET.SubElement(sym_el, "description")
        d_el.text = sym.description.strip()
    for w in sym.wires:
        _emit_wire(sym_el, w)
    for c in sym.circles:
        _emit_circle(sym_el, c)
    for r in sym.rectangles:
        _emit_rectangle(sym_el, r)
    for poly in sym.polygons:
        _emit_polygon(sym_el, poly)
    for pin in sym.pins:
        _emit_pin(sym_el, pin)
    for t in sym.texts:
        _emit_text(sym_el, t)


def _emit_deviceset(parent: ET.Element, ds: Deviceset) -> None:
    attrs = {"name": ds.name, "prefix": ds.prefix}
    if ds.uservalue:
        attrs["uservalue"] = "yes"
    ds_el = ET.SubElement(parent, "deviceset", attrs)
    if ds.description.strip():
        d_el = ET.SubElement(ds_el, "description")
        d_el.text = ds.description.strip()

    gates_el = ET.SubElement(ds_el, "gates")
    for g in ds.gates:
        g_attrs = {
            "name": g.name,
            "symbol": g.symbol,
            "x": _fmt(g.x),
            "y": _fmt(g.y),
        }
        if g.addlevel != "next":
            g_attrs["addlevel"] = g.addlevel
        if g.swaplevel != 0:
            g_attrs["swaplevel"] = str(g.swaplevel)
        ET.SubElement(gates_el, "gate", g_attrs)

    devices_el = ET.SubElement(ds_el, "devices")
    for dev in ds.devices:
        dev_attrs = {"name": dev.name}
        if dev.package:
            dev_attrs["package"] = dev.package
        dev_el = ET.SubElement(devices_el, "device", dev_attrs)

        if dev.connects:
            conns_el = ET.SubElement(dev_el, "connects")
            for c in dev.connects:
                c_attrs = {"gate": c.gate, "pin": c.pin, "pad": c.pad}
                if c.route != "all":
                    c_attrs["route"] = c.route
                ET.SubElement(conns_el, "connect", c_attrs)

        techs_el = ET.SubElement(dev_el, "technologies")
        if not dev.technologies:
            ET.SubElement(techs_el, "technology", {"name": ""})
        else:
            for t_name in sorted(dev.technologies.keys()):
                tech = dev.technologies[t_name]
                t_el = ET.SubElement(techs_el, "technology", {"name": tech.name})
                for a_name in sorted(tech.attributes.keys()):
                    attr = tech.attributes[a_name]
                    ET.SubElement(
                        t_el,
                        "attribute",
                        {
                            "name": attr.name,
                            "value": attr.value,
                            "constant": _yes_no(attr.constant),
                        },
                    )


def serialize_library_xml(
    library: Library,
    *,
    layers: Optional[Mapping[int, LayerDef]] = None,
) -> str:
    """Serialize a :class:`Library` into strictly valid EAGLE v6.6.0 ``.lbr`` XML."""
    root = ET.Element("eagle", {"version": "6.6.0"})
    drawing = ET.SubElement(root, "drawing")

    settings = ET.SubElement(drawing, "settings")
    ET.SubElement(settings, "setting", {"alwaysvectorfont": "no"})
    ET.SubElement(settings, "setting", {"verticaltext": "up"})

    ET.SubElement(
        drawing,
        "grid",
        {
            "distance": "0.1",
            "unitdist": "inch",
            "unit": "inch",
            "style": "lines",
            "multiple": "1",
            "display": "yes",
            "altdistance": "0.01",
            "altunitdist": "inch",
            "altunit": "inch",
        },
    )

    layers_el = ET.SubElement(drawing, "layers")
    layer_list = (
        [layers[k] for k in sorted(layers.keys())]
        if layers
        else list(DEFAULT_EAGLE6_LAYERS)
    )
    for ldef in layer_list:
        ET.SubElement(
            layers_el,
            "layer",
            {
                "number": str(ldef.number),
                "name": ldef.name,
                "color": str(ldef.color),
                "fill": str(ldef.fill),
                "visible": _yes_no(ldef.visible),
                "active": _yes_no(ldef.active),
            },
        )

    lib_el = ET.SubElement(drawing, "library")
    if library.description.strip():
        d_el = ET.SubElement(lib_el, "description")
        d_el.text = library.description.strip()

    packages_el = ET.SubElement(lib_el, "packages")
    for pkg_name in sorted(library.packages.keys()):
        _emit_package(packages_el, library.packages[pkg_name])

    symbols_el = ET.SubElement(lib_el, "symbols")
    for sym_name in sorted(library.symbols.keys()):
        _emit_symbol(symbols_el, library.symbols[sym_name])

    devicesets_el = ET.SubElement(lib_el, "devicesets")
    for ds_name in sorted(library.devicesets.keys()):
        _emit_deviceset(devicesets_el, library.devicesets[ds_name])

    ET.indent(root, space="")
    xml_body = ET.tostring(root, encoding="unicode")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE eagle SYSTEM "eagle.dtd">\n'
        f"{xml_body}\n"
    )


def write_staged_lbr(
    library: Library,
    output_path: str | Path,
    *,
    overwrite: bool = False,
    layers: Optional[Mapping[int, LayerDef]] = None,
) -> Path:
    """Write ``library`` to an isolated staged ``.lbr`` file.

    Refuses ``.sch``/``.brd``/``.dru`` targets and refuses to overwrite an
    existing ``.lbr`` file unless ``overwrite=True``.
    """
    dest = Path(output_path).expanduser().resolve()
    if dest.suffix.lower() in _FORBIDDEN_EXTENSIONS:
        raise ValueError(
            f"Refusing to write library XML to protected project file '{dest}'."
        )
    if dest.exists() and not overwrite:
        raise FileExistsError(
            f"Staged .lbr file already exists: {dest}. Pass overwrite=True to replace it."
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(serialize_library_xml(library, layers=layers), encoding="utf-8")
    return dest
