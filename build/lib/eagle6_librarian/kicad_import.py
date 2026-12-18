"""Pure-Python KiCad S-expression importer (``.kicad_mod`` & ``.kicad_sym``) for EAGLE v6.6.0.

Translates KiCad v5/v6/v7/v8 footprints (``.kicad_mod``) and symbol libraries
(``.kicad_sym``) into native :class:`~eagle6_librarian.models.Package` and
:class:`~eagle6_librarian.models.Symbol` objects with house-style EAGLE v6.6.0
layer mapping, Y-axis coordinate conversion, and automatic courtyard synthesis.

Coordinate System Notes:
- KiCad PCB footprints (``.kicad_mod``) use a **Y-down** coordinate system
  (+Y points downward), whereas CadSoft EAGLE uses **Y-up** (+Y points upward).
  All footprint Y coordinates are therefore negated (``eagle_y = -kicad_y``).
- KiCad schematic symbols (``.kicad_sym``) already use **Y-up** coordinates in
  millimetres, matching EAGLE's internal symbol coordinate system.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Optional

from eagle6_librarian.models import (
    Circle,
    Hole,
    Layer,
    Package,
    Pad,
    Pin,
    Polygon,
    PolygonVertex,
    Smd,
    Symbol,
    Text,
    Wire,
)

# KiCad footprint layer -> EAGLE v6.6.0 layer number
_KICAD_LAYER_MAP: dict[str, int] = {
    "F.Cu": int(Layer.TOP),
    "B.Cu": int(Layer.BOTTOM),
    "F.SilkS": int(Layer.TPLACE),
    "F.Silkscreen": int(Layer.TPLACE),
    "B.SilkS": int(Layer.BPLACE),
    "B.Silkscreen": int(Layer.BPLACE),
    "F.Fab": int(Layer.TDOCU),
    "B.Fab": int(Layer.BDOCU),
    "F.CrtYd": int(Layer.TKEEPOUT),
    "B.CrtYd": int(Layer.BKEEPOUT),
    "F.Paste": int(Layer.TCREAM),
    "B.Paste": int(Layer.BCREAM),
    "F.Mask": int(Layer.TSTOP),
    "B.Mask": int(Layer.BSTOP),
    "Edge.Cuts": int(Layer.DIMENSION),
}

# KiCad symbol pin electrical type -> EAGLE v6.6.0 pin direction
_KICAD_PIN_DIR_MAP: dict[str, str] = {
    "input": "in",
    "output": "out",
    "bidirectional": "io",
    "tri_state": "hiz",
    "passive": "pas",
    "power_in": "pwr",
    "power_out": "pwr",
    "open_collector": "oc",
    "open_emitter": "oc",
    "no_connect": "nc",
    "unspecified": "io",
    "free": "io",
}


# ---------------------------------------------------------------------------
# Pure-Python S-Expression Parser
# ---------------------------------------------------------------------------


def _tokenize_sexpr(text: str) -> list[str]:
    """Tokenize a KiCad S-expression string into parens, quoted strings, and atoms."""
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch in "()":
            tokens.append(ch)
            i += 1
            continue
        if ch == '"':
            buf: list[str] = []
            i += 1
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                elif c == '"':
                    i += 1
                    break
                else:
                    buf.append(c)
                    i += 1
            tokens.append('"' + "".join(buf) + '"')
            continue
        start = i
        while i < n and text[i] not in ' \t\r\n()"':
            i += 1
        tokens.append(text[start:i])
    return tokens


def parse_sexpr(text: str) -> list[Any]:
    """Parse a KiCad S-expression document into nested Python lists of strings."""
    tokens = _tokenize_sexpr(text)
    pos = 0
    total = len(tokens)

    def _read() -> Any:
        nonlocal pos
        if pos >= total:
            raise ValueError("Unexpected EOF while parsing S-expression.")
        tok = tokens[pos]
        if tok == "(":
            pos += 1
            lst: list[Any] = []
            while pos < total and tokens[pos] != ")":
                lst.append(_read())
            if pos >= total:
                raise ValueError("Unclosed '(' in S-expression.")
            pos += 1  # consume ')'
            return lst
        if tok == ")":
            raise ValueError("Unexpected ')' in S-expression.")
        pos += 1
        if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
            return tok[1:-1]
        return tok

    result = _read()
    if not isinstance(result, list):
        raise ValueError("Top-level KiCad S-expression must be a list.")
    return result


def _find_child(node: list[Any], tag: str) -> Optional[list[Any]]:
    for item in node[1:]:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def _find_children(node: list[Any], tag: str) -> list[list[Any]]:
    return [
        item for item in node[1:] if isinstance(item, list) and item and item[0] == tag
    ]


def _parse_xy_rot(at_node: Optional[list[Any]]) -> tuple[float, float, float]:
    if not at_node or len(at_node) < 3:
        return (0.0, 0.0, 0.0)
    x = float(at_node[1])
    y = float(at_node[2])
    rot = float(at_node[3]) if len(at_node) >= 4 else 0.0
    return (x, y, rot)


def _format_eagle_rot(angle_deg: float) -> str:
    norm = round(angle_deg % 360.0, 2)
    if abs(norm - 360.0) < 1e-3 or abs(norm) < 1e-3:
        return "R0"
    if abs(norm - round(norm)) < 1e-3:
        return f"R{int(round(norm))}"
    return f"R{norm}"


def _extract_stroke_width(node: list[Any], default: float = 0.15) -> float:
    stroke = _find_child(node, "stroke")
    if stroke is not None:
        w = _find_child(stroke, "width")
        if w and len(w) >= 2:
            return float(w[1])
    w = _find_child(node, "width")
    if w and len(w) >= 2:
        return float(w[1])
    return default


# ---------------------------------------------------------------------------
# .kicad_mod -> EAGLE Package
# ---------------------------------------------------------------------------


def parse_kicad_mod_text(text: str, *, package_name: Optional[str] = None) -> Package:
    """Parse KiCad ``.kicad_mod`` S-expression text into an EAGLE v6 :class:`Package`."""
    tree = parse_sexpr(text)
    if not tree or tree[0] not in ("footprint", "module"):
        raise ValueError(
            f"Expected top-level (footprint ...) or (module ...) in .kicad_mod, got {tree[0] if tree else None!r}."
        )

    raw_name = str(tree[1]) if len(tree) >= 2 else "KICAD_PKG"
    # Strip optional KiCad library prefix "Lib:Footprint"
    clean_name = package_name or raw_name.split(":")[-1]
    descr_node = _find_child(tree, "descr")
    descr = str(descr_node[1]) if descr_node and len(descr_node) >= 2 else ""

    pkg = Package(name=clean_name, description=descr)

    # 1. Pads (SMD, THT, NPTH)
    for pad_node in _find_children(tree, "pad"):
        if len(pad_node) < 4:
            continue
        p_name = str(pad_node[1])
        p_type = str(pad_node[2]).lower()
        p_shape = str(pad_node[3]).lower()

        kx, ky, krot = _parse_xy_rot(_find_child(pad_node, "at"))
        ex, ey = round(kx, 4), round(-ky, 4)  # KiCad Y-down -> EAGLE Y-up
        size_node = _find_child(pad_node, "size")
        sx = float(size_node[1]) if size_node and len(size_node) >= 2 else 1.0
        sy = float(size_node[2]) if size_node and len(size_node) >= 3 else sx

        layers_node = _find_child(pad_node, "layers")
        pad_layers = [str(x) for x in layers_node[1:]] if layers_node else []

        if p_type == "smd":
            eagle_layer = (
                int(Layer.BOTTOM)
                if ("B.Cu" in pad_layers and "F.Cu" not in pad_layers)
                else int(Layer.TOP)
            )
            rr_node = _find_child(pad_node, "roundrect_rratio")
            roundness = 0
            if p_shape == "oval":
                roundness = 100
            elif p_shape == "roundrect" and rr_node and len(rr_node) >= 2:
                roundness = min(100, max(0, int(round(float(rr_node[1]) * 200))))

            has_mask = any("Mask" in l or "*.Mask" in l for l in pad_layers) if pad_layers else True
            has_paste = any("Paste" in l or "*.Paste" in l for l in pad_layers) if pad_layers else True

            pkg.smds.append(
                Smd(
                    name=p_name,
                    x=ex,
                    y=ey,
                    dx=round(sx, 4),
                    dy=round(sy, 4),
                    layer=eagle_layer,
                    roundness=roundness,
                    rot=_format_eagle_rot(krot),
                    stop=has_mask,
                    cream=has_paste,
                )
            )
        elif p_type == "thru_hole":
            drill_node = _find_child(pad_node, "drill")
            drill = float(drill_node[1]) if drill_node and len(drill_node) >= 2 else 0.8
            eagle_shape = {
                "circle": "round",
                "rect": "square",
                "roundrect": "square",
                "oval": "long",
            }.get(p_shape, "round")
            pkg.pads.append(
                Pad(
                    name=p_name,
                    x=ex,
                    y=ey,
                    drill=round(drill, 4),
                    diameter=round(min(sx, sy), 4),
                    shape=eagle_shape,
                    rot=_format_eagle_rot(krot),
                )
            )
        elif p_type == "np_thru_hole":
            drill_node = _find_child(pad_node, "drill")
            drill = float(drill_node[1]) if drill_node and len(drill_node) >= 2 else min(sx, sy)
            pkg.holes.append(Hole(x=ex, y=ey, drill=round(drill, 4)))

    # 2. Graphic lines (fp_line)
    for line_node in _find_children(tree, "fp_line"):
        layer_node = _find_child(line_node, "layer")
        if not layer_node or str(layer_node[1]) not in _KICAD_LAYER_MAP:
            continue
        eagle_layer = _KICAD_LAYER_MAP[str(layer_node[1])]
        s_node = _find_child(line_node, "start")
        e_node = _find_child(line_node, "end")
        if not s_node or not e_node:
            continue
        width = _extract_stroke_width(line_node, default=0.15 if eagle_layer == int(Layer.TPLACE) else 0.12)
        pkg.wires.append(
            Wire(
                x1=round(float(s_node[1]), 4),
                y1=round(-float(s_node[2]), 4),
                x2=round(float(e_node[1]), 4),
                y2=round(-float(e_node[2]), 4),
                width=round(max(0.05, width), 4),
                layer=eagle_layer,
            )
        )

    # 3. Graphic rectangles (fp_rect) -> 4 closed wires
    for rect_node in _find_children(tree, "fp_rect"):
        layer_node = _find_child(rect_node, "layer")
        if not layer_node or str(layer_node[1]) not in _KICAD_LAYER_MAP:
            continue
        eagle_layer = _KICAD_LAYER_MAP[str(layer_node[1])]
        s_node = _find_child(rect_node, "start")
        e_node = _find_child(rect_node, "end")
        if not s_node or not e_node:
            continue
        x1, y1 = round(float(s_node[1]), 4), round(-float(s_node[2]), 4)
        x2, y2 = round(float(e_node[1]), 4), round(-float(e_node[2]), 4)
        width = round(max(0.05, _extract_stroke_width(rect_node, default=0.12)), 4)
        pkg.wires.extend(
            [
                Wire(x1=x1, y1=y1, x2=x2, y2=y1, width=width, layer=eagle_layer),
                Wire(x1=x2, y1=y1, x2=x2, y2=y2, width=width, layer=eagle_layer),
                Wire(x1=x2, y1=y2, x2=x1, y2=y2, width=width, layer=eagle_layer),
                Wire(x1=x1, y1=y2, x2=x1, y2=y1, width=width, layer=eagle_layer),
            ]
        )

    # 4. Graphic circles (fp_circle)
    for circ_node in _find_children(tree, "fp_circle"):
        layer_node = _find_child(circ_node, "layer")
        if not layer_node or str(layer_node[1]) not in _KICAD_LAYER_MAP:
            continue
        eagle_layer = _KICAD_LAYER_MAP[str(layer_node[1])]
        c_node = _find_child(circ_node, "center")
        e_node = _find_child(circ_node, "end")
        if not c_node or not e_node:
            continue
        cx, cy = float(c_node[1]), -float(c_node[2])
        ex, ey = float(e_node[1]), -float(e_node[2])
        radius = math.hypot(ex - cx, ey - cy)
        width = round(max(0.05, _extract_stroke_width(circ_node, default=0.15)), 4)
        pkg.circles.append(
            Circle(x=round(cx, 4), y=round(cy, 4), radius=round(radius, 4), width=width, layer=eagle_layer)
        )

    # 5. Graphic polygons (fp_poly)
    for poly_node in _find_children(tree, "fp_poly"):
        layer_node = _find_child(poly_node, "layer")
        if not layer_node or str(layer_node[1]) not in _KICAD_LAYER_MAP:
            continue
        eagle_layer = _KICAD_LAYER_MAP[str(layer_node[1])]
        pts_node = _find_child(poly_node, "pts")
        if not pts_node:
            continue
        verts = tuple(
            PolygonVertex(x=round(float(xy[1]), 4), y=round(-float(xy[2]), 4))
            for xy in _find_children(pts_node, "xy")
            if len(xy) >= 3
        )
        if verts:
            pkg.polygons.append(
                Polygon(
                    width=round(max(0.05, _extract_stroke_width(poly_node, default=0.1)), 4),
                    layer=eagle_layer,
                    vertices=verts,
                )
            )

    # 6. Reference & Value placeholders (KiCad v5/6/7 fp_text or v8 property)
    has_name = False
    has_value = False
    for text_node in _find_children(tree, "fp_text") + _find_children(tree, "property"):
        if len(text_node) < 3:
            continue
        role = str(text_node[1]).lower()
        kx, ky, krot = _parse_xy_rot(_find_child(text_node, "at"))
        if role == "reference":
            pkg.texts.append(
                Text(
                    value=">NAME",
                    x=round(kx, 4),
                    y=round(-ky, 4),
                    size=0.8128,
                    layer=int(Layer.TNAMES),
                    font="vector",
                    ratio=12,
                    rot=_format_eagle_rot(krot),
                )
            )
            has_name = True
        elif role == "value":
            pkg.texts.append(
                Text(
                    value=">VALUE",
                    x=round(kx, 4),
                    y=round(-ky, 4),
                    size=0.8128,
                    layer=int(Layer.TVALUES),
                    font="vector",
                    ratio=12,
                    rot=_format_eagle_rot(krot),
                )
            )
            has_value = True

    # Ensure courtyard & >NAME/>VALUE exist for EAGLE house-style readiness
    xs = [s.x for s in pkg.smds] + [p.x for p in pkg.pads] + [w.x1 for w in pkg.wires]
    ys = [s.y for s in pkg.smds] + [p.y for p in pkg.pads] + [w.y1 for w in pkg.wires]
    min_x, max_x = (min(xs), max(xs)) if xs else (-1.0, 1.0)
    min_y, max_y = (min(ys), max(ys)) if ys else (-1.0, 1.0)

    if not pkg.has_layer_geometry(int(Layer.TKEEPOUT)):
        x1, y1, x2, y2 = round(min_x - 0.5, 4), round(min_y - 0.5, 4), round(max_x + 0.5, 4), round(max_y + 0.5, 4)
        pkg.wires.extend(
            [
                Wire(x1=x1, y1=y2, x2=x2, y2=y2, width=0.05, layer=int(Layer.TKEEPOUT)),
                Wire(x1=x2, y1=y2, x2=x2, y2=y1, width=0.05, layer=int(Layer.TKEEPOUT)),
                Wire(x1=x2, y1=y1, x2=x1, y2=y1, width=0.05, layer=int(Layer.TKEEPOUT)),
                Wire(x1=x1, y1=y1, x2=x1, y2=y2, width=0.05, layer=int(Layer.TKEEPOUT)),
            ]
        )
    if not has_name:
        pkg.texts.append(
            Text(value=">NAME", x=round(min_x, 4), y=round(max_y + 0.8, 4), size=0.8128, layer=int(Layer.TNAMES), font="vector", ratio=12)
        )
    if not has_value:
        pkg.texts.append(
            Text(value=">VALUE", x=round(min_x, 4), y=round(min_y - 1.6, 4), size=0.8128, layer=int(Layer.TVALUES), font="vector", ratio=12)
        )

    return pkg


def import_kicad_mod(path: str | Path, *, package_name: Optional[str] = None) -> Package:
    """Read a ``.kicad_mod`` file and translate it into an EAGLE v6 :class:`Package`."""
    p = Path(path).expanduser().resolve()
    return parse_kicad_mod_text(p.read_text(encoding="utf-8"), package_name=package_name)


# ---------------------------------------------------------------------------
# .kicad_sym -> EAGLE Symbols
# ---------------------------------------------------------------------------


def _kicad_pin_length_to_eagle(length_mm: float) -> str:
    if length_mm <= 0.5:
        return "point"
    if length_mm <= 3.5:
        return "short"
    if length_mm <= 6.0:
        return "middle"
    return "long"


def _collect_symbol_primitives(node: list[Any], sym: Symbol) -> None:
    """Recursively collect rectangles, polylines, circles, and pins from a KiCad symbol unit."""
    for rect in _find_children(node, "rectangle"):
        s_node = _find_child(rect, "start")
        e_node = _find_child(rect, "end")
        if s_node and e_node:
            x1, y1 = round(float(s_node[1]), 4), round(float(s_node[2]), 4)
            x2, y2 = round(float(e_node[1]), 4), round(float(e_node[2]), 4)
            sym.wires.extend(
                [
                    Wire(x1=x1, y1=y1, x2=x2, y2=y1, width=0.254, layer=int(Layer.SYMBOLS)),
                    Wire(x1=x2, y1=y1, x2=x2, y2=y2, width=0.254, layer=int(Layer.SYMBOLS)),
                    Wire(x1=x2, y1=y2, x2=x1, y2=y2, width=0.254, layer=int(Layer.SYMBOLS)),
                    Wire(x1=x1, y1=y2, x2=x1, y2=y1, width=0.254, layer=int(Layer.SYMBOLS)),
                ]
            )

    for poly in _find_children(node, "polyline"):
        pts = _find_child(poly, "pts")
        if pts:
            coords = [
                (round(float(xy[1]), 4), round(float(xy[2]), 4))
                for xy in _find_children(pts, "xy")
                if len(xy) >= 3
            ]
            for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
                sym.wires.append(Wire(x1=x1, y1=y1, x2=x2, y2=y2, width=0.254, layer=int(Layer.SYMBOLS)))

    for circ in _find_children(node, "circle"):
        c_node = _find_child(circ, "center")
        r_node = _find_child(circ, "radius")
        if c_node and r_node:
            sym.circles.append(
                Circle(
                    x=round(float(c_node[1]), 4),
                    y=round(float(c_node[2]), 4),
                    radius=round(float(r_node[1]), 4),
                    width=0.254,
                    layer=int(Layer.SYMBOLS),
                )
            )

    for pin in _find_children(node, "pin"):
        if len(pin) < 3:
            continue
        p_type = str(pin[1]).lower()
        px, py, prot = _parse_xy_rot(_find_child(pin, "at"))
        len_node = _find_child(pin, "length")
        plen = float(len_node[1]) if len_node and len(len_node) >= 2 else 2.54
        name_node = _find_child(pin, "name")
        num_node = _find_child(pin, "number")
        p_name = str(name_node[1]) if name_node and len(name_node) >= 2 else ""
        p_num = str(num_node[1]) if num_node and len(num_node) >= 2 else ""
        final_name = p_name if (p_name and p_name != "~") else (p_num or "PIN")

        sym.pins.append(
            Pin(
                name=final_name,
                x=round(px, 4),
                y=round(py, 4),
                length=_kicad_pin_length_to_eagle(plen),
                direction=_KICAD_PIN_DIR_MAP.get(p_type, "io"),
                rot=_format_eagle_rot(prot),
            )
        )

    # Recurse into KiCad unit sub-symbols (e.g. (symbol "PART_0_1" ...))
    for sub in _find_children(node, "symbol"):
        _collect_symbol_primitives(sub, sym)


def parse_kicad_sym_text(text: str) -> list[Symbol]:
    """Parse KiCad ``.kicad_sym`` library text into EAGLE v6 :class:`Symbol` objects."""
    tree = parse_sexpr(text)
    if not tree or tree[0] != "kicad_symbol_lib":
        raise ValueError(
            f"Expected top-level (kicad_symbol_lib ...) in .kicad_sym, got {tree[0] if tree else None!r}."
        )

    symbols: list[Symbol] = []
    for sym_node in _find_children(tree, "symbol"):
        if len(sym_node) < 2:
            continue
        sym_name = str(sym_node[1]).split(":")[-1]
        sym = Symbol(name=sym_name)
        _collect_symbol_primitives(sym_node, sym)

        ys = [p.y for p in sym.pins] + [w.y1 for w in sym.wires] + [w.y2 for w in sym.wires]
        xs = [p.x for p in sym.pins] + [w.x1 for w in sym.wires] + [w.x2 for w in sym.wires]
        top_y = max(ys) if ys else 5.08
        bot_y = min(ys) if ys else -5.08
        left_x = min(xs) if xs else -5.08
        sym.texts.append(
            Text(value=">NAME", x=round(left_x, 4), y=round(top_y + 2.54, 4), size=1.778, layer=int(Layer.NAMES))
        )
        sym.texts.append(
            Text(value=">VALUE", x=round(left_x, 4), y=round(bot_y - 4.318, 4), size=1.778, layer=int(Layer.VALUES))
        )
        symbols.append(sym)
    return symbols


def import_kicad_sym(path: str | Path) -> list[Symbol]:
    """Read a ``.kicad_sym`` file and translate all symbols into EAGLE v6 :class:`Symbol` objects."""
    p = Path(path).expanduser().resolve()
    return parse_kicad_sym_text(p.read_text(encoding="utf-8"))
