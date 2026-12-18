"""Library management operations: extract, merge/cherry-pick, diff, and normalize.

All operations strictly obey the ``eagle6-librarian`` safety invariant:
source ``.lbr``, ``.sch``, and ``.brd`` files are never mutated in place.
Outputs are written either as human-reviewable EAGLE v6 ``.scr`` scripts or
to isolated staged ``.lbr`` paths.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from eagle6_librarian.lbr_writer import write_staged_lbr
from eagle6_librarian.models import (
    Connect,
    Device,
    Deviceset,
    Gate,
    Layer,
    Library,
    Package,
    Symbol,
    Text,
    Wire,
)
from eagle6_librarian.parser import parse_eagle_file

ConflictPolicy = Literal["skip", "rename", "replace"]


# ---------------------------------------------------------------------------
# 1. Extract / Harvest Embedded or Selective Libraries
# ---------------------------------------------------------------------------


def subset_library_by_devicesets(
    library: Library, deviceset_names: Sequence[str]
) -> Library:
    """Return a new :class:`Library` containing only ``deviceset_names`` and their transitive deps."""
    out = Library(name=library.name, description=library.description)
    for ds_name in deviceset_names:
        if ds_name not in library.devicesets:
            raise KeyError(
                f"Deviceset '{ds_name}' not found in library '{library.name}'."
            )
        ds = deepcopy(library.devicesets[ds_name])
        out.devicesets[ds.name] = ds
        for gate in ds.gates:
            if gate.symbol in library.symbols and gate.symbol not in out.symbols:
                out.symbols[gate.symbol] = deepcopy(library.symbols[gate.symbol])
        for dev in ds.devices:
            if dev.package and dev.package in library.packages and dev.package not in out.packages:
                out.packages[dev.package] = deepcopy(library.packages[dev.package])
    return out


def extract_libraries(
    source_path: str | Path,
    output_dir: str | Path,
    *,
    library_names: Optional[Sequence[str]] = None,
    devicesets: Optional[Sequence[str]] = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Harvest standalone ``.lbr`` file(s) from a ``.sch``, ``.brd``, or ``.lbr`` source.

    Writes every extracted library to an isolated ``<output_dir>/<lib_name>.lbr``
    path using :func:`write_staged_lbr`.
    """
    doc = parse_eagle_file(source_path)
    out_root = Path(output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    selected_names = (
        list(library_names) if library_names else sorted(doc.libraries.keys())
    )
    extracted: list[dict[str, Any]] = []

    for lib_name in selected_names:
        if lib_name not in doc.libraries:
            raise KeyError(
                f"Library '{lib_name}' not found in '{doc.source_path}'. "
                f"Available: {sorted(doc.libraries.keys())}"
            )
        lib = doc.libraries[lib_name]
        if devicesets:
            lib = subset_library_by_devicesets(lib, devicesets)
        dest = write_staged_lbr(
            lib, out_root / f"{lib.name}.lbr", overwrite=overwrite, layers=doc.layers
        )
        extracted.append(
            {
                "library": lib.name,
                "path": str(dest),
                "packages": len(lib.packages),
                "symbols": len(lib.symbols),
                "devicesets": len(lib.devicesets),
            }
        )

    return {
        "source_path": str(doc.source_path),
        "source_kind": doc.source_kind,
        "extracted": extracted,
    }


# ---------------------------------------------------------------------------
# 2. Merge / Cherry-Pick Between Libraries
# ---------------------------------------------------------------------------


def _unique_name(base_name: str, existing: set[str], suffix: str) -> str:
    candidate = f"{base_name}{suffix}"
    idx = 2
    while candidate in existing:
        candidate = f"{base_name}{suffix}{idx}"
        idx += 1
    return candidate


def merge_libraries(
    base: Library,
    donor: Library,
    *,
    devicesets: Optional[Sequence[str]] = None,
    packages: Optional[Sequence[str]] = None,
    symbols: Optional[Sequence[str]] = None,
    on_conflict: ConflictPolicy = "skip",
    rename_suffix: str = "_IMPORT",
) -> tuple[Library, list[dict[str, str]]]:
    """Merge all or cherry-picked items from ``donor`` into a deep copy of ``base``.

    When ``devicesets`` are cherry-picked, their referenced symbols and packages
    are automatically copied and rewired if renamed due to a naming collision.
    """
    if on_conflict not in ("skip", "rename", "replace"):
        raise ValueError(f"Unsupported on_conflict policy: {on_conflict!r}")

    merged = deepcopy(base)
    actions: list[dict[str, str]] = []

    selective = any(x is not None for x in (devicesets, packages, symbols))
    if selective:
        ds_names = list(devicesets or ())
        pkg_names = set(packages or ())
        sym_names = set(symbols or ())
        # Transitive closure for cherry-picked devicesets
        for ds_name in ds_names:
            if ds_name not in donor.devicesets:
                raise KeyError(f"Deviceset '{ds_name}' not found in donor library '{donor.name}'.")
            ds = donor.devicesets[ds_name]
            for g in ds.gates:
                if g.symbol in donor.symbols:
                    sym_names.add(g.symbol)
            for d in ds.devices:
                if d.package and d.package in donor.packages:
                    pkg_names.add(d.package)
    else:
        ds_names = sorted(donor.devicesets.keys())
        pkg_names = set(donor.packages.keys())
        sym_names = set(donor.symbols.keys())

    pkg_remap: dict[str, str] = {}
    sym_remap: dict[str, str] = {}

    # Copy packages
    for p_name in sorted(pkg_names):
        if p_name not in donor.packages:
            raise KeyError(f"Package '{p_name}' not found in donor library '{donor.name}'.")
        pkg_copy = deepcopy(donor.packages[p_name])
        if p_name in merged.packages:
            if on_conflict == "skip":
                pkg_remap[p_name] = p_name
                actions.append({"kind": "package", "name": p_name, "action": "skipped"})
                continue
            if on_conflict == "rename":
                new_name = _unique_name(p_name, set(merged.packages.keys()), rename_suffix)
                pkg_copy.name = new_name
                merged.packages[new_name] = pkg_copy
                pkg_remap[p_name] = new_name
                actions.append({"kind": "package", "name": p_name, "action": f"renamed->{new_name}"})
                continue
            merged.packages[p_name] = pkg_copy
            pkg_remap[p_name] = p_name
            actions.append({"kind": "package", "name": p_name, "action": "replaced"})
        else:
            merged.packages[p_name] = pkg_copy
            pkg_remap[p_name] = p_name
            actions.append({"kind": "package", "name": p_name, "action": "added"})

    # Copy symbols
    for s_name in sorted(sym_names):
        if s_name not in donor.symbols:
            raise KeyError(f"Symbol '{s_name}' not found in donor library '{donor.name}'.")
        sym_copy = deepcopy(donor.symbols[s_name])
        if s_name in merged.symbols:
            if on_conflict == "skip":
                sym_remap[s_name] = s_name
                actions.append({"kind": "symbol", "name": s_name, "action": "skipped"})
                continue
            if on_conflict == "rename":
                new_name = _unique_name(s_name, set(merged.symbols.keys()), rename_suffix)
                sym_copy.name = new_name
                merged.symbols[new_name] = sym_copy
                sym_remap[s_name] = new_name
                actions.append({"kind": "symbol", "name": s_name, "action": f"renamed->{new_name}"})
                continue
            merged.symbols[s_name] = sym_copy
            sym_remap[s_name] = s_name
            actions.append({"kind": "symbol", "name": s_name, "action": "replaced"})
        else:
            merged.symbols[s_name] = sym_copy
            sym_remap[s_name] = s_name
            actions.append({"kind": "symbol", "name": s_name, "action": "added"})

    # Copy devicesets (rewiring gate symbol & device package names if renamed)
    for ds_name in ds_names:
        ds_copy = deepcopy(donor.devicesets[ds_name])
        ds_copy.gates = [
            Gate(
                name=g.name,
                symbol=sym_remap.get(g.symbol, g.symbol),
                x=g.x,
                y=g.y,
                addlevel=g.addlevel,
                swaplevel=g.swaplevel,
            )
            for g in ds_copy.gates
        ]
        for dev in ds_copy.devices:
            if dev.package:
                dev.package = pkg_remap.get(dev.package, dev.package)

        if ds_name in merged.devicesets:
            if on_conflict == "skip":
                actions.append({"kind": "deviceset", "name": ds_name, "action": "skipped"})
                continue
            if on_conflict == "rename":
                new_name = _unique_name(ds_name, set(merged.devicesets.keys()), rename_suffix)
                ds_copy.name = new_name
                merged.devicesets[new_name] = ds_copy
                actions.append({"kind": "deviceset", "name": ds_name, "action": f"renamed->{new_name}"})
                continue
            merged.devicesets[ds_name] = ds_copy
            actions.append({"kind": "deviceset", "name": ds_name, "action": "replaced"})
        else:
            merged.devicesets[ds_name] = ds_copy
            actions.append({"kind": "deviceset", "name": ds_name, "action": "added"})

    return (merged, actions)


# ---------------------------------------------------------------------------
# 3. Diff Two Libraries (Project-vs-Master Drift Audit)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ItemDiff:
    """Difference summary for a single package, symbol, or deviceset."""

    kind: str  # "package" | "symbol" | "deviceset"
    name: str
    status: str  # "added" | "removed" | "modified"
    details: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "status": self.status,
            "details": list(self.details),
        }


