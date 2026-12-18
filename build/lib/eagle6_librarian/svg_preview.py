"""Pure-Python, zero-dependency SVG visual preview renderer for EAGLE packages and symbols.

Renders :class:`~eagle6_librarian.models.Package` footprints (copper SMDs/pads,
segmented ``tCream`` paste apertures, ``tPlace`` silkscreen, ``tDocu`` assembly
outline, ``tKeepout`` courtyard, ``>NAME``/``>VALUE`` labels, and dimension
summary) and :class:`~eagle6_librarian.models.Symbol` schematics (with ``0.1"``
grid dots and pin direction callouts) into standalone SVG files.
"""

from __future__ import annotations

from html import escape
import math
from pathlib import Path

from eagle6_librarian.models import (
    INCH_GRID_MM,
    Layer,
    Package,
    Symbol,
    parse_eagle_rotation,
)

_PROTECTED_EXTENSIONS: frozenset[str] = frozenset({".lbr", ".sch", ".brd", ".dru"})

# CAD dark-theme layer palette
_LAYER_COLORS: dict[int, str] = {
    int(Layer.TOP): "#e05252",
    int(Layer.BOTTOM): "#4f86f7",
    int(Layer.PADS): "#2ecc71",
    int(Layer.TPLACE): "#f0f6fc",
    int(Layer.BPLACE): "#9ecbff",
    int(Layer.TNAMES): "#f1c40f",
    int(Layer.TVALUES): "#e67e22",
    int(Layer.TCREAM): "#58a6ff",
    int(Layer.TKEEPOUT): "#c084fc",
    int(Layer.TDOCU): "#8b949e",
    int(Layer.SYMBOLS): "#ff7b72",
    int(Layer.PINS): "#3fb950",
    int(Layer.NAMES): "#f1c40f",
    int(Layer.VALUES): "#e67e22",
}


def _layer_color(layer: int) -> str:
    return _LAYER_COLORS.get(layer, "#8b949e")


def _compute_package_bounds(pkg: Package) -> tuple[float, float, float, float]:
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
    for w in pkg.wires:
        xs.extend([w.x1, w.x2])
        ys.extend([w.y1, w.y2])
    for c in pkg.circles:
        xs.extend([c.x - c.radius, c.x + c.radius])
        ys.extend([c.y - c.radius, c.y + c.radius])
    for r in pkg.rectangles:
        xs.extend([r.x1, r.x2])
        ys.extend([r.y1, r.y2])
    for t in pkg.texts:
        xs.extend([t.x, t.x + max(1.0, len(t.value) * t.size * 0.55)])
        ys.extend([t.y, t.y + t.size])
    if not xs:
        return (-2.0, -2.0, 2.0, 2.0)
    return (min(xs), min(ys), max(xs), max(ys))


