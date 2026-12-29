"""The dashboard's theme: sizes, spacing and text colours as plain, validated data.

Like the art contract, but for the interface. The UI team's designer replaces these values;
the page gets them as CSS variables and never runs anything an agent wrote.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Hex = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]


class Theme(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text_px: int = Field(default=13, ge=12, le=18)  # normal text
    small_px: int = Field(default=11, ge=10, le=16)  # labels and details
    tap_px: int = Field(default=24, ge=20, le=48)  # height of buttons and tabs on a phone
    gap_px: int = Field(default=10, ge=4, le=20)  # space between and inside panels
    line: float = Field(default=1.45, ge=1.2, le=1.8)
    text: Hex = "#f3ebd9"
    dim: Hex = "#8d8499"  # secondary text
    heading: Hex = "#8a6a3c"  # panel titles

    @model_validator(mode="after")
    def _order(self) -> Theme:
        if self.small_px > self.text_px:
            raise ValueError("small_px must not be larger than text_px")
        return self

    def css(self) -> str:
        return (
            f":root{{--fs:{self.text_px}px;--fs-small:{self.small_px}px;--tap:{self.tap_px}px;"
            f"--gap:{self.gap_px}px;--lh:{self.line};--text:{self.text};--dim:{self.dim};"
            f"--heading:{self.heading}}}\n"
        )


def load(ui_dir: Path, name: str = "theme") -> Theme:
    """The theme in use, or the default when there is none (or it no longer fits)."""
    try:
        return Theme.model_validate_json((ui_dir / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Theme()
