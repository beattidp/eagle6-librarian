"""ToS-compliant, ephemeral, rate-limited DigiKey ProductSearch v4 API client.

Design constraints enforced by this module (per DigiKey API User Agreement):
- **OAuth 2.0 ``client_credentials`` flow:** Reads ``CLIENT_ID:CLIENT_SECRET``
  from ``~/.digikey-api-key``, exchanges them for a short-lived in-memory Bearer
  token via ``POST /v1/oauth2/token``, and never writes tokens or secrets to disk.
- **No caching or persistence:** All API responses are returned strictly in
  memory (``ephemeral_only: true``) and are never cached or stored on disk.
- **Mandatory attribution & unmodified links:** Every response carries
  :data:`DIGIKEY_ATTRIBUTION` and preserves unmodified ``ProductUrl`` and
  ``DatasheetUrl`` fields.
- **Throttling protection:** Spaces requests by at least
  :data:`DEFAULT_MIN_INTERVAL_S` seconds and maps HTTP ``403``/``429`` to a
  fail-closed ``disabled_throttled`` state (DigiKey enforces a 10-minute
  ``403 Forbidden`` lockout when per-second limits are exceeded).
- **Zero external dependencies:** Implemented using the Python standard library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Optional, Sequence
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_DIGIKEY_KEY_PATH: Path = Path.home() / ".digikey-api-key"
DIGIKEY_ATTRIBUTION: str = "Data provided by DigiKey"
DIGIKEY_SOURCE_NAME: str = "DigiKey"
DIGIKEY_TOKEN_URL: str = "https://api.digikey.com/v1/oauth2/token"
DIGIKEY_BASE_URL: str = "https://api.digikey.com/products/v4"
DEFAULT_MIN_INTERVAL_S: float = 1.2
MAX_LIMIT_PER_CALL: int = 50


class DigiKeyError(RuntimeError):
    """Base exception for DigiKey API client errors."""


class DigiKeyConfigError(DigiKeyError):
    """Raised when ``~/.digikey-api-key`` is missing, empty, or malformed."""


class DigiKeyApiError(DigiKeyError):
    """Raised when a DigiKey API request fails."""


class DigiKeyAuthError(DigiKeyApiError):
    """Raised when DigiKey OAuth2 credentials or token are rejected."""


class DigiKeyThrottleError(DigiKeyApiError):
    """Raised when DigiKey returns HTTP 403/429 (rate-limit lockout)."""


def _redact_secrets(text: str, secrets: Sequence[str]) -> str:
    """Scrub raw and URL-encoded credential/token strings from error messages."""
    sanitized = text
    for secret in secrets:
        if not secret:
            continue
        sanitized = sanitized.replace(secret, "[REDACTED]")
        encoded = urllib.parse.quote(secret, safe="")
        if encoded != secret:
            sanitized = sanitized.replace(encoded, "[REDACTED]")
    return sanitized


def load_digikey_credentials(key_path: Path | str | None = None) -> tuple[str, str]:
    """Load ``(client_id, client_secret)`` from ``~/.digikey-api-key``."""
    path = Path(key_path).expanduser() if key_path is not None else DEFAULT_DIGIKEY_KEY_PATH
    if not path.is_file():
        raise DigiKeyConfigError(
            f"DigiKey API key file not found at '{path}'. "
            "Place your 'CLIENT_ID:CLIENT_SECRET' in '~/.digikey-api-key'."
        )
    raw = path.read_text(encoding="utf-8").strip()
    if not raw or ":" not in raw:
        raise DigiKeyConfigError(
            f"DigiKey API key file '{path}' must contain 'CLIENT_ID:CLIENT_SECRET'."
        )
    client_id, client_secret = raw.split(":", 1)
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not client_id or not client_secret:
        raise DigiKeyConfigError(
            f"DigiKey API key file '{path}' has an empty client ID or client secret."
        )
    return client_id, client_secret


def is_digikey_configured(key_path: Path | str | None = None) -> bool:
    """Return ``True`` if a well-formed ``CLIENT_ID:CLIENT_SECRET`` file exists."""
    try:
        load_digikey_credentials(key_path)
        return True
    except DigiKeyConfigError:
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
        with self._lock:
            now = self._clock()
            if self._last_call is not None and self._min_interval_s > 0.0:
                remaining = self._min_interval_s - (now - self._last_call)
                if remaining > 0.0:
                    self._sleeper(remaining)
                    now = self._clock()
            self._last_call = now


@dataclass(frozen=True)
class DigiKeyStatus:
    """Availability and validation status for DigiKey ProductSearch v4."""

    enabled: bool
    configured: bool
    validated: bool
    status: str  # "enabled" | "unverified" | "disabled_missing_key" | "disabled_invalid_key" | "disabled_throttled" | "disabled_unreachable"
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


@dataclass(frozen=True)
class DigiKeyParameter:
    """Single parametric specification entry from DigiKey v4."""

    name: str
    value: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "value": self.value}


@dataclass(frozen=True)
class DigiKeyPart:
    """Normalized, ephemeral part record returned by DigiKey ProductSearch v4."""

    manufacturer: str
    mpn: str
    digikey_part_number: str
    category: str
    description: str
    detailed_description: str
    datasheet_url: str
    datasheet_available: bool
    product_url: str
    product_status: str
    quantity_available: Optional[int]
    unit_price: Optional[float]
    normally_stocking: bool
    discontinued: bool
    end_of_life: bool
    photo_url: str
    package_case: str
    supplier_device_package: str
    parameters: tuple[DigiKeyParameter, ...] = field(default_factory=tuple)
    source: str = DIGIKEY_SOURCE_NAME

    def to_dict(self) -> dict[str, Any]:
        return {
            "manufacturer": self.manufacturer,
            "mpn": self.mpn,
            "digikey_part_number": self.digikey_part_number,
            "category": self.category,
            "description": self.description,
            "detailed_description": self.detailed_description,
            "datasheet_url": self.datasheet_url,
            "datasheet_available": self.datasheet_available,
            "product_url": self.product_url,
            "product_status": self.product_status,
            "quantity_available": self.quantity_available,
            "unit_price": self.unit_price,
            "normally_stocking": self.normally_stocking,
            "discontinued": self.discontinued,
            "end_of_life": self.end_of_life,
            "photo_url": self.photo_url,
            "package_case": self.package_case,
            "supplier_device_package": self.supplier_device_package,
            "parameters": [p.to_dict() for p in self.parameters],
            "source": self.source,
        }


@dataclass(frozen=True)
class DigiKeySearchResponse:
    """Ephemeral DigiKey ProductSearch v4 response with mandatory attribution."""

    query: str
    total_results: int
    returned_count: int
    parts: tuple[DigiKeyPart, ...]
    attribution: str = DIGIKEY_ATTRIBUTION
    source: str = DIGIKEY_SOURCE_NAME
    ephemeral_only: bool = True
    notes: str = (
        "Live, ephemeral response. Do not cache, persist, or store DigiKey "
        "catalog/pricing/stock data to disk, databases, or memory ledgers. "
        "Keep DigiKey results distinctly attributed from other distributors."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "total_results": self.total_results,
            "returned_count": self.returned_count,
            "parts": [p.to_dict() for p in self.parts],
            "attribution": self.attribution,
            "source": self.source,
            "ephemeral_only": self.ephemeral_only,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class DigiKeyMediaItem:
    """Single media link entry from ``GET /search/{productNumber}/media``."""

    media_type: str
    title: str
    url: str
    thumbnail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "media_type": self.media_type,
            "title": self.title,
            "url": self.url,
            "thumbnail": self.thumbnail,
        }


def _parse_product(raw: dict[str, Any]) -> DigiKeyPart:
    mfg_obj = raw.get("Manufacturer") or {}
    mfg_name = str(mfg_obj.get("Name") or "") if isinstance(mfg_obj, dict) else str(mfg_obj)
    cat_obj = raw.get("Category") or {}
    cat_name = str(cat_obj.get("Name") or "") if isinstance(cat_obj, dict) else str(cat_obj)
    desc_obj = raw.get("Description") or {}
    desc_short = str(desc_obj.get("ProductDescription") or "") if isinstance(desc_obj, dict) else str(desc_obj)
    desc_detail = str(desc_obj.get("DetailedDescription") or "") if isinstance(desc_obj, dict) else ""
    status_obj = raw.get("ProductStatus") or {}
    status_text = str(status_obj.get("Status") or "") if isinstance(status_obj, dict) else str(status_obj)

    variations = raw.get("ProductVariations") or []
    dk_pn = ""
    if variations and isinstance(variations[0], dict):
        dk_pn = str(variations[0].get("DigiKeyProductNumber") or "")

    ds_url = str(raw.get("DatasheetUrl") or "").strip()
    params_list: list[DigiKeyParameter] = []
    pkg_case = ""
    supplier_pkg = ""
    for item in raw.get("Parameters") or []:
        if not isinstance(item, dict):
            continue
        pname = str(item.get("ParameterText") or "")
        pval = str(item.get("ValueText") or "")
        if pname:
            params_list.append(DigiKeyParameter(name=pname, value=pval))
            low = pname.lower()
            if low == "package / case":
                pkg_case = pval
            elif low == "supplier device package":
                supplier_pkg = pval

    qty_raw = raw.get("QuantityAvailable")
    try:
        qty_val: Optional[int] = int(qty_raw) if qty_raw is not None else None
    except (TypeError, ValueError):
        qty_val = None

    price_raw = raw.get("UnitPrice")
    try:
        price_val: Optional[float] = float(price_raw) if price_raw is not None else None
    except (TypeError, ValueError):
        price_val = None

    return DigiKeyPart(
        manufacturer=mfg_name,
        mpn=str(raw.get("ManufacturerProductNumber") or ""),
        digikey_part_number=dk_pn,
        category=cat_name,
        description=desc_short,
        detailed_description=desc_detail,
        datasheet_url=ds_url,
        datasheet_available=bool(ds_url),
        product_url=str(raw.get("ProductUrl") or "").strip(),
        product_status=status_text,
        quantity_available=qty_val,
        unit_price=price_val,
        normally_stocking=bool(raw.get("NormallyStocking", False)),
        discontinued=bool(raw.get("Discontinued", False)),
        end_of_life=bool(raw.get("EndOfLife", False)),
        photo_url=str(raw.get("PhotoUrl") or "").strip(),
        package_case=pkg_case,
        supplier_device_package=supplier_pkg,
        parameters=tuple(params_list),
    )


class DigiKeyClient:
    """Rate-limited, zero-cache client for DigiKey ProductSearch v4."""

    def __init__(
        self,
        *,
        key_path: Path | str | None = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        timeout_s: float = 15.0,
        transport: Optional[Callable[..., Any]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._key_path = key_path
        self._explicit_client_id = client_id.strip() if client_id else None
        self._explicit_client_secret = client_secret.strip() if client_secret else None
        self._timeout_s = float(timeout_s)
        self._transport = transport or urllib.request.urlopen
        self._clock = clock
        self._limiter = _RateLimiter(
            min_interval_s=min_interval_s, clock=clock, sleeper=sleeper
        )
        self._token_lock = threading.Lock()
        self._access_token: Optional[str] = None
        self._token_expires_at: float = 0.0
        self._validated: bool = False
        self._disabled_status: Optional[str] = None
        self._disabled_warning: Optional[str] = None

    def _display_key_path(self) -> str:
        if self._explicit_client_id is not None:
            return "<explicit>"
        if self._key_path is None:
            return "~/.digikey-api-key"
        return str(self._key_path)

    def _get_credentials(self) -> tuple[str, str]:
        if self._explicit_client_id is not None or self._explicit_client_secret is not None:
            if not self._explicit_client_id or not self._explicit_client_secret:
                raise DigiKeyConfigError("Explicit DigiKey client ID/secret must both be non-empty.")
            return self._explicit_client_id, self._explicit_client_secret
        return load_digikey_credentials(self._key_path)

    def reset_status(self) -> None:
        """Clear cached in-memory token, validation, and disabled state."""
        with self._token_lock:
            self._access_token = None
            self._token_expires_at = 0.0
        self._validated = False
        self._disabled_status = None
        self._disabled_warning = None

    def _ensure_token(self) -> tuple[str, str]:
        """Return ``(client_id, access_token)``, refreshing via OAuth2 if needed."""
        if self._disabled_status == "disabled_invalid_key":
            raise DigiKeyAuthError(
                self._disabled_warning
                or "DigiKey API credentials are invalid or unauthorized. DigiKey features are disabled."
            )
        if self._disabled_status == "disabled_throttled":
            raise DigiKeyThrottleError(
                self._disabled_warning
                or "DigiKey API is temporarily throttled (403/429). Wait before retrying."
            )

        client_id, client_secret = self._get_credentials()
        with self._token_lock:
            if self._access_token and self._clock() < self._token_expires_at:
                return client_id, self._access_token

            self._limiter.wait()
            body = urllib.parse.urlencode(
                {
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                DIGIKEY_TOKEN_URL,
                data=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with self._transport(req, timeout=self._timeout_s) as resp:
                    raw_bytes = resp.read()
            except urllib.error.HTTPError as exc:
                detail = _redact_secrets(
                    f"HTTP {exc.code}: {exc.reason}", (client_id, client_secret)
                )
                if exc.code in (400, 401):
                    self._disabled_status = "disabled_invalid_key"
                    self._disabled_warning = (
                        "DigiKey API credentials are invalid or unauthorized. "
                        "DigiKey search features are disabled."
                    )
                    raise DigiKeyAuthError(f"DigiKey OAuth2 failed ({detail}).") from None
                if exc.code in (403, 429):
                    self._disabled_status = "disabled_throttled"
                    self._disabled_warning = (
                        "DigiKey API returned HTTP 403/429 (possible 10-minute throttle lockout). "
                        "DigiKey search features are temporarily disabled."
                    )
                    raise DigiKeyThrottleError(f"DigiKey OAuth2 throttled ({detail}).") from None
                raise DigiKeyApiError(f"DigiKey OAuth2 failed ({detail}).") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                detail = _redact_secrets(str(exc), (client_id, client_secret))
                raise DigiKeyApiError(f"DigiKey OAuth2 network error: {detail}") from None

            try:
                data = json.loads(raw_bytes.decode("utf-8"))
                token = str(data["access_token"])
                expires_in = float(data.get("expires_in", 600))
            except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                detail = _redact_secrets(str(exc), (client_id, client_secret))
                raise DigiKeyApiError(f"Invalid DigiKey OAuth2 response: {detail}") from None

            self._access_token = token
            self._token_expires_at = self._clock() + max(0.0, expires_in - 30.0)
            self._validated = True
            self._disabled_status = None
            self._disabled_warning = None
            return client_id, token

    def _request_json(
        self,
        method: str,
        endpoint: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        client_id, token = self._ensure_token()
        self._limiter.wait()

        url = f"{DIGIKEY_BASE_URL}{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}",
            "X-DIGIKEY-Client-Id": client_id,
            "X-DIGIKEY-Locale-Site": "US",
            "X-DIGIKEY-Locale-Language": "en",
            "X-DIGIKEY-Locale-Currency": "USD",
            "Accept": "application/json",
        }
        body: Optional[bytes] = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        secrets = (client_id, token)
        try:
            with self._transport(req, timeout=self._timeout_s) as resp:
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            detail = _redact_secrets(f"HTTP {exc.code}: {exc.reason}", secrets)
            if exc.code == 401:
                with self._token_lock:
                    self._access_token = None
                    self._token_expires_at = 0.0
                self._disabled_status = "disabled_invalid_key"
                self._disabled_warning = (
                    "DigiKey API credentials are invalid or unauthorized. "
                    "DigiKey search features are disabled."
                )
                raise DigiKeyAuthError(f"DigiKey API authentication failed ({detail}).") from None
            if exc.code in (403, 429):
                self._disabled_status = "disabled_throttled"
                self._disabled_warning = (
                    "DigiKey API returned HTTP 403/429 (possible 10-minute throttle lockout). "
                    "DigiKey search features are temporarily disabled."
                )
                raise DigiKeyThrottleError(f"DigiKey API throttled ({detail}).") from None
            raise DigiKeyApiError(f"DigiKey API request failed ({detail}).") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            detail = _redact_secrets(str(exc), secrets)
            raise DigiKeyApiError(f"DigiKey API network error: {detail}") from None

        try:
            return json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            detail = _redact_secrets(str(exc), secrets)
            raise DigiKeyApiError(f"Invalid JSON from DigiKey API: {detail}") from None

    def check_status(self, *, verify_live: bool = False) -> DigiKeyStatus:
        """Check whether DigiKey API features are enabled, missing, invalid, or throttled."""
        key_display = self._display_key_path()
        try:
            self._get_credentials()
        except DigiKeyConfigError:
            return DigiKeyStatus(
                enabled=False,
                configured=False,
                validated=False,
                status="disabled_missing_key",
                warning=(
                    f"DigiKey API credentials not found or malformed at '{key_display}'. "
                    "Expected 'CLIENT_ID:CLIENT_SECRET'. DigiKey search features are disabled."
                ),
                key_path=key_display,
            )

        if self._disabled_status in ("disabled_invalid_key", "disabled_throttled"):
            return DigiKeyStatus(
                enabled=False,
                configured=True,
                validated=False,
                status=self._disabled_status,
                warning=self._disabled_warning,
                key_path=key_display,
            )

        if verify_live:
            try:
                self._ensure_token()
            except DigiKeyAuthError:
                return DigiKeyStatus(
                    enabled=False,
                    configured=True,
                    validated=False,
                    status="disabled_invalid_key",
                    warning=self._disabled_warning
                    or "DigiKey API credentials are invalid or unauthorized.",
                    key_path=key_display,
                )
            except DigiKeyThrottleError:
                return DigiKeyStatus(
                    enabled=False,
                    configured=True,
                    validated=False,
                    status="disabled_throttled",
                    warning=self._disabled_warning
                    or "DigiKey API is temporarily throttled.",
                    key_path=key_display,
                )
            except DigiKeyApiError as exc:
                return DigiKeyStatus(
                    enabled=False,
                    configured=True,
                    validated=False,
                    status="disabled_unreachable",
                    warning=(
                        f"DigiKey API is currently unreachable ({exc}). "
                        "DigiKey search features are disabled."
                    ),
                    key_path=key_display,
                )
            return DigiKeyStatus(
                enabled=True,
                configured=True,
                validated=True,
                status="enabled",
                warning=None,
                key_path=key_display,
            )

        return DigiKeyStatus(
            enabled=True,
            configured=True,
            validated=self._validated,
            status="enabled" if self._validated else "unverified",
            warning=None,
            key_path=key_display,
        )

    def search_keyword(
        self,
        keywords: str,
        *,
        limit: int = 10,
        offset: int = 0,
        in_stock_only: bool = True,
        exclude_marketplace: bool = True,
    ) -> DigiKeySearchResponse:
        """Search DigiKey parts by keyword/MPN (``POST /search/keyword``)."""
        q = keywords.strip()
        if not q:
            raise ValueError("Search query must not be empty.")
        clamped = max(1, min(int(limit), MAX_LIMIT_PER_CALL))
        payload: dict[str, Any] = {
            "Keywords": q,
            "Limit": clamped,
            "Offset": max(0, int(offset)),
            "FilterOptionsRequest": {
                "MarketPlaceFilter": "ExcludeMarketPlace" if exclude_marketplace else "NoFilter",
                "SearchOptions": ["InStock"] if in_stock_only else [],
            },
        }
        data = self._request_json("POST", "/search/keyword", payload)
        raw_products = list(data.get("Products") or [])[:clamped]
        parts = tuple(_parse_product(p) for p in raw_products if isinstance(p, dict))
        try:
            total = int(data.get("ProductsCount") or len(parts))
        except (TypeError, ValueError):
            total = len(parts)
        return DigiKeySearchResponse(
            query=q,
            total_results=total,
            returned_count=len(parts),
            parts=parts,
        )

    def get_product_details(self, product_number: str) -> dict[str, Any]:
        """Fetch expanded details for a single part (``GET /search/{pn}/productdetails``)."""
        pn = product_number.strip()
        if not pn:
            raise ValueError("product_number must not be empty.")
        quoted = urllib.parse.quote(pn, safe="")
        data = self._request_json("GET", f"/search/{quoted}/productdetails")
        prod = data.get("Product") if isinstance(data.get("Product"), dict) else data
        part = _parse_product(prod)
        return {
            "part": part.to_dict(),
            "attribution": DIGIKEY_ATTRIBUTION,
            "source": DIGIKEY_SOURCE_NAME,
            "ephemeral_only": True,
        }

    def get_product_media(self, product_number: str) -> dict[str, Any]:
        """Fetch media links for a part (``GET /search/{pn}/media``)."""
        pn = product_number.strip()
        if not pn:
            raise ValueError("product_number must not be empty.")
        quoted = urllib.parse.quote(pn, safe="")
        data = self._request_json("GET", f"/search/{quoted}/media")
        items = [
            DigiKeyMediaItem(
                media_type=str(m.get("MediaType") or ""),
                title=str(m.get("Title") or ""),
                url=str(m.get("Url") or "").strip(),
                thumbnail=str(m.get("Thumbnail") or "").strip(),
            ).to_dict()
            for m in (data.get("MediaLinks") or [])
            if isinstance(m, dict)
        ]
        return {
            "product_number": pn,
            "media": items,
            "attribution": DIGIKEY_ATTRIBUTION,
            "source": DIGIKEY_SOURCE_NAME,
            "ephemeral_only": True,
        }

    def get_substitutions(self, product_number: str) -> dict[str, Any]:
        """Fetch substitution suggestions (``GET /search/{pn}/substitutions``)."""
        pn = product_number.strip()
        if not pn:
            raise ValueError("product_number must not be empty.")
        quoted = urllib.parse.quote(pn, safe="")
        data = self._request_json("GET", f"/search/{quoted}/substitutions")
        subs = list(data.get("ProductSubstitutes") or [])
        return {
            "product_number": pn,
            "count": len(subs),
            "substitutions": subs,
            "attribution": DIGIKEY_ATTRIBUTION,
            "source": DIGIKEY_SOURCE_NAME,
            "ephemeral_only": True,
        }
