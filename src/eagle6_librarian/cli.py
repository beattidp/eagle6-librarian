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
from eagle6_librarian.jobs import (
    JobStatus,
    JobStore,
    PartJobRequest,
    PartSpec,
)
from eagle6_librarian.parser import (
    EagleParseError,
    LegacyBinaryEagleError,
    parse_eagle_file,
)
from eagle6_librarian.scr_writer import emit_library_script, write_script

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
    except (
        FileNotFoundError,
        LegacyBinaryEagleError,
        EagleParseError,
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
