"""Unit tests for DigiKeyClient, MCP tools, and CLI subcommands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import urllib.error

import pytest

from eagle6_librarian import cli, mcp_server
from eagle6_librarian.digikey_client import (
    DIGIKEY_ATTRIBUTION,
    DigiKeyAuthError,
    DigiKeyClient,
    DigiKeyConfigError,
    DigiKeyThrottleError,
    is_digikey_configured,
    load_digikey_credentials,
)


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, n: int = -1) -> bytes:
        return self._payload if n < 0 else self._payload[:n]

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def _sample_product() -> dict[str, Any]:
    return {
        "Manufacturer": {"Id": 488, "Name": "onsemi"},
        "ManufacturerProductNumber": "LM358DR2G",
        "ProductVariations": [{"DigiKeyProductNumber": "LM358DR2GOSTR-ND"}],
        "Category": {"Name": "Linear - Amplifiers"},
        "Description": {
            "ProductDescription": "IC OP AMP 2CH 8-SOIC",
            "DetailedDescription": "Standard Amplifier 2 Circuit 8-SOIC",
        },
        "DatasheetUrl": "https://www.onsemi.com/pdf/datasheet/lm358-d.pdf",
        "ProductUrl": "https://www.digikey.com/en/products/detail/onsemi/LM358DR2G/661123",
        "ProductStatus": {"Id": 0, "Status": "Active"},
        "QuantityAvailable": 51594,
        "UnitPrice": 0.26,
        "NormallyStocking": True,
        "Discontinued": False,
        "EndOfLife": False,
        "PhotoUrl": "https://media.digikey.com/lm358.jpg",
        "Parameters": [
            {"ParameterText": "Package / Case", "ValueText": "8-SOIC"},
            {"ParameterText": "Supplier Device Package", "ValueText": "8-SOIC"},
        ],
    }


def test_load_digikey_credentials_validation(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    assert is_digikey_configured(missing) is False
    with pytest.raises(DigiKeyConfigError):
        load_digikey_credentials(missing)

    malformed = tmp_path / "bad"
    malformed.write_text("no_colon_here", encoding="utf-8")
    assert is_digikey_configured(malformed) is False
    with pytest.raises(DigiKeyConfigError):
        load_digikey_credentials(malformed)

    valid = tmp_path / "ok"
    valid.write_text("cid_123:csec_456\n", encoding="utf-8")
    assert is_digikey_configured(valid) is True
    assert load_digikey_credentials(valid) == ("cid_123", "csec_456")


def test_digikey_client_oauth_search_details_media_subs() -> None:
    seen_urls: list[str] = []
    now = [100.0]

    def fake_transport(req: Any, timeout: float = 15.0) -> _FakeResponse:
        seen_urls.append(req.full_url)
        if "/v1/oauth2/token" in req.full_url:
            return _FakeResponse(json.dumps({"access_token": "tok_abc", "expires_in": 600}).encode("utf-8"))
        if "/search/keyword" in req.full_url:
            return _FakeResponse(json.dumps({"ProductsCount": 1, "Products": [_sample_product()]}).encode("utf-8"))
        if "/productdetails" in req.full_url:
            return _FakeResponse(json.dumps({"Product": _sample_product()}).encode("utf-8"))
        if "/media" in req.full_url:
            return _FakeResponse(
                json.dumps({"MediaLinks": [{"MediaType": "Datasheet", "Title": "DS", "Url": "https://example.com/ds.pdf", "Thumbnail": ""}]}).encode("utf-8")
            )
        if "/substitutions" in req.full_url:
            return _FakeResponse(json.dumps({"ProductSubstitutes": [{"ManufacturerProductNumber": "LM358DR"}]}).encode("utf-8"))
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    client = DigiKeyClient(
        client_id="my_id",
        client_secret="my_secret",
        min_interval_s=0.0,
        transport=fake_transport,
        clock=lambda: now[0],
    )

    res = client.search_keyword("LM358DR", limit=2)
    assert res.attribution == DIGIKEY_ATTRIBUTION
    assert res.ephemeral_only is True
    assert res.parts[0].mpn == "LM358DR2G"
    assert res.parts[0].package_case == "8-SOIC"
    assert res.parts[0].digikey_part_number == "LM358DR2GOSTR-ND"

    details = client.get_product_details("LM358DR2G")
    assert details["part"]["mpn"] == "LM358DR2G"
    media = client.get_product_media("LM358DR2G")
    assert media["media"][0]["media_type"] == "Datasheet"
    subs = client.get_substitutions("LM358DR2G")
    assert subs["count"] == 1
    # Token fetched only once across all 4 calls
    assert sum(1 for u in seen_urls if "/v1/oauth2/token" in u) == 1


def test_digikey_fail_closed_auth_throttle_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_client = DigiKeyClient(key_path=tmp_path / "none", min_interval_s=0.0)
    monkeypatch.setattr(mcp_server, "_digikey_client", missing_client)
    st = mcp_server.get_digikey_status()
    assert st["enabled"] is False
    assert st["status"] == "disabled_missing_key"
    assert mcp_server.search_digikey_parts("LM358")["enabled"] is False

    def http_401(req: Any, timeout: float = 15.0) -> _FakeResponse:
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, None)  # type: ignore[arg-type]

    bad_client = DigiKeyClient(client_id="bad_id", client_secret="bad_sec", min_interval_s=0.0, transport=http_401)
    with pytest.raises(DigiKeyAuthError):
        bad_client.search_keyword("LM358")
    assert bad_client.check_status().status == "disabled_invalid_key"

    def http_403(req: Any, timeout: float = 15.0) -> _FakeResponse:
        if "/v1/oauth2/token" in req.full_url:
            return _FakeResponse(json.dumps({"access_token": "tok", "expires_in": 600}).encode("utf-8"))
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", None, None)  # type: ignore[arg-type]

    throt_client = DigiKeyClient(client_id="id", client_secret="sec", min_interval_s=0.0, transport=http_403)
    with pytest.raises(DigiKeyThrottleError):
        throt_client.search_keyword("LM358")
    assert throt_client.check_status().status == "disabled_throttled"

    rc = cli.main(["digikey-status", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert "enabled" in out
    assert rc in (0, 1)
