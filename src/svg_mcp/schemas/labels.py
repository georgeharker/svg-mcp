"""Input schemas for the label-placement tool."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LabelSpec(BaseModel):
    """One label to place: its text, the anchor it should point at, and optional styling."""

    text: str = Field(min_length=1)
    x: float
    y: float
    anchor: Literal["start", "middle", "end"] = "start"
    priority: int = 0
    target: str | None = None
    style: dict[str, str] | None = None
