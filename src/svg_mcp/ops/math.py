"""Add a typeset formula as a path node (the ``add_math`` op)."""

from __future__ import annotations

from ..math import math_path
from ..model.document import Document
from ..model.handles import NodeRef
from .construct import add_path

Style = dict[str, str]


def add_math(
    doc: Document,
    *,
    tex: str,
    x: float,
    y: float,
    size: float = 16.0,
    color: str = "#1a1a1a",
    name: str | None = None,
) -> NodeRef:
    """Typeset ``tex`` and add it at the baseline ``(x, y)`` as one path node."""
    rendered = math_path(tex, size)
    style: Style = {"fill": color, "stroke": "none"}
    ref = add_path(
        doc,
        d=rendered.d,
        name=name,
        style=style,
        transform=f"translate({x} {y})",
        themed=False,
    )
    element = doc.resolve(ref.id)
    element.set("data-math", "1")
    return ref
