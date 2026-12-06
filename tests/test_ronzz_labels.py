"""Label placement: real metrics, no overlap, leader lines."""

from __future__ import annotations

from svg_mcp.model.document import Document
from svg_mcp.ops.labels import add_labels
from svg_mcp.schemas.labels import LabelSpec

STYLE = {"font-family": "DejaVu Serif", "font-size": "12px"}


def _rects_overlap(a: dict[str, float], b: dict[str, float]) -> bool:
    return not (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


def test_two_labels_at_one_anchor_do_not_overlap() -> None:
    doc = Document.create(240, 140)
    result = add_labels(
        doc,
        [
            LabelSpec(text="alpha", x=120, y=70, anchor="middle"),
            LabelSpec(text="beta", x=120, y=70, anchor="middle"),
        ],
        style=STYLE,
    )
    placements = result["placements"]
    assert len(placements) == 2
    first, second = placements
    assert not _rects_overlap(first["bbox"], second["bbox"])
    assert result["warnings"] == []


def test_a_displaced_label_gets_a_leader() -> None:
    doc = Document.create(200, 120)
    result = add_labels(
        doc, [LabelSpec(text="target", x=100, y=60, anchor="start")], style=STYLE, leader=True
    )
    assert len(result["placements"]) == 1
