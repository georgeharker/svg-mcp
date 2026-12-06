"""The document audit catches hand-rolled math and upload-unsafe content."""

from __future__ import annotations

from svg_mcp.model.document import Document
from svg_mcp.ops.audit import audit_document
from svg_mcp.ops.construct import add_text

STYLE = {"font-family": "DejaVu Serif", "font-size": "12px"}


def test_hand_rolled_math_in_text_is_an_error() -> None:
    doc = Document.create(200, 100)
    add_text(doc, x=10, y=40, content="x² + √2", style=STYLE)
    result = audit_document(doc)
    assert result["ok"] is False
    assert any(item["code"] == "math-in-text" for item in result["errors"])


def test_a_clean_document_passes() -> None:
    doc = Document.create(200, 100)
    add_text(doc, x=10, y=40, content="a plain label", style=STYLE)
    result = audit_document(doc)
    assert result["ok"] is True
