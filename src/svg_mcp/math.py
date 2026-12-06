"""Math typesetting: TeX → a path-only SVG fragment.

Uses matplotlib's mathtext engine (the optional ``math`` extra) with the STIX font set, so a
formula becomes one ``<path>`` of glyph outlines — no ``<text>``, no ``<use>``/``<defs>``, no
font dependency in the reader. The path's coordinate system has its origin on the baseline and
y pointing down (SVG), so a caller places it with ``translate(x y)``.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model.errors import InvalidArgument

#: mathtext's subset; longer inputs are almost always a mistake or an abuse.
MAX_TEX_CHARS = 2000
#: mathtext's font set; STIX is Times-like and matches the house serif.
MATH_FONTSET = "stix"


@dataclass(frozen=True, slots=True)
class MathPath:
    """A typeset formula as a single SVG path plus its baseline-relative extent."""

    d: str
    x0: float
    y0: float
    x1: float
    y1: float


def _strip_delimiters(tex: str) -> str:
    text = tex.strip()
    if text.startswith("$$") and text.endswith("$$") and len(text) > 4:
        text = text[2:-2].strip()
    elif text.startswith("$") and text.endswith("$") and len(text) > 2:
        text = text[1:-1].strip()
    elif (
        text.startswith("\\(")
        and text.endswith("\\)")
        or text.startswith("\\[")
        and text.endswith("\\]")
    ):
        text = text[2:-2].strip()
    if not text:
        raise InvalidArgument("the formula is empty")
    if len(text) > MAX_TEX_CHARS:
        raise InvalidArgument(f"the formula is longer than {MAX_TEX_CHARS} characters")
    return text


def _path_to_svg_d(vertices: list[tuple[float, float]], codes: list[int]) -> str:
    parts: list[str] = []
    i = 0
    while i < len(codes):
        code = codes[i]
        x, y = vertices[i]
        if code == 1:  # MOVETO
            parts.append(f"M {x:.4f} {-y:.4f}")
            i += 1
        elif code == 2:  # LINETO
            parts.append(f"L {x:.4f} {-y:.4f}")
            i += 1
        elif code == 3:  # CURVE3 (quadratic)
            x1, y1 = vertices[i + 1]
            parts.append(f"Q {x:.4f} {-y:.4f} {x1:.4f} {-y1:.4f}")
            i += 2
        elif code == 4:  # CURVE4 (cubic)
            x1, y1 = vertices[i + 1]
            x2, y2 = vertices[i + 2]
            parts.append(f"C {x:.4f} {-y:.4f} {x1:.4f} {-y1:.4f} {x2:.4f} {-y2:.4f}")
            i += 3
        elif code == 79:  # CLOSEPOLY
            parts.append("Z")
            i += 1
        else:  # pragma: no cover - matplotlib emits only the codes above
            i += 1
    return " ".join(parts)


def math_path(tex: str, size: float, *, fontset: str = MATH_FONTSET) -> MathPath:
    """Render ``tex`` to a path-only fragment at ``size`` user units."""
    if size <= 0:
        raise InvalidArgument(f"size must be positive (got {size})")
    formula = _strip_delimiters(tex)

    try:
        import matplotlib

        matplotlib.use("Agg")
        from matplotlib.font_manager import FontProperties
        from matplotlib.textpath import TextPath
    except Exception as exc:  # pragma: no cover - optional dependency
        raise InvalidArgument(
            "math typesetting requires the optional 'math' extra (matplotlib>=3.8)"
        ) from exc

    matplotlib.rcParams["mathtext.fontset"] = fontset
    try:
        text_path = TextPath(
            (0.0, 0.0),
            f"${formula}$",
            size=size,
            prop=FontProperties(family="STIXGeneral", size=size),
            usetex=False,
        )
    except Exception as exc:
        raise InvalidArgument(f"could not typeset the formula: {exc}") from exc

    vertices = [(float(x), float(y)) for x, y in text_path.vertices]
    codes = [int(code) for code in text_path.codes]
    d = _path_to_svg_d(vertices, codes)
    if not d:
        raise InvalidArgument("the formula produced no glyphs")

    bbox = text_path.get_extents()
    return MathPath(d=d, x0=bbox.x0, y0=-bbox.y1, x1=bbox.x1, y1=-bbox.y0)
