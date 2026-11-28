"""Command-line interface for ``eagle6-librarian``.

Provides read-only library auditing and EAGLE v6.6.0 ``.scr`` script export.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Optional, Sequence

from eagle6_librarian import __version__
from eagle6_librarian.auditor import AuditConfig, LibraryAuditor
from eagle6_librarian.parser import (
    EagleParseError,
    LegacyBinaryEagleError,
    parse_eagle_file,
)
from eagle6_librarian.scr_writer import emit_library_script, write_script


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eagle6-librarian",
        description=(
            "CadSoft EAGLE v6.6.0 library auditing, authoring, and management toolkit."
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

    # If the user passed any selective filters, emit only those categories.
    selective = any(
        x is not None for x in (args.packages, args.symbols, args.devicesets)
    )
    packages = args.packages if selective else None
    symbols = args.symbols if selective else None
    devicesets = args.devicesets if selective else None
    if selective:
        packages = packages or []
        symbols = symbols or []
        devicesets = devicesets or []

    try:
        script = emit_library_script(
            lib,
            packages=packages,
            symbols=symbols,
            devicesets=devicesets,
        )
    except KeyError as exc:
        print(f"Error: requested item not found in library '{lib.name}': {exc}", file=sys.stderr)
        return 2

    if args.output is not None:
        dest = write_script(script, args.output, overwrite=args.overwrite)
        print(f"Wrote EAGLE v6 script to {dest}")
    else:
        sys.stdout.write(script)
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
    except (FileNotFoundError, LegacyBinaryEagleError, EagleParseError, ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
