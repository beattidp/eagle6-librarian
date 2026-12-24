"""Decoupled MCP server (``eagle6-librarian-mcp``) for CadSoft EAGLE v6.6.0 libraries.

Exposes all ``eagle6-librarian`` capabilities as structured, JSON-returning MCP
tools — supporting both direct agent workflows and decoupled integration with
``eagle6-capture`` (search/recommend + on-demand Part Authoring Jobs) and
``eagle6-mcp`` (staged inspection and verification).

Compatible with both ``mcp >= 2.0`` (:class:`MCPServer`) and ``mcp 1.x``
(:class:`FastMCP`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
    from mcp.server.mcpserver.exceptions import ToolError as _ToolError
except ImportError:  # pragma: no cover - mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]

    try:
        from mcp.server.fastmcp.exceptions import ToolError as _ToolError  # type: ignore[no-redef]
    except ImportError:
        _ToolError = ValueError  # type: ignore[assignment,misc]

from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.catalog import LibraryCatalog, SearchQuery
from eagle6_librarian.ipc7351 import (
    generate_chip,
    generate_package_from_variant,
)
from eagle6_librarian.jobs import (
    JobStatus,
    JobStore,
    PackageVariantSpec,
    PartJobRequest,
    PartSpec,
)
from eagle6_librarian.kicad_import import import_kicad_mod, import_kicad_sym
from eagle6_librarian.lbr_writer import write_staged_lbr
from eagle6_librarian.lib_ops import (
    NormalizeConfig,
    diff_libraries,
    extract_libraries,
    merge_libraries,
    normalize_library,
)
from eagle6_librarian.datasheet_store import DatasheetStore
from eagle6_librarian.digikey_client import (
    DIGIKEY_ATTRIBUTION,
    DigiKeyAuthError,
    DigiKeyClient,
    DigiKeyConfigError,
    DigiKeyThrottleError,
)
from eagle6_librarian.models import Library
from eagle6_librarian.mouser_client import (
    MOUSER_ATTRIBUTION,
    MouserAuthError,
    MouserClient,
    MouserConfigError,
)
from eagle6_librarian.part_builder import execute_part_job, materialize_part_spec
from eagle6_librarian.parser import parse_eagle_file
from eagle6_librarian.scr_writer import (
    emit_library_script,
    emit_package_script,
    write_script,
)
from eagle6_librarian.svg_preview import render_package_svg, write_svg

DEFAULT_JOBS_DIR = ".eagle6-librarian/jobs"

mcp = _MCPServer("eagle6-librarian")

_mouser_client: Optional[MouserClient] = None
_digikey_client: Optional[DigiKeyClient] = None


def _get_mouser_client() -> MouserClient:
    """Return a module-level singleton so rate limiting spans MCP calls."""
    global _mouser_client
    if _mouser_client is None:
        _mouser_client = MouserClient()
    return _mouser_client


def _get_digikey_client() -> DigiKeyClient:
    """Return a module-level singleton so OAuth2 token and rate limiting span MCP calls."""
    global _digikey_client
    if _digikey_client is None:
        _digikey_client = DigiKeyClient()
    return _digikey_client


def _select_library(path: str, library_name: Optional[str] = None) -> Library:
    doc = parse_eagle_file(path)
    if not doc.libraries:
        raise ValueError(f"No libraries found in '{path}'.")
    if library_name:
        if library_name not in doc.libraries:
            raise ValueError(
                f"Library '{library_name}' not found. Available: {sorted(doc.libraries.keys())}"
            )
        return doc.libraries[library_name]
    if len(doc.libraries) == 1:
        return next(iter(doc.libraries.values()))
    raise ValueError(
        f"Multiple libraries in '{path}' ({sorted(doc.libraries.keys())}); specify library_name."
    )


@mcp.tool()
def audit_library(
    path: str,
    require_bom: bool = False,
    require_vector_font: bool = False,
    silkscreen_clearance_mm: float = 0.15,
    min_annular_ring_mm: float = 0.15,
) -> dict[str, Any]:
    """Read-only audit of an EAGLE v6.6.0 .lbr, .sch, or .brd file for symbol, package, deviceset, and hygiene issues."""
    doc = parse_eagle_file(path)
    config = AuditConfig(
        silkscreen_pad_clearance_mm=silkscreen_clearance_mm,
        min_annular_ring_mm=min_annular_ring_mm,
        require_vector_font=require_vector_font,
        require_bom_attributes=require_bom,
    )
    report = LibraryAuditor(config).audit_document(doc)
    return report.to_dict()


@mcp.tool()
def search_parts(
    paths: list[str],
    query: str = "",
    prefix: Optional[str] = None,
    package: Optional[str] = None,
    package_type: Optional[str] = None,
    min_pins: Optional[int] = None,
    max_pins: Optional[int] = None,
    only_passing: bool = False,
    include_projects: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """Search local EAGLE .lbr libraries by deviceset, MPN, manufacturer, package, prefix, or pin count (audit-ranked)."""
    catalog = LibraryCatalog.from_paths(paths, include_projects=include_projects, audit=True)
    sq = SearchQuery(
        query=query,
        prefix=prefix,
        package=package,
        package_type=package_type,
        min_pins=min_pins,
        max_pins=max_pins,
        only_passing=only_passing,
        limit=limit,
    )
    results = catalog.search(sq)
    return {
        "query": sq.to_dict(),
        "count": len(results),
        "matches": [r.to_dict() for r in results],
        "skipped_files": catalog.skipped_files,
    }


@mcp.tool()
def recommend_parts(
    paths: list[str],
    query: str = "",
    prefix: Optional[str] = None,
    package: Optional[str] = None,
    package_type: Optional[str] = None,
    min_pins: Optional[int] = None,
    max_pins: Optional[int] = None,
    include_projects: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    """Recommend vetted local EAGLE parts for eagle6-capture; sets suggest_create_job=True when no audit-passing match exists."""
    catalog = LibraryCatalog.from_paths(paths, include_projects=include_projects, audit=True)
    sq = SearchQuery(
        query=query,
        prefix=prefix,
        package=package,
        package_type=package_type,
        min_pins=min_pins,
        max_pins=max_pins,
        only_passing=False,
        limit=limit,
    )
    return catalog.recommend(sq)


@mcp.tool()
def create_part_job(
    query: str,
    mpn: str = "",
    manufacturer: str = "",
    prefix: str = "",
    preferred_packages: Optional[list[str]] = None,
    target_library: str = "",
    requester: str = "eagle6-capture",
    datasheet_url: str = "",
    notes: str = "",
    jobs_dir: str = DEFAULT_JOBS_DIR,
) -> dict[str, Any]:
    """Create a queued Part Authoring Job when a requested symbol/footprint does not yet exist in local libraries."""
    store = JobStore(jobs_dir)
    req = PartJobRequest(
        query=query,
        mpn=mpn,
        manufacturer=manufacturer,
        prefix=prefix,
        preferred_packages=tuple(preferred_packages or ()),
        target_library=target_library,
        requester=requester,
        datasheet_url=datasheet_url,
        notes=notes,
    )
    return store.create(req).to_dict()


@mcp.tool()
def list_part_jobs(
    status: Optional[str] = None,
    jobs_dir: str = DEFAULT_JOBS_DIR,
) -> dict[str, Any]:
    """List persisted Part Authoring Jobs, optionally filtered by lifecycle status."""
    store = JobStore(jobs_dir)
    status_filter = JobStatus(status) if status else None
    jobs = store.list(status=status_filter)
    return {"count": len(jobs), "jobs": [j.to_dict() for j in jobs]}


@mcp.tool()
def get_part_job(
    job_id: str,
    jobs_dir: str = DEFAULT_JOBS_DIR,
) -> dict[str, Any]:
    """Inspect a single Part Authoring Job manifest by job_id."""
    return JobStore(jobs_dir).get(job_id).to_dict()


@mcp.tool()
def attach_part_spec(
    job_id: str,
    part_spec: dict[str, Any],
    note: str = "",
    jobs_dir: str = DEFAULT_JOBS_DIR,
) -> dict[str, Any]:
    """Validate and attach a declarative PartSpec dict to a Part Authoring Job, advancing it to spec_ready."""
    spec = PartSpec.from_dict(part_spec)
    return JobStore(jobs_dir).attach_spec(job_id, spec, note=note).to_dict()


@mcp.tool()
def run_part_job(
    job_id: str,
    output_dir: str,
    hand_solder: bool = False,
    overwrite: bool = False,
    jobs_dir: str = DEFAULT_JOBS_DIR,
) -> dict[str, Any]:
    """Execute a spec_ready Part Authoring Job: synthesize .scr, staged .lbr, SVG previews, and audit report."""
    store = JobStore(jobs_dir)
    return execute_part_job(
        store, job_id, output_dir, hand_solder=hand_solder, overwrite=overwrite
    ).to_dict()


@mcp.tool()
def generate_package(
    family: str,
    name: str,
    dimensions_mm: Optional[dict[str, float]] = None,
    preset: Optional[str] = None,
    density: str = "N",
    hand_solder: bool = False,
    output_scr: Optional[str] = None,
    preview_svg: Optional[str] = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate an IPC-7351B/IPC-2222 EAGLE v6 package, self-audit it, and optionally write .scr and SVG preview.

    Supported families and canonical ``dimensions_mm`` keys:
      - ``chip``: ``preset`` (e.g. "0805") or ``body_l, body_w, term_l``
      - ``soic`` / ``sop`` / ``ssop`` / ``tssop`` / ``msop``: ``pin_count, pitch, span, body_w, body_l`` (optional ``lead_w, lead_l``)
      - ``qfp`` / ``lqfp`` / ``tqfp``: ``pin_count, pitch, body_w`` (optional ``span_x/span, span_y, body_l, lead_w, lead_l``)
      - ``qfn`` / ``dfn``: ``pin_count, pitch, body_w`` (optional ``body_l, lead_w, lead_l, ep_w, ep_l``)
      - ``sot`` / ``sot23`` / ``sc70``: optional ``pin_count, pitch, span, body_w, body_l, lead_w, lead_l``
      - ``dip``: ``pin_count`` (optional ``pitch, row_spacing, drill, pad_diameter``)
      - ``header``: ``pins_per_row`` (optional ``rows, pitch, drill, pad_diameter``)
    Common long-form aliases (e.g. ``body_length``, ``body_width``, ``lead_span``, ``lead_length``, ``lead_width``) are also accepted.
    """
    try:
        if family.strip().lower() == "chip" and preset:
            pkg = generate_chip(name, preset=preset, density=density, hand_solder=hand_solder)
        else:
            variant = PackageVariantSpec(
                variant_name="",
                package_name=name,
                family=family,
                ipc_density=density,
                dimensions_mm=dict(dimensions_mm or {}),
            )
            pkg = generate_package_from_variant(variant, hand_solder=hand_solder)

        findings = LibraryAuditor(AuditConfig(require_vector_font=True)).audit_library(
            Library(name="generated", packages={pkg.name: pkg}), check_hygiene=False
        )
        script = emit_package_script(pkg)
        scr_path = str(write_script(script, output_scr, overwrite=overwrite)) if output_scr else None
        svg_path = (
            str(write_svg(render_package_svg(pkg), preview_svg, overwrite=overwrite))
            if preview_svg
            else None
        )
    except (ValueError, KeyError, FileExistsError) as exc:
        raise _ToolError(str(exc)) from exc
    return {
        "package": pkg.name,
        "family": family,
        "smd_count": len(pkg.smds),
        "pad_count": len(pkg.pads),
        "audit_findings": len(findings),
        "scr_path": scr_path,
        "svg_path": svg_path,
        "script": script if scr_path is None else None,
    }


