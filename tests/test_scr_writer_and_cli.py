"""Unit tests for the EAGLE v6.6.0 .scr script emitter and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eagle6_librarian.cli import main as cli_main
from eagle6_librarian.parser import parse_eagle_file
from eagle6_librarian.scr_writer import (
    emit_deviceset_script,
    emit_library_script,
    emit_package_script,
    emit_symbol_script,
    write_script,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_emit_library_script_contains_valid_eagle_commands() -> None:
    """Round-trip clean_basic.lbr to an EAGLE v6 .scr script and check key syntax."""
    doc = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr")
    lib = doc.libraries["clean_basic"]

    script = emit_library_script(lib)
    lines = script.splitlines()
    assert "GRID MM;" in lines
    assert "SET WIRE_BEND 2;" in lines
    assert lines[-1] == "GRID LAST;"
    assert "EDIT 'R0805.pac';" in lines
    assert "EDIT 'SOIC8.pac';" in lines
    assert "EDIT 'R-US.sym';" in lines
    assert "EDIT 'IC8.sym';" in lines
    assert "EDIT 'R-US.dev';" in lines
    assert "EDIT 'GENERIC-IC8.dev';" in lines
    assert any(line.startswith("SMD ") and "'1'" in line for line in lines)
    assert any(line.startswith("PIN 'VCC' Pwr ") for line in lines)
    assert "PREFIX 'R';" in lines
    assert "VALUE On;" in lines
    assert "CONNECT 'G$1.VCC' '8';" in lines
    assert "ATTRIBUTE 'MFG' 'YAGEO' VARIABLE;" in lines


def test_emit_individual_item_scripts() -> None:
    """Standalone package, symbol, and deviceset script emitters work independently."""
    doc = parse_eagle_file(FIXTURES_DIR / "clean_basic.lbr")
    lib = doc.libraries["clean_basic"]

    pkg_scr = emit_package_script(lib.packages["R0805"])
    assert "EDIT 'R0805.pac';" in pkg_scr
    assert "GRID LAST;" in pkg_scr

    sym_scr = emit_symbol_script(lib.symbols["IC8"])
    assert "EDIT 'IC8.sym';" in sym_scr

    ds_scr = emit_deviceset_script(lib.devicesets["R-US"])
    assert "EDIT 'R-US.dev';" in ds_scr


def test_write_script_protects_eagle_files_and_existing_scripts(tmp_path: Path) -> None:
    """write_script must refuse protected EAGLE extensions and accidental overwrites."""
    with pytest.raises(ValueError):
        write_script("GRID MM;\n", tmp_path / "danger.lbr")
    with pytest.raises(ValueError):
        write_script("GRID MM;\n", tmp_path / "danger.brd")
    with pytest.raises(ValueError):
        write_script("GRID MM;\n", tmp_path / "danger.sch")

    out = tmp_path / "safe.scr"
    written = write_script("GRID MM;\nGRID LAST;\n", out)
    assert written == out.resolve()
    assert out.read_text(encoding="utf-8").startswith("GRID MM;")

    with pytest.raises(FileExistsError):
        write_script("GRID MM;\n", out)

    write_script("GRID MM;\n# updated\nGRID LAST;\n", out, overwrite=True)
    assert "# updated" in out.read_text(encoding="utf-8")


def test_cli_audit_and_emit_scr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify CLI exit codes and JSON/script output for audit and emit-scr."""
    rc_clean = cli_main(["audit", str(FIXTURES_DIR / "clean_basic.lbr"), "--json"])
    assert rc_clean == 0
    clean_json = json.loads(capsys.readouterr().out)
    assert clean_json["passed"] is True

    rc_flawed = cli_main(["audit", str(FIXTURES_DIR / "flawed_audit.lbr")])
    assert rc_flawed == 1
    flawed_out = capsys.readouterr().out
    assert "PKG-001" in flawed_out
    assert "SYM-001" in flawed_out

    scr_out = tmp_path / "r0805.scr"
    rc_scr = cli_main(
        [
            "emit-scr",
            str(FIXTURES_DIR / "clean_basic.lbr"),
            "--package",
            "R0805",
            "-o",
            str(scr_out),
        ]
    )
    assert rc_scr == 0
    assert scr_out.is_file()
    content = scr_out.read_text(encoding="utf-8")
    assert "EDIT 'R0805.pac';" in content
    assert "EDIT 'SOIC8.pac';" not in content
