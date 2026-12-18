"""``eagle6-librarian``: CadSoft EAGLE v6.6.0 library auditing, authoring, and management."""

from __future__ import annotations

from eagle6_librarian.auditor import AuditConfig, AuditFinding, AuditReport, LibraryAuditor, Severity
from eagle6_librarian.catalog import CatalogEntry, LibraryCatalog, SearchQuery, SearchResult, VariantEntry
from eagle6_librarian.ipc7351 import (
    CHIP_PRESETS_MM,
    DensityLevel,
    generate_chip,
    generate_dip,
    generate_header,
    generate_package_from_variant,
    generate_qfn,
    generate_qfp,
    generate_soic,
    generate_sot,
)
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
from eagle6_librarian.kicad_import import (
    import_kicad_mod,
    import_kicad_sym,
    parse_kicad_mod_text,
    parse_kicad_sym_text,
)
from eagle6_librarian.lbr_writer import serialize_library_xml, write_staged_lbr
from eagle6_librarian.lib_ops import (
    ItemDiff,
    LibraryDiff,
    NormalizeConfig,
    diff_libraries,
    extract_libraries,
    merge_libraries,
    normalize_library,
    subset_library_by_devicesets,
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
from eagle6_librarian.part_builder import (
    build_library_from_part_spec,
    build_symbol_for_gate,
    execute_part_job,
    load_pins_from_csv,
    materialize_part_spec,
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
from eagle6_librarian.svg_preview import render_package_svg, render_symbol_svg, write_svg

__all__ = [
    "__version__",
    "CHIP_PRESETS_MM",
    "INCH_GRID_MM",
    "AuditConfig",
    "AuditFinding",
    "AuditReport",
    "CatalogEntry",
    "DatasheetSource",
    "DensityLevel",
    "Deviceset",
    "EagleDocument",
    "EagleParseError",
    "EagleScriptBuilder",
    "ItemDiff",
    "JobArtifact",
    "JobStatus",
    "JobStore",
    "Layer",
    "LegacyBinaryEagleError",
    "Library",
    "LibraryAuditor",
    "LibraryCatalog",
    "LibraryDiff",
    "NormalizeConfig",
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
    "build_library_from_part_spec",
    "build_symbol_for_gate",
    "diff_libraries",
    "emit_deviceset_script",
    "emit_library_script",
    "emit_package_script",
    "emit_symbol_script",
    "execute_part_job",
    "extract_libraries",
    "generate_chip",
    "generate_dip",
    "generate_header",
    "generate_package_from_variant",
    "generate_qfn",
    "generate_qfp",
    "generate_soic",
    "generate_sot",
    "import_kicad_mod",
    "import_kicad_sym",
    "load_pins_from_csv",
    "materialize_part_spec",
    "merge_libraries",
    "normalize_library",
    "parse_eagle_file",
    "parse_kicad_mod_text",
    "parse_kicad_sym_text",
    "render_package_svg",
    "render_symbol_svg",
    "serialize_library_xml",
    "subset_library_by_devicesets",
    "write_script",
    "write_staged_lbr",
    "write_svg",
]

__version__ = "0.1.0"
