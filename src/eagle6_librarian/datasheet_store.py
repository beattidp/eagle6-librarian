"""Persistent reference vault for manufacturer datasheets and mechanical drawings.

Stores **only** manufacturer engineering reference documents (datasheets,
mechanical drawings, application notes) retrieved by URL or supplied by the
designer (local file path or future drag-and-drop UI). Never stores Mouser
pricing, stock, or distributor catalog data.

Default location: ``~/.eagle6-librarian/datasheets/``
Override via ``EAGLE6_LIBRARIAN_DATASHEETS_DIR`` or explicit ``store_dir``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_DATASHEETS_DIR: Path = Path.home() / ".eagle6-librarian" / "datasheets"
ENV_DATASHEETS_DIR: str = "EAGLE6_LIBRARIAN_DATASHEETS_DIR"
VALID_DOC_KINDS: frozenset[str] = frozenset(
    {"datasheet", "mechanical_drawing", "application_note", "other"}
)
MAX_DOWNLOAD_BYTES: int = 50 * 1024 * 1024  # 50 MiB

_CONTENT_TYPE_EXT: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/svg+xml": ".svg",
    "image/tiff": ".tiff",
    "image/gif": ".gif",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sanitize_slug(text: str, fallback: str = "unknown") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", text.strip()).strip("._-")
    return cleaned[:64] if cleaned else fallback


def _resolve_store_dir(store_dir: Path | str | None = None) -> Path:
    if store_dir is not None:
        return Path(store_dir).expanduser().resolve()
    env_val = os.environ.get(ENV_DATASHEETS_DIR, "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return DEFAULT_DATASHEETS_DIR.expanduser().resolve()


@dataclass(frozen=True)
class StoredDocument:
    """Metadata record for a document persisted in :class:`DatasheetStore`."""

    doc_id: str
    mpn: str
    manufacturer: str
    doc_kind: str
    local_path: str
    filename: str
    sha256: str
    size_bytes: int
    source_url: str = ""
    original_filename: str = ""
    added_at: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "mpn": self.mpn,
            "manufacturer": self.manufacturer,
            "doc_kind": self.doc_kind,
            "local_path": self.local_path,
            "filename": self.filename,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "source_url": self.source_url,
            "original_filename": self.original_filename,
            "added_at": self.added_at,
            "notes": self.notes,
        }

    def to_datasheet_source_dict(self) -> dict[str, Any]:
        """Return a dict matching ``eagle6_librarian.jobs.DatasheetSource``."""
        return {
            "url": self.source_url,
            "local_path": self.local_path,
            "manufacturer": self.manufacturer,
            "revision": "",
            "notes": self.notes or f"Stored {self.doc_kind} ({self.filename})",
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StoredDocument":
        return cls(
            doc_id=str(data["doc_id"]),
            mpn=str(data["mpn"]),
            manufacturer=str(data.get("manufacturer", "")),
            doc_kind=str(data.get("doc_kind", "datasheet")),
            local_path=str(data["local_path"]),
            filename=str(data["filename"]),
            sha256=str(data["sha256"]),
            size_bytes=int(data.get("size_bytes", 0)),
            source_url=str(data.get("source_url", "")),
            original_filename=str(data.get("original_filename", "")),
            added_at=str(data.get("added_at", "")),
            notes=str(data.get("notes", "")),
        )


def _infer_extension(url: str, content_type: str = "") -> str:
    parsed_path = Path(urllib.parse.urlparse(url).path)
    if parsed_path.suffix and len(parsed_path.suffix) <= 8:
        return parsed_path.suffix.lower()
    ctype = content_type.split(";", 1)[0].strip().lower()
    if ctype in _CONTENT_TYPE_EXT:
        return _CONTENT_TYPE_EXT[ctype]
    guessed = mimetypes.guess_extension(ctype) if ctype else None
    if guessed:
        return guessed.lower()
    return ".bin"


class DatasheetStore:
    """Content-hashed persistent store for datasheets and mechanical drawings."""

    def __init__(self, store_dir: Path | str | None = None) -> None:
        self.root: Path = _resolve_store_dir(store_dir)
        self.files_dir: Path = self.root / "files"
        self.index_path: Path = self.root / "index.json"

    def _ensure_dirs(self) -> None:
        self.files_dir.mkdir(parents=True, exist_ok=True)

    def _load_index(self) -> list[StoredDocument]:
        if not self.index_path.is_file():
            return []
        raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        return [StoredDocument.from_dict(item) for item in raw.get("documents", [])]

    def _save_index(self, docs: list[StoredDocument]) -> None:
        self._ensure_dirs()
        payload = {"version": "1.0", "documents": [d.to_dict() for d in docs]}
        self.index_path.write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )

    def _validate_meta(self, mpn: str, doc_kind: str) -> tuple[str, str]:
        clean_mpn = mpn.strip()
        if not clean_mpn:
            raise ValueError("mpn must not be empty.")
        clean_kind = doc_kind.strip().lower()
        if clean_kind not in VALID_DOC_KINDS:
            raise ValueError(
                f"Invalid doc_kind '{doc_kind}'. Valid values: {sorted(VALID_DOC_KINDS)}"
            )
        return clean_mpn, clean_kind

    def _build_filename(
        self, mpn: str, manufacturer: str, doc_kind: str, sha256: str, ext: str
    ) -> str:
        mfg_slug = _sanitize_slug(manufacturer, fallback="generic")
        mpn_slug = _sanitize_slug(mpn, fallback="part")
        safe_ext = ext if ext.startswith(".") else f".{ext}" if ext else ".bin"
        return f"{mfg_slug}__{mpn_slug}__{doc_kind}__{sha256[:8]}{safe_ext}"

    def _find_duplicate(
        self, docs: list[StoredDocument], mpn: str, doc_kind: str, sha256: str
    ) -> Optional[StoredDocument]:
        mpn_key = mpn.upper()
        for doc in docs:
            if (
                doc.mpn.upper() == mpn_key
                and doc.doc_kind == doc_kind
                and doc.sha256 == sha256
                and Path(doc.local_path).is_file()
            ):
                return doc
        return None

    def store_from_file(
        self,
        source_path: Path | str,
        *,
        mpn: str,
        manufacturer: str = "",
        doc_kind: str = "datasheet",
        notes: str = "",
    ) -> StoredDocument:
        """Copy a local datasheet or drawing file into the vault (deduplicated)."""
        clean_mpn, clean_kind = self._validate_meta(mpn, doc_kind)
        src = Path(source_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Reference file not found: '{src}'")

        data = src.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()

        docs = self._load_index()
        existing = self._find_duplicate(docs, clean_mpn, clean_kind, sha256)
        if existing is not None:
            return existing

        self._ensure_dirs()
        filename = self._build_filename(
            clean_mpn, manufacturer, clean_kind, sha256, src.suffix.lower() or ".bin"
        )
        dest = self.files_dir / filename
        if not dest.exists():
            shutil.copy2(src, dest)

        doc = StoredDocument(
            doc_id=sha256[:12],
            mpn=clean_mpn,
            manufacturer=manufacturer.strip(),
            doc_kind=clean_kind,
            local_path=str(dest),
            filename=filename,
            sha256=sha256,
            size_bytes=len(data),
            source_url="",
            original_filename=src.name,
            added_at=_utc_now_iso(),
            notes=notes.strip(),
        )
        docs.append(doc)
        self._save_index(docs)
        return doc

    def store_from_url(
        self,
        url: str,
        *,
        mpn: str,
        manufacturer: str = "",
        doc_kind: str = "datasheet",
        notes: str = "",
        timeout_s: float = 20.0,
        transport: Optional[Callable[..., Any]] = None,
    ) -> StoredDocument:
        """Download a manufacturer datasheet/drawing from *url* into the vault."""
        clean_mpn, clean_kind = self._validate_meta(mpn, doc_kind)
        clean_url = url.strip()
        parsed = urllib.parse.urlparse(clean_url)
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError(
                f"Unsupported URL scheme '{parsed.scheme}' (expected http or https)."
            )

        opener = transport or urllib.request.urlopen
        req = urllib.request.Request(
            clean_url,
            headers={"User-Agent": "eagle6-librarian/0.1 (manufacturer reference fetch)"},
        )
        try:
            with opener(req, timeout=timeout_s) as resp:
                content_type = str(resp.headers.get("Content-Type", "")) if hasattr(resp, "headers") else ""
                raw_bytes = resp.read(MAX_DOWNLOAD_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"Failed to download reference from '{clean_url}': HTTP {exc.code} {exc.reason}"
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"Failed to download reference from '{clean_url}': {exc}"
            ) from None

        if len(raw_bytes) > MAX_DOWNLOAD_BYTES:
            raise ValueError(
                f"Downloaded file exceeds maximum allowed size ({MAX_DOWNLOAD_BYTES} bytes)."
            )

        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        docs = self._load_index()
        existing = self._find_duplicate(docs, clean_mpn, clean_kind, sha256)
        if existing is not None:
            return existing

        self._ensure_dirs()
        ext = _infer_extension(clean_url, content_type)
        filename = self._build_filename(
            clean_mpn, manufacturer, clean_kind, sha256, ext
        )
        dest = self.files_dir / filename
        if not dest.exists():
            dest.write_bytes(raw_bytes)

        orig_name = Path(parsed.path).name or filename
        doc = StoredDocument(
            doc_id=sha256[:12],
            mpn=clean_mpn,
            manufacturer=manufacturer.strip(),
            doc_kind=clean_kind,
            local_path=str(dest),
            filename=filename,
            sha256=sha256,
            size_bytes=len(raw_bytes),
            source_url=clean_url,
            original_filename=orig_name,
            added_at=_utc_now_iso(),
            notes=notes.strip(),
        )
        docs.append(doc)
        self._save_index(docs)
        return doc

    def list_documents(
        self,
        *,
        mpn: Optional[str] = None,
        manufacturer: Optional[str] = None,
        doc_kind: Optional[str] = None,
    ) -> list[StoredDocument]:
        """List stored reference documents with optional substring/kind filters."""
        docs = self._load_index()
        if mpn:
            needle = mpn.strip().lower()
            docs = [d for d in docs if needle in d.mpn.lower()]
        if manufacturer:
            needle = manufacturer.strip().lower()
            docs = [d for d in docs if needle in d.manufacturer.lower()]
        if doc_kind:
            kind_key = doc_kind.strip().lower()
            docs = [d for d in docs if d.doc_kind == kind_key]
        return docs

    def get_document(self, doc_id: str) -> StoredDocument:
        """Retrieve a single stored reference document by *doc_id*."""
        for doc in self._load_index():
            if doc.doc_id == doc_id:
                return doc
        raise KeyError(f"Stored reference document '{doc_id}' not found.")
