"""3D solids: the far-vertex rule and non-empty wireframes."""

from __future__ import annotations

from svg_mcp.model.document import Document
from svg_mcp.ops.solids import add_box3d, add_cone3d, add_cylinder3d, add_sphere3d


def test_box_has_twelve_edges_and_three_hidden_at_the_far_vertex() -> None:
    doc = Document.create(300, 300)
    result = add_box3d(
        doc,
        origin=(0.0, 0.0, 0.0),
        u=(60.0, 0.0, 0.0),
        v=(0.0, 40.0, 0.0),
        w=(0.0, 0.0, 50.0),
        origin_screen=(100.0, 200.0),
    )
    assert len(result["vertices"]) == 8
    assert len(result["hidden_edges"]) == 3
    assert len(result["nodes"]) == 12


def test_other_solids_add_nodes() -> None:
    doc = Document.create(300, 300)
    assert add_sphere3d(doc, center=(0.0, 0.0, 0.0), radius=40.0, origin_screen=(150, 150))["nodes"]
    assert add_cone3d(
        doc,
        base_center=(0.0, 0.0, 0.0),
        radius=40.0,
        apex=(0.0, 0.0, 80.0),
        origin_screen=(150, 200),
    )["nodes"]
    assert add_cylinder3d(
        doc,
        base_center=(0.0, 0.0, 0.0),
        radius=40.0,
        height=80.0,
        origin_screen=(150, 200),
    )["nodes"]