@dataclass
class LibraryDiff:
    """Structured drift report comparing ``left`` (e.g. embedded) vs ``right`` (e.g. master)."""

    left_name: str
    right_name: str
    items: list[ItemDiff] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.items)

    def to_dict(self) -> dict[str, Any]:
        return {
            "left": self.left_name,
            "right": self.right_name,
            "has_changes": self.has_changes,
            "change_count": len(self.items),
            "items": [i.to_dict() for i in self.items],
        }

    def format_text(self) -> str:
        lines = [f"Library Diff: {self.left_name} -> {self.right_name}"]
        if not self.items:
            lines.append("No differences detected.")
            return "\n".join(lines)
        for item in self.items:
            detail_str = f" ({'; '.join(item.details)})" if item.details else ""
            lines.append(f"  [{item.status.upper():8s}] {item.kind}:{item.name}{detail_str}")
        return "\n".join(lines)


def _package_signature(pkg: Package) -> dict[str, Any]:
    return {
        "smds": sorted((s.name, round(s.x, 3), round(s.y, 3), round(s.dx, 3), round(s.dy, 3), s.rot) for s in pkg.smds),
        "pads": sorted((p.name, round(p.x, 3), round(p.y, 3), round(p.drill, 3), round(p.diameter, 3), p.shape) for p in pkg.pads),
        "has_courtyard": pkg.has_layer_geometry(int(Layer.TKEEPOUT)),
        "has_docu": pkg.has_layer_geometry(int(Layer.TDOCU)),
        "wire_count": len(pkg.wires),
    }


