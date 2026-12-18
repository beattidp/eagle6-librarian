"""Local EAGLE v6.6.0 library catalog index, search, and recommendation engine.

Scans one or more ``.lbr`` files or directories (and optionally embedded
``.sch``/``.brd`` project libraries) in strictly read-only mode, pairs every
deviceset with its package variants, BOM attributes, and
:class:`~eagle6_librarian.auditor.LibraryAuditor` health summary, and serves
ranked part recommendations for both CLI users and ``eagle6-capture``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Optional, Sequence

from eagle6_librarian.auditor import AuditConfig, AuditFinding, LibraryAuditor, Severity
from eagle6_librarian.models import Deviceset, Library, Package, SourceKind
from eagle6_librarian.parser import (
    EagleParseError,
    LegacyBinaryEagleError,
    parse_eagle_file,
)

# Protected EAGLE extensions that save_index() must never overwrite.
_PROTECTED_EXTENSIONS: frozenset[str] = frozenset({".lbr", ".sch", ".brd", ".dru"})

CATALOG_SCHEMA_VERSION: str = "1.0"


def _classify_package_type(package: Optional[Package]) -> str:
    """Return ``'smd'``, ``'tht'``, ``'mixed'``, or ``'none'`` for a package."""
    if package is None:
        return "none"
    has_smd = bool(package.smds)
    has_pad = bool(package.pads)
    if has_smd and has_pad:
        return "mixed"
    if has_smd:
        return "smd"
    if has_pad:
        return "tht"
    return "none"


@dataclass(frozen=True)
class VariantEntry:
    """Indexed package/technology variant of a deviceset."""

    device_name: str
    package: Optional[str]
    pad_count: int
    package_type: str  # "smd" | "tht" | "mixed" | "none"
    technologies: tuple[str, ...] = ()
    mfg: str = ""
    mpn: str = ""
    attributes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_name": self.device_name,
            "package": self.package,
            "pad_count": self.pad_count,
            "package_type": self.package_type,
            "technologies": list(self.technologies),
            "mfg": self.mfg,
            "mpn": self.mpn,
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VariantEntry":
        return cls(
            device_name=str(data.get("device_name", "")),
            package=data.get("package"),
            pad_count=int(data.get("pad_count", 0)),
            package_type=str(data.get("package_type", "none")),
            technologies=tuple(str(t) for t in data.get("technologies", [])),
            mfg=str(data.get("mfg", "")),
            mpn=str(data.get("mpn", "")),
            attributes={
                str(k): str(v) for k, v in dict(data.get("attributes", {})).items()
            },
        )


@dataclass(frozen=True)
class CatalogEntry:
    """A single searchable deviceset indexed from a local EAGLE library."""

    library_name: str
    source_path: str
    source_kind: SourceKind
    deviceset: str
    prefix: str
    description: str
    pin_count: int
    gate_count: int
    symbols: tuple[str, ...]
    variants: tuple[VariantEntry, ...]
    audit_errors: int = 0
    audit_warnings: int = 0

    @property
    def audit_passed(self) -> bool:
        """Return True if this deviceset and its symbols/packages have zero audit errors."""
        return self.audit_errors == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "library_name": self.library_name,
            "source_path": self.source_path,
            "source_kind": self.source_kind,
            "deviceset": self.deviceset,
            "prefix": self.prefix,
            "description": self.description,
            "pin_count": self.pin_count,
            "gate_count": self.gate_count,
            "symbols": list(self.symbols),
            "variants": [v.to_dict() for v in self.variants],
            "audit_errors": self.audit_errors,
            "audit_warnings": self.audit_warnings,
            "audit_passed": self.audit_passed,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CatalogEntry":
        kind = str(data.get("source_kind", "lbr"))
        if kind not in ("lbr", "sch", "brd"):
            kind = "lbr"
        return cls(
            library_name=str(data["library_name"]),
            source_path=str(data["source_path"]),
            source_kind=kind,  # type: ignore[arg-type]
            deviceset=str(data["deviceset"]),
            prefix=str(data.get("prefix", "")),
            description=str(data.get("description", "")),
            pin_count=int(data.get("pin_count", 0)),
            gate_count=int(data.get("gate_count", 0)),
            symbols=tuple(str(s) for s in data.get("symbols", [])),
            variants=tuple(
                VariantEntry.from_dict(v) for v in data.get("variants", [])
            ),
            audit_errors=int(data.get("audit_errors", 0)),
            audit_warnings=int(data.get("audit_warnings", 0)),
        )


@dataclass(frozen=True)
class SearchQuery:
    """Filter and ranking parameters for :meth:`LibraryCatalog.search`."""

    query: str = ""
    prefix: Optional[str] = None
    package: Optional[str] = None
    package_type: Optional[str] = None  # "smd" | "tht" | "mixed" | "none"
    min_pins: Optional[int] = None
    max_pins: Optional[int] = None
    only_passing: bool = False
    limit: int = 20

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "prefix": self.prefix,
            "package": self.package,
            "package_type": self.package_type,
            "min_pins": self.min_pins,
            "max_pins": self.max_pins,
            "only_passing": self.only_passing,
            "limit": self.limit,
        }


@dataclass(frozen=True)
class SearchResult:
    """A ranked catalog match with human-readable match reasons."""

    entry: CatalogEntry
    score: float
    matched_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 2),
            "matched_reasons": list(self.matched_reasons),
            "entry": self.entry.to_dict(),
        }


def _count_related_findings(
    deviceset: Deviceset, findings: Sequence[AuditFinding]
) -> tuple[int, int]:
    """Count (errors, warnings) affecting ``deviceset`` or its symbols/packages."""
    sym_names = {g.symbol for g in deviceset.gates}
    pkg_names = {d.package for d in deviceset.devices if d.package}
    errors = 0
    warnings = 0
    for f in findings:
        relevant = (
            (f.element_type == "deviceset" and f.element_name == deviceset.name)
            or (f.element_type == "symbol" and f.element_name in sym_names)
            or (f.element_type == "package" and f.element_name in pkg_names)
        )
        if not relevant:
            continue
        if f.severity is Severity.ERROR:
            errors += 1
        elif f.severity is Severity.WARNING:
            warnings += 1
    return (errors, warnings)


def _index_library(
    lib: Library,
    *,
    source_path: Path,
    source_kind: SourceKind,
    auditor: Optional[LibraryAuditor],
) -> list[CatalogEntry]:
    """Extract :class:`CatalogEntry` items for every deviceset in ``lib``."""
    findings: list[AuditFinding] = []
    if auditor is not None:
        findings = auditor.audit_library(lib, check_hygiene=False)

    entries: list[CatalogEntry] = []
    for ds_name in sorted(lib.devicesets.keys()):
        ds = lib.devicesets[ds_name]
        symbols = tuple(sorted({g.symbol for g in ds.gates if g.symbol}))
        pin_count = sum(
            len(lib.symbols[g.symbol].pins)
            for g in ds.gates
            if g.symbol in lib.symbols
        )

        variants: list[VariantEntry] = []
        for dev in ds.devices:
            pkg = lib.packages.get(dev.package) if dev.package else None
            pad_count = (len(pkg.smds) + len(pkg.pads)) if pkg is not None else 0
            pkg_type = _classify_package_type(pkg)

            merged_attrs: dict[str, str] = {}
            mfg = ""
            mpn = ""
            tech_names = tuple(sorted(dev.technologies.keys()))
            for t_name in tech_names:
                tech = dev.technologies[t_name]
                for a_name, attr in tech.attributes.items():
                    if a_name not in merged_attrs and attr.value.strip():
                        merged_attrs[a_name] = attr.value.strip()
                    upper = a_name.upper()
                    if not mfg and upper in ("MFG", "MANUFACTURER", "MFR"):
                        mfg = attr.value.strip()
                    if not mpn and upper in ("MPN", "MFG_PART_NUM", "PARTNO", "PART_NUMBER"):
                        mpn = attr.value.strip()

            variants.append(
                VariantEntry(
                    device_name=dev.name,
                    package=dev.package,
                    pad_count=pad_count,
                    package_type=pkg_type,
                    technologies=tech_names,
                    mfg=mfg,
                    mpn=mpn,
                    attributes=merged_attrs,
                )
            )

        err_count, warn_count = _count_related_findings(ds, findings)
        entries.append(
            CatalogEntry(
                library_name=lib.name,
                source_path=str(source_path),
                source_kind=source_kind,
                deviceset=ds.name,
                prefix=ds.prefix,
                description=ds.description.strip(),
                pin_count=pin_count,
                gate_count=len(ds.gates),
                symbols=symbols,
                variants=tuple(variants),
                audit_errors=err_count,
                audit_warnings=warn_count,
            )
        )
    return entries


def _discover_files(
    paths: Sequence[str | Path], *, recursive: bool, include_projects: bool
) -> list[Path]:
    """Expand file/directory inputs into a sorted, deduplicated list of EAGLE files."""
    exts = {".lbr"}
    if include_projects:
        exts.update({".sch", ".brd"})

    found: set[Path] = set()
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_file():
            found.add(p)
        elif p.is_dir():
            iterator = p.rglob("*") if recursive else p.glob("*")
            for candidate in iterator:
                if candidate.is_file() and candidate.suffix.lower() in exts:
                    found.add(candidate.resolve())
    return sorted(found)


class LibraryCatalog:
    """Searchable, audit-aware catalog of local EAGLE v6.6.0 library devicesets."""

    def __init__(
        self,
        entries: Optional[list[CatalogEntry]] = None,
        skipped_files: Optional[list[dict[str, str]]] = None,
    ) -> None:
        self.entries: list[CatalogEntry] = list(entries or [])
        self.skipped_files: list[dict[str, str]] = list(skipped_files or [])

    @classmethod
    def from_paths(
        cls,
        paths: Sequence[str | Path],
        *,
        recursive: bool = True,
        include_projects: bool = False,
        audit: bool = True,
        audit_config: Optional[AuditConfig] = None,
    ) -> "LibraryCatalog":
        """Build a :class:`LibraryCatalog` by scanning files and directories (read-only)."""
        auditor = LibraryAuditor(audit_config) if audit else None
        entries: list[CatalogEntry] = []
        skipped: list[dict[str, str]] = []

        for file_path in _discover_files(
            paths, recursive=recursive, include_projects=include_projects
        ):
            try:
                doc = parse_eagle_file(file_path)
            except (LegacyBinaryEagleError, EagleParseError, OSError) as exc:
                skipped.append({"path": str(file_path), "reason": str(exc)})
                continue

            for lib_name in sorted(doc.libraries.keys()):
                entries.extend(
                    _index_library(
                        doc.libraries[lib_name],
                        source_path=doc.source_path,
                        source_kind=doc.source_kind,
                        auditor=auditor,
                    )
                )

        return cls(entries=entries, skipped_files=skipped)

    def search(self, query: SearchQuery) -> list[SearchResult]:
        """Filter and rank catalog entries matching ``query``."""
        tokens = [t.lower() for t in query.query.split() if t.strip()]
        prefix_filter = query.prefix.strip().upper() if query.prefix else None
        pkg_filter = query.package.strip().lower() if query.package else None
        pkg_type_filter = (
            query.package_type.strip().lower() if query.package_type else None
        )

        results: list[SearchResult] = []
        for entry in self.entries:
            # -- Hard filters ------------------------------------------------
            if query.only_passing and not entry.audit_passed:
                continue
            if prefix_filter and entry.prefix.strip().upper() != prefix_filter:
                continue
            if query.min_pins is not None and entry.pin_count < query.min_pins:
                continue
            if query.max_pins is not None and entry.pin_count > query.max_pins:
                continue
            if pkg_filter:
                if not any(
                    v.package and pkg_filter in v.package.lower()
                    for v in entry.variants
                ):
                    continue
            if pkg_type_filter:
                if not any(v.package_type == pkg_type_filter for v in entry.variants):
                    continue

            # -- Token relevance scoring -------------------------------------
            score = 0.0
            reasons: list[str] = []

            ds_lower = entry.deviceset.lower()
            desc_lower = entry.description.lower()
            lib_lower = entry.library_name.lower()
            pkg_names_lower = [
                v.package.lower() for v in entry.variants if v.package
            ]
            mpns_lower = [v.mpn.lower() for v in entry.variants if v.mpn]
            mfgs_lower = [v.mfg.lower() for v in entry.variants if v.mfg]
            sym_names_lower = [s.lower() for s in entry.symbols]

            if tokens:
                matched_all = True
                for tok in tokens:
                    tok_score = 0.0
                    if tok in mpns_lower:
                        tok_score = max(tok_score, 60.0)
                        reasons.append(f"exact MPN '{tok}'")
                    elif any(tok in m for m in mpns_lower):
                        tok_score = max(tok_score, 40.0)
                        reasons.append(f"MPN match '{tok}'")

                    if tok == ds_lower:
                        tok_score = max(tok_score, 55.0)
                        reasons.append(f"exact deviceset '{entry.deviceset}'")
                    elif ds_lower.startswith(tok):
                        tok_score = max(tok_score, 35.0)
                        reasons.append(f"deviceset prefix '{tok}'")
                    elif tok in ds_lower:
                        tok_score = max(tok_score, 25.0)
                        reasons.append(f"deviceset contains '{tok}'")

                    if any(tok == p for p in pkg_names_lower):
                        tok_score = max(tok_score, 30.0)
                        reasons.append(f"package '{tok}'")
                    elif any(tok in p for p in pkg_names_lower):
                        tok_score = max(tok_score, 20.0)
                        reasons.append(f"package match '{tok}'")

                    if any(tok in m for m in mfgs_lower):
                        tok_score = max(tok_score, 20.0)
                        reasons.append(f"manufacturer '{tok}'")

                    if tok in desc_lower:
                        tok_score = max(tok_score, 15.0)
                        reasons.append(f"description '{tok}'")

                    if tok in lib_lower or any(tok in s for s in sym_names_lower):
                        tok_score = max(tok_score, 10.0)
                        reasons.append(f"library/symbol '{tok}'")

                    if tok_score <= 0.0:
                        matched_all = False
                        break
                    score += tok_score

                if not matched_all:
                    continue
            else:
                score = 10.0
                reasons.append("filter match")

            # -- Audit-health ranking boost/penalty --------------------------
            if entry.audit_passed:
                score += 15.0
                reasons.append("audit pass")
            else:
                score -= 20.0
                reasons.append(f"audit errors ({entry.audit_errors})")
            if entry.audit_warnings > 0:
                score -= min(10.0, 2.0 * entry.audit_warnings)

            # Deduplicate reasons while preserving order.
            unique_reasons = tuple(dict.fromkeys(reasons))
            results.append(
                SearchResult(entry=entry, score=score, matched_reasons=unique_reasons)
            )

        results.sort(
            key=lambda r: (
                -r.score,
                r.entry.audit_errors,
                r.entry.audit_warnings,
                r.entry.deviceset,
                r.entry.library_name,
            )
        )
        return results[: max(0, query.limit)]

    def recommend(self, query: SearchQuery) -> dict[str, Any]:
        """Return a structured recommendation payload for ``eagle6-capture``.

        Sets ``suggest_create_job = True`` when no audit-passing local match
        exists for ``query``, signalling that ``eagle6-capture`` may submit a
        Part Authoring Job to ``eagle6-librarian``.
        """
        matches = self.search(query)
        passing_matches = [m for m in matches if m.entry.audit_passed]
        return {
            "schema_version": CATALOG_SCHEMA_VERSION,
            "query": query.to_dict(),
            "found": bool(matches),
            "passing_count": len(passing_matches),
            "suggest_create_job": len(passing_matches) == 0,
            "matches": [m.to_dict() for m in matches],
            "skipped_files": list(self.skipped_files),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": CATALOG_SCHEMA_VERSION,
            "entry_count": len(self.entries),
            "entries": [e.to_dict() for e in self.entries],
            "skipped_files": list(self.skipped_files),
        }

    def save_index(self, output_path: str | Path, *, overwrite: bool = True) -> Path:
        """Persist the catalog index as JSON (refusing protected EAGLE extensions)."""
        dest = Path(output_path).expanduser().resolve()
        if dest.suffix.lower() in _PROTECTED_EXTENSIONS:
            raise ValueError(
                f"Refusing to write catalog index to protected EAGLE file '{dest}'."
            )
        if dest.exists() and not overwrite:
            raise FileExistsError(f"Catalog index already exists: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        return dest

    @classmethod
    def load_index(cls, index_path: str | Path) -> "LibraryCatalog":
        """Load a previously saved JSON catalog index."""
        path = Path(index_path).expanduser().resolve()
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = [CatalogEntry.from_dict(e) for e in data.get("entries", [])]
        skipped = list(data.get("skipped_files", []))
        return cls(entries=entries, skipped_files=skipped)
