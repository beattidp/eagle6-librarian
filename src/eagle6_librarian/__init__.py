"""``eagle6-librarian``: CadSoft EAGLE v6.6.0 library auditing, authoring, and management."""

from __future__ import annotations

from eagle6_librarian.auditor import AuditConfig, AuditFinding, AuditReport, LibraryAuditor, Severity
from eagle6_librarian.models import (
    INCH_GRID_MM,
    EagleDocument,
    Layer,
    Library,
    Package,
    Symbol,
    Deviceset,
)
from eagle6_librarian.parser import (
    EagleParseError,
    LegacyBinaryEagleError,
    parse_eagle_file,
)
from eagle6_librarian.scr_writer import (
    EagleScriptBuilder,
    emit_deviceset_script,
    emit_library_script,
    emit_package_script,
    emit_symbol_script,
    write_script,
)

__all__ = [
    "__version__",
    "INCH_GRID_MM",
    "AuditConfig",
    "AuditFinding",
    "AuditReport",
    "Deviceset",
    "EagleDocument",
    "EagleParseError",
    "EagleScriptBuilder",
    "Layer",
    "LegacyBinaryEagleError",
    "Library",
    "LibraryAuditor",
    "Package",
    "Severity",
    "Symbol",
    "emit_deviceset_script",
    "emit_library_script",
    "emit_package_script",
    "emit_symbol_script",
    "parse_eagle_file",
    "write_script",
]

__version__ = "0.1.0"
