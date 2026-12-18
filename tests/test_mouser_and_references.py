"""Unit tests for MouserClient, DatasheetStore, MCP tools, and CLI subcommands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import urllib.error

import pytest

from eagle6_librarian import cli, mcp_server
from eagle6_librarian.datasheet_store import DatasheetStore
from eagle6_librarian.mouser_client import (
    MOUSER_ATTRIBUTION,
    MouserApiError,
    MouserClient,
    MouserConfigError,
    is_mouser_configured,
    load_mouser_api_key,
)


class _FakeResponse:
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        self._payload = payload
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._payload if n < 0 else self._payload[:n]

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def _sample_mouser_payload(ds_url: str = "") -> dict[str, Any]:
    return {
        "Errors": [],
        "SearchResults": {
            "NumberOfResult": 1,
            "Parts": [
                {
                    "Manufacturer": "Texas Instruments",
                    "ManufacturerPartNumber": "LM358DR",
                    "MouserPartNumber": "595-LM358DR",
                    "Category": "Operational Amplifiers - Op Amps",
                    "Description": "Dual Op Amp",
                    "DataSheetUrl": ds_url,
                    "ProductDetailUrl": "https://www.mouser.com/ProductDetail/TI/LM358DR",
                    "LifecycleStatus": None,
                    "Availability": "1000 In Stock",
                    "AvailabilityInStock": "1000",
                    "ROHSStatus": "RoHS Compliant",
                    "ImagePath": "https://www.mouser.com/images/lm358.jpg",
                    "LeadTime": "6 Weeks",
                    "Min": "1",
                    "Mult": "1",
                    "PriceBreaks": [
                        {"Quantity": 1, "Price": "$0.34", "RawPrice": 0.34, "Currency": "USD"}
                    ],
                }
            ],
        },
    }


def test_load_mouser_api_key_and_configured(tmp_path: Path) -> None:
    missing = tmp_path / "missing-key"
    assert is_mouser_configured(missing) is False
    with pytest.raises(MouserConfigError):
        load_mouser_api_key(missing)

    empty = tmp_path / "empty-key"
    empty.write_text("   \n", encoding="utf-8")
    assert is_mouser_configured(empty) is False
    with pytest.raises(MouserConfigError):
        load_mouser_api_key(empty)

    valid = tmp_path / "valid-key"
    valid.write_text("secret-test-key-123\n", encoding="utf-8")
    assert is_mouser_configured(valid) is True
    assert load_mouser_api_key(valid) == "secret-test-key-123"


def test_mouser_client_all_endpoints_and_tos_metadata() -> None:
    captured_urls: list[str] = []
    captured_bodies: list[dict[str, Any]] = []

    def fake_transport(req: Any, timeout: float = 15.0) -> _FakeResponse:
        captured_urls.append(req.full_url)
        captured_bodies.append(json.loads(req.data.decode("utf-8")))
        return _FakeResponse(json.dumps(_sample_mouser_payload("")).encode("utf-8"))

    client = MouserClient(
        api_key="test-key", min_interval_s=0.0, transport=fake_transport
    )

    r1 = client.search("LM358", mode="keyword", in_stock_only=True, rohs_only=True, limit=5)
    assert "/v1/search/keyword" in captured_urls[-1]
    assert captured_bodies[-1]["SearchByKeywordRequest"]["searchOptions"] == "RohsAndInStock"
    assert r1.attribution == MOUSER_ATTRIBUTION
    assert r1.ephemeral_only is True
    assert r1.parts[0].datasheet_available is False
    assert r1.parts[0].price_breaks[0].raw_price == 0.34

    r2 = client.search("LM358DR", mode="partnumber", exact=True)
    assert "/v1/search/partnumber" in captured_urls[-1]
    assert captured_bodies[-1]["SearchByPartRequest"]["partSearchOptions"] == "Exact"
    assert r2.returned_count == 1

    client.search("LM358", mode="keyword", manufacturer="Texas Instruments")
    assert "/v2/search/keywordandmanufacturer" in captured_urls[-1]

    client.search("LM358DR", mode="partnumber", manufacturer="Texas Instruments")
    assert "/v2/search/partnumberandmanufacturer" in captured_urls[-1]

    with pytest.raises(ValueError):
        client.search("LM358", mode="invalid")


def test_mouser_client_redacts_api_key_and_rate_limits() -> None:
    now = [100.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        now[0] += dt

    def ok_transport(req: Any, timeout: float = 15.0) -> _FakeResponse:
        return _FakeResponse(
            json.dumps(_sample_mouser_payload("https://example.com/ds.pdf")).encode("utf-8")
        )

    client = MouserClient(
        api_key="SUPER-SECRET-KEY",
        min_interval_s=2.2,
        transport=ok_transport,
        clock=fake_clock,
        sleeper=fake_sleep,
    )
    res1 = client.search_by_keyword("op amp")
    assert res1.parts[0].datasheet_available is True
    res2 = client.search_by_keyword("regulator")
    assert res2.returned_count == 1
    assert sleeps == pytest.approx([2.2])

    def err_transport(req: Any, timeout: float = 15.0) -> _FakeResponse:
        raise urllib.error.URLError(f"boom apiKey=SUPER-SECRET-KEY")

    err_client = MouserClient(
        api_key="SUPER-SECRET-KEY", min_interval_s=0.0, transport=err_transport
    )
    with pytest.raises(MouserApiError) as exc_info:
        err_client.search_by_keyword("op amp")
    assert "SUPER-SECRET-KEY" not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_datasheet_store_file_url_and_dedup(tmp_path: Path) -> None:
    store = DatasheetStore(tmp_path / "vault")
    src_pdf = tmp_path / "lm358.pdf"
    src_pdf.write_bytes(b"%PDF-1.4 dummy lm358 datasheet")

    doc1 = store.store_from_file(
        src_pdf, mpn="LM358DR", manufacturer="Texas Instruments", doc_kind="datasheet"
    )
    assert Path(doc1.local_path).is_file()
    assert doc1.to_datasheet_source_dict()["local_path"] == doc1.local_path

    # Duplicate content returns same record
    doc2 = store.store_from_file(
        src_pdf, mpn="lm358dr", manufacturer="Texas Instruments", doc_kind="datasheet"
    )
    assert doc2.doc_id == doc1.doc_id
    assert len(store.list_documents()) == 1

    # URL storage with mocked transport
    def fake_dl(req: Any, timeout: float = 20.0) -> _FakeResponse:
        return _FakeResponse(b"PNGDATA", headers={"Content-Type": "image/png"})

    doc3 = store.store_from_url(
        "https://example.com/soic8_drawing",
        mpn="LM358DR",
        manufacturer="Texas Instruments",
        doc_kind="mechanical_drawing",
        transport=fake_dl,
    )
    assert doc3.filename.endswith(".png")
    assert len(store.list_documents(mpn="LM358", doc_kind="mechanical_drawing")) == 1
    assert store.get_document(doc3.doc_id).doc_id == doc3.doc_id

    with pytest.raises(ValueError):
        store.store_from_url("file:///etc/passwd", mpn="BAD")


def test_mcp_and_cli_mouser_and_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_transport(req: Any, timeout: float = 15.0) -> _FakeResponse:
        return _FakeResponse(
            json.dumps(_sample_mouser_payload("https://example.com/lm358.pdf")).encode("utf-8")
        )

    monkeypatch.setattr(
        mcp_server,
        "_mouser_client",
        MouserClient(api_key="mcp-test-key", min_interval_s=0.0, transport=fake_transport),
    )

    m_res = mcp_server.search_mouser_parts("LM358DR", mode="partnumber", limit=2)
    assert m_res["attribution"] == MOUSER_ATTRIBUTION
    assert m_res["parts"][0]["mpn"] == "LM358DR"

    # Reference vault MCP tools
    local_pdf = tmp_path / "mech.pdf"
    local_pdf.write_bytes(b"%PDF-1.4 mechanical drawing")
    vault_dir = str(tmp_path / "vault")

    stored = mcp_server.store_part_reference(
        mpn="LM358DR",
        manufacturer="Texas Instruments",
        doc_kind="mechanical_drawing",
        local_path=str(local_pdf),
        store_dir=vault_dir,
    )
    assert stored["datasheet_source"]["local_path"].endswith(".pdf")

    listed = mcp_server.list_part_references(mpn="LM358", store_dir=vault_dir)
    assert listed["count"] == 1

    # CLI ref add + list
    rc = cli.main(
        [
            "ref",
            "add",
            "--mpn",
            "TLV70033",
            "--mfg",
            "TI",
            "--kind",
            "datasheet",
            "--file",
            str(local_pdf),
            "--store-dir",
            vault_dir,
            "--json",
        ]
    )
    assert rc == 0
    out_add = json.loads(capsys.readouterr().out)
    assert out_add["document"]["mpn"] == "TLV70033"

    rc2 = cli.main(["ref", "list", "--store-dir", vault_dir, "--json"])
    assert rc2 == 0
    out_list = json.loads(capsys.readouterr().out)
    assert out_list["count"] == 2


def test_mouser_status_fail_closed_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Missing key -> disabled_missing_key + warning notice
    missing_client = MouserClient(key_path=tmp_path / "no-key", min_interval_s=0.0)
    st_missing = missing_client.check_status(verify_live=True)
    assert st_missing.enabled is False
    assert st_missing.configured is False
    assert st_missing.status == "disabled_missing_key"
    assert st_missing.warning is not None

    monkeypatch.setattr(mcp_server, "_mouser_client", missing_client)
    mcp_st = mcp_server.get_mouser_status()
    assert mcp_st["enabled"] is False
    assert mcp_st["status"] == "disabled_missing_key"
    res_disabled = mcp_server.search_mouser_parts("LM358")
    assert res_disabled["enabled"] is False
    assert res_disabled["parts"] == []
    assert res_disabled["warning"]

    # Invalid API key via HTTP 401 -> disabled_invalid_key and no repeat calls
    calls = [0]

    def http_401(req: Any, timeout: float = 15.0) -> _FakeResponse:
        calls[0] += 1
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, None)  # type: ignore[arg-type]

    invalid_client = MouserClient(api_key="bad-key", min_interval_s=0.0, transport=http_401)
    st_401 = invalid_client.check_status(verify_live=True)
    assert st_401.enabled is False
    assert st_401.status == "disabled_invalid_key"
    assert calls[0] == 1
    # Second check fails fast without hitting transport
    st_401_cached = invalid_client.check_status(verify_live=True)
    assert st_401_cached.enabled is False
    assert calls[0] == 1

    # Invalid API key via Mouser Errors payload
    def api_auth_err(req: Any, timeout: float = 15.0) -> _FakeResponse:
        return _FakeResponse(
            json.dumps({"Errors": [{"Message": "Invalid unique identifier"}]}).encode("utf-8")
        )

    bad_id_client = MouserClient(api_key="bad-id", min_interval_s=0.0, transport=api_auth_err)
    monkeypatch.setattr(mcp_server, "_mouser_client", bad_id_client)
    res_auth = mcp_server.search_mouser_parts("LM358")
    assert res_auth["enabled"] is False
    assert res_auth["status"] == "disabled_invalid_key"

    # Unreachable network -> disabled_unreachable
    def net_err(req: Any, timeout: float = 15.0) -> _FakeResponse:
        raise urllib.error.URLError("network down")

    down_client = MouserClient(api_key="ok-key", min_interval_s=0.0, transport=net_err)
    st_down = down_client.check_status(verify_live=True)
    assert st_down.enabled is False
    assert st_down.status == "disabled_unreachable"
    assert st_down.warning is not None

    # Valid live probe -> enabled + validated
    def ok_transport(req: Any, timeout: float = 15.0) -> _FakeResponse:
        return _FakeResponse(json.dumps(_sample_mouser_payload("")).encode("utf-8"))

    ok_client = MouserClient(api_key="good-key", min_interval_s=0.0, transport=ok_transport)
    st_ok = ok_client.check_status(verify_live=True)
    assert st_ok.enabled is True
    assert st_ok.validated is True
    assert st_ok.status == "enabled"
    assert st_ok.warning is None

    # CLI mouser-status --json
    rc_status = cli.main(["mouser-status", "--json"])
    out_status = json.loads(capsys.readouterr().out)
    assert "enabled" in out_status
    assert rc_status in (0, 1)
