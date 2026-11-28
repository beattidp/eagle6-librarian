"""``eagle6-librarian``: CadSoft EAGLE v6.6.0 library auditing, authoring, and management."""

from __future__ import annotations

from eagle6_librarian.auditor import AuditConfig, AuditFinding, AuditReport, LibraryAuditor, Severity
from eagle6_librarian.catalog import CatalogEntry, LibraryCatalog, SearchQuery, SearchResult, VariantEntry
from eagle6_librarian.jobs import (
    DatasheetSource,
    JobArtifact,
    JobStatus,
    JobStore,
    PackageVariantSpec,
    PartAuthoringJob,
    PartJobRequest,
    PartSpec,
    PinSpec,
)
from eagle6_librarian.models import (
    INCH_GRID_MM,
    Deviceset,
    EagleDocument,
    Layer,
    Library,
    Package,
    Symbol,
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
    "CatalogEntry",
    "DatasheetSource",
    "Deviceset",
    "EagleDocument",
    "EagleParseError",
    "EagleScriptBuilder",
    "JobArtifact",
    "JobStatus",
    "JobStore",
    "Layer",
    "LegacyBinaryEagleError",
    "Library",
    "LibraryAuditor",
    "LibraryCatalog",
    "Package",
    "PackageVariantSpec",
    "PartAuthoringJob",
    "PartJobRequest",
    "PartSpec",
    "PinSpec",
    "SearchQuery",
    "SearchResult",
    "Severity",
    "Symbol",
    "VariantEntry",
    "emit_deviceset_script",
    "emit_library_script",
    "emit_package_script",
    "emit_symbol_script",
    "parse_eagle_file",
    "write_script",
]

__version__ = "0.1.0"