def _symbol_signature(sym: Symbol) -> dict[str, Any]:
    return {
        "pins": sorted((p.name, round(p.x, 3), round(p.y, 3), p.direction, p.rot) for p in sym.pins),
        "wire_count": len(sym.wires),
    }


def _deviceset_signature(ds: Deviceset) -> dict[str, Any]:
    return {
        "prefix": ds.prefix,
        "gates": sorted((g.name, g.symbol) for g in ds.gates),
        "devices": sorted(
            (
                d.name,
                d.package or "",
                tuple(sorted((c.gate, c.pin, c.pad) for c in d.connects)),
            )
            for d in ds.devices
        ),
    }


def diff_libraries(left: Library, right: Library) -> LibraryDiff:
    """Compare ``left`` against ``right`` across packages, symbols, and devicesets."""
    diff = LibraryDiff(left_name=left.name, right_name=right.name)

    def _compare_dict(kind: str, l_map: dict[str, Any], r_map: dict[str, Any], sig_fn: Any) -> None:
        all_names = sorted(set(l_map.keys()) | set(r_map.keys()))
        for name in all_names:
            if name not in l_map:
                diff.items.append(ItemDiff(kind=kind, name=name, status="added"))
            elif name not in r_map:
                diff.items.append(ItemDiff(kind=kind, name=name, status="removed"))
            else:
                l_sig = sig_fn(l_map[name])
                r_sig = sig_fn(r_map[name])
                changed_keys = [k for k in l_sig if l_sig[k] != r_sig[k]]
                if changed_keys:
                    diff.items.append(
                        ItemDiff(
                            kind=kind,
                            name=name,
                            status="modified",
                            details=tuple(f"{k} changed" for k in changed_keys),
                        )
                    )

    _compare_dict("package", left.packages, right.packages, _package_signature)
    _compare_dict("symbol", left.symbols, right.symbols, _symbol_signature)
    _compare_dict("deviceset", left.devicesets, right.devicesets, _deviceset_signature)
    return diff