def render_package_svg(
    package: Package, *, width_px: int = 720, height_px: int = 560
) -> str:
    """Render ``package`` to a standalone SVG string with dimension callouts."""
    min_x, min_y, max_x, max_y = _compute_package_bounds(package)
    span_x = max(1.0, max_x - min_x)
    span_y = max(1.0, max_y - min_y)

    header_h = 40
    footer_h = 34
    pad_px = 36
    avail_w = max(100, width_px - 2 * pad_px)
    avail_h = max(100, height_px - header_h - footer_h - 2 * pad_px)
    scale = min(avail_w / span_x, avail_h / span_y)

    cx_mm = 0.5 * (min_x + max_x)
    cy_mm = 0.5 * (min_y + max_y)
    cx_px = 0.5 * width_px
    cy_px = header_h + 0.5 * (height_px - header_h - footer_h)

    def tx(x: float) -> float:
        return cx_px + (x - cx_mm) * scale

    def ty(y: float) -> float:
        # Invert Y because SVG Y grows downward while EAGLE Y grows upward.
        return cy_px - (y - cy_mm) * scale

    elems: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{height_px}" '
        f'viewBox="0 0 {width_px} {height_px}">',
        '<rect width="100%" height="100%" fill="#0d1117"/>',
        f'<text x="16" y="25" fill="#f0f6fc" font-family="monospace" font-size="14" font-weight="bold">'
        f'Package: {escape(package.name)}</text>',
        f'<text x="{width_px - 16}" y="25" fill="#8b949e" font-family="monospace" font-size="11" '
        f'text-anchor="end">{escape(package.description[:70])}</text>',
        # Origin crosshair
        f'<line x1="{tx(-0.4):.2f}" y1="{ty(0):.2f}" x2="{tx(0.4):.2f}" y2="{ty(0):.2f}" '
        f'stroke="#30363d" stroke-width="1"/>',
        f'<line x1="{tx(0):.2f}" y1="{ty(-0.4):.2f}" x2="{tx(0):.2f}" y2="{ty(0.4):.2f}" '
        f'stroke="#30363d" stroke-width="1"/>',
    ]

    # 1. tKeepout (39) courtyard & tDocu (51) assembly wires
    for w in package.wires:
        if w.layer not in (int(Layer.TKEEPOUT), int(Layer.TDOCU)):
            continue
        stroke_w = max(1.0, w.width * scale)
        dash = ' stroke-dasharray="5,3"' if w.layer == int(Layer.TKEEPOUT) else ""
        elems.append(
            f'<line x1="{tx(w.x1):.2f}" y1="{ty(w.y1):.2f}" '
            f'x2="{tx(w.x2):.2f}" y2="{ty(w.y2):.2f}" '
            f'stroke="{_layer_color(w.layer)}" stroke-width="{stroke_w:.2f}" '
            f'stroke-linecap="round"{dash}/>'
        )

    # 2. Copper SMDs
    for smd in package.smds:
        angle_deg, _, _ = parse_eagle_rotation(smd.rot)
        w_px = smd.dx * scale
        h_px = smd.dy * scale
        px = tx(smd.x)
        py = ty(smd.y)
        rx_px = (smd.roundness / 100.0) * 0.5 * min(w_px, h_px)
        transform = f' transform="rotate({-angle_deg:.2f} {px:.2f} {py:.2f})"' if abs(angle_deg) > 1e-3 else ""
        elems.append(
            f'<rect x="{px - 0.5 * w_px:.2f}" y="{py - 0.5 * h_px:.2f}" '
            f'width="{w_px:.2f}" height="{h_px:.2f}" rx="{rx_px:.2f}" '
            f'fill="{_layer_color(smd.layer)}" fill-opacity="0.88" stroke="#ff9494" stroke-width="0.7"{transform}/>'
        )
        font_sz = max(7.0, min(11.0, min(w_px, h_px) * 0.55))
        elems.append(
            f'<text x="{px:.2f}" y="{py + font_sz * 0.35:.2f}" fill="#0d1117" '
            f'font-family="monospace" font-size="{font_sz:.1f}" font-weight="bold" '
            f'text-anchor="middle">{escape(smd.name)}</text>'
        )

    # 3. Segmented tCream (31) paste rectangles
    for r in package.rectangles:
        rx1, ry1 = tx(min(r.x1, r.x2)), ty(max(r.y1, r.y2))
        rw = abs(r.x2 - r.x1) * scale
        rh = abs(r.y2 - r.y1) * scale
        elems.append(
            f'<rect x="{rx1:.2f}" y="{ry1:.2f}" width="{rw:.2f}" height="{rh:.2f}" '
            f'fill="{_layer_color(r.layer)}" fill-opacity="0.45" stroke="{_layer_color(r.layer)}" stroke-width="0.8"/>'
        )

    # 4. THT Pads
    for pad in package.pads:
        px, py = tx(pad.x), ty(pad.y)
        outer_r = pad.effective_outer_radius_mm() * scale
        drill_r = 0.5 * pad.drill * scale
        if pad.shape.lower() == "square":
            elems.append(
                f'<rect x="{px - outer_r:.2f}" y="{py - outer_r:.2f}" '
                f'width="{2 * outer_r:.2f}" height="{2 * outer_r:.2f}" '
                f'fill="{_layer_color(int(Layer.PADS))}" fill-opacity="0.9"/>'
            )
        else:
            elems.append(
                f'<circle cx="{px:.2f}" cy="{py:.2f}" r="{outer_r:.2f}" '
                f'fill="{_layer_color(int(Layer.PADS))}" fill-opacity="0.9"/>'
            )
        elems.append(
            f'<circle cx="{px:.2f}" cy="{py:.2f}" r="{drill_r:.2f}" fill="#0d1117"/>'
        )
        elems.append(
            f'<text x="{px:.2f}" y="{py + 3.5:.2f}" fill="#f0f6fc" font-family="monospace" '
            f'font-size="9" text-anchor="middle">{escape(pad.name)}</text>'
        )

    # 5. tPlace (21) silkscreen wires & circles
    for w in package.wires:
        if w.layer in (int(Layer.TKEEPOUT), int(Layer.TDOCU)):
            continue
        stroke_w = max(1.2, w.width * scale)
        elems.append(
            f'<line x1="{tx(w.x1):.2f}" y1="{ty(w.y1):.2f}" '
            f'x2="{tx(w.x2):.2f}" y2="{ty(w.y2):.2f}" '
            f'stroke="{_layer_color(w.layer)}" stroke-width="{stroke_w:.2f}" stroke-linecap="round"/>'
        )
    for c in package.circles:
        stroke_w = max(1.0, c.width * scale)
        elems.append(
            f'<circle cx="{tx(c.x):.2f}" cy="{ty(c.y):.2f}" r="{max(1.5, c.radius * scale):.2f}" '
            f'fill="none" stroke="{_layer_color(c.layer)}" stroke-width="{stroke_w:.2f}"/>'
        )

    # 6. Texts (>NAME / >VALUE)
    for t in package.texts:
        font_sz = max(9.0, min(14.0, t.size * scale))
        elems.append(
            f'<text x="{tx(t.x):.2f}" y="{ty(t.y):.2f}" fill="{_layer_color(t.layer)}" '
            f'font-family="monospace" font-size="{font_sz:.1f}">{escape(t.value)}</text>'
        )

    # Footer summary bar
    footer_y = height_px - 12
    summary = (
        f"SMDs: {len(package.smds)} | THT Pads: {len(package.pads)} | "
        f"Bounds: {span_x:.2f} x {span_y:.2f} mm | "
        f"Scale: {scale:.1f} px/mm"
    )
    elems.append(
        f'<text x="16" y="{footer_y}" fill="#8b949e" font-family="monospace" font-size="11">'
        f'{escape(summary)}</text>'
    )
    elems.append("</svg>\n")
    return "\n".join(elems)


