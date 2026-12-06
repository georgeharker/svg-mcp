"""Document audit: the checks a scripted geometry contract used to make, now server-side.

Reports canvas overflow, text collisions, text-over-artwork, formulas left as text, missing
font tiers, and the upload-safety issues from :mod:`svg_mcp.validate`. The model fixes every
error, re-audits, and only then exports.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass

from ..model.document import Document
from ..query import get_bbox
from ..typeset import measure_text, parse_font_size
from ..validate import validate_svg_text

Rect = tuple[float, float, float, float]

_ASCENT_RATIO = 0.8
#: superscript/subscript characters and bare operators are what hand-rolled math looks like.
_MATH_TEXT = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]|[∑∏∫∮√∂∇]")
_TEXT_TAGS = {"text"}


@dataclass(slots=True)
class Finding:
    code: str
    node: str | None
    message: str

    def as_dict(self) -> dict[str, str | None]:
        return {"code": self.code, "node": self.node, "message": self.message}


def _local(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _canvas(doc: Document) -> tuple[float, float] | None:
    root = doc.svg

    def number(value: object) -> float | None:
        if value is None:
            return None
        try:
            return float(str(value).strip().removesuffix("px"))
        except ValueError:
            return None

    width, height = number(root.get("width")), number(root.get("height"))
    if width and height and width > 0 and height > 0:
        return width, height
    viewbox = str(root.get("viewBox") or "").replace(",", " ").split()
    if len(viewbox) == 4:
        with contextlib.suppress(ValueError):
            w, h = float(viewbox[2]), float(viewbox[3])
            if w > 0 and h > 0:
                return w, h
    return None


def _style_of(element: object) -> dict[str, str]:
    style: dict[str, str] = {}
    raw = getattr(element, "get", lambda _name: None)("style")
    if raw:
        for part in str(raw).split(";"):
            if ":" in part:
                key, value = part.split(":", 1)
                style[key.strip()] = value.strip()
    for key in ("font-family", "font-size", "font-weight", "font-style", "text-anchor"):
        attr_value = getattr(element, "get", lambda _name: None)(key)
        if attr_value is not None:
            style.setdefault(key, str(attr_value))
    return style


def _text_metrics(text: str, style: dict[str, str]) -> tuple[float, float]:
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
    left = x - width / 2 if anchor == "middle" else x - width if anchor == "end" else x
    return (left, y - ascent, left + width, y + descent)


def _overlap(a: Rect, b: Rect) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _has_math_ancestor(element: object) -> bool:
    node = getattr(element, "getparent", lambda: None)()
    while node is not None:
        if getattr(node, "get", lambda _name: None)("data-math") is not None:
            return True
        node = getattr(node, "getparent", lambda: None)()
    return False


def _inside_canvas(rect: Rect, size: tuple[float, float], tolerance: float) -> bool:
    width, height = size
    return (
        rect[0] >= -tolerance
        and rect[1] >= -tolerance
        and rect[2] <= width + tolerance
        and rect[3] <= height + tolerance
    )


def audit_document(
    doc: Document,
    *,
    mediawiki: bool = True,
    font_tiers: list[float] | None = None,
    tolerance: float = 0.5,
) -> dict[str, object]:
    """Run every structural and upload-safety check over ``doc``."""
    errors: list[Finding] = []
    warnings: list[Finding] = []
    text_rects: list[tuple[str, Rect]] = []
    shape_rects: list[tuple[str, Rect]] = []
    text_runs = 0
    canvas = _canvas(doc)

    for element in doc.svg.iter():
        tag = _local(element.tag)
        node_id = element.get("id")
        if tag in _TEXT_TAGS:
            content = element.text or ""
            if not content.strip():
                continue
            text_runs += 1
            style = _style_of(element)
            x = element.get("x")
            y = element.get("y")
            if x is not None and y is not None:
                with contextlib.suppress(Exception):
                    width, height = _text_metrics(content, style)
                    anchor = style.get("text-anchor", "start")
                    rect = _rect(float(x), float(y), width, height, anchor)
                    text_rects.append((str(node_id) if node_id else "", rect))
                    if canvas is not None and not _inside_canvas(rect, canvas, tolerance):
                        errors.append(
                            Finding(
                                "text-outside-canvas",
                                str(node_id) if node_id else None,
                                f"text {content[:40]!r} extends outside the canvas",
                            )
                        )
            if _MATH_TEXT.search(content) and not _has_math_ancestor(element):
                errors.append(
                    Finding(
                        "math-in-text",
                        str(node_id) if node_id else None,
                        f"text {content[:40]!r} contains hand-rolled math; use add_math",
                    )
                )
            if font_tiers and style.get("font-size"):
                size = parse_font_size(style.get("font-size"), 0.0)
                if size and not any(
                    abs(size - tier) <= max(0.01, tier * 0.02) for tier in font_tiers
                ):
                    warnings.append(
                        Finding(
                            "font-tier",
                            str(node_id) if node_id else None,
                            f"font size {size:g} is outside the house tiers {font_tiers}",
                        )
                    )
            continue

        if node_id is None or tag in {"defs", "style", "metadata", "namedview", "svg"}:
            continue
        with contextlib.suppress(Exception):
            box = get_bbox(doc, str(node_id))
            if box and box["width"] > 0 and box["height"] > 0:
                rect = (box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"])
                shape_rects.append((str(node_id), rect))
                if canvas is not None and not _inside_canvas(rect, canvas, tolerance):
                    errors.append(
                        Finding(
                            "shape-outside-canvas",
                            str(node_id),
                            f"node {node_id} extends outside the canvas",
                        )
                    )

    for i, (a_id, a_rect) in enumerate(text_rects):
        for b_id, b_rect in text_rects[i + 1 :]:
            if _overlap(a_rect, b_rect):
                errors.append(Finding("text-collision", a_id, f"text {a_id} overlaps text {b_id}"))
    for text_id, text_rect in text_rects:
        for shape_id, shape_rect in shape_rects:
            if _overlap(text_rect, shape_rect):
                warnings.append(
                    Finding(
                        "text-over-artwork",
                        text_id,
                        f"text {text_id} overlaps node {shape_id}",
                    )
                )

    if mediawiki:
        for issue in validate_svg_text(doc.to_svg()):
            target = errors if issue.severity == "error" else warnings
            target.append(Finding(issue.code, None, issue.message))

    return {
        "ok": not errors,
        "errors": [finding.as_dict() for finding in errors],
        "warnings": [finding.as_dict() for finding in warnings],
        "metrics": {
            "text_runs": text_runs,
            "shapes": len(shape_rects),
            "canvas": {"width": canvas[0], "height": canvas[1]} if canvas else None,
        },
    }