# ---------------------------------------------------------------------------
# 4. House-Style Normalization
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NormalizeConfig:
    """House-style normalization rules applied by :func:`normalize_library`."""

    min_silkscreen_width_mm: float = 0.15
    min_text_ratio: int = 12
    min_pkg_text_size_mm: float = 0.8128
    force_vector_font: bool = True
    synthesize_missing_courtyard: bool = True
    courtyard_margin_mm: float = 0.25
    add_missing_placeholders: bool = True


def _package_extents(pkg: Package) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for s in pkg.smds:
        cx, cy, hw, hh, angle = s.oriented_box()
        if abs(angle % 180.0 - 90.0) < 1e-3:
            hw, hh = hh, hw
        xs.extend([cx - hw, cx + hw])
        ys.extend([cy - hh, cy + hh])
    for p in pkg.pads:
        r = p.effective_outer_radius_mm()
        xs.extend([p.x - r, p.x + r])
        ys.extend([p.y - r, p.y + r])
    for w in pkg.wires:
        xs.extend([w.x1, w.x2])
        ys.extend([w.y1, w.y2])
    if not xs:
        return (-1.0, -1.0, 1.0, 1.0)
    return (min(xs), min(ys), max(xs), max(ys))


def normalize_library(
    library: Library, *, config: Optional[NormalizeConfig] = None
) -> tuple[Library, list[str]]:
    """Return a normalized copy of ``library`` plus a log of all adjustments made."""
    cfg = config or NormalizeConfig()
    norm = deepcopy(library)
    changes: list[str] = []

    for pkg_name in sorted(norm.packages.keys()):
        pkg = norm.packages[pkg_name]

        # 1. Enforce minimum silkscreen wire width on tPlace (21)
        new_wires: list[Wire] = []
        fixed_silk_count = 0
        for w in pkg.wires:
            if w.layer == int(Layer.TPLACE) and w.width < cfg.min_silkscreen_width_mm - 1e-9:
                new_wires.append(
                    Wire(
                        x1=w.x1,
                        y1=w.y1,
                        x2=w.x2,
                        y2=w.y2,
                        width=cfg.min_silkscreen_width_mm,
                        layer=w.layer,
                        curve=w.curve,
                        style=w.style,
                        cap=w.cap,
                    )
                )
                fixed_silk_count += 1
            else:
                new_wires.append(w)
        pkg.wires = new_wires
        if fixed_silk_count:
            changes.append(
                f"package:{pkg_name}: raised {fixed_silk_count} tPlace wire(s) to {cfg.min_silkscreen_width_mm} mm"
            )

        # 2. Enforce vector font, ratio, and size on >NAME (25) / >VALUE (27)
        new_texts: list[Text] = []
        has_name = False
        has_value = False
        for t in pkg.texts:
            upper = t.value.strip().upper()
            if t.layer == int(Layer.TNAMES) and upper == ">NAME":
                has_name = True
            if t.layer == int(Layer.TVALUES) and upper == ">VALUE":
                has_value = True
            if t.layer in (int(Layer.TNAMES), int(Layer.TVALUES)):
                new_font = "vector" if cfg.force_vector_font else t.font
                new_ratio = max(t.ratio, cfg.min_text_ratio)
                new_size = max(t.size, cfg.min_pkg_text_size_mm)
                if (new_font, new_ratio, new_size) != (t.font, t.ratio, t.size):
                    changes.append(
                        f"package:{pkg_name}: normalized text '{t.value}' on layer {t.layer} "
                        f"(font={new_font}, ratio={new_ratio}%, size={new_size:.4f})"
                    )
                new_texts.append(
                    Text(
                        value=t.value,
                        x=t.x,
                        y=t.y,
                        size=new_size,
                        layer=t.layer,
                        font=new_font,
                        ratio=new_ratio,
                        rot=t.rot,
                        align=t.align,
                    )
                )
            else:
                new_texts.append(t)
        pkg.texts = new_texts

        min_x, min_y, max_x, max_y = _package_extents(pkg)

        # 3. Synthesize missing tKeepout (39) courtyard
        if cfg.synthesize_missing_courtyard and not pkg.has_layer_geometry(int(Layer.TKEEPOUT)):
            x1 = round(min_x - cfg.courtyard_margin_mm, 4)
            y1 = round(min_y - cfg.courtyard_margin_mm, 4)
            x2 = round(max_x + cfg.courtyard_margin_mm, 4)
            y2 = round(max_y + cfg.courtyard_margin_mm, 4)
            pkg.wires.extend(
                [
                    Wire(x1=x1, y1=y2, x2=x2, y2=y2, width=0.05, layer=int(Layer.TKEEPOUT)),
                    Wire(x1=x2, y1=y2, x2=x2, y2=y1, width=0.05, layer=int(Layer.TKEEPOUT)),
                    Wire(x1=x2, y1=y1, x2=x1, y2=y1, width=0.05, layer=int(Layer.TKEEPOUT)),
                    Wire(x1=x1, y1=y1, x2=x1, y2=y2, width=0.05, layer=int(Layer.TKEEPOUT)),
                ]
            )
            changes.append(f"package:{pkg_name}: synthesized tKeepout (39) courtyard")

        # 4. Add missing >NAME / >VALUE placeholders
        if cfg.add_missing_placeholders:
            if not has_name:
                pkg.texts.append(
                    Text(
                        value=">NAME",
                        x=round(min_x, 4),
                        y=round(max_y + cfg.courtyard_margin_mm + 0.45, 4),
                        size=cfg.min_pkg_text_size_mm,
                        layer=int(Layer.TNAMES),
                        font="vector",
                        ratio=cfg.min_text_ratio,
                    )
                )
                changes.append(f"package:{pkg_name}: added missing '>NAME' on tNames (25)")
            if not has_value:
                pkg.texts.append(
                    Text(
                        value=">VALUE",
                        x=round(min_x, 4),
                        y=round(min_y - cfg.courtyard_margin_mm - 0.45 - cfg.min_pkg_text_size_mm, 4),
                        size=cfg.min_pkg_text_size_mm,
                        layer=int(Layer.TVALUES),
                        font="vector",
                        ratio=cfg.min_text_ratio,
                    )
                )
                changes.append(f"package:{pkg_name}: added missing '>VALUE' on tValues (27)")

    for sym_name in sorted(norm.symbols.keys()):
        sym = norm.symbols[sym_name]
        if cfg.add_missing_placeholders:
            has_name = any(
                t.layer == int(Layer.NAMES) and t.value.strip().upper() == ">NAME"
                for t in sym.texts
            )
            has_value = any(
                t.layer == int(Layer.VALUES) and t.value.strip().upper() == ">VALUE"
                for t in sym.texts
            )
            ys = [p.y for p in sym.pins] + [w.y1 for w in sym.wires] + [w.y2 for w in sym.wires]
            xs = [p.x for p in sym.pins] + [w.x1 for w in sym.wires] + [w.x2 for w in sym.wires]
            top_y = max(ys) if ys else 5.08
            bot_y = min(ys) if ys else -5.08
            left_x = min(xs) if xs else -5.08
            if not has_name:
                sym.texts.append(
                    Text(value=">NAME", x=round(left_x, 4), y=round(top_y + 2.54, 4), size=1.778, layer=int(Layer.NAMES))
                )
                changes.append(f"symbol:{sym_name}: added missing '>NAME' on Names (95)")
            if not has_value:
                sym.texts.append(
                    Text(value=">VALUE", x=round(left_x, 4), y=round(bot_y - 4.318, 4), size=1.778, layer=int(Layer.VALUES))
                )
                changes.append(f"symbol:{sym_name}: added missing '>VALUE' on Values (96)")

    return (norm, changes)
