"""Command-line interface for ``eagle6-librarian``.

Provides read-only library auditing, EAGLE v6.6.0 ``.scr`` script export,
local library search/recommendation, and Part Authoring Job management for
``eagle6-capture`` integration.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Optional, Sequence

from eagle6_librarian import __version__
from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.catalog import LibraryCatalog, SearchQuery
from eagle6_librarian.ipc7351 import (
    CHIP_PRESETS_MM,
    generate_chip,
    generate_dip,
    generate_header,
    generate_qfn,
    generate_qfp,
    generate_soic,
    generate_sot,
)
from eagle6_librarian.jobs import (
    JobStatus,
    JobStore,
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
from eagle6_librarian.datasheet_store import DatasheetStore, VALID_DOC_KINDS
from eagle6_librarian.digikey_client import DigiKeyClient, DigiKeyError
from eagle6_librarian.models import Library
from eagle6_librarian.mouser_client import MouserClient, MouserError
from eagle6_librarian.part_builder import (
    execute_part_job,
    materialize_part_spec,
)
from eagle6_librarian.parser import (
    EagleParseError,
    LegacyBinaryEagleError,
    parse_eagle_file,
)
from eagle6_librarian.scr_writer import emit_library_script, emit_package_script, write_script
from eagle6_librarian.svg_preview import render_package_svg, write_svg

DEFAULT_JOBS_DIR = Path(".eagle6-librarian") / "jobs"


def _add_search_filter_args(cmd: argparse.ArgumentParser) -> None:
    cmd.add_argument(
        "paths",
        nargs="+",
        type=Path,
        help="One or more .lbr files, library directories, or a saved JSON index (--from-index).",
    )
    cmd.add_argument(
        "--from-index",
        action="store_true",
        help="Treat the first path as a previously saved JSON catalog index.",
    )
    cmd.add_argument(
        "-q",
        "--query",
        type=str,
        default="",
        help="Free-text search tokens (deviceset, MPN, MFG, package, description).",
    )
    cmd.add_argument("--prefix", type=str, default=None, help="Filter by designator prefix (e.g. R, U).")
    cmd.add_argument("--package", type=str, default=None, help="Filter by package name substring (e.g. SOIC, 0805).")
    cmd.add_argument(
        "--package-type",
        choices=("smd", "tht", "mixed", "none"),
        default=None,
        help="Filter by package mounting type.",
    )
    cmd.add_argument("--min-pins", type=int, default=None, help="Minimum symbol pin count.")
    cmd.add_argument("--max-pins", type=int, default=None, help="Maximum symbol pin count.")
    cmd.add_argument(
        "--only-passing",
        action="store_true",
        help="Exclude parts that have audit errors.",
    )
    cmd.add_argument(
        "--no-audit",
        action="store_true",
        help="Skip running LibraryAuditor during live indexing (faster for huge trees).",
    )
    cmd.add_argument(
        "--include-projects",
        action="store_true",
        help="Also scan embedded libraries inside .sch/.brd files.",
    )
    cmd.add_argument("--limit", type=int, default=20, help="Maximum matches to return (default: 20).")
    cmd.add_argument("--save-index", type=Path, default=None, help="Save scanned catalog index to a JSON file.")
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eagle6-librarian",
        description=(
            "CadSoft EAGLE v6.6.0 library auditing, search/recommendation, "
            "part-job management, and authoring toolkit."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # -- audit subcommand ----------------------------------------------------
    audit_cmd = subparsers.add_parser(
        "audit",
        help="Audit an EAGLE v6.6.0 .lbr, .sch, or .brd file (read-only).",
    )
    audit_cmd.add_argument(
        "path",
        type=Path,
        help="Path to the .lbr, .sch, or .brd file to audit.",
    )
    audit_cmd.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit structured JSON report instead of human-readable text.",
    )
    audit_cmd.add_argument(
        "--strict",
        action="store_true",
        help="Return non-zero exit code on warnings as well as errors.",
    )
    audit_cmd.add_argument(
        "--require-bom",
        action="store_true",
        help="Warn if device technologies are missing MFG/MPN BOM attributes.",
    )
    audit_cmd.add_argument(
        "--require-vector-font",
        action="store_true",
        help="Warn if >NAME/>VALUE package text does not use vector font.",
    )
    audit_cmd.add_argument(
        "--silkscreen-clearance",
        type=float,
        default=0.15,
        help="Minimum tPlace silkscreen-to-copper clearance in mm (default: 0.15).",
    )
    audit_cmd.add_argument(
        "--min-annular-ring",
        type=float,
        default=0.15,
        help="Minimum THT pad annular ring in mm when diameter is explicit (default: 0.15).",
    )

    # -- emit-scr subcommand -------------------------------------------------
    scr_cmd = subparsers.add_parser(
        "emit-scr",
        help="Export a library (or selected items) as a human-reviewable EAGLE v6 .scr script.",
    )
    scr_cmd.add_argument(
        "path",
        type=Path,
        help="Path to the source .lbr, .sch, or .brd file.",
    )
    scr_cmd.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Destination .scr path (prints to stdout if omitted).",
    )
    scr_cmd.add_argument(
        "--library",
        type=str,
        default=None,
        help="Library name to export (required when source has multiple embedded libraries).",
    )
    scr_cmd.add_argument(
        "--package",
        action="append",
        dest="packages",
        default=None,
        help="Export only the named package(s) (repeatable).",
    )
    scr_cmd.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        default=None,
        help="Export only the named symbol(s) (repeatable).",
    )
    scr_cmd.add_argument(
        "--deviceset",
        action="append",
        dest="devicesets",
        default=None,
        help="Export only the named deviceset(s) (repeatable).",
    )
    scr_cmd.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite the destination .scr file if it already exists.",
    )

    # -- search & recommend subcommands --------------------------------------
    search_cmd = subparsers.add_parser(
        "search",
        help="Search local EAGLE .lbr libraries by deviceset, MPN, package, or pins.",
    )
    _add_search_filter_args(search_cmd)

    rec_cmd = subparsers.add_parser(
        "recommend",
        help="Recommend vetted local parts (signals suggest_create_job if none pass).",
    )
    _add_search_filter_args(rec_cmd)

    # -- job subcommand group ------------------------------------------------
    job_cmd = subparsers.add_parser(
        "job",
        help="Manage on-demand Part Authoring Jobs (used by eagle6-capture).",
    )
    job_sub = job_cmd.add_subparsers(dest="job_action", required=True)

    job_create = job_sub.add_parser("create", help="Create a new queued Part Authoring Job.")
    job_create.add_argument("-q", "--query", type=str, default="", help="Functional description or part query.")
    job_create.add_argument("--mpn", type=str, default="", help="Target manufacturer part number (MPN).")
    job_create.add_argument("--mfg", type=str, default="", help="Manufacturer name.")
    job_create.add_argument("--prefix", type=str, default="", help="Desired reference designator prefix (e.g. U, R).")
    job_create.add_argument(
        "--package",
        action="append",
        dest="preferred_packages",
        default=[],
        help="Preferred package variant(s) (repeatable, e.g. --package SOIC8 --package TSSOP8).",
    )
    job_create.add_argument("--target-library", type=str, default="", help="Optional target house library name.")
    job_create.add_argument("--requester", type=str, default="eagle6-capture", help="Requester tool or user name.")
    job_create.add_argument("--datasheet-url", type=str, default="", help="Optional datasheet URL.")
    job_create.add_argument("--notes", type=str, default="", help="Additional authoring notes.")
    job_create.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR, help="Job manifest store directory.")
    job_create.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    job_list = job_sub.add_parser("list", help="List persisted Part Authoring Jobs.")
    job_list.add_argument(
        "--status",
        choices=[s.value for s in JobStatus],
        default=None,
        help="Filter jobs by lifecycle status.",
    )
    job_list.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR, help="Job manifest store directory.")
    job_list.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    job_status = job_sub.add_parser("status", help="Inspect a single Part Authoring Job manifest.")
    job_status.add_argument("job_id", type=str, help="Job identifier (e.g. job-20261128-a1b2c3d4).")
    job_status.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR, help="Job manifest store directory.")
    job_status.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    job_attach = job_sub.add_parser(
        "attach-spec",
        help="Validate and attach a declarative PartSpec JSON file to a job (advances to spec_ready).",
    )
    job_attach.add_argument("job_id", type=str, help="Job identifier.")
    job_attach.add_argument("spec_path", type=Path, help="Path to PartSpec JSON file.")
    job_attach.add_argument("--note", type=str, default="", help="Optional transition note.")
    job_attach.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR, help="Job manifest store directory.")
    job_attach.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    job_run = job_sub.add_parser(
        "run",
        help="Execute a spec_ready Part Authoring Job (synthesizes .scr, staged .lbr, SVGs, and audit report).",
    )
    job_run.add_argument("job_id", type=str, help="Job identifier.")
    job_run.add_argument("-o", "--output-dir", required=True, type=Path, help="Isolated staging output directory.")
    job_run.add_argument("--hand-solder", action="store_true", help="Extend toe fillets for hand soldering.")
    job_run.add_argument("--overwrite", action="store_true", help="Overwrite existing staged outputs.")
    job_run.add_argument("--jobs-dir", type=Path, default=DEFAULT_JOBS_DIR, help="Job manifest store directory.")
    job_run.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    # -- gen-part subcommand -------------------------------------------------
    part_cmd = subparsers.add_parser(
        "gen-part",
        help="Synthesize a multi-gate symbol, IPC-7351B packages, and multi-variant deviceset from a PartSpec JSON.",
    )
    part_cmd.add_argument("spec_path", type=Path, help="Path to declarative PartSpec JSON file.")
    part_cmd.add_argument("-o", "--output-dir", required=True, type=Path, help="Isolated staging output directory.")
    part_cmd.add_argument("--hand-solder", action="store_true", help="Extend toe fillets for hand soldering.")
    part_cmd.add_argument("--overwrite", action="store_true", help="Overwrite existing staged outputs.")
    part_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    # -- gen-package subcommand ----------------------------------------------
    pkg_cmd = subparsers.add_parser(
        "gen-package",
        help="Generate an IPC-7351B / IPC-2222 EAGLE v6 package .scr script and optional SVG preview.",
    )
    pkg_cmd.add_argument(
        "--family",
        required=True,
        choices=("chip", "soic", "tssop", "qfp", "qfn", "dfn", "sot", "dip", "header"),
        help="Footprint family to synthesize.",
    )
    pkg_cmd.add_argument("--name", required=True, type=str, help="EAGLE package name (e.g. R0805, SOIC8).")
    pkg_cmd.add_argument(
        "--preset",
        choices=sorted(CHIP_PRESETS_MM.keys()),
        default=None,
        help="Standard imperial chip preset (for --family chip).",
    )
    pkg_cmd.add_argument("--pins", type=int, default=None, help="Total pin count (or pins per row for header).")
    pkg_cmd.add_argument("--rows", type=int, default=1, help="Number of rows (1 or 2, for --family header).")
    pkg_cmd.add_argument("--pitch", type=float, default=None, help="Pin pitch in mm.")
    pkg_cmd.add_argument("--span", type=float, default=None, help="Lead-tip-to-lead-tip span in mm.")
    pkg_cmd.add_argument("--body-w", type=float, default=None, help="Component body width in mm.")
    pkg_cmd.add_argument("--body-l", type=float, default=None, help="Component body length in mm.")
    pkg_cmd.add_argument("--term-l", type=float, default=None, help="Chip termination length in mm.")
    pkg_cmd.add_argument("--lead-w", type=float, default=None, help="Lead width in mm.")
    pkg_cmd.add_argument("--lead-l", type=float, default=None, help="Lead length in mm.")
    pkg_cmd.add_argument("--ep-w", type=float, default=0.0, help="Exposed thermal pad width in mm (QFN/DFN).")
    pkg_cmd.add_argument("--ep-l", type=float, default=0.0, help="Exposed thermal pad length in mm (QFN/DFN).")
    pkg_cmd.add_argument("--row-spacing", type=float, default=7.62, help="DIP row-to-row spacing in mm.")
    pkg_cmd.add_argument("--drill", type=float, default=None, help="THT drill diameter in mm.")
    pkg_cmd.add_argument("--density", choices=("M", "N", "L"), default="N", help="IPC-7351B density level.")
    pkg_cmd.add_argument("--hand-solder", action="store_true", help="Extend toe fillets for hand soldering.")
    pkg_cmd.add_argument("-o", "--output", type=Path, default=None, help="Destination .scr file path.")
    pkg_cmd.add_argument("--preview", type=Path, default=None, help="Optional destination .svg preview path.")
    pkg_cmd.add_argument("--overwrite", action="store_true", help="Overwrite existing .scr/.svg output files.")
    pkg_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    # -- extract subcommand --------------------------------------------------
    ext_cmd = subparsers.add_parser(
        "extract",
        help="Harvest standalone staged .lbr file(s) from a .sch, .brd, or .lbr source.",
    )
    ext_cmd.add_argument("source", type=Path, help="Source .sch, .brd, or .lbr file.")
    ext_cmd.add_argument("-o", "--output-dir", required=True, type=Path, help="Isolated output directory.")
    ext_cmd.add_argument("--library", action="append", dest="libraries", default=None, help="Library name(s) to extract.")
    ext_cmd.add_argument("--deviceset", action="append", dest="devicesets", default=None, help="Deviceset(s) to extract.")
    ext_cmd.add_argument("--overwrite", action="store_true", help="Overwrite existing staged .lbr files.")
    ext_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    # -- merge subcommand ----------------------------------------------------
    merge_cmd = subparsers.add_parser(
        "merge",
        help="Merge or cherry-pick devicesets/packages/symbols from donor into base (staged output).",
    )
    merge_cmd.add_argument("base", type=Path, help="Base .lbr file (read-only).")
    merge_cmd.add_argument("donor", type=Path, help="Donor .lbr/.sch/.brd file (read-only).")
    merge_cmd.add_argument("-o", "--output", required=True, type=Path, help="Staged destination .lbr or .scr path.")
    merge_cmd.add_argument("--donor-library", type=str, default=None, help="Donor library name if donor has multiple.")
    merge_cmd.add_argument("--deviceset", action="append", dest="devicesets", default=None, help="Cherry-pick deviceset(s).")
    merge_cmd.add_argument("--package", action="append", dest="packages", default=None, help="Cherry-pick package(s).")
    merge_cmd.add_argument("--symbol", action="append", dest="symbols", default=None, help="Cherry-pick symbol(s).")
    merge_cmd.add_argument("--on-conflict", choices=("skip", "rename", "replace"), default="skip")
    merge_cmd.add_argument("--overwrite", action="store_true", help="Overwrite destination if it exists.")
    merge_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    # -- diff subcommand -----------------------------------------------------
    diff_cmd = subparsers.add_parser(
        "diff",
        help="Compare two EAGLE libraries (e.g. embedded project .sch vs master .lbr) for drift.",
    )
    diff_cmd.add_argument("left", type=Path, help="Left .lbr/.sch/.brd file.")
    diff_cmd.add_argument("right", type=Path, help="Right .lbr/.sch/.brd file.")
    diff_cmd.add_argument("--left-library", type=str, default=None, help="Library name in left document.")
    diff_cmd.add_argument("--right-library", type=str, default=None, help="Library name in right document.")
    diff_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON diff report.")

    # -- normalize subcommand ------------------------------------------------
    norm_cmd = subparsers.add_parser(
        "normalize",
        help="Normalize house-style silkscreen width, vector text, and missing courtyards (.scr or staged .lbr).",
    )
    norm_cmd.add_argument("source", type=Path, help="Source .lbr file (read-only).")
    norm_cmd.add_argument("-o", "--output", required=True, type=Path, help="Destination .scr or staged .lbr path.")
    norm_cmd.add_argument("--overwrite", action="store_true", help="Overwrite destination if it exists.")
    norm_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    # -- import-kicad subcommand ---------------------------------------------
    kc_cmd = subparsers.add_parser(
        "import-kicad",
        help="Import a KiCad .kicad_mod footprint or .kicad_sym symbol library into EAGLE v6 .scr or staged .lbr.",
    )
    kc_cmd.add_argument("source", type=Path, help="Path to .kicad_mod or .kicad_sym file.")
    kc_cmd.add_argument("-o", "--output", required=True, type=Path, help="Destination .scr or staged .lbr path.")
    kc_cmd.add_argument("--name", type=str, default=None, help="Override imported package name (for .kicad_mod).")
    kc_cmd.add_argument("--preview", type=Path, default=None, help="Optional SVG preview path (for .kicad_mod).")
    kc_cmd.add_argument("--overwrite", action="store_true", help="Overwrite destination if it exists.")
    kc_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary.")

    # -- mouser-status subcommand --------------------------------------------
    mstatus_cmd = subparsers.add_parser(
        "mouser-status",
        help="Check whether ~/.mouser-api-key is configured and working.",
    )
    mstatus_cmd.add_argument(
        "--verify",
        action="store_true",
        help="Perform a live ephemeral probe against the Mouser Search API.",
    )
    mstatus_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    # -- mouser-search subcommand --------------------------------------------
    mouser_cmd = subparsers.add_parser(
        "mouser-search",
        help="Live ephemeral Mouser Search API lookup (reads ~/.mouser-api-key).",
    )
    mouser_cmd.add_argument("query", type=str, help="Keyword or part number to search.")
    mouser_cmd.add_argument(
        "--mode",
        choices=("keyword", "partnumber"),
        default="keyword",
        help="Search mode (default: keyword).",
    )
    mouser_cmd.add_argument("--mfg", type=str, default=None, help="Filter by manufacturer name.")
    mouser_cmd.add_argument("--all-stock", action="store_true", help="Include out-of-stock parts.")
    mouser_cmd.add_argument("--rohs", action="store_true", help="Filter to RoHS-compliant parts.")
    mouser_cmd.add_argument("--exact", action="store_true", help="Exact match for partnumber mode.")
    mouser_cmd.add_argument("--limit", type=int, default=10, help="Max results (1-50, default: 10).")
    mouser_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    # -- digikey subcommands -------------------------------------------------
    dk_status_cmd = subparsers.add_parser(
        "digikey-status",
        help="Check whether ~/.digikey-api-key (CLIENT_ID:CLIENT_SECRET) is configured and working.",
    )
    dk_status_cmd.add_argument(
        "--verify",
        action="store_true",
        help="Validate credentials live via DigiKey OAuth2 client_credentials.",
    )
    dk_status_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    dk_search_cmd = subparsers.add_parser(
        "digikey-search",
        help="Live ephemeral DigiKey ProductSearch v4 lookup.",
    )
    dk_search_cmd.add_argument("query", type=str, help="Keyword or part number.")
    dk_search_cmd.add_argument("--limit", type=int, default=10, help="Max results (1-50, default: 10).")
    dk_search_cmd.add_argument("--all-stock", action="store_true", help="Include out-of-stock parts.")
    dk_search_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    dk_details_cmd = subparsers.add_parser(
        "digikey-details",
        help="Fetch expanded parametric details for a single part from DigiKey v4.",
    )
    dk_details_cmd.add_argument("product_number", type=str, help="MPN or DigiKey part number.")
    dk_details_cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    # -- ref subcommand group (persistent datasheet/drawing vault) -----------
    ref_cmd = subparsers.add_parser(
        "ref",
        help="Manage the persistent manufacturer datasheet & mechanical drawing vault.",
    )
    ref_sub = ref_cmd.add_subparsers(dest="ref_action", required=True)

    ref_add = ref_sub.add_parser("add", help="Store a datasheet or drawing from URL or local file.")
    ref_add.add_argument("--mpn", required=True, type=str, help="Manufacturer part number.")
    ref_add.add_argument("--mfg", type=str, default="", help="Manufacturer name.")
    ref_add.add_argument(
        "--kind",
        choices=sorted(VALID_DOC_KINDS),
        default="datasheet",
        help="Document kind (default: datasheet).",
    )
    ref_src = ref_add.add_mutually_exclusive_group(required=True)
    ref_src.add_argument("--url", type=str, default=None, help="HTTP(S) URL to download.")
    ref_src.add_argument("--file", type=Path, default=None, help="Local file path to copy into vault.")
    ref_add.add_argument("--notes", type=str, default="", help="Optional notes.")
    ref_add.add_argument("--store-dir", type=Path, default=None, help="Override reference vault directory.")
    ref_add.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    ref_list = ref_sub.add_parser("list", help="List stored datasheets and drawings.")
    ref_list.add_argument("--mpn", type=str, default=None, help="Filter by MPN substring.")
    ref_list.add_argument("--mfg", type=str, default=None, help="Filter by manufacturer substring.")
    ref_list.add_argument(
        "--kind",
        choices=sorted(VALID_DOC_KINDS),
        default=None,
        help="Filter by document kind.",
    )
    ref_list.add_argument("--store-dir", type=Path, default=None, help="Override reference vault directory.")
    ref_list.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    return parser


def _run_audit(args: argparse.Namespace) -> int:
    doc = parse_eagle_file(args.path)
    config = AuditConfig(
        silkscreen_pad_clearance_mm=args.silkscreen_clearance,
        min_annular_ring_mm=args.min_annular_ring,
        require_vector_font=args.require_vector_font,
        require_bom_attributes=args.require_bom,
    )
    auditor = LibraryAuditor(config)
    report = auditor.audit_document(doc)

    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(report.format_text())

    if report.error_count > 0:
        return 1
    if args.strict and report.warning_count > 0:
        return 1
    return 0


def _run_emit_scr(args: argparse.Namespace) -> int:
    doc = parse_eagle_file(args.path)
    if not doc.libraries:
        print(f"Error: no libraries found in '{args.path}'.", file=sys.stderr)
        return 2

    if args.library:
        if args.library not in doc.libraries:
            avail = ", ".join(sorted(doc.libraries.keys()))
            print(
                f"Error: library '{args.library}' not found. Available: {avail}",
                file=sys.stderr,
            )
            return 2
        lib = doc.libraries[args.library]
    elif len(doc.libraries) == 1:
        lib = next(iter(doc.libraries.values()))
    else:
        avail = ", ".join(sorted(doc.libraries.keys()))
        print(
            f"Error: multiple libraries present ({avail}); specify --library <name>.",
            file=sys.stderr,
        )
        return 2

    selective = any(
        x is not None for x in (args.packages, args.symbols, args.devicesets)
    )
    packages = (args.packages or []) if selective else None
    symbols = (args.symbols or []) if selective else None
    devicesets = (args.devicesets or []) if selective else None

    try:
        script = emit_library_script(
            lib,
            packages=packages,
            symbols=symbols,
            devicesets=devicesets,
        )
    except KeyError as exc:
        print(
            f"Error: requested item not found in library '{lib.name}': {exc}",
            file=sys.stderr,
        )
        return 2

    if args.output is not None:
        dest = write_script(script, args.output, overwrite=args.overwrite)
        print(f"Wrote EAGLE v6 script to {dest}")
    else:
        sys.stdout.write(script)
    return 0


def _load_catalog_from_args(args: argparse.Namespace) -> LibraryCatalog:
    if args.from_index:
        catalog = LibraryCatalog.load_index(args.paths[0])
    else:
        catalog = LibraryCatalog.from_paths(
            args.paths,
            include_projects=args.include_projects,
            audit=not args.no_audit,
        )
    if args.save_index is not None:
        catalog.save_index(args.save_index, overwrite=True)
    return catalog


def _run_search_or_recommend(args: argparse.Namespace, *, recommend: bool) -> int:
    catalog = _load_catalog_from_args(args)
    query = SearchQuery(
        query=args.query,
        prefix=args.prefix,
        package=args.package,
        package_type=args.package_type,
        min_pins=args.min_pins,
        max_pins=args.max_pins,
        only_passing=args.only_passing,
        limit=args.limit,
    )

    if recommend:
        payload = catalog.recommend(query)
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            matches = payload["matches"]
            print(
                f"Recommendations: {len(matches)} match(es) "
                f"({payload['passing_count']} audit-passing), "
                f"suggest_create_job={payload['suggest_create_job']}"
            )
            for m in matches:
                e = m["entry"]
                pkgs = ", ".join(v["package"] or "<none>" for v in e["variants"])
                health = "PASS" if e["audit_passed"] else f"ERR:{e['audit_errors']}"
                print(
                    f"  [{m['score']:5.1f}] {e['library_name']}/{e['deviceset']} "
                    f"(prefix={e['prefix'] or '-'}, pins={e['pin_count']}, "
                    f"pkgs=[{pkgs}], audit={health})"
                )
        return 0

    results = catalog.search(query)
    if args.as_json:
        print(
            json.dumps(
                {
                    "query": query.to_dict(),
                    "count": len(results),
                    "matches": [r.to_dict() for r in results],
                    "skipped_files": catalog.skipped_files,
                },
                indent=2,
            )
        )
    else:
        print(f"Search matches: {len(results)} (indexed {len(catalog.entries)} deviceset(s))")
        for r in results:
            e = r.entry
            pkgs = ", ".join(v.package or "<none>" for v in e.variants)
            health = "PASS" if e.audit_passed else f"ERR:{e.audit_errors}"
            print(
                f"  [{r.score:5.1f}] {e.library_name}/{e.deviceset} "
                f"(prefix={e.prefix or '-'}, pins={e.pin_count}, "
                f"pkgs=[{pkgs}], audit={health})"
            )
    return 0


def _run_job(args: argparse.Namespace) -> int:
    store = JobStore(args.jobs_dir)

    if args.job_action == "create":
        req = PartJobRequest(
            query=args.query,
            mpn=args.mpn,
            manufacturer=args.mfg,
            prefix=args.prefix,
            preferred_packages=tuple(args.preferred_packages or ()),
            target_library=args.target_library,
            requester=args.requester,
            datasheet_url=args.datasheet_url,
            notes=args.notes,
        )
        job = store.create(req)
        if args.as_json:
            print(json.dumps(job.to_dict(), indent=2))
        else:
            print(f"Created job {job.job_id} [{job.status.value}] for query={req.query!r}")
        return 0

    if args.job_action == "list":
        status_filter = JobStatus(args.status) if args.status else None
        jobs = store.list(status=status_filter)
        if args.as_json:
            print(json.dumps({"count": len(jobs), "jobs": [j.to_dict() for j in jobs]}, indent=2))
        else:
            print(f"Jobs ({len(jobs)}):")
            for j in jobs:
                print(
                    f"  {j.job_id} [{j.status.value:16s}] "
                    f"mpn={j.request.mpn or '-'} query={j.request.query!r}"
                )
        return 0

    if args.job_action == "status":
        job = store.get(args.job_id)
        if args.as_json:
            print(json.dumps(job.to_dict(), indent=2))
        else:
            print(f"Job: {job.job_id}")
            print(f"Status: {job.status.value}")
            print(f"Requester: {job.request.requester}")
            print(f"Query: {job.request.query}")
            if job.part_spec:
                print(
                    f"PartSpec: {job.part_spec.deviceset_name} "
                    f"({len(job.part_spec.pins)} pins, {len(job.part_spec.variants)} variant(s))"
                )
            if job.artifacts:
                print(f"Artifacts: {len(job.artifacts)}")
        return 0

    if args.job_action == "attach-spec":
        spec_data = json.loads(Path(args.spec_path).read_text(encoding="utf-8"))
        spec = PartSpec.from_dict(spec_data)
        job = store.attach_spec(args.job_id, spec, note=args.note)
        if args.as_json:
            print(json.dumps(job.to_dict(), indent=2))
        else:
            print(
                f"Attached PartSpec '{spec.deviceset_name}' to {job.job_id} -> [{job.status.value}]"
            )
        return 0

    if args.job_action == "run":
        job = execute_part_job(
            store,
            args.job_id,
            args.output_dir,
            hand_solder=args.hand_solder,
            overwrite=args.overwrite,
        )
        if args.as_json:
            print(json.dumps(job.to_dict(), indent=2))
        else:
            print(f"Job {job.job_id} -> [{job.status.value}] ({len(job.artifacts)} artifact(s))")
            for a in job.artifacts:
                print(f"  - [{a.kind}] {a.path}")
        return 0 if job.status is JobStatus.READY_FOR_REVIEW else 1

    return 0


def _run_gen_part(args: argparse.Namespace) -> int:
    spec_data = json.loads(Path(args.spec_path).read_text(encoding="utf-8"))
    spec = PartSpec.from_dict(spec_data)
    result = materialize_part_spec(
        spec,
        args.output_dir,
        hand_solder=args.hand_solder,
        overwrite=args.overwrite,
    )
    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"Generated part '{result['deviceset']}' "
            f"({len(result['symbols'])} symbol(s), {len(result['packages'])} package(s), "
            f"audit_passed={result['audit_passed']})"
        )
        print(f"  .scr:  {result['scr_path']}")
        print(f"  .lbr:  {result['staged_lbr_path']}")
        print(f"  audit: {result['audit_report_path']}")
    return 0 if result["audit_passed"] else 1


def _run_gen_package(args: argparse.Namespace) -> int:
    fam = args.family
    if fam == "chip":
        pkg = generate_chip(
            args.name,
            body_l=args.body_l,
            body_w=args.body_w,
            term_l=args.term_l,
            preset=args.preset,
            density=args.density,
            hand_solder=args.hand_solder,
        )
    elif fam in ("soic", "tssop"):
        if args.pins is None or args.pitch is None or args.span is None or args.body_w is None or args.body_l is None:
            raise ValueError(f"--family {fam} requires --pins, --pitch, --span, --body-w, and --body-l.")
        pkg = generate_soic(
            args.name,
            pin_count=args.pins,
            pitch=args.pitch,
            span=args.span,
            body_w=args.body_w,
            body_l=args.body_l,
            lead_w=args.lead_w if args.lead_w is not None else 0.42,
            lead_l=args.lead_l if args.lead_l is not None else 0.70,
            density=args.density,
            hand_solder=args.hand_solder,
        )
    elif fam == "qfp":
        if args.pins is None or args.pitch is None or args.span is None or args.body_w is None:
            raise ValueError("--family qfp requires --pins, --pitch, --span, and --body-w.")
        pkg = generate_qfp(
            args.name,
            pin_count=args.pins,
            pitch=args.pitch,
            span_x=args.span,
            body_w=args.body_w,
            body_l=args.body_l,
            lead_w=args.lead_w if args.lead_w is not None else 0.22,
            lead_l=args.lead_l if args.lead_l is not None else 0.60,
            density=args.density,
            hand_solder=args.hand_solder,
        )
    elif fam in ("qfn", "dfn"):
        if args.pins is None or args.pitch is None or args.body_w is None:
            raise ValueError(f"--family {fam} requires --pins, --pitch, and --body-w.")
        pkg = generate_qfn(
            args.name,
            pin_count=args.pins,
            pitch=args.pitch,
            body_w=args.body_w,
            body_l=args.body_l,
            lead_w=args.lead_w if args.lead_w is not None else 0.25,
            lead_l=args.lead_l if args.lead_l is not None else 0.40,
            ep_w=args.ep_w,
            ep_l=args.ep_l,
            dual_row=(fam == "dfn"),
            density=args.density,
        )
    elif fam == "sot":
        pkg = generate_sot(
            args.name,
            pin_count=args.pins if args.pins is not None else 3,
            pitch=args.pitch if args.pitch is not None else 0.95,
            span=args.span if args.span is not None else 2.40,
            body_w=args.body_w if args.body_w is not None else 1.30,
            body_l=args.body_l if args.body_l is not None else 2.90,
            lead_w=args.lead_w if args.lead_w is not None else 0.40,
            lead_l=args.lead_l if args.lead_l is not None else 0.50,
            density=args.density,
            hand_solder=args.hand_solder,
        )
    elif fam == "dip":
        if args.pins is None:
            raise ValueError("--family dip requires --pins.")
        pkg = generate_dip(
            args.name,
            pin_count=args.pins,
            pitch=args.pitch if args.pitch is not None else 2.54,
            row_spacing=args.row_spacing,
            drill=args.drill if args.drill is not None else 0.80,
            density=args.density,
        )
    else:  # header
        if args.pins is None:
            raise ValueError("--family header requires --pins (pins per row).")
        pkg = generate_header(
            args.name,
            pins_per_row=args.pins,
            rows=args.rows,
            pitch=args.pitch if args.pitch is not None else 2.54,
            drill=args.drill if args.drill is not None else 1.00,
            density=args.density,
        )

    # Self-audit the generated package immediately.
    audit_findings = LibraryAuditor(AuditConfig(require_vector_font=True)).audit_library(
        Library(name="generated", packages={pkg.name: pkg}), check_hygiene=False
    )

    script = emit_package_script(pkg)
    scr_path: Optional[Path] = None
    svg_path: Optional[Path] = None

    if args.output is not None:
        scr_path = write_script(script, args.output, overwrite=args.overwrite)
    if args.preview is not None:
        svg_path = write_svg(render_package_svg(pkg), args.preview, overwrite=args.overwrite)

    if args.as_json:
        print(
            json.dumps(
                {
                    "package": pkg.name,
                    "family": fam,
                    "smd_count": len(pkg.smds),
                    "pad_count": len(pkg.pads),
                    "audit_findings": len(audit_findings),
                    "scr_path": str(scr_path) if scr_path else None,
                    "svg_path": str(svg_path) if svg_path else None,
                },
                indent=2,
            )
        )
    elif scr_path is not None:
        print(
            f"Generated package '{pkg.name}' ({len(pkg.smds)} SMDs, {len(pkg.pads)} THT pads, "
            f"{len(audit_findings)} audit findings) -> {scr_path}"
        )
        if svg_path is not None:
            print(f"Wrote SVG preview -> {svg_path}")
    else:
        sys.stdout.write(script)
    return 0


def _select_library(path: Path, lib_name: Optional[str]) -> Library:
    doc = parse_eagle_file(path)
    if not doc.libraries:
        raise ValueError(f"No libraries found in '{path}'.")
    if lib_name:
        if lib_name not in doc.libraries:
            raise ValueError(
                f"Library '{lib_name}' not found in '{path}'. Available: {sorted(doc.libraries.keys())}"
            )
        return doc.libraries[lib_name]
    if len(doc.libraries) == 1:
        return next(iter(doc.libraries.values()))
    raise ValueError(
        f"Multiple libraries in '{path}' ({sorted(doc.libraries.keys())}); specify library name."
    )


def _run_extract(args: argparse.Namespace) -> int:
    result = extract_libraries(
        args.source,
        args.output_dir,
        library_names=args.libraries,
        devicesets=args.devicesets,
        overwrite=args.overwrite,
    )
    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Extracted {len(result['extracted'])} library file(s) from {result['source_path']}:")
        for item in result["extracted"]:
            print(
                f"  - {item['library']} -> {item['path']} "
                f"({item['devicesets']} devicesets, {item['packages']} packages, {item['symbols']} symbols)"
            )
    return 0


def _run_merge(args: argparse.Namespace) -> int:
    base_lib = _select_library(args.base, None)
    donor_lib = _select_library(args.donor, args.donor_library)
    merged, actions = merge_libraries(
        base_lib,
        donor_lib,
        devicesets=args.devicesets,
        packages=args.packages,
        symbols=args.symbols,
        on_conflict=args.on_conflict,
    )
    dest: Path
    if args.output.suffix.lower() == ".lbr":
        dest = write_staged_lbr(merged, args.output, overwrite=args.overwrite)
    else:
        dest = write_script(emit_library_script(merged), args.output, overwrite=args.overwrite)

    if args.as_json:
        print(json.dumps({"output": str(dest), "actions": actions}, indent=2))
    else:
        print(f"Merged into {dest} ({len(actions)} action(s))")
    return 0


def _run_diff(args: argparse.Namespace) -> int:
    left_lib = _select_library(args.left, args.left_library)
    right_lib = _select_library(args.right, args.right_library)
    diff = diff_libraries(left_lib, right_lib)
    if args.as_json:
        print(json.dumps(diff.to_dict(), indent=2))
    else:
        print(diff.format_text())
    return 1 if diff.has_changes else 0


def _run_normalize(args: argparse.Namespace) -> int:
    src_lib = _select_library(args.source, None)
    norm_lib, changes = normalize_library(src_lib, config=NormalizeConfig())
    if args.output.suffix.lower() == ".lbr":
        dest = write_staged_lbr(norm_lib, args.output, overwrite=args.overwrite)
    else:
        dest = write_script(emit_library_script(norm_lib), args.output, overwrite=args.overwrite)
    if args.as_json:
        print(json.dumps({"output": str(dest), "change_count": len(changes), "changes": changes}, indent=2))
    else:
        print(f"Normalized '{src_lib.name}' -> {dest} ({len(changes)} change(s))")
        for c in changes:
            print(f"  - {c}")
    return 0


def _run_import_kicad(args: argparse.Namespace) -> int:
    src = Path(args.source).expanduser().resolve()
    suffix = src.suffix.lower()
    lib = Library(name=src.stem)
    svg_path: Optional[Path] = None

    if suffix == ".kicad_mod":
        pkg = import_kicad_mod(src, package_name=args.name)
        lib.packages[pkg.name] = pkg
        if args.preview is not None:
            svg_path = write_svg(render_package_svg(pkg), args.preview, overwrite=args.overwrite)
    elif suffix == ".kicad_sym":
        for sym in import_kicad_sym(src):
            lib.symbols[sym.name] = sym
    else:
        raise ValueError(f"Unsupported KiCad file extension '{suffix}' (expected .kicad_mod or .kicad_sym).")

    if args.output.suffix.lower() == ".lbr":
        dest = write_staged_lbr(lib, args.output, overwrite=args.overwrite)
    else:
        dest = write_script(emit_library_script(lib), args.output, overwrite=args.overwrite)

    if args.as_json:
        print(
            json.dumps(
                {
                    "source": str(src),
                    "output": str(dest),
                    "packages": sorted(lib.packages.keys()),
                    "symbols": sorted(lib.symbols.keys()),
                    "svg_preview": str(svg_path) if svg_path else None,
                },
                indent=2,
            )
        )
    else:
        print(
            f"Imported KiCad '{src.name}' -> {dest} "
            f"({len(lib.packages)} package(s), {len(lib.symbols)} symbol(s))"
        )
    return 0


def _run_mouser_status(args: argparse.Namespace) -> int:
    status = MouserClient().check_status(verify_live=args.verify)
    if args.as_json:
        print(json.dumps(status.to_dict(), indent=2))
    elif status.enabled:
        state = "verified" if status.validated else "configured (unverified)"
        print(f"Mouser API: enabled ({state}) — key: {status.key_path}")
    else:
        print(f"WARNING: {status.warning}", file=sys.stderr)
    return 0 if status.enabled else 1


def _run_mouser_search(args: argparse.Namespace) -> int:
    client = MouserClient()
    res = client.search(
        args.query,
        mode=args.mode,
        manufacturer=args.mfg,
        in_stock_only=not args.all_stock,
        rohs_only=args.rohs,
        exact=args.exact,
        limit=args.limit,
    )
    if args.as_json:
        print(json.dumps(res.to_dict(), indent=2))
        return 0
    print(f"{res.attribution} — {res.returned_count} of {res.total_results} result(s) (ephemeral)")
    for p in res.parts:
        ds = p.datasheet_url if p.datasheet_available else "(no datasheet URL)"
        print(
            f"  {p.manufacturer} | {p.mpn} | {p.mouser_part_number} | "
            f"{p.availability} | {ds}"
        )
        if p.product_detail_url:
            print(f"    Link: {p.product_detail_url}")
    return 0


def _run_digikey_status(args: argparse.Namespace) -> int:
    status = DigiKeyClient().check_status(verify_live=args.verify)
    if args.as_json:
        print(json.dumps(status.to_dict(), indent=2))
    elif status.enabled:
        state = "verified" if status.validated else "configured (unverified)"
        print(f"DigiKey API: enabled ({state}) — key: {status.key_path}")
    else:
        print(f"WARNING: {status.warning}", file=sys.stderr)
    return 0 if status.enabled else 1


def _run_digikey_search(args: argparse.Namespace) -> int:
    client = DigiKeyClient()
    res = client.search_keyword(
        args.query,
        limit=args.limit,
        in_stock_only=not args.all_stock,
    )
    if args.as_json:
        print(json.dumps(res.to_dict(), indent=2))
        return 0
    print(f"{res.attribution} — {res.returned_count} of {res.total_results} result(s) (ephemeral)")
    for p in res.parts:
        pkg = p.supplier_device_package or p.package_case or "-"
        ds = p.datasheet_url if p.datasheet_available else "(no datasheet URL)"
        print(
            f"  {p.manufacturer} | {p.mpn} | {p.digikey_part_number} | "
            f"{pkg} | qty={p.quantity_available} | {ds}"
        )
        if p.product_url:
            print(f"    Link: {p.product_url}")
    return 0


def _run_digikey_details(args: argparse.Namespace) -> int:
    client = DigiKeyClient()
    res = client.get_product_details(args.product_number)
    if args.as_json:
        print(json.dumps(res, indent=2))
        return 0
    part = res["part"]
    print(f"{res['attribution']} (ephemeral)")
    print(f"  {part['manufacturer']} | {part['mpn']} | {part['digikey_part_number']}")
    print(f"  Status: {part['product_status']} | Qty: {part['quantity_available']} | Price: {part['unit_price']}")
    print(f"  Package: {part['supplier_device_package'] or part['package_case'] or '-'}")
    print(f"  Datasheet: {part['datasheet_url'] or '(none)'}")
    return 0


def _run_ref(args: argparse.Namespace) -> int:
    store = DatasheetStore(args.store_dir)
    if args.ref_action == "add":
        if args.url:
            doc = store.store_from_url(
                args.url,
                mpn=args.mpn,
                manufacturer=args.mfg,
                doc_kind=args.kind,
                notes=args.notes,
            )
        else:
            doc = store.store_from_file(
                args.file,
                mpn=args.mpn,
                manufacturer=args.mfg,
                doc_kind=args.kind,
                notes=args.notes,
            )
        if args.as_json:
            print(
                json.dumps(
                    {"document": doc.to_dict(), "datasheet_source": doc.to_datasheet_source_dict()},
                    indent=2,
                )
            )
        else:
            print(f"Stored {doc.doc_kind} for {doc.mpn} -> {doc.local_path} (id={doc.doc_id})")
        return 0

    docs = store.list_documents(mpn=args.mpn, manufacturer=args.mfg, doc_kind=args.kind)
    if args.as_json:
        print(
            json.dumps(
                {
                    "store_dir": str(store.root),
                    "count": len(docs),
                    "documents": [d.to_dict() for d in docs],
                },
                indent=2,
            )
        )
    else:
        print(f"Reference vault: {store.root} ({len(docs)} document(s))")
        for d in docs:
            print(f"  [{d.doc_id}] {d.manufacturer} | {d.mpn} | {d.doc_kind} | {d.local_path}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entry point for the ``eagle6-librarian`` CLI."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "audit":
            return _run_audit(args)
        if args.command == "emit-scr":
            return _run_emit_scr(args)
        if args.command == "search":
            return _run_search_or_recommend(args, recommend=False)
        if args.command == "recommend":
            return _run_search_or_recommend(args, recommend=True)
        if args.command == "job":
            return _run_job(args)
        if args.command == "gen-package":
            return _run_gen_package(args)
        if args.command == "gen-part":
            return _run_gen_part(args)
        if args.command == "extract":
            return _run_extract(args)
        if args.command == "merge":
            return _run_merge(args)
        if args.command == "diff":
            return _run_diff(args)
        if args.command == "normalize":
            return _run_normalize(args)
        if args.command == "import-kicad":
            return _run_import_kicad(args)
        if args.command == "mouser-status":
            return _run_mouser_status(args)
        if args.command == "mouser-search":
            return _run_mouser_search(args)
        if args.command == "digikey-status":
            return _run_digikey_status(args)
        if args.command == "digikey-search":
            return _run_digikey_search(args)
        if args.command == "digikey-details":
            return _run_digikey_details(args)
        if args.command == "ref":
            return _run_ref(args)
    except (
        FileNotFoundError,
        LegacyBinaryEagleError,
        EagleParseError,
        MouserError,
        DigiKeyError,
        ValueError,
        FileExistsError,
        json.JSONDecodeError,
        KeyError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
