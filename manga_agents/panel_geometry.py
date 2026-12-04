"""
Pyxel Oracle — PanelGeometry
=============================
Generates diverse, artist-quality page layouts for manga generation.

Design philosophy
-----------------
A real manga artist never uses the same grid twice.  Layouts are driven by
scene *energy* — quiet dialog uses even grids, fights use jagged asymmetric
splits, reveals use bold full-width panels, flashbacks use vignette insets.

All layouts are defined as a list of (x_frac, y_frac, w_frac, h_frac) in
0.0–1.0 space.  The compositor converts these to pixels accounting for gutter.

Layout selection hierarchy
--------------------------
1. Chapter climax / splash  → SPLASH_TEMPLATES
2. Fight sequence page       → FIGHT_TEMPLATES
3. Dialog-heavy page         → DIALOG_TEMPLATES
4. Mixed action / narration  → ACTION_TEMPLATES
5. Environmental / calm      → CALM_TEMPLATES
6. Cutaway / multi-location  → CUTAWAY_TEMPLATES
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple


# ── Panel slot ────────────────────────────────────────────────────────────────

class PanelRect(NamedTuple):
    x: float   # 0.0–1.0
    y: float
    w: float
    h: float

    def to_pixels(self, page_w: int, page_h: int, gutter: int) -> tuple[int, int, int, int]:
        x = int(self.x * page_w) + gutter // 2
        y = int(self.y * page_h) + gutter // 2
        w = max(20, int(self.w * page_w) - gutter)
        h = max(20, int(self.h * page_h) - gutter)
        return x, y, w, h


class PanelShape(str, Enum):
    RECT = "rect"
    LEFT_SLANT = "left_slant"
    RIGHT_SLANT = "right_slant"
    TOP_SLANT = "top_slant"
    BOTTOM_SLANT = "bottom_slant"
    DIAGONAL_LEFT = "diagonal_left"
    DIAGONAL_RIGHT = "diagonal_right"
    INSET = "inset"
    BLEED = "bleed"


@dataclass(frozen=True)
class PanelSlot:
    """Pixel-space panel slot with a true polygon mask."""

    x: int
    y: int
    w: int
    h: int
    shape: str = PanelShape.RECT.value

    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    def polygon_local(self) -> list[tuple[int, int]]:
        inset = max(8, min(24, min(self.w, self.h) // 22))
        small = max(5, min(14, inset // 2))
        shape = (self.shape or PanelShape.RECT.value).lower()
        if shape == PanelShape.LEFT_SLANT.value:
            return [(small, 0), (self.w, 0), (self.w - small, self.h), (0, self.h)]
        if shape == PanelShape.RIGHT_SLANT.value:
            return [(0, 0), (self.w - small, 0), (self.w, self.h), (small, self.h)]
        if shape == PanelShape.TOP_SLANT.value:
            return [(0, small), (self.w, 0), (self.w, self.h), (0, self.h - small)]
        if shape == PanelShape.BOTTOM_SLANT.value:
            return [(0, 0), (self.w, small), (self.w, self.h - small), (0, self.h)]
        if shape == PanelShape.DIAGONAL_LEFT.value:
            return [(inset, 0), (self.w, 0), (self.w - inset, self.h), (0, self.h)]
        if shape == PanelShape.DIAGONAL_RIGHT.value:
            return [(0, 0), (self.w - inset, 0), (self.w, self.h), (inset, self.h)]
        if shape == PanelShape.INSET.value:
            return [(small, small), (self.w - small, 0), (self.w, self.h - small), (0, self.h)]
        return [(0, 0), (self.w, 0), (self.w, self.h), (0, self.h)]

    def polygon_absolute(self) -> list[tuple[int, int]]:
        return [(self.x + px, self.y + py) for px, py in self.polygon_local()]

    def safe_inset(self) -> tuple[int, int, int, int]:
        """Inset used by lettering to avoid slanted cut-off corners."""
        shape = (self.shape or PanelShape.RECT.value).lower()
        if shape == PanelShape.RECT.value:
            return (0, 0, 0, 0)
        if shape in {PanelShape.DIAGONAL_LEFT.value, PanelShape.DIAGONAL_RIGHT.value}:
            inset = max(8, min(24, min(self.w, self.h) // 22))
        else:
            inset = max(6, min(self.w, self.h) // 18)
        return (inset, inset // 2, inset, inset // 2)


# ── Page energy classification ─────────────────────────────────────────────────

class PageEnergy(str, Enum):
    SPLASH   = "splash"    # single image or 2-panel reveal
    FIGHT    = "fight"     # fight sequence, asymmetric, aggressive
    ACTION   = "action"    # general action / movement
    EMOTION  = "emotion"   # reaction, eye/face inserts, internal tension
    DIALOG   = "dialog"    # conversation dominated
    CALM     = "calm"      # atmosphere / narration / establishing
    CUTAWAY  = "cutaway"   # multiple locations in same page
    FLASHBACK= "flashback" # time-shifted content, inset style


# ── Layout banks ──────────────────────────────────────────────────────────────
# fmt: (x, y, w, h) tuples; all values 0.0–1.0

SPLASH_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [
        [PanelRect(0.0, 0.0, 1.0, 1.0)],
    ],
    2: [
        [PanelRect(0.0, 0.0, 1.0, 0.62), PanelRect(0.0, 0.62, 1.0, 0.38)],
        [PanelRect(0.0, 0.0, 1.0, 0.70), PanelRect(0.0, 0.70, 1.0, 0.30)],
    ],
    3: [
        [PanelRect(0.0, 0.0, 1.0, 0.58),
         PanelRect(0.0, 0.58, 0.50, 0.42), PanelRect(0.50, 0.58, 0.50, 0.42)],
        [PanelRect(0.0, 0.0, 1.0, 0.55),
         PanelRect(0.0, 0.55, 0.35, 0.45), PanelRect(0.35, 0.55, 0.65, 0.45)],
    ],
    4: [
        [PanelRect(0.0, 0.0, 1.0, 0.50),
         PanelRect(0.0, 0.50, 0.33, 0.50),
         PanelRect(0.33, 0.50, 0.34, 0.50),
         PanelRect(0.67, 0.50, 0.33, 0.50)],
    ],
}

# Fight layouts: asymmetric, dynamic splits, diagonal implication via size contrast
FIGHT_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [[PanelRect(0.0, 0.0, 1.0, 1.0)]],
    2: [
        [PanelRect(0.0, 0.0, 0.60, 1.0),  PanelRect(0.60, 0.0, 0.40, 1.0)],
        [PanelRect(0.0, 0.0, 1.0, 0.58),  PanelRect(0.0, 0.58, 1.0, 0.42)],
        [PanelRect(0.0, 0.0, 0.40, 1.0),  PanelRect(0.40, 0.0, 0.60, 1.0)],
    ],
    3: [
        # Impact frame on left, two reactions stacked right
        [PanelRect(0.0, 0.0, 0.58, 1.0),
         PanelRect(0.58, 0.0, 0.42, 0.50),
         PanelRect(0.58, 0.50, 0.42, 0.50)],
        # Wide top fight + two inserts bottom
        [PanelRect(0.0, 0.0, 1.0, 0.52),
         PanelRect(0.0, 0.52, 0.48, 0.48),
         PanelRect(0.48, 0.52, 0.52, 0.48)],
        # Three uneven vertical strips — left, center (impact), right
        [PanelRect(0.0, 0.0, 0.28, 1.0),
         PanelRect(0.28, 0.0, 0.44, 1.0),
         PanelRect(0.72, 0.0, 0.28, 1.0)],
    ],
    4: [
        # Top wide establishing + 3 action below
        [PanelRect(0.0, 0.0, 1.0, 0.38),
         PanelRect(0.0, 0.38, 0.40, 0.62),
         PanelRect(0.40, 0.38, 0.60, 0.38),
         PanelRect(0.40, 0.76, 0.60, 0.24)],
        # Pinwheel: large top-left, right strip, two bottom
        [PanelRect(0.0, 0.0, 0.62, 0.55),
         PanelRect(0.62, 0.0, 0.38, 1.0),
         PanelRect(0.0, 0.55, 0.30, 0.45),
         PanelRect(0.30, 0.55, 0.32, 0.45)],
    ],
    5: [
        [PanelRect(0.0, 0.0, 1.0, 0.38),
         PanelRect(0.0, 0.38, 0.34, 0.31),
         PanelRect(0.34, 0.38, 0.33, 0.31),
         PanelRect(0.67, 0.38, 0.33, 0.31),
         PanelRect(0.0, 0.69, 1.0, 0.31)],
        [PanelRect(0.0, 0.0, 0.64, 0.58),
         PanelRect(0.64, 0.0, 0.36, 0.36),
         PanelRect(0.64, 0.36, 0.36, 0.64),
         PanelRect(0.0, 0.58, 0.32, 0.42),
         PanelRect(0.32, 0.58, 0.32, 0.42)],
        [PanelRect(0.0, 0.0, 0.36, 1.0),
         PanelRect(0.36, 0.0, 0.64, 0.30),
         PanelRect(0.36, 0.30, 0.30, 0.40),
         PanelRect(0.66, 0.30, 0.34, 0.40),
         PanelRect(0.36, 0.70, 0.64, 0.30)],
    ],
    6: [
        [PanelRect(0.0,  0.0,  0.50, 0.38),
         PanelRect(0.50, 0.0,  0.50, 0.38),
         PanelRect(0.0,  0.38, 0.30, 0.30),
         PanelRect(0.30, 0.38, 0.40, 0.30),
         PanelRect(0.70, 0.38, 0.30, 0.62),
         PanelRect(0.0,  0.68, 0.70, 0.32)],
    ],
}

DIALOG_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [[PanelRect(0.0, 0.0, 1.0, 1.0)]],
    2: [
        [PanelRect(0.0, 0.0, 1.0, 0.50), PanelRect(0.0, 0.50, 1.0, 0.50)],
    ],
    3: [
        [PanelRect(0.0, 0.0, 1.0, 0.38),
         PanelRect(0.0, 0.38, 0.52, 0.62),
         PanelRect(0.52, 0.38, 0.48, 0.62)],
        # OTS left, reaction right, full width bottom
        [PanelRect(0.0, 0.0, 0.52, 0.52),
         PanelRect(0.52, 0.0, 0.48, 0.52),
         PanelRect(0.0, 0.52, 1.0, 0.48)],
    ],
    4: [
        [PanelRect(0.0, 0.0, 0.55, 0.50), PanelRect(0.55, 0.0, 0.45, 0.50),
         PanelRect(0.0, 0.50, 0.45, 0.50), PanelRect(0.45, 0.50, 0.55, 0.50)],
        [PanelRect(0.0, 0.0, 1.0, 0.33),
         PanelRect(0.0, 0.33, 0.50, 0.34), PanelRect(0.50, 0.33, 0.50, 0.34),
         PanelRect(0.0, 0.67, 1.0, 0.33)],
    ],
    5: [
        [PanelRect(0.0, 0.0, 0.55, 0.50), PanelRect(0.55, 0.0, 0.45, 0.50),
         PanelRect(0.0, 0.50, 0.34, 0.50), PanelRect(0.34, 0.50, 0.33, 0.50),
         PanelRect(0.67, 0.50, 0.33, 0.50)],
    ],
    6: [
        [PanelRect(0.0, 0.0,  0.58, 0.42),
         PanelRect(0.58, 0.0,  0.42, 0.28),
         PanelRect(0.58, 0.28, 0.42, 0.34),
         PanelRect(0.0, 0.42,  0.30, 0.58),
         PanelRect(0.30, 0.42, 0.34, 0.58),
         PanelRect(0.64, 0.62, 0.36, 0.38)],
        [PanelRect(0.0, 0.0,  1.0,  0.28),
         PanelRect(0.0, 0.28, 0.36, 0.36),
         PanelRect(0.36, 0.28, 0.64, 0.36),
         PanelRect(0.0, 0.64,  0.42, 0.36),
         PanelRect(0.42, 0.64, 0.29, 0.36),
         PanelRect(0.71, 0.64, 0.29, 0.36)],
    ],
}

ACTION_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [[PanelRect(0.0, 0.0, 1.0, 1.0)]],
    2: [
        [PanelRect(0.0, 0.0, 0.55, 1.0), PanelRect(0.55, 0.0, 0.45, 1.0)],
        [PanelRect(0.0, 0.0, 1.0, 0.55), PanelRect(0.0, 0.55, 1.0, 0.45)],
    ],
    3: [
        [PanelRect(0.0, 0.0, 1.0, 0.50),
         PanelRect(0.0, 0.50, 0.50, 0.50), PanelRect(0.50, 0.50, 0.50, 0.50)],
        [PanelRect(0.0, 0.0, 0.50, 0.50), PanelRect(0.50, 0.0, 0.50, 0.50),
         PanelRect(0.0, 0.50, 1.0, 0.50)],
    ],
    4: [
        [PanelRect(0.0, 0.0, 0.55, 0.50), PanelRect(0.55, 0.0, 0.45, 0.50),
         PanelRect(0.0, 0.50, 0.45, 0.50), PanelRect(0.45, 0.50, 0.55, 0.50)],
        [PanelRect(0.0, 0.0, 1.0, 0.40),
         PanelRect(0.0, 0.40, 0.34, 0.60),
         PanelRect(0.34, 0.40, 0.33, 0.60),
         PanelRect(0.67, 0.40, 0.33, 0.60)],
    ],
    5: [
        [PanelRect(0.0, 0.0, 1.0, 0.42),
         PanelRect(0.0, 0.42, 0.34, 0.58), PanelRect(0.34, 0.42, 0.33, 0.58),
         PanelRect(0.67, 0.42, 0.33, 0.29), PanelRect(0.67, 0.71, 0.33, 0.29)],
        [PanelRect(0.0, 0.0, 0.58, 0.56),
         PanelRect(0.58, 0.0, 0.42, 0.30),
         PanelRect(0.58, 0.30, 0.42, 0.26),
         PanelRect(0.0, 0.56, 0.48, 0.44),
         PanelRect(0.48, 0.56, 0.52, 0.44)],
        [PanelRect(0.0, 0.0, 0.38, 1.0),
         PanelRect(0.38, 0.0, 0.62, 0.34),
         PanelRect(0.38, 0.34, 0.31, 0.34),
         PanelRect(0.69, 0.34, 0.31, 0.34),
         PanelRect(0.38, 0.68, 0.62, 0.32)],
    ],
    6: [
        [PanelRect(0.0, 0.0, 0.34, 0.50), PanelRect(0.34, 0.0, 0.33, 0.50),
         PanelRect(0.67, 0.0, 0.33, 0.50),
         PanelRect(0.0, 0.50, 0.50, 0.50), PanelRect(0.50, 0.50, 0.25, 0.50),
         PanelRect(0.75, 0.50, 0.25, 0.50)],
    ],
}

EMOTION_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [[PanelRect(0.0, 0.0, 1.0, 1.0)]],
    2: [
        [PanelRect(0.0, 0.0, 1.0, 0.62), PanelRect(0.0, 0.62, 1.0, 0.38)],
        [PanelRect(0.0, 0.0, 0.58, 1.0), PanelRect(0.58, 0.0, 0.42, 1.0)],
    ],
    3: [
        [PanelRect(0.0, 0.0, 0.66, 1.0),
         PanelRect(0.66, 0.0, 0.34, 0.45),
         PanelRect(0.66, 0.45, 0.34, 0.55)],
        [PanelRect(0.0, 0.0, 1.0, 0.48),
         PanelRect(0.0, 0.48, 0.42, 0.52),
         PanelRect(0.42, 0.48, 0.58, 0.52)],
    ],
    4: [
        [PanelRect(0.0, 0.0, 1.0, 0.40),
         PanelRect(0.0, 0.40, 0.38, 0.60),
         PanelRect(0.38, 0.40, 0.30, 0.60),
         PanelRect(0.68, 0.40, 0.32, 0.60)],
        [PanelRect(0.0, 0.0, 0.50, 1.0),
         PanelRect(0.50, 0.0, 0.50, 0.34),
         PanelRect(0.50, 0.34, 0.50, 0.28),
         PanelRect(0.50, 0.62, 0.50, 0.38)],
    ],
    5: [
        [PanelRect(0.0, 0.0, 0.60, 0.58),
         PanelRect(0.60, 0.0, 0.40, 0.28),
         PanelRect(0.60, 0.28, 0.40, 0.30),
         PanelRect(0.0, 0.58, 0.42, 0.42),
         PanelRect(0.42, 0.58, 0.58, 0.42)],
        [PanelRect(0.0, 0.0, 1.0, 0.34),
         PanelRect(0.0, 0.34, 0.30, 0.33),
         PanelRect(0.30, 0.34, 0.40, 0.33),
         PanelRect(0.70, 0.34, 0.30, 0.33),
         PanelRect(0.0, 0.67, 1.0, 0.33)],
    ],
}

CALM_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [[PanelRect(0.0, 0.0, 1.0, 1.0)]],
    2: [
        [PanelRect(0.0, 0.0, 1.0, 0.48), PanelRect(0.0, 0.48, 1.0, 0.52)],
    ],
    3: [
        [PanelRect(0.0, 0.0, 1.0, 0.52),
         PanelRect(0.0, 0.52, 0.48, 0.48), PanelRect(0.48, 0.52, 0.52, 0.48)],
    ],
    4: [
        [PanelRect(0.0, 0.0, 0.50, 0.50), PanelRect(0.50, 0.0, 0.50, 0.50),
         PanelRect(0.0, 0.50, 0.50, 0.50), PanelRect(0.50, 0.50, 0.50, 0.50)],
    ],
    5: [
        [PanelRect(0.0, 0.0, 1.0, 0.40),
         PanelRect(0.0, 0.40, 0.25, 0.60), PanelRect(0.25, 0.40, 0.25, 0.60),
         PanelRect(0.50, 0.40, 0.25, 0.60), PanelRect(0.75, 0.40, 0.25, 0.60)],
        [PanelRect(0.0, 0.0, 0.58, 0.52),
         PanelRect(0.58, 0.0, 0.42, 0.26),
         PanelRect(0.58, 0.26, 0.42, 0.26),
         PanelRect(0.0, 0.52, 0.50, 0.48),
         PanelRect(0.50, 0.52, 0.50, 0.48)],
    ],
    6: [
        [PanelRect(0.0, 0.0,  1.0,  0.34),
         PanelRect(0.0, 0.34, 0.44, 0.33),
         PanelRect(0.44, 0.34, 0.56, 0.33),
         PanelRect(0.0, 0.67,  0.28, 0.33),
         PanelRect(0.28, 0.67, 0.36, 0.33),
         PanelRect(0.64, 0.67, 0.36, 0.33)],
        [PanelRect(0.0, 0.0,  0.36, 0.55),
         PanelRect(0.36, 0.0, 0.64, 0.30),
         PanelRect(0.36, 0.30, 0.32, 0.25),
         PanelRect(0.68, 0.30, 0.32, 0.25),
         PanelRect(0.0, 0.55,  0.50, 0.45),
         PanelRect(0.50, 0.55, 0.50, 0.45)],
    ],
}

CUTAWAY_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    4: [
        # Inset cutaway: large main + inset top-right
        [PanelRect(0.0, 0.0, 0.72, 1.0),
         PanelRect(0.72, 0.0, 0.28, 0.33),
         PanelRect(0.72, 0.33, 0.28, 0.34),
         PanelRect(0.72, 0.67, 0.28, 0.33)],
    ],
    5: [
        [PanelRect(0.0, 0.0, 0.62, 0.55),
         PanelRect(0.62, 0.0, 0.38, 0.55),
         PanelRect(0.0, 0.55, 0.34, 0.45),
         PanelRect(0.34, 0.55, 0.33, 0.45),
         PanelRect(0.67, 0.55, 0.33, 0.45)],
    ],
}

FLASHBACK_TEMPLATES: dict[int, list[list[PanelRect]]] = {
    1: [[PanelRect(0.10, 0.08, 0.80, 0.84)]],   # inset with margin for vignette
    2: [
        [PanelRect(0.05, 0.05, 0.90, 0.50), PanelRect(0.05, 0.57, 0.90, 0.38)],
    ],
    3: [
        [PanelRect(0.05, 0.05, 0.90, 0.38),
         PanelRect(0.05, 0.45, 0.43, 0.50),
         PanelRect(0.52, 0.45, 0.43, 0.50)],
    ],
}

# All template banks by energy
_TEMPLATE_BANKS: dict[PageEnergy, dict[int, list[list[PanelRect]]]] = {
    PageEnergy.SPLASH:    SPLASH_TEMPLATES,
    PageEnergy.FIGHT:     FIGHT_TEMPLATES,
    PageEnergy.ACTION:    ACTION_TEMPLATES,
    PageEnergy.EMOTION:   EMOTION_TEMPLATES,
    PageEnergy.DIALOG:    DIALOG_TEMPLATES,
    PageEnergy.CALM:      CALM_TEMPLATES,
    PageEnergy.CUTAWAY:   CUTAWAY_TEMPLATES,
    PageEnergy.FLASHBACK: FLASHBACK_TEMPLATES,
}


def _shape_sequence(
    energy: PageEnergy,
    n_panels: int,
    rng: random.Random,
) -> list[str]:
    """Choose polygon masks for a page without harming readable calm pages."""
    rect = PanelShape.RECT.value
    if n_panels <= 0:
        return []
    if energy in {PageEnergy.DIALOG, PageEnergy.CALM, PageEnergy.FLASHBACK}:
        if energy == PageEnergy.FLASHBACK:
            return [PanelShape.INSET.value] + [rect] * (n_panels - 1)
        return [rect] * n_panels
    if energy == PageEnergy.EMOTION:
        seq = [rect, PanelShape.INSET.value, PanelShape.LEFT_SLANT.value, PanelShape.RIGHT_SLANT.value, rect, rect]
        return seq[:n_panels]
    if energy == PageEnergy.SPLASH:
        if n_panels == 1:
            return [PanelShape.BLEED.value]
        return [rect] + [PanelShape.LEFT_SLANT.value, PanelShape.RIGHT_SLANT.value, rect][: n_panels - 1]
    if energy == PageEnergy.CUTAWAY:
        seq = [PanelShape.RECT.value, PanelShape.INSET.value, PanelShape.LEFT_SLANT.value, PanelShape.RIGHT_SLANT.value, rect, rect]
        return seq[:n_panels]

    dynamic_sets = [
        [
            PanelShape.DIAGONAL_LEFT.value,
            PanelShape.RIGHT_SLANT.value,
            PanelShape.LEFT_SLANT.value,
            PanelShape.BOTTOM_SLANT.value,
            PanelShape.TOP_SLANT.value,
            rect,
        ],
        [
            PanelShape.DIAGONAL_RIGHT.value,
            PanelShape.LEFT_SLANT.value,
            PanelShape.RIGHT_SLANT.value,
            PanelShape.TOP_SLANT.value,
            PanelShape.BOTTOM_SLANT.value,
            rect,
        ],
        [
            rect,
            PanelShape.DIAGONAL_LEFT.value,
            PanelShape.DIAGONAL_RIGHT.value,
            PanelShape.LEFT_SLANT.value,
            PanelShape.RIGHT_SLANT.value,
            rect,
        ],
    ]
    chosen = list(rng.choice(dynamic_sets))
    if energy == PageEnergy.FIGHT and n_panels >= 3:
        chosen[0] = rng.choice([PanelShape.DIAGONAL_LEFT.value, PanelShape.DIAGONAL_RIGHT.value])
        chosen[-1] = rng.choice([PanelShape.BOTTOM_SLANT.value, PanelShape.TOP_SLANT.value, rect])
    return chosen[:n_panels]


# ── PageSpec ──────────────────────────────────────────────────────────────────

@dataclass
class PageSpec:
    page_number: int
    energy:      PageEnergy
    panels:      list[PanelRect]        # ordered list of rects
    panel_specs: list[dict]             # matching planner panel dicts
    layout_name: str = ""
    panel_shapes: list[str] = field(default_factory=list)

    def to_pixel_rects(self, page_w: int, page_h: int, gutter: int = 6
                       ) -> list[tuple[int, int, int, int]]:
        return [pr.to_pixels(page_w, page_h, gutter) for pr in self.panels]

    def to_pixel_slots(self, page_w: int, page_h: int, gutter: int = 6
                       ) -> list[PanelSlot]:
        slots: list[PanelSlot] = []
        shapes = self.panel_shapes or [PanelShape.RECT.value] * len(self.panels)
        for idx, pr in enumerate(self.panels):
            x, y, w, h = pr.to_pixels(page_w, page_h, gutter)
            shape = shapes[idx] if idx < len(shapes) else PanelShape.RECT.value
            slots.append(PanelSlot(x=x, y=y, w=w, h=h, shape=shape))
        return slots


# ── Energy classifier ─────────────────────────────────────────────────────────

def classify_page_energy(panel_specs: list[dict]) -> PageEnergy:
    """
    Determine the dominant energy for a page based on its panel specs.
    Checks beat_type, layout_importance, dialog density, flashback flags.
    """
    if any(p.get("layout_importance") == "splash" for p in panel_specs):
        return PageEnergy.SPLASH

    has_flashback = any(p.get("is_flashback") for p in panel_specs)
    if has_flashback:
        return PageEnergy.FLASHBACK

    emotion_panels = sum(
        1
        for p in panel_specs
        if p.get("layout_importance") == "small_insert"
        or "emotion" in (p.get("cinematic_tags") or [])
        or "detail_insert" in (p.get("cinematic_tags") or [])
    )
    if emotion_panels >= max(1, len(panel_specs) // 3):
        return PageEnergy.EMOTION

    beat_types = [p.get("beat_type", "") for p in panel_specs]
    fight_count = sum(1 for bt in beat_types if "fight" in bt)
    if fight_count >= max(1, len(panel_specs) // 2):
        return PageEnergy.FIGHT

    # Cutaway: multiple different scene_ids on same page
    scene_ids = {p.get("source_scene_id") for p in panel_specs if p.get("source_scene_id") is not None}
    if len(scene_ids) > 1 and len(panel_specs) >= 4:
        return PageEnergy.CUTAWAY

    action_kw = frozenset(["action", "transition", "fight_power_up"])
    action_count = sum(1 for bt in beat_types if bt in action_kw)
    if action_count >= max(1, len(panel_specs) // 2):
        return PageEnergy.ACTION

    # Dialog density
    total_dialog = sum(len(p.get("dialog") or []) for p in panel_specs)
    if total_dialog >= len(panel_specs) * 1.5:
        return PageEnergy.DIALOG

    # Environmental / narration
    env_count = sum(1 for bt in beat_types if bt in ("environmental", "narration"))
    if env_count >= max(1, len(panel_specs) * 2 // 3):
        return PageEnergy.CALM

    return PageEnergy.ACTION


# ── Layout selector ───────────────────────────────────────────────────────────

def select_layout(
    panel_specs: list[dict],
    page_energy: PageEnergy | None = None,
    page_number: int = 1,
    rng: random.Random | None = None,
) -> PageSpec:
    """
    Select a layout for the given panel specs.

    The rng seed can be fixed per project for reproducibility.
    """
    caller_rng = rng
    if rng is None:
        rng = random.Random(page_number * 7919)

    n = min(len(panel_specs), 6)
    if n == 0:
        return PageSpec(page_number, PageEnergy.CALM, [], panel_specs)

    if page_energy is None:
        page_energy = classify_page_energy(panel_specs)

    bank = _TEMPLATE_BANKS.get(page_energy, ACTION_TEMPLATES)

    # Fallback chain: exact n → n-1 (with trim) → ACTION_TEMPLATES
    templates = bank.get(n)
    if templates is None:
        for fallback_n in range(n - 1, 0, -1):
            templates = bank.get(fallback_n)
            if templates:
                # Trim specs to match
                panel_specs = panel_specs[:fallback_n]
                n = fallback_n
                break
    if templates is None:
        templates = ACTION_TEMPLATES.get(n, ACTION_TEMPLATES.get(4, []))

    if not templates:
        chosen = []
    elif caller_rng is None and len(templates) > 1:
        chosen = templates[(page_number - 1) % len(templates)]
    else:
        chosen = rng.choice(templates)
    layout_name = f"{page_energy.value}_{n}p_v{templates.index(chosen) if chosen in templates else 0}"
    shapes = _shape_sequence(page_energy, len(chosen), rng)
    for idx, spec in enumerate(panel_specs[:len(shapes)]):
        if spec.get("layout_importance") == "small_insert":
            shapes[idx] = PanelShape.INSET.value
        elif spec.get("layout_importance") == "wide" and shapes[idx] == PanelShape.RECT.value and page_energy in {PageEnergy.ACTION, PageEnergy.FIGHT, PageEnergy.EMOTION}:
            shapes[idx] = PanelShape.DIAGONAL_LEFT.value if idx % 2 == 0 else PanelShape.DIAGONAL_RIGHT.value

    return PageSpec(
        page_number  = page_number,
        energy       = page_energy,
        panels       = chosen,
        panel_specs  = panel_specs[:n],
        layout_name  = layout_name,
        panel_shapes  = shapes,
    )


# ── Page grouper ──────────────────────────────────────────────────────────────

def _target_page_density(current: list[dict], style: str, page_number: int) -> int:
    if style == "childrens_book":
        return 3
    if style == "manhwa":
        return 4
    dialog_count = sum(len(p.get("dialog") or []) for p in current)
    has_wide = any(p.get("layout_importance") == "wide" for p in current)
    has_insert = any(p.get("layout_importance") == "small_insert" for p in current)
    has_reveal = any("reveal" in (p.get("cinematic_tags") or []) for p in current)
    has_action = any(
        "combat" in (p.get("cinematic_tags") or [])
        or "pursuit" in (p.get("cinematic_tags") or [])
        for p in current
    )
    if dialog_count > 8:
        return 3
    if dialog_count > 5:
        return 4
    if has_insert:
        return 3 if page_number % 3 == 0 else 4
    if has_wide or has_reveal:
        return 3 if page_number % 2 == 0 else 4
    if has_action:
        return 4 if page_number % 2 else 5
    rhythm = [4, 5, 3, 4, 5, 4]
    return rhythm[(page_number - 1) % len(rhythm)]


def group_panels_into_pages(
    panel_specs: list[dict],
    style: str = "manga",
    rng: random.Random | None = None,
) -> list[PageSpec]:
    """
    Intelligently group panels into pages respecting energy, dialog density,
    and splash breaks.  Returns fully specified PageSpec list.
    """
    pages: list[PageSpec] = []
    current: list[dict] = []

    def _flush(page_number: int) -> PageSpec:
        energy = classify_page_energy(current)
        layout = select_layout(current, energy, page_number=page_number, rng=rng)
        return layout

    for spec in panel_specs:
        importance = spec.get("layout_importance", "normal")
        beat_type  = spec.get("beat_type", "")

        # Splash always gets its own page; the cinematic director only assigns
        # this to true mega events, never as a quota filler.
        if importance == "splash" and current:
            pages.append(_flush(len(pages) + 1))
            current = []

        # Flashback start / end gets new page
        if beat_type in ("flashback_start", "flashback_end") and current:
            pages.append(_flush(len(pages) + 1))
            current = []

        current.append(spec)
        if importance == "splash":
            pages.append(_flush(len(pages) + 1))
            current = []
            continue

        effective_max = _target_page_density(current, style, len(pages) + 1)

        if len(current) >= effective_max:
            pages.append(_flush(len(pages) + 1))
            current = []

    if current:
        pages.append(_flush(len(pages) + 1))

    return pages


# ── Shot-to-aspect-ratio hints (for image generation) ─────────────────────────

SHOT_ASPECT_HINTS: dict[str, tuple[str, int, int]] = {
    # shot_type → (api_size_string, w_px, h_px)
    "ECU":   ("1024x1024", 1024, 1024),
    "CU":    ("1024x1024", 1024, 1024),
    "MCU":   ("1024x1024", 1024, 1024),
    "MS":    ("1024x1024", 1024, 1024),
    "MLS":   ("1024x1024", 1024, 1024),
    "LS":    ("1536x1024", 1536, 1024),    # wider for full body + environment
    "ELS":   ("1536x1024", 1536, 1024),
    "OTS":   ("1024x1024", 1024, 1024),
    "POV":   ("1024x1024", 1024, 1024),
    "DUTCH": ("1024x1536", 1024, 1536),    # tall Dutch angles for tension
    "BIRD":  ("1536x1024", 1536, 1024),
    "WORM":  ("1024x1536", 1024, 1536),
}

def get_image_size(shot_type: str, layout_importance: str,
                   style: str = "manga",
                   slot_aspect: float | None = None) -> tuple[str, int, int]:
    if style == "manhwa":
        return "1024x1536", 1024, 1536
    if slot_aspect:
        try:
            aspect = float(slot_aspect)
        except (TypeError, ValueError):
            aspect = 1.0
        if aspect >= 1.12:
            return "1536x1024", 1536, 1024
        if aspect <= 0.89:
            return "1024x1536", 1024, 1536
    if layout_importance == "splash":
        return "1536x1024", 1536, 1024
    return SHOT_ASPECT_HINTS.get(shot_type, ("1024x1024", 1024, 1024))