@mcp.tool()
def generate_part(
    part_spec: dict[str, Any],
    output_dir: str,
    hand_solder: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Synthesize a multi-gate symbol, IPC-7351B packages, and multi-variant deviceset directly from a PartSpec dict.

    Accepts flat top-level ``pins`` or nested ``gates: [{"name": "G$1", "pins": [...]}]``.
    For non-soldered / mechanical BOM-only parts (heat sinks, mating connectors, hardware),
    set ``bom_only: true`` or use a variant with ``family: "bom-only"`` (empty ``pins`` and
    empty ``package_name`` are allowed).
    """
    try:
        spec = PartSpec.from_dict(part_spec)
        return materialize_part_spec(
            spec, output_dir, hand_solder=hand_solder, overwrite=overwrite
        )
    except (ValueError, KeyError, FileExistsError) as exc:
        raise _ToolError(str(exc)) from exc


@mcp.tool()
def extract_project_libraries(
    source_path: str,
    output_dir: str,
    library_names: Optional[list[str]] = None,
    devicesets: Optional[list[str]] = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Harvest embedded libraries from a .sch/.brd (or selective devicesets from a .lbr) into isolated staged .lbr files."""
    return extract_libraries(
        source_path,
        output_dir,
        library_names=library_names,
        devicesets=devicesets,
        overwrite=overwrite,
    )


@mcp.tool()
def merge_library_items(
    base_path: str,
    donor_path: str,
    output_path: str,
    donor_library: Optional[str] = None,
    devicesets: Optional[list[str]] = None,
    packages: Optional[list[str]] = None,
    symbols: Optional[list[str]] = None,
    on_conflict: str = "skip",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Merge or cherry-pick devicesets/packages/symbols from donor into base and write to an isolated .lbr or .scr."""
    base_lib = _select_library(base_path)
    donor_lib = _select_library(donor_path, donor_library)
    merged, actions = merge_libraries(
        base_lib,
        donor_lib,
        devicesets=devicesets,
        packages=packages,
        symbols=symbols,
        on_conflict=on_conflict,  # type: ignore[arg-type]
    )
    out = Path(output_path)
    if out.suffix.lower() == ".lbr":
        dest = write_staged_lbr(merged, out, overwrite=overwrite)
    else:
        dest = write_script(emit_library_script(merged), out, overwrite=overwrite)
    return {"output": str(dest), "actions": actions}


@mcp.tool()
def diff_library_files(
    left_path: str,
    right_path: str,
    left_library: Optional[str] = None,
    right_library: Optional[str] = None,
) -> dict[str, Any]:
    """Compare two EAGLE libraries (e.g. embedded project .sch vs master .lbr) for package/symbol/deviceset drift."""
    left_lib = _select_library(left_path, left_library)
    right_lib = _select_library(right_path, right_library)
    return diff_libraries(left_lib, right_lib).to_dict()


@mcp.tool()
def normalize_library_file(
    source_path: str,
    output_path: str,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Normalize house-style silkscreen widths, vector text, and missing courtyards into a reviewable .scr or staged .lbr."""
    src_lib = _select_library(source_path)
    norm_lib, changes = normalize_library(src_lib, config=NormalizeConfig())
    out = Path(output_path)
    if out.suffix.lower() == ".lbr":
        dest = write_staged_lbr(norm_lib, out, overwrite=overwrite)
    else:
        dest = write_script(emit_library_script(norm_lib), out, overwrite=overwrite)
    return {"output": str(dest), "change_count": len(changes), "changes": changes}


@mcp.tool()
def import_kicad_file(
    source_path: str,
    output_path: str,
    package_name: Optional[str] = None,
    preview_svg: Optional[str] = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Import a KiCad .kicad_mod footprint or .kicad_sym symbol library into an EAGLE v6 .scr or staged .lbr."""
    src = Path(source_path).expanduser().resolve()
    suffix = src.suffix.lower()
    lib = Library(name=src.stem)
    svg_path: Optional[str] = None

    if suffix == ".kicad_mod":
        pkg = import_kicad_mod(src, package_name=package_name)
        lib.packages[pkg.name] = pkg
        if preview_svg:
            svg_path = str(write_svg(render_package_svg(pkg), preview_svg, overwrite=overwrite))
    elif suffix == ".kicad_sym":
        for sym in import_kicad_sym(src):
            lib.symbols[sym.name] = sym
    else:
        raise ValueError(
            f"Unsupported KiCad extension '{suffix}' (expected .kicad_mod or .kicad_sym)."
        )

    out = Path(output_path)
    if out.suffix.lower() == ".lbr":
        dest = write_staged_lbr(lib, out, overwrite=overwrite)
    else:
        dest = write_script(emit_library_script(lib), out, overwrite=overwrite)

    return {
        "source": str(src),
        "output": str(dest),
        "packages": sorted(lib.packages.keys()),
        "symbols": sorted(lib.symbols.keys()),
        "svg_preview": svg_path,
    }


@mcp.tool()
def get_mouser_status(verify_live: bool = False) -> dict[str, Any]:
    """Check whether Mouser API features are enabled, missing a key, or disabled due to an invalid key."""
    return _get_mouser_client().check_status(verify_live=verify_live).to_dict()


@mcp.tool()
def search_mouser_parts(
    query: str,
    mode: str = "keyword",
    manufacturer: Optional[str] = None,
    in_stock_only: bool = True,
    rohs_only: bool = False,
    exact: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    """Live, ephemeral Mouser Search API lookup (ToS-compliant: never cached or stored on disk)."""
    client = _get_mouser_client()

    def _disabled_payload(status: str, warning: Optional[str]) -> dict[str, Any]:
        return {
            "enabled": False,
            "status": status,
            "warning": warning,
            "query": query,
            "mode": mode,
            "manufacturer": manufacturer,
            "total_results": 0,
            "returned_count": 0,
            "parts": [],
            "attribution": MOUSER_ATTRIBUTION,
            "source": "Mouser Electronics",
            "ephemeral_only": True,
        }

    st = client.check_status(verify_live=False)
    if not st.enabled:
        return _disabled_payload(st.status, st.warning)

    try:
        response = client.search(
            query,
            mode=mode,
            manufacturer=manufacturer,
            in_stock_only=in_stock_only,
            rohs_only=rohs_only,
            exact=exact,
            limit=limit,
        )
    except (MouserConfigError, MouserAuthError):
        st_after = client.check_status(verify_live=False)
        return _disabled_payload(st_after.status, st_after.warning)

    payload = response.to_dict()
    payload["enabled"] = True
    return payload


@mcp.tool()
def store_part_reference(
    mpn: str,
    manufacturer: str = "",
    doc_kind: str = "datasheet",
    url: Optional[str] = None,
    local_path: Optional[str] = None,
    notes: str = "",
    store_dir: Optional[str] = None,
) -> dict[str, Any]:
    """Persist a manufacturer datasheet or mechanical drawing (from URL or local file) in the reference vault."""
    has_url = bool(url and url.strip())
    has_file = bool(local_path and local_path.strip())
    if has_url == has_file:
        raise ValueError("Provide exactly one of 'url' or 'local_path'.")
    store = DatasheetStore(store_dir)
    if has_url:
        doc = store.store_from_url(
            str(url), mpn=mpn, manufacturer=manufacturer, doc_kind=doc_kind, notes=notes
        )
    else:
        doc = store.store_from_file(
            str(local_path), mpn=mpn, manufacturer=manufacturer, doc_kind=doc_kind, notes=notes
        )
    return {
        "document": doc.to_dict(),
        "datasheet_source": doc.to_datasheet_source_dict(),
    }


@mcp.tool()
def list_part_references(
    mpn: Optional[str] = None,
    manufacturer: Optional[str] = None,
    doc_kind: Optional[str] = None,
    store_dir: Optional[str] = None,
) -> dict[str, Any]:
    """List stored manufacturer datasheets and mechanical drawings from the persistent reference vault."""
    store = DatasheetStore(store_dir)
    docs = store.list_documents(mpn=mpn, manufacturer=manufacturer, doc_kind=doc_kind)
    return {
        "store_dir": str(store.root),
        "count": len(docs),
        "documents": [d.to_dict() for d in docs],
    }


@mcp.tool()
def get_digikey_status(verify_live: bool = False) -> dict[str, Any]:
    """Check whether DigiKey API features are enabled, missing credentials, invalid, or throttled."""
    return _get_digikey_client().check_status(verify_live=verify_live).to_dict()


@mcp.tool()
def search_digikey_parts(
    query: str,
    limit: int = 10,
    in_stock_only: bool = True,
    exclude_marketplace: bool = True,
) -> dict[str, Any]:
    """Live, ephemeral DigiKey ProductSearch v4 lookup (never cached or persisted)."""
    client = _get_digikey_client()

    def _disabled_payload(status: str, warning: Optional[str]) -> dict[str, Any]:
        return {
            "enabled": False,
            "status": status,
            "warning": warning,
            "query": query,
            "total_results": 0,
            "returned_count": 0,
            "parts": [],
            "attribution": DIGIKEY_ATTRIBUTION,
            "source": "DigiKey",
            "ephemeral_only": True,
        }

    st = client.check_status(verify_live=False)
    if not st.enabled:
        return _disabled_payload(st.status, st.warning)

    try:
        response = client.search_keyword(
            query,
            limit=limit,
            in_stock_only=in_stock_only,
            exclude_marketplace=exclude_marketplace,
        )
    except (DigiKeyConfigError, DigiKeyAuthError, DigiKeyThrottleError):
        st_after = client.check_status(verify_live=False)
        return _disabled_payload(st_after.status, st_after.warning)

    payload = response.to_dict()
    payload["enabled"] = True
    return payload


@mcp.tool()
def get_digikey_product_details(product_number: str) -> dict[str, Any]:
    """Fetch expanded parametric details for a single part from DigiKey ProductSearch v4."""
    client = _get_digikey_client()
    st = client.check_status(verify_live=False)
    if not st.enabled:
        return {"enabled": False, "status": st.status, "warning": st.warning, "part": None}
    try:
        payload = client.get_product_details(product_number)
    except (DigiKeyConfigError, DigiKeyAuthError, DigiKeyThrottleError):
        st_after = client.check_status(verify_live=False)
        return {"enabled": False, "status": st_after.status, "warning": st_after.warning, "part": None}
    payload["enabled"] = True
    return payload


@mcp.tool()
def get_digikey_media(product_number: str) -> dict[str, Any]:
    """Fetch datasheet/photo/media links for a part from DigiKey ProductSearch v4."""
    client = _get_digikey_client()
    st = client.check_status(verify_live=False)
    if not st.enabled:
        return {"enabled": False, "status": st.status, "warning": st.warning, "media": []}
    try:
        payload = client.get_product_media(product_number)
    except (DigiKeyConfigError, DigiKeyAuthError, DigiKeyThrottleError):
        st_after = client.check_status(verify_live=False)
        return {"enabled": False, "status": st_after.status, "warning": st_after.warning, "media": []}
    payload["enabled"] = True
    return payload


@mcp.tool()
def get_digikey_substitutions(product_number: str) -> dict[str, Any]:
    """Fetch active replacement/substitution suggestions for a part from DigiKey v4."""
    client = _get_digikey_client()
    st = client.check_status(verify_live=False)
    if not st.enabled:
        return {"enabled": False, "status": st.status, "warning": st.warning, "substitutions": []}
    try:
        payload = client.get_substitutions(product_number)
    except (DigiKeyConfigError, DigiKeyAuthError, DigiKeyThrottleError):
        st_after = client.check_status(verify_live=False)
        return {"enabled": False, "status": st_after.status, "warning": st_after.warning, "substitutions": []}
    payload["enabled"] = True
    return payload


def main() -> None:
    """Entry point for the ``eagle6-librarian-mcp`` stdio MCP server."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
