"""Tool profiles: a curated subset of the 180+ tools for a focused model.

The server registers every tool when no profile is set (upstream behaviour). A profile keeps
only the named tools and swaps in a focused instruction block, so a model is not asked to pick
from the whole catalogue. The model's own MCP tool filter remains a second, optional gate.
"""

from __future__ import annotations

#: The illustration workflow: build with facades/primitives, place labels and math, audit,
#: render, export. Charts, diagrams, effects and the live preview are deliberately absent.
ILLUSTRATOR: frozenset[str] = frozenset(
    {
        # session / document
        "create_session",
        "end_session",
        "create_document",
        "load_theme",
        "list_documents",
        "current_context",
        "export_svg",
        "render_document",
        "render_svg",
        "import_svg",
        # primitives
        "add_rect",
        "add_circle",
        "add_line",
        "add_path",
        "add_paths",
        "add_text",
        "create_group",
        "add_image",
        # structure
        "translate_node",
        "rotate_node",
        "scale_node",
        "reparent",
        "duplicate",
        "find",
        "outline",
        "describe_node",
        # shape extras
        "boolean",
        "offset_path",
        "add_variable_width_path",
        "add_squircle",
        "add_rounded_polygon",
        "add_pill",
        "define_clip",
        "define_mask",
        "apply_clip",
        "apply_mask",
        # 3D solids
        "add_box3d",
        "add_sphere3d",
        "add_cone3d",
        "add_cylinder3d",
        # annotations
        "add_labels",
        "add_callout",
        "add_legend",
        # text / math
        "measure_text",
        "text_to_path",
        "list_fonts",
        "add_math",
        # quality
        "audit_document",
        "validate_svg",
    }
)

PROFILES: dict[str, frozenset[str]] = {"illustrator": ILLUSTRATOR}

ILLUSTRATOR_INSTRUCTIONS = """\
svg-mcp is the illustration toolkit. Build the figure with tool calls; never hand-write SVG.

- `create_session` once, then `create_document`, then `load_theme(document_id, name="house")`.
- Prefer the facades: `add_box3d` / `add_sphere3d` / `add_cone3d` / `add_cylinder3d` for solids
  (wireframe; hidden edges are dashed); `add_callout` / `add_legend` for annotations.
- Labels: `add_labels` (real font metrics, collision placement, leader lines). Never place two
  labels by hand.
- Math: `add_math` for any formula inside the figure; never Unicode superscripts or bare
  operators in `<text>`.
- `audit_document` after building: every error is fatal (canvas overflow, text collisions,
  hand-rolled math, upload-unsafe content); fix and re-audit.
- `render_document` to see it, iterate, then `export_svg(path=...)` and `validate_svg`.
- `execute_code` may compute values, but the document is built with these tools.
"""


def active_profile(name: str | None) -> frozenset[str] | None:
    """The allowlist for ``name``, or ``None`` for the full tool set."""
    if not name:
        return None
    try:
        return PROFILES[name]
    except KeyError as exc:
        raise ValueError(
            f"unknown SVG_MCP_PROFILE {name!r}; known profiles: {', '.join(sorted(PROFILES))}"
        ) from exc


def instructions_for(name: str | None, default: str) -> str:
    if name == "illustrator":
        return ILLUSTRATOR_INSTRUCTIONS
    return default
