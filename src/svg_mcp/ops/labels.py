"""Collision-aware label placement.

The model supplies where a label should point; this op measures the text with the real font
metrics, finds the nearest free slot that stays inside the canvas and clear of existing
geometry, and adds the text plus (optionally) a leader line and target dot. It never shrinks
text and never leaves two labels overlapping; when no slot is free it places the label anyway
and reports a warning.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass

from ..model.document import Document
from ..query import get_bbox
from ..schemas.labels import LabelSpec
from ..typeset import measure_text, parse_font_size
from .construct import add_circle, add_line, add_text

Style = dict[str, str]
Rect = tuple[float, float, float, float]

_DEFAULT_STYLE: Style = {
    "font-family": "Liberation Serif, Times New Roman, Times, serif",
    "font-size": "16px",
    "fill": "#1a1a1a",
}
_LEADER_STYLE: Style = {"stroke": "#1a1a1a", "stroke-width": "0.6", "fill": "none"}
_DOT_STYLE: Style = {"fill": "#1a1a1a", "stroke": "none"}

_ASCENT_RATIO = 0.8
_DIRECTIONS = ((0, -1), (0, 1), (1, 0), (-1, 0), (1, -1), (-1, -1), (1, 1), (-1, 1))


@dataclass(slots=True)
class Placement:
    id: str
    text: str
    x: float
    y: float
    bbox: dict[str, float]
    leader: bool


def _text_metrics(text: str, style: Style) -> tuple[float, float]:
    family = style.get("font-family", "Liberation Serif").split(",")[0].strip().strip("'\"")
    size = parse_font_size(style.get("font-size"), 16.0)
    bold = style.get("font-weight", "").strip().lower() in {
        "bold",
        "bolder",
        "600",
        "700",
        "800",
        "900",
    }
    italic = style.get("font-style", "").strip().lower() in {"italic", "oblique"}
    return measure_text(text, font_family=family, font_size=size, bold=bold, italic=italic)


def _rect(x: float, y: float, width: float, height: float, anchor: str) -> Rect:
    ascent = height * _ASCENT_RATIO
    descent = height - ascent
    if anchor == "middle":
        left = x - width / 2
    elif anchor == "end":
        left = x - width
    else:
        left = x
    return (left, y - ascent, left + width, y + descent)


def _intersects(a: Rect, b: Rect, pad: float = 0.0) -> bool:
    return not (
        a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1]
    )


def _canvas(doc: Document) -> tuple[float, float] | None:
    root = doc.svg

    def number(value: object) -> float | None:
        if value is None:
            return None
        try:
            return float(str(value).strip().removesuffix("px"))
        except ValueError:
            return None

    width = number(root.get("width"))
    height = number(root.get("height"))
    if width and height and width > 0 and height > 0:
        return width, height
    viewbox = str(root.get("viewBox") or "").replace(",", " ").split()
    if len(viewbox) == 4:
        with contextlib.suppress(ValueError):
            w, h = float(viewbox[2]), float(viewbox[3])
            if w > 0 and h > 0:
                return w, h
    return None


def _existing_rects(doc: Document) -> list[Rect]:
    rects: list[Rect] = []
    for element in doc.svg.iter():
        node_id = element.get("id")
        if node_id is None:
            continue
        tag = str(element.tag).rsplit("}", 1)[-1]
        if tag in {"svg", "defs", "style", "metadata", "namedview"}:
            continue
        if tag == "text":
            x = element.get("x")
            y = element.get("y")
            content = element.text or ""
            if x is None or y is None or not content:
                continue
            style_attr = str(element.get("style") or "")
            style: Style = {}
            for part in style_attr.split(";"):
                if ":" in part:
                    key, value = part.split(":", 1)
                    style[key.strip()] = value.strip()
            anchor = style.get("text-anchor", "start")
            with contextlib.suppress(Exception):
                width, height = _text_metrics(content, style)
                rects.append(_rect(float(x), float(y), width, height, anchor))
            continue
        with contextlib.suppress(Exception):
            box = get_bbox(doc, str(node_id))
            if box and box["width"] > 0 and box["height"] > 0:
                rects.append(
                    (
                        box["x"],
                        box["y"],
                        box["x"] + box["width"],
                        box["y"] + box["height"],
                    )
                )
    return rects


def add_labels(
    doc: Document,
    labels: list[LabelSpec],
    *,
    style: Style | None = None,
    leader: bool = True,
    margin: float = 4.0,
    name_prefix: str = "label",
) -> dict[str, object]:
    """Place ``labels`` around their anchors and add them to ``doc``."""
    if not labels:
        return {"placements": [], "warnings": []}

    occupied = _existing_rects(doc)
    canvas = _canvas(doc)
    placements: list[Placement] = []
    warnings: list[str] = []

    ordered = sorted(enumerate(labels), key=lambda item: (-item[1].priority, item[0]))
    for index, spec in ordered:
        merged: Style = {**_DEFAULT_STYLE, **(style or {}), **(spec.style or {})}
        merged["text-anchor"] = spec.anchor
        width, height = _text_metrics(spec.text, merged)

        step = height + margin
        offsets: list[tuple[float, float]] = [(0.0, 0.0)]
        for ring in range(1, 8):
            for dx, dy in _DIRECTIONS:
                offsets.append((dx * ring * (width + margin), dy * ring * step))

        chosen: tuple[float, float] | None = None
        for off_x, off_y in offsets:
            rect = _rect(spec.x + off_x, spec.y + off_y, width, height, spec.anchor)
            if canvas is not None and (
                rect[0] < 0 or rect[1] < 0 or rect[2] > canvas[0] or rect[3] > canvas[1]
            ):
                continue
            if any(_intersects(rect, other, pad=margin / 2) for other in occupied):
                continue
            chosen = (spec.x + off_x, spec.y + off_y)
            occupied.append(rect)
            break

        if chosen is None:
            chosen = (spec.x, spec.y)
            occupied.append(_rect(*chosen, width, height, spec.anchor))
            warnings.append(
                f"no free slot for label {spec.text!r}; placed at its anchor and may overlap"
            )

        has_leader = leader and (abs(chosen[0] - spec.x) > 0.01 or abs(chosen[1] - spec.y) > 0.01)
        label_style = {**merged}
        ref = add_text(
            doc,
            x=chosen[0],
            y=chosen[1],
            content=spec.text,
            name=f"{name_prefix}-{index + 1}",
            style=label_style,
            themed=False,
        )
        if has_leader:
            rect = _rect(*chosen, width, height, spec.anchor)
            edge_x = min(max(spec.x, rect[0]), rect[2])
            edge_y = min(max(spec.y, rect[1]), rect[3])
            add_line(
                doc,
                x1=edge_x,
                y1=edge_y,
                x2=spec.x,
                y2=spec.y,
                style=_LEADER_STYLE,
                themed=False,
            )
            add_circle(doc, cx=spec.x, cy=spec.y, r=1.2, style=_DOT_STYLE, themed=False)

        rect = _rect(*chosen, width, height, spec.anchor)
        placements.append(
            Placement(
                id=ref.id,
                text=spec.text,
                x=chosen[0],
                y=chosen[1],
                bbox={"x": rect[0], "y": rect[1], "width": width, "height": height},
                leader=has_leader,
            )
        )

    return {
        "placements": [
            {
                "id": placement.id,
                "text": placement.text,
                "x": placement.x,
                "y": placement.y,
                "bbox": placement.bbox,
                "leader": placement.leader,
            }
            for placement in placements
        ],
        "warnings": warnings,
    }
