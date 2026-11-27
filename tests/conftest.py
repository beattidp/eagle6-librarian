"""Shared pytest fixtures for ``eagle6-librarian``."""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    """Return the path to synthetic EAGLE v6 ``.lbr`` test fixtures."""
    return FIXTURES_DIR
