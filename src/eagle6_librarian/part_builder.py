"""Datasheet-to-Symbol & Multi-Variant Deviceset Builder + Job Execution Runner.

Consumes a declarative :class:`~eagle6_librarian.jobs.PartSpec` (from JSON,
CSV pinout table, or a persisted :class:`~eagle6_librarian.jobs.PartAuthoringJob`)
and synthesizes:
1. Strict ``0.1"`` (2.54 mm) grid schematic :class:`~eagle6_librarian.models.Symbol`
   object(s) with automatic power/ground/input/output pin grouping and multi-gate
   splitting.
2. Parametric IPC-7351B :class:`~eagle6_librarian.models.Package` footprints for
   every declared variant via :func:`~eagle6_librarian.ipc7351.generate_package_from_variant`.
3. A verified multi-variant :class:`~eagle6_librarian.models.Deviceset` with
   complete ``<connects>`` and ``MFG`` / ``MPN`` / ``PACKAGE`` / ``DATASHEET``
   technology attributes.
4. End-to-end staged artifact emission (``.scr``, isolated ``.lbr``, SVG
   previews, and JSON audit report) with automated re-parse & audit verification.
"""

from __future__ import annotations

from collections import OrderedDict
import csv
import json
import math
from pathlib import Path
from typing import Any, Sequence

from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.ipc7351 import generate_package_from_variant
from eagle6_librarian.jobs import (
    BOM_ONLY_FAMILIES,
    JobArtifact,
    JobStatus,
    JobStore,
    PackageVariantSpec,
    PartAuthoringJob,
    PartSpec,
    PinSpec,
)
from eagle6_librarian.lbr_writer import write_staged_lbr
from eagle6_librarian.models import (
    INCH_GRID_MM,
    Attribute,
    Connect,
    Device,
    Deviceset,
    Gate,
    Layer,
    Library,
    Pin,
    Symbol,
    Technology,
    Text,
    Wire,
)
from eagle6_librarian.parser import parse_eagle_file
from eagle6_librarian.scr_writer import emit_library_script, write_script
from eagle6_librarian.svg_preview import (
    render_package_svg,
    render_symbol_svg,
    write_svg,
)

_GROUND_KEYWORDS: tuple[str, ...] = (
    "GND",
    "VSS",
    "DGND",
    "AGND",
    "PGND",
    "COM",
    "VEE",
    "RTN",
    "EP",
)


def _snap_grid(val: float, grid: float = INCH_GRID_MM) -> float:
    return round(round(val / grid) * grid, 4)


def _ceil_grid(val: float, grid: float = INCH_GRID_MM) -> float:
    return round(math.ceil(val / grid - 1e-9) * grid, 4)


def _classify_pin_side(pin: PinSpec, pas_index: int) -> str:
    """Choose schematic symbol side (``left``/``right``/``top``/``bottom``) for ``pin``."""
    if pin.side != "auto":
        return pin.side
    upper = pin.name.upper()
    if pin.direction in ("pwr", "sup"):
        if any(kw in upper for kw in _GROUND_KEYWORDS):
            return "bottom"
        return "top"
    if pin.direction == "in":
        return "left"
    if pin.direction in ("out", "oc", "hiz"):
        return "right"
    if pin.direction == "io":
        return "right"
    # Passive or NC pins alternate left/right for compact symmetric symbols.
    return "left" if (pas_index % 2 == 0) else "right"


def load_pins_from_csv(csv_path: str | Path) -> list[PinSpec]:
    """Load declarative :class:`PinSpec` rows from a CSV file.

    Expected header columns: ``name,number[,direction,gate,side,description]``.
    """
    path = Path(csv_path).expanduser().resolve()
    pins: list[PinSpec] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            name = (row.get("name") or "").strip()
            number = (row.get("number") or "").strip()
            if not name or not number:
                continue
            pins.append(
                PinSpec(
                    name=name,
                    number=number,
                    direction=(row.get("direction") or "io").strip().lower(),
                    gate=(row.get("gate") or "G$1").strip() or "G$1",
                    side=(row.get("side") or "auto").strip().lower() or "auto",
                    description=(row.get("description") or "").strip(),
                )
            )
    return pins