def render_symbol_svg(
    symbol: Symbol, *, width_px: int = 720, height_px: int = 560
) -> str:
    """Render a schematic ``Symbol`` to SVG with 0.1\" (2.54 mm) grid dots and pin labels."""
    xs: list[float] = []
    ys: list[float] = []
    for w in symbol.wires:
        xs.extend([w.x1, w.x2])
        ys.extend([w.y1, w.y2])
    for p in symbol.pins:
        xs.append(p.x)
        ys.append(p.y)
    for t in symbol.texts:
        xs.append(t.x)
        ys.append(t.y)
    if not xs:
        min_x, min_y, max_x, max_y = (-5.08, -5.08, 5.08, 5.08)
    else:
        min_x, min_y, max_x, max_y = (
            min(xs) - 2.54,
            min(ys) - 2.54,
            max(xs) + 2.54,
            max(ys) + 2.54,
        )

    span_x = max(5.08, max_x - min_x)
    span_y = max(5.08, max_y - min_y)
    pad_px = 40
    scale = min((width_px - 2 * pad_px) / span_x, (height_px - 70 - 2 * pad_px) / span_y)
    cx_mm = 0.5 * (min_x + max_x)
    cy_mm = 0.5 * (min_y + max_y)

    def tx(x: float) -> float:
        return 0.5 * width_px + (x - cx_mm) * scale

    def ty(y: float) -> float:
        return 35 + 0.5 * (height_px - 70) - (y - cy_mm) * scale

    elems: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{height_px}" '
        f'viewBox="0 0 {width_px} {height_px}">',
        '<rect width="100%" height="100%" fill="#0d1117"/>',
        f'<text x="16" y="24" fill="#f0f6fc" font-family="monospace" font-size="14" font-weight="bold">'
        f'Symbol: {escape(symbol.name)} ({len(symbol.pins)} pins)</text>',
    ]

    # 0.1" (2.54 mm) grid dots
    gx_start = math.floor(min_x / INCH_GRID_MM)
    gx_end = math.ceil(max_x / INCH_GRID_MM)
    gy_start = math.floor(min_y / INCH_GRID_MM)
    gy_end = math.ceil(max_y / INCH_GRID_MM)
    if (gx_end - gx_start) * (gy_end - gy_start) <= 1200:
        for ix in range(gx_start, gx_end + 1):
            for iy in range(gy_start, gy_end + 1):
                elems.append(
                    f'<circle cx="{tx(ix * INCH_GRID_MM):.1f}" cy="{ty(iy * INCH_GRID_MM):.1f}" '
                    f'r="1.0" fill="#30363d"/>'
                )

    for w in symbol.wires:
        elems.append(
            f'<line x1="{tx(w.x1):.2f}" y1="{ty(w.y1):.2f}" '
            f'x2="{tx(w.x2):.2f}" y2="{ty(w.y2):.2f}" '
            f'stroke="{_layer_color(w.layer)}" stroke-width="{max(1.5, w.width * scale):.2f}" stroke-linecap="round"/>'
        )

    pin_len_map = {"point": 0.0, "short": 2.54, "middle": 5.08, "long": 7.62}
    for pin in symbol.pins:
        angle_deg, _, _ = parse_eagle_rotation(pin.rot)
        plen = pin_len_map.get(pin.length.lower(), 2.54)
        rad = math.radians(angle_deg)
        x2 = pin.x + plen * math.cos(rad)
        y2 = pin.y + plen * math.sin(rad)
        elems.append(
            f'<line x1="{tx(pin.x):.2f}" y1="{ty(pin.y):.2f}" '
            f'x2="{tx(x2):.2f}" y2="{ty(y2):.2f}" '
            f'stroke="{_layer_color(int(Layer.PINS))}" stroke-width="1.8"/>'
        )
        elems.append(
            f'<circle cx="{tx(pin.x):.2f}" cy="{ty(pin.y):.2f}" r="3.0" '
            f'fill="none" stroke="{_layer_color(int(Layer.PINS))}" stroke-width="1.2"/>'
        )
        elems.append(
            f'<text x="{tx(x2):.2f}" y="{ty(y2) - 4:.2f}" fill="#f0f6fc" '
            f'font-family="monospace" font-size="10" text-anchor="middle">'
            f'{escape(pin.name)} [{escape(pin.direction)}]</text>'
        )

    for t in symbol.texts:
        elems.append(
            f'<text x="{tx(t.x):.2f}" y="{ty(t.y):.2f}" fill="{_layer_color(t.layer)}" '
            f'font-family="monospace" font-size="11">{escape(t.value)}</text>'
        )

    elems.append("</svg>\n")
    return "\n".join(elems)


def write_svg(svg_content: str, output_path: str | Path, *, overwrite: bool = False) -> Path:
    """Safely write an SVG preview file (refusing protected EAGLE extensions)."""
    dest = Path(output_path).expanduser().resolve()
    if dest.suffix.lower() in _PROTECTED_EXTENSIONS:
        raise ValueError(f"Refusing to write SVG to protected EAGLE file '{dest}'.")
    if dest.exists() and not overwrite:
        raise FileExistsError(f"SVG file already exists: {dest}. Pass overwrite=True to replace.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(svg_content, encoding="utf-8")
    return dest
