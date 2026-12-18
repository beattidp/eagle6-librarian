"""ToS-compliant, ephemeral, rate-limited Mouser Search API client.

Design constraints enforced by this module (per Mouser Search API Terms of
Service):
- **No caching or persistence:** All responses are returned strictly in memory
  and are never written to disk, SQLite, or a local catalog index.
- **Mandatory attribution & unmodified links:** Every response carries
  :data:`MOUSER_ATTRIBUTION` and preserves unmodified ``ProductDetailUrl`` and
  ``DataSheetUrl`` fields.
- **API key hygiene:** Reads strictly from ``~/.mouser-api-key`` (never stored
  in tracked sources) and redacts the key from all exception messages.
- **Client-side rate limiting:** Spaces requests by at least
  :data:`DEFAULT_MIN_INTERVAL_S` seconds (< 30 requests/minute).
- **Zero external dependencies:** Implemented using the Python standard library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_MOUSER_KEY_PATH: Path = Path.home() / ".mouser-api-key"
MOUSER_ATTRIBUTION: str = "Data provided by Mouser Electronics"
MOUSER_SOURCE_NAME: str = "Mouser Electronics"
MOUSER_BASE_URL: str = "https://api.mouser.com/api"
DEFAULT_MIN_INTERVAL_S: float = 2.2
MAX_RECORDS_PER_CALL: int = 50


class MouserError(RuntimeError):
    """Base exception for Mouser API client errors."""


class MouserConfigError(MouserError):
    """Raised when the Mouser API key file is missing or empty."""


class MouserApiError(MouserError):
    """Raised when a Mouser API request fails or returns API errors."""


class MouserAuthError(MouserApiError):
    """Raised when the Mouser API key is rejected or unauthorized."""


_AUTH_ERROR_PHRASES: tuple[str, ...] = (
    "api key",
    "invalid unique identifier",
    "unauthorized",
    "access denied",
)


def _is_auth_error_message(message: str) -> bool:
    low = message.lower()
    if any(phrase in low for phrase in _AUTH_ERROR_PHRASES):
        return True
    return "invalid" in low and "key" in low


@dataclass(frozen=True)
class MouserStatus:
    """Availability and validation status for the Mouser Search API."""

    enabled: bool
    configured: bool
    validated: bool
    status: str  # "enabled" | "unverified" | "disabled_missing_key" | "disabled_invalid_key" | "disabled_unreachable"
    warning: Optional[str]
    key_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "configured": self.configured,
            "validated": self.validated,
            "status": self.status,
            "warning": self.warning,
            "key_path": self.key_path,
        }


def _redact_api_key(text: str, api_key: str) -> str:
    """Scrub raw and URL-encoded API key occurrences from error messages."""
    if not text or not api_key:
        return text
    sanitized = text.replace(api_key, "[REDACTED]")
    encoded = urllib.parse.quote(api_key, safe="")
    if encoded != api_key:
        sanitized = sanitized.replace(encoded, "[REDACTED]")
    return sanitized


def load_mouser_api_key(key_path: Path | str | None = None) -> str:
    """Load the Mouser Search API key from ``~/.mouser-api-key`` (or *key_path*)."""
    path = Path(key_path).expanduser() if key_path is not None else DEFAULT_MOUSER_KEY_PATH
    if not path.is_file():
        raise MouserConfigError(
            f"Mouser API key file not found at '{path}'. "
            "Place your Mouser Search API key in '~/.mouser-api-key'."
        )
    key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise MouserConfigError(f"Mouser API key file '{path}' is empty.")
    return key


def is_mouser_configured(key_path: Path | str | None = None) -> bool:
    """Return ``True`` if a non-empty Mouser API key file is present."""
    try:
        load_mouser_api_key(key_path)
        return True
    except MouserConfigError:
        return False


class _RateLimiter:
    """Thread-safe minimum-interval rate limiter."""

    def __init__(
        self,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._min_interval_s = max(0.0, float(min_interval_s))
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._last_call: Optional[float] = None

    def wait(self) -> None:
        """Block if needed so consecutive calls are spaced by ``min_interval_s``."""
        with self._lock:
            now = self._clock()
            if self._last_call is not None and self._min_interval_s > 0.0:
                elapsed = now - self._last_call
                remaining = self._min_interval_s - elapsed
                if remaining > 0.0:
                    self._sleeper(remaining)
                    now = self._clock()
            self._last_call = now


@dataclass(frozen=True)
class MouserPriceBreak:
    """Single quantity price break returned by the Mouser Search API."""

    quantity: int
    price: str
    raw_price: Optional[float]
    currency: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "quantity": self.quantity,
            "price": self.price,
            "raw_price": self.raw_price,
            "currency": self.currency,
        }


@dataclass(frozen=True)
class MouserPart:
    """Normalized, ephemeral part record returned by Mouser Search API."""

    manufacturer: str
    mpn: str
    mouser_part_number: str
    category: str
    description: str
    datasheet_url: str
    datasheet_available: bool
    product_detail_url: str
    lifecycle_status: str
    availability: str
    availability_in_stock: str
    rohs_status: str
    image_path: str
    lead_time: str
    min_order_qty: str
    mult_order_qty: str
    price_breaks: tuple[MouserPriceBreak, ...] = field(default_factory=tuple)
    source: str = MOUSER_SOURCE_NAME

    def to_dict(self) -> dict[str, Any]:
        return {
            "manufacturer": self.manufacturer,
            "mpn": self.mpn,
            "mouser_part_number": self.mouser_part_number,
            "category": self.category,
            "description": self.description,
            "datasheet_url": self.datasheet_url,
            "datasheet_available": self.datasheet_available,
            "product_detail_url": self.product_detail_url,
            "lifecycle_status": self.lifecycle_status,
            "availability": self.availability,
            "availability_in_stock": self.availability_in_stock,
            "rohs_status": self.rohs_status,
            "image_path": self.image_path,
            "lead_time": self.lead_time,
            "min_order_qty": self.min_order_qty,
            "mult_order_qty": self.mult_order_qty,
            "price_breaks": [pb.to_dict() for pb in self.price_breaks],
            "source": self.source,
        }


@dataclass(frozen=True)
class MouserSearchResponse:
    """Ephemeral Mouser Search API response with mandatory ToS attribution."""

    query: str
    mode: str
    manufacturer: Optional[str]
    total_results: int
    returned_count: int
    parts: tuple[MouserPart, ...]
    attribution: str = MOUSER_ATTRIBUTION
    source: str = MOUSER_SOURCE_NAME
    ephemeral_only: bool = True
    notes: str = (
        "Live, ephemeral response. Do not cache, persist, or store Mouser "
        "catalog/pricing/stock data to disk, databases, or memory ledgers."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "mode": self.mode,
            "manufacturer": self.manufacturer,
            "total_results": self.total_results,
            "returned_count": self.returned_count,
            "parts": [p.to_dict() for p in self.parts],
            "attribution": self.attribution,
            "source": self.source,
            "ephemeral_only": self.ephemeral_only,
            "notes": self.notes,
        }


def _build_search_options(*, in_stock_only: bool, rohs_only: bool) -> str:
    if in_stock_only and rohs_only:
        return "RohsAndInStock"
    if in_stock_only:
        return "InStock"
    if rohs_only:
        return "Rohs"
    return "None"


def _parse_part(raw: dict[str, Any]) -> MouserPart:
    ds_url = str(raw.get("DataSheetUrl") or "").strip()
    breaks: list[MouserPriceBreak] = []
    for item in raw.get("PriceBreaks") or []:
        raw_p = item.get("RawPrice")
        try:
            raw_price_val: Optional[float] = float(raw_p) if raw_p is not None else None
        except (TypeError, ValueError):
            raw_price_val = None
        try:
            qty_val = int(item.get("Quantity") or 0)
        except (TypeError, ValueError):
            qty_val = 0
        breaks.append(
            MouserPriceBreak(
                quantity=qty_val,
                price=str(item.get("Price") or ""),
                raw_price=raw_price_val,
                currency=str(item.get("Currency") or ""),
            )
        )

    return MouserPart(
        manufacturer=str(raw.get("Manufacturer") or ""),
        mpn=str(raw.get("ManufacturerPartNumber") or ""),
        mouser_part_number=str(raw.get("MouserPartNumber") or ""),
        category=str(raw.get("Category") or ""),
        description=str(raw.get("Description") or ""),
        datasheet_url=ds_url,
        datasheet_available=bool(ds_url),
        product_detail_url=str(raw.get("ProductDetailUrl") or "").strip(),
        lifecycle_status=str(raw.get("LifecycleStatus") or ""),
        availability=str(raw.get("Availability") or ""),
        availability_in_stock=str(raw.get("AvailabilityInStock") or ""),
        rohs_status=str(raw.get("ROHSStatus") or ""),
        image_path=str(raw.get("ImagePath") or "").strip(),
        lead_time=str(raw.get("LeadTime") or ""),
        min_order_qty=str(raw.get("Min") or ""),
        mult_order_qty=str(raw.get("Mult") or ""),
        price_breaks=tuple(breaks),
    )


class MouserClient:
    """Rate-limited, zero-cache client for the Mouser Search API (v1/v2)."""

    def __init__(
        self,
        *,
        key_path: Path | str | None = None,
        api_key: Optional[str] = None,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        timeout_s: float = 15.0,
        transport: Optional[Callable[..., Any]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._key_path = key_path
        self._explicit_api_key = api_key.strip() if api_key else None
        self._timeout_s = float(timeout_s)
        self._transport = transport or urllib.request.urlopen
        self._limiter = _RateLimiter(
            min_interval_s=min_interval_s, clock=clock, sleeper=sleeper
        )
        self._validated: bool = False
        self._disabled_status: Optional[str] = None
        self._disabled_warning: Optional[str] = None

    def _display_key_path(self) -> str:
        if self._explicit_api_key is not None:
            return "<explicit>"
        if self._key_path is None:
            return "~/.mouser-api-key"
        return str(self._key_path)

    def reset_status(self) -> None:
        """Clear cached in-memory validation and disabled state."""
        self._validated = False
        self._disabled_status = None
        self._disabled_warning = None

    def check_status(self, *, verify_live: bool = False) -> MouserStatus:
        """Check whether Mouser API features are enabled, missing a key, or invalid."""
        key_display = self._display_key_path()
        try:
            self._get_api_key()
        except MouserConfigError:
            return MouserStatus(
                enabled=False,
                configured=False,
                validated=False,
                status="disabled_missing_key",
                warning=(
                    f"Mouser API key not found or empty at '{key_display}'. "
                    "Mouser search features are disabled."
                ),
                key_path=key_display,
            )

        if self._disabled_status == "disabled_invalid_key":
            return MouserStatus(
                enabled=False,
                configured=True,
                validated=False,
                status="disabled_invalid_key",
                warning=self._disabled_warning,
                key_path=key_display,
            )

        if verify_live:
            try:
                self._post_json(
                    "/v1/search/partnumber",
                    {
                        "SearchByPartRequest": {
                            "mouserPartNumber": "LM358",
                            "partSearchOptions": "Exact",
                        }
                    },
                )
            except MouserAuthError:
                return MouserStatus(
                    enabled=False,
                    configured=True,
                    validated=False,
                    status="disabled_invalid_key",
                    warning=self._disabled_warning
                    or "Mouser API key is invalid or unauthorized. Mouser search features are disabled.",
                    key_path=key_display,
                )
            except MouserApiError as exc:
                return MouserStatus(
                    enabled=False,
                    configured=True,
                    validated=False,
                    status="disabled_unreachable",
                    warning=(
                        f"Mouser API is currently unreachable ({exc}). "
                        "Mouser search features are disabled."
                    ),
                    key_path=key_display,
                )
            return MouserStatus(
                enabled=True,
                configured=True,
                validated=True,
                status="enabled",
                warning=None,
                key_path=key_display,
            )

        return MouserStatus(
            enabled=True,
            configured=True,
            validated=self._validated,
            status="enabled" if self._validated else "unverified",
            warning=None,
            key_path=key_display,
        )

    def _get_api_key(self) -> str:
        if self._explicit_api_key is not None:
            if not self._explicit_api_key:
                raise MouserConfigError("Explicit Mouser API key is empty.")
            return self._explicit_api_key
        return load_mouser_api_key(self._key_path)

    def _post_json(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._disabled_status == "disabled_invalid_key":
            raise MouserAuthError(
                self._disabled_warning
                or "Mouser API key is invalid or unauthorized. Mouser search features are disabled."
            )

        api_key = self._get_api_key()
        self._limiter.wait()

        url = f"{MOUSER_BASE_URL}{endpoint}?apiKey={urllib.parse.quote(api_key, safe='')}"
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )

        try:
            with self._transport(req, timeout=self._timeout_s) as resp:
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            detail = _redact_api_key(f"HTTP {exc.code}: {exc.reason}", api_key)
            if exc.code in (401, 403):
                self._disabled_status = "disabled_invalid_key"
                self._disabled_warning = (
                    "Mouser API key is invalid or unauthorized. "
                    "Mouser search features are disabled."
                )
                raise MouserAuthError(f"Mouser API authentication failed ({detail}).") from None
            raise MouserApiError(f"Mouser API request failed ({detail}).") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            detail = _redact_api_key(str(exc), api_key)
            raise MouserApiError(f"Mouser API network error: {detail}") from None

        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            detail = _redact_api_key(str(exc), api_key)
            raise MouserApiError(f"Invalid JSON from Mouser API: {detail}") from None

        errors = data.get("Errors") or []
        if errors:
            messages = [
                _redact_api_key(str(e.get("Message") or e), api_key)
                for e in errors
            ]
            joined = "; ".join(messages)
            if any(_is_auth_error_message(m) for m in messages):
                self._disabled_status = "disabled_invalid_key"
                self._disabled_warning = (
                    "Mouser API key is invalid or unauthorized. "
                    "Mouser search features are disabled."
                )
                raise MouserAuthError(f"Mouser API authentication error: {joined}")
            raise MouserApiError(f"Mouser API error: {joined}")

        self._validated = True
        self._disabled_status = None
        self._disabled_warning = None
        return data

    def _to_response(
        self,
        data: dict[str, Any],
        *,
        query: str,
        mode: str,
        manufacturer: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> MouserSearchResponse:
        sr = data.get("SearchResults") or {}
        raw_parts = list(sr.get("Parts") or [])
        if limit is not None:
            raw_parts = raw_parts[: max(1, min(int(limit), MAX_RECORDS_PER_CALL))]
        parts = tuple(_parse_part(p) for p in raw_parts)
        try:
            total = int(sr.get("NumberOfResult") or len(parts))
        except (TypeError, ValueError):
            total = len(parts)
        return MouserSearchResponse(
            query=query,
            mode=mode,
            manufacturer=manufacturer,
            total_results=total,
            returned_count=len(parts),
            parts=parts,
        )

    def search_by_keyword(
        self,
        keyword: str,
        *,
        records: int = 10,
        starting_record: int = 0,
        in_stock_only: bool = True,
        rohs_only: bool = False,
    ) -> MouserSearchResponse:
        """Search Mouser parts by keyword (``POST /api/v1/search/keyword``)."""
        q = keyword.strip()
        if not q:
            raise ValueError("Search keyword must not be empty.")
        clamped = max(1, min(int(records), MAX_RECORDS_PER_CALL))
        payload = {
            "SearchByKeywordRequest": {
                "keyword": q,
                "records": clamped,
                "startingRecord": max(0, int(starting_record)),
                "searchOptions": _build_search_options(
                    in_stock_only=in_stock_only, rohs_only=rohs_only
                ),
                "searchWithYourSignUpLanguage": "English",
            }
        }
        data = self._post_json("/v1/search/keyword", payload)
        return self._to_response(data, query=q, mode="keyword", limit=clamped)

    def search_by_partnumber(
        self,
        part_number: str,
        *,
        exact: bool = False,
        limit: int = MAX_RECORDS_PER_CALL,
    ) -> MouserSearchResponse:
        """Search Mouser parts by part number (``POST /api/v1/search/partnumber``)."""
        q = part_number.strip()
        if not q:
            raise ValueError("Part number must not be empty.")
        payload = {
            "SearchByPartRequest": {
                "mouserPartNumber": q,
                "partSearchOptions": "Exact" if exact else "None",
            }
        }
        data = self._post_json("/v1/search/partnumber", payload)
        return self._to_response(data, query=q, mode="partnumber", limit=limit)

    def search_by_keyword_and_manufacturer(
        self,
        keyword: str,
        manufacturer_name: str,
        *,
        records: int = 10,
        starting_record: int = 0,
        in_stock_only: bool = True,
        rohs_only: bool = False,
    ) -> MouserSearchResponse:
        """Search by keyword and manufacturer (``POST /api/v2/search/keywordandmanufacturer``)."""
        q = keyword.strip()
        mfg = manufacturer_name.strip()
        if not q or not mfg:
            raise ValueError("Both keyword and manufacturer_name must be non-empty.")
        clamped = max(1, min(int(records), MAX_RECORDS_PER_CALL))
        payload = {
            "SearchByKeywordMfrNameRequest": {
                "manufacturerName": mfg,
                "keyword": q,
                "records": clamped,
                "startingRecord": max(0, int(starting_record)),
                "searchOptions": _build_search_options(
                    in_stock_only=in_stock_only, rohs_only=rohs_only
                ),
                "searchWithYourSignUpLanguage": "English",
            }
        }
        data = self._post_json("/v2/search/keywordandmanufacturer", payload)
        return self._to_response(
            data, query=q, mode="keyword", manufacturer=mfg, limit=clamped
        )

    def search_by_partnumber_and_manufacturer(
        self,
        part_number: str,
        manufacturer_name: str,
        *,
        exact: bool = False,
        limit: int = MAX_RECORDS_PER_CALL,
    ) -> MouserSearchResponse:
        """Search by part number and manufacturer (``POST /api/v2/search/partnumberandmanufacturer``)."""
        q = part_number.strip()
        mfg = manufacturer_name.strip()
        if not q or not mfg:
            raise ValueError("Both part_number and manufacturer_name must be non-empty.")
        payload = {
            "SearchByPartMfrNameRequest": {
                "manufacturerName": mfg,
                "mouserPartNumber": q,
                "partSearchOptions": "Exact" if exact else "None",
            }
        }
        data = self._post_json("/v2/search/partnumberandmanufacturer", payload)
        return self._to_response(
            data, query=q, mode="partnumber", manufacturer=mfg, limit=limit
        )

    def search(
        self,
        query: str,
        *,
        mode: str = "keyword",
        manufacturer: Optional[str] = None,
        in_stock_only: bool = True,
        rohs_only: bool = False,
        exact: bool = False,
        limit: int = 10,
    ) -> MouserSearchResponse:
        """Unified dispatcher across the four Mouser search endpoints."""
        normalized_mode = mode.strip().lower()
        if normalized_mode not in ("keyword", "partnumber"):
            raise ValueError(
                f"Unsupported search mode '{mode}' (expected 'keyword' or 'partnumber')."
            )
        clamped = max(1, min(int(limit), MAX_RECORDS_PER_CALL))
        mfg = manufacturer.strip() if manufacturer and manufacturer.strip() else None

        if normalized_mode == "partnumber":
            if mfg:
                return self.search_by_partnumber_and_manufacturer(
                    query, mfg, exact=exact, limit=clamped
                )
            return self.search_by_partnumber(query, exact=exact, limit=clamped)

        if mfg:
            return self.search_by_keyword_and_manufacturer(
                query,
                mfg,
                records=clamped,
                in_stock_only=in_stock_only,
                rohs_only=rohs_only,
            )
        return self.search_by_keyword(
            query,
            records=clamped,
            in_stock_only=in_stock_only,
            rohs_only=rohs_only,
        )