def build_symbol_for_gate(
    symbol_name: str,
    pins: Sequence[PinSpec],
    *,
    description: str = "",
) -> Symbol:
    """Build a strict ``0.1"`` (2.54 mm) grid :class:`Symbol` for one gate's pins."""
    left_pins: list[PinSpec] = []
    right_pins: list[PinSpec] = []
    top_pins: list[PinSpec] = []
    bottom_pins: list[PinSpec] = []

    pas_idx = 0
    for p in pins:
        side = _classify_pin_side(p, pas_idx)
        if p.side == "auto" and p.direction in ("pas", "nc"):
            pas_idx += 1
        if side == "left":
            left_pins.append(p)
        elif side == "right":
            right_pins.append(p)
        elif side == "top":
            top_pins.append(p)
        else:
            bottom_pins.append(p)

    # Compute box half-height and half-width as exact integer multiples of 2.54 mm.
    max_vert = max(len(left_pins), len(right_pins), 1)
    max_horiz = max(len(top_pins), len(bottom_pins), 1)

    max_left_chars = max((len(p.name) for p in left_pins), default=2)
    max_right_chars = max((len(p.name) for p in right_pins), default=2)

    min_half_w_for_labels = 0.5 * (max_left_chars + max_right_chars + 3) * 1.27
    min_half_w_for_tb = 0.5 * (max_horiz + 1) * INCH_GRID_MM
    half_w = max(5.08, _ceil_grid(max(min_half_w_for_labels, min_half_w_for_tb)))

    min_half_h_for_lr = 0.5 * (max_vert + 1) * INCH_GRID_MM
    half_h = max(5.08, _ceil_grid(min_half_h_for_lr))

    sym = Symbol(name=symbol_name, description=description)

    # Body outline on layer 94 (Symbols)
    sym.wires.extend(
        [
            Wire(x1=-half_w, y1=half_h, x2=half_w, y2=half_h, width=0.254, layer=int(Layer.SYMBOLS)),
            Wire(x1=half_w, y1=half_h, x2=half_w, y2=-half_h, width=0.254, layer=int(Layer.SYMBOLS)),
            Wire(x1=half_w, y1=-half_h, x2=-half_w, y2=-half_h, width=0.254, layer=int(Layer.SYMBOLS)),
            Wire(x1=-half_w, y1=-half_h, x2=-half_w, y2=half_h, width=0.254, layer=int(Layer.SYMBOLS)),
        ]
    )

    def _place_axis_offsets(count: int) -> list[float]:
        """Return ``count`` exact 2.54 mm grid offsets centered near 0."""
        start_idx = -((count - 1) // 2)
        return [round((start_idx + i) * INCH_GRID_MM, 4) for i in range(count)]

    # Left side (top to bottom), pointing right (R0)
    if left_pins:
        ys = list(reversed(_place_axis_offsets(len(left_pins))))
        px = round(-(half_w + INCH_GRID_MM), 4)
        for p, y in zip(left_pins, ys):
            sym.pins.append(
                Pin(name=p.name, x=px, y=y, length="short", direction=p.direction, rot="R0")
            )

    # Right side (top to bottom), pointing left (R180)
    if right_pins:
        ys = list(reversed(_place_axis_offsets(len(right_pins))))
        px = round(half_w + INCH_GRID_MM, 4)
        for p, y in zip(right_pins, ys):
            sym.pins.append(
                Pin(name=p.name, x=px, y=y, length="short", direction=p.direction, rot="R180")
            )

    # Top side (left to right), pointing down (R270)
    if top_pins:
        xs = _place_axis_offsets(len(top_pins))
        py = round(half_h + INCH_GRID_MM, 4)
        for p, x in zip(top_pins, xs):
            sym.pins.append(
                Pin(name=p.name, x=x, y=py, length="short", direction=p.direction, rot="R270")
            )

    # Bottom side (left to right), pointing up (R90)
    if bottom_pins:
        xs = _place_axis_offsets(len(bottom_pins))
        py = round(-(half_h + INCH_GRID_MM), 4)
        for p, x in zip(bottom_pins, xs):
            sym.pins.append(
                Pin(name=p.name, x=x, y=py, length="short", direction=p.direction, rot="R90")
            )

    # >NAME (layer 95) and >VALUE (layer 96) clear of top/bottom pins
    top_clearance = INCH_GRID_MM * (2 if top_pins else 1)
    bot_clearance = INCH_GRID_MM * (2 if bottom_pins else 1)
    sym.texts.append(
        Text(
            value=">NAME",
            x=_snap_grid(-half_w),
            y=round(half_h + top_clearance, 4),
            size=1.778,
            layer=int(Layer.NAMES),
        )
    )
    sym.texts.append(
        Text(
            value=">VALUE",
            x=_snap_grid(-half_w),
            y=round(-(half_h + bot_clearance + 1.778), 4),
            size=1.778,
            layer=int(Layer.VALUES),
        )
    )
    return sym


def build_library_from_part_spec(
    spec: PartSpec,
    *,
    library_name: str = "",
    hand_solder: bool = False,
) -> Library:
    """Assemble a complete, audit-clean :class:`Library` from a :class:`PartSpec`.

    Generates all gate symbols on strict ``0.1"`` grid, all IPC-7351B package
    variants, and a single multi-variant :class:`Deviceset` with verified
    pin-to-pad ``<connects>`` and BOM attributes (``MFG``, ``MPN``, ``PACKAGE``,
    ``DATASHEET``).
    """
    errors = spec.validate()
    if errors:
        raise ValueError("Invalid PartSpec: " + "; ".join(errors))

    lib_name = library_name.strip() or spec.deviceset_name
    lib = Library(name=lib_name, description=spec.description)

    # 1. Group pins by gate (preserving declaration order)
    gates_map: OrderedDict[str, list[PinSpec]] = OrderedDict()
    for pin in spec.pins:
        gates_map.setdefault(pin.gate, []).append(pin)

    multi_gate = len(gates_map) > 1
    gates: list[Gate] = []
    if not gates_map:
        # Zero-pin BOM-only mechanical / mating part symbol
        sym = build_symbol_for_gate(
            spec.deviceset_name, [], description=spec.description
        )
        sym.texts.append(
            Text(
                value="BOM ONLY",
                x=-3.81,
                y=-0.635,
                size=1.27,
                layer=int(Layer.SYMBOLS),
            )
        )
        lib.symbols[sym.name] = sym
        gates.append(Gate(name="G$1", symbol=sym.name, x=0.0, y=0.0))
    else:
        for idx, (gate_name, gate_pins) in enumerate(gates_map.items()):
            sym_name = f"{spec.deviceset_name}_{gate_name}" if multi_gate else spec.deviceset_name
            sym = build_symbol_for_gate(
                sym_name, gate_pins, description=f"{spec.description} (Gate {gate_name})"
            )
            lib.symbols[sym.name] = sym
            gates.append(
                Gate(
                    name=gate_name,
                    symbol=sym.name,
                    x=round(idx * 25.4, 4),
                    y=0.0,
                )
            )

    # 2. Synthesize every package variant and build device connects + technologies
    devices: list[Device] = []
    datasheet_url = spec.datasheets[0].url if spec.datasheets else ""
    effective_variants = list(spec.variants)
    if not effective_variants and spec.is_bom_only:
        effective_variants.append(
            PackageVariantSpec(
                variant_name="",
                package_name="",
                family="bom-only",
                mpn=spec.base_mpn,
            )
        )

    for var in effective_variants:
        if var.family.strip().lower() in BOM_ONLY_FAMILIES:
            attrs: dict[str, Attribute] = {}
            if spec.manufacturer.strip():
                attrs["MFG"] = Attribute(name="MFG", value=spec.manufacturer.strip())
            mpn_val = var.mpn.strip() or spec.base_mpn.strip()
            if mpn_val:
                attrs["MPN"] = Attribute(name="MPN", value=mpn_val)
            attrs["BOM_ONLY"] = Attribute(name="BOM_ONLY", value="YES")
            if datasheet_url:
                attrs["DATASHEET"] = Attribute(name="DATASHEET", value=datasheet_url)
            devices.append(
                Device(
                    name=var.variant_name,
                    package=None,
                    connects=[],
                    technologies={"": Technology(name="", attributes=attrs)},
                )
            )
            continue

        pkg = generate_package_from_variant(var, hand_solder=hand_solder)
        lib.packages[pkg.name] = pkg
        pkg_pads = pkg.pad_names()

        connects: list[Connect] = []
        for pin in spec.pins:
            pad_target = var.pin_map.get(pin.name, pin.number).strip()
            if pin.direction == "nc" and pad_target not in pkg_pads:
                continue
            for pad_tok in pad_target.split():
                if pad_tok not in pkg_pads:
                    raise ValueError(
                        f"Variant '{var.variant_name}' (package '{pkg.name}') maps "
                        f"{pin.gate}.{pin.name} to unknown pad '{pad_tok}'. "
                        f"Available pads: {sorted(pkg_pads)}"
                    )
            connects.append(Connect(gate=pin.gate, pin=pin.name, pad=pad_target))

        attrs: dict[str, Attribute] = {}
        if spec.manufacturer.strip():
            attrs["MFG"] = Attribute(name="MFG", value=spec.manufacturer.strip())
        mpn_val = var.mpn.strip() or spec.base_mpn.strip()
        if mpn_val:
            attrs["MPN"] = Attribute(name="MPN", value=mpn_val)
        attrs["PACKAGE"] = Attribute(name="PACKAGE", value=pkg.name)
        if datasheet_url:
            attrs["DATASHEET"] = Attribute(name="DATASHEET", value=datasheet_url)

        devices.append(
            Device(
                name=var.variant_name,
                package=pkg.name,
                connects=connects,
                technologies={"": Technology(name="", attributes=attrs)},
            )
        )

    lib.devicesets[spec.deviceset_name] = Deviceset(
        name=spec.deviceset_name,
        prefix=spec.prefix,
        uservalue=spec.uservalue,
        description=spec.description,
        gates=gates,
        devices=devices,
    )
    return lib


def materialize_part_spec(
    spec: PartSpec,
    output_dir: str | Path,
    *,
    hand_solder: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Synthesize, emit staged ``.scr``/``.lbr``/SVGs, and self-audit a :class:`PartSpec`.

    Returns a summary dict containing output paths and verification results.
    """
    out_root = Path(output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    lib = build_library_from_part_spec(spec, hand_solder=hand_solder)
    base = spec.deviceset_name

    scr_path = write_script(
        emit_library_script(lib), out_root / f"{base}.scr", overwrite=overwrite
    )
    lbr_path = write_staged_lbr(
        lib, out_root / f"{base}.lbr", overwrite=overwrite
    )

    svg_paths: list[str] = []
    for pkg_name, pkg in sorted(lib.packages.items()):
        p_svg = write_svg(
            render_package_svg(pkg),
            out_root / f"{pkg_name}.pac.svg",
            overwrite=overwrite,
        )
        svg_paths.append(str(p_svg))
    for sym_name, sym in sorted(lib.symbols.items()):
        s_svg = write_svg(
            render_symbol_svg(sym),
            out_root / f"{sym_name}.sym.svg",
            overwrite=overwrite,
        )
        svg_paths.append(str(s_svg))

    # Re-parse the staged .lbr from disk and run strict LibraryAuditor verification.
    parsed_doc = parse_eagle_file(lbr_path)
    report = LibraryAuditor(AuditConfig(require_vector_font=True)).audit_document(
        parsed_doc
    )
    audit_path = out_root / f"{base}_audit.json"
    audit_path.write_text(
        json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8"
    )

    return {
        "deviceset": spec.deviceset_name,
        "packages": sorted(lib.packages.keys()),
        "symbols": sorted(lib.symbols.keys()),
        "scr_path": str(scr_path),
        "staged_lbr_path": str(lbr_path),
        "svg_paths": svg_paths,
        "audit_report_path": str(audit_path),
        "audit_passed": report.passed,
        "audit_errors": report.error_count,
        "audit_warnings": report.warning_count,
    }


def execute_part_job(
    store: JobStore,
    job_id: str,
    output_dir: str | Path,
    *,
    hand_solder: bool = False,
    overwrite: bool = False,
) -> PartAuthoringJob:
    """Execute a ``spec_ready`` :class:`PartAuthoringJob` end-to-end.

    Transitions: ``generating -> verifying -> ready_for_review`` (or ``failed``).
    Records all generated ``.scr``, staged ``.lbr``, SVG previews, and audit
    report artifacts onto the job manifest.
    """
    job = store.get(job_id)
    if job.part_spec is None:
        raise ValueError(
            f"Job '{job_id}' has no attached PartSpec (status={job.status.value}). "
            "Attach a PartSpec first via attach_spec()."
        )

    store.update_status(job_id, JobStatus.GENERATING, note="Synthesizing packages, symbols & deviceset")
    try:
        result = materialize_part_spec(
            job.part_spec,
            output_dir,
            hand_solder=hand_solder,
            overwrite=overwrite,
        )
    except Exception as exc:
        return store.update_status(
            job_id, JobStatus.FAILED, note="Synthesis failed", error=str(exc)
        )

    store.update_status(job_id, JobStatus.VERIFYING, note="Verifying staged .lbr via LibraryAuditor")
    store.add_artifact(
        job_id,
        JobArtifact(
            kind="scr",
            path=result["scr_path"],
            summary=f"Reviewable EAGLE v6 .scr script for {result['deviceset']}",
        ),
    )
    store.add_artifact(
        job_id,
        JobArtifact(
            kind="staged_lbr",
            path=result["staged_lbr_path"],
            summary=f"Isolated staged EAGLE v6.6.0 .lbr for {result['deviceset']}",
        ),
    )
    for svg_p in result["svg_paths"]:
        store.add_artifact(
            job_id,
            JobArtifact(kind="svg_preview", path=svg_p, summary="SVG visual preview"),
        )
    store.add_artifact(
        job_id,
        JobArtifact(
            kind="audit_report",
            path=result["audit_report_path"],
            summary=(
                f"Audit passed={result['audit_passed']} "
                f"(errors={result['audit_errors']}, warnings={result['audit_warnings']})"
            ),
        ),
    )

    if not result["audit_passed"]:
        return store.update_status(
            job_id,
            JobStatus.FAILED,
            note="Staged .lbr failed LibraryAuditor",
            error=f"{result['audit_errors']} audit error(s); see {result['audit_report_path']}",
        )

    return store.update_status(
        job_id,
        JobStatus.READY_FOR_REVIEW,
        note=(
            f"Generated {len(result['packages'])} package(s) and "
            f"{len(result['symbols'])} symbol(s); audit passed with 0 errors"
        ),
    )
