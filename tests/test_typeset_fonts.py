"""typeset's font helpers: the head table's unitsPerEm, and a font with no Unicode cmap.

Built with fontTools' FontBuilder in memory: real fonts, no font files."""

from __future__ import annotations

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

from svg_mcp import typeset


def _font(*, units_per_em: int = 1000, with_cmap: bool = True) -> TTFont:
    fb = FontBuilder(units_per_em, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    if with_cmap:
        fb.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    empty = pen.glyph()
    fb.setupGlyf({".notdef": empty, "A": empty})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "A": (600, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    font: TTFont = fb.font
    return font


def test_units_per_em_reads_the_head_table() -> None:
    assert typeset._units_per_em(_font(units_per_em=2048)) == 2048


def test_the_character_map_is_read() -> None:
    assert typeset._char_map(_font()) == {65: "A"}


def test_a_font_without_a_unicode_cmap_maps_nothing() -> None:
    """A cmap table with no Unicode subtable makes getBestCmap return None: every character
    then falls back to .notdef instead of the old crash on None.get."""
    font = _font()
    font["cmap"].tables = []
    assert font.getBestCmap() is None
    assert typeset._char_map(font) == {}


def test_a_font_without_a_cmap_table_maps_nothing() -> None:
    assert typeset._char_map(_font(with_cmap=False)) == {}
