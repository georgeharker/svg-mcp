"""Filesystem confinement and the tool profiles."""

from __future__ import annotations

import pytest

from svg_mcp.fs import resolve_read, resolve_write
from svg_mcp.model.errors import InvalidArgument
from svg_mcp.profile import active_profile


def test_read_inside_a_root_is_allowed(tmp_path: object) -> None:
    from pathlib import Path

    root = Path(str(tmp_path))
    target = root / "x.svg"
    target.write_text("<svg/>", encoding="utf-8")
    assert resolve_read(str(target), (str(root),)) == target


def test_read_outside_a_root_is_rejected() -> None:
    with pytest.raises(InvalidArgument):
        resolve_read("/etc/passwd", ("/tmp",))


def test_no_roots_disables_paths() -> None:
    with pytest.raises(InvalidArgument):
        resolve_write("/tmp/x.svg", ())


def test_profiles() -> None:
    assert active_profile(None) is None
    allowed = active_profile("illustrator")
    assert allowed is not None
    assert "add_math" in allowed
    with pytest.raises(ValueError):
        active_profile("nope")
