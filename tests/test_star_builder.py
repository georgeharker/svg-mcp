"""ops.paths._star builds stars the way inkex.PathElement.star does.

_star exists only so a checker sees rounded as the float it is (star() is unannotated); it
calls inkex's private _starpath. These tests pin it to star() itself, so an inkex change that
breaks the match fails here rather than quietly drawing different stars.
"""

from __future__ import annotations

import inkex
import pytest

from svg_mcp.ops.paths import _star

ATTRS = (
    "sodipodi:cx",
    "sodipodi:cy",
    "sodipodi:r1",
    "sodipodi:r2",
    "sodipodi:arg1",
    "sodipodi:arg2",
    "sodipodi:sides",
    "inkscape:rounded",
    "inkscape:flatsided",
    "sodipodi:type",
)


@pytest.mark.parametrize(
    ("center", "radii", "sides", "rounded", "flatsided"),
    [
        ((50.0, 50.0), (40.0, 20.0), 5, 0, False),
        ((10.5, -3.25), (12.0, 4.0), 7, 1, False),
        ((0.0, 0.0), (30.0, 30.0), 6, 0, True),
        ((100.0, 80.0), (25.0, 10.0), 3, 2, True),
        ((5.0, 5.0), (8.0, 2.0), 2, 1, False),
    ],
)
def test_star_matches_inkex(
    center: tuple[float, float],
    radii: tuple[float, float],
    sides: int,
    rounded: int,
    flatsided: bool,
) -> None:
    """Whole-number rounding (star()'s own typing; 1 and 2 exercise the curved corners)."""
    ours = _star(center, radii, sides=sides, rounded=rounded, flatsided=flatsided)
    theirs = inkex.PathElement.star(
        center, radii, sides=sides, rounded=rounded, flatsided=flatsided
    )
    for attr in ATTRS:
        assert ours.get(attr) == theirs.get(attr), attr
    assert str(ours.path) == str(theirs.path)


def test_a_fractional_rounding_is_stored_and_curves_the_corners() -> None:
    """The case star()'s typing can't express: a fraction, as Inkscape stores it."""
    star = _star((50.0, 50.0), (40.0, 20.0), sides=5, rounded=0.3, flatsided=False)
    assert star.get("inkscape:rounded") == "0.3"
    assert " c " in f" {star.path} "  # rounded corners are curves
    plain = _star((50.0, 50.0), (40.0, 20.0), sides=5, rounded=0, flatsided=False)
    assert " c " not in f" {plain.path} "
