"""Smoke tests verifying package scaffold and version metadata."""

from __future__ import annotations

import eagle6_librarian


def test_package_version() -> None:
    """Verify the package exposes a non-empty semantic version string."""
    assert isinstance(eagle6_librarian.__version__, str)
    assert eagle6_librarian.__version__
