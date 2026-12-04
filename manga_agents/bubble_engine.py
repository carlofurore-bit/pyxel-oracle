"""
Pyxel Oracle — BubbleEngine
Draws manga speech bubbles, thought clouds, shout bursts, and caption boxes
directly onto panel images using PIL. All text is rendered with the manga font.

This is the layer that guarantees 100% legible, accurate dialog —
completely independent of the image generation model.

Font priority: AnimeAce3BB_Regular.otf → AnimeAce3BB_Bold.otf → DejaVuSans (system fallback)
"""

import math
import re
import textwrap
import os
from pathlib import Path
from typing import Any, Tuple
from PIL import Image, ImageDraw, ImageFont
from manga_agents.sfx_engine import infer_sfx_for_panel, normalize_sfx_items, sfx_mode, visible_sfx_text

# ── Font loading ───────────────────────────────────────────────────────────────
FONT_DIR = Path(__file__).parent.parent / "assets" / "fonts"

FONT_CANDIDATES = [
    # Anime Ace 3 BB — exact filenames from Blambot download
    FONT_DIR / "AnimeAce3BB_Regular.otf",
    FONT_DIR / "AnimeAce3BB_Italic.otf",         # italic as fallback if regular missing
    # Anime Ace 2 TTF fallback
    FONT_DIR / "AnimeAce2.ttf",
    # System fallbacks
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
]
FONT_BOLD_CANDIDATES = [
    # Anime Ace 3 BB bold — exact filenames from Blambot download
    FONT_DIR / "AnimeAce3BB_Bold.otf",
    FONT_DIR / "AnimeAce3BB_BoldItalic.otf",     # bold-italic fallback
    FONT_DIR / "AnimeAce3BB_Regular.otf",         # regular if no bold variant found
    # Anime Ace 2 TTF fallback
    FONT_DIR / "AnimeAce2Bold.ttf",
    FONT_DIR / "AnimeAce2.ttf",
    # System fallbacks
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
]
FONT_JP_BOLD_CANDIDATES = [
    Path("C:/Windows/Fonts/YuGothB.ttc"),
    Path("C:/Windows/Fonts/meiryob.ttc"),
    Path("C:/Windows/Fonts/msgothic.ttc"),
    Path("C:/Windows/Fonts/YuGothM.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
    Path("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc"),
    *FONT_BOLD_CANDIDATES,
]

def _load_font(candidates: list, size: int) -> ImageFont.FreeTypeFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(str(path), size=size)
            except Exception:
                continue
    return ImageFont.load_default()

# ── Bubble sizing constants ────────────────────────────────────────────────────
BUBBLE_PADDING     = 14   # pixels inside bubble edge
BUBBLE_LINE_HEIGHT = 1.35
TAIL_SIZE          = 22   # pixels for the speech tail triangle
BORDER_WIDTH       = 3    # outline stroke width
SFX_ROTATION       = -8   # degrees of tilt for SFX text

# ── Zone layout ───────────────────────────────────────────────────────────────
# We divide each panel into zones for bubble placement.
# Zone assignment is deterministic from character index + dialog index.

def _get_bubble_zones(
    img_w: int,
    img_h: int,
    n_dialogs: int,
    safe_inset: tuple[int, int, int, int] | None = None,
) -> list[Tuple[int,int,int,int]]:
    """
    Return (x, y, max_w, max_h) zones for placing bubbles.
    AVOIDS the center of the panel (where character faces typically are).
    Uses top edge and bottom edge only — never center band.
    """
    left_i, top_i, right_i, bottom_i = safe_inset or (0, 0, 0, 0)
    margin    = int(img_w * 0.04)
    left_x    = margin + left_i
    right_x   = img_w // 2
    # Keep bubbles in the lower half to reduce face occlusion.
    # Many portraits place heads/expressions in the upper half.
    low_y_1   = int(img_h * 0.58) + top_i // 2
    low_y_2   = int(img_h * 0.74)
    zone_h_1  = int(img_h * 0.16)
    zone_h_2  = max(36, int(img_h * 0.18) - bottom_i)
    half_w    = max(80, img_w // 2 - margin * 2 - max(left_i, right_i))

    # Cycle through lower quadrants only — avoid the center/upper face area.
    zone_defs = [
        (left_x,           low_y_1,        half_w, zone_h_1),       # lower-left
        (right_x,          low_y_1,        half_w, zone_h_1),       # lower-right
        (left_x,           low_y_2,        half_w, zone_h_2),       # bottom-left
        (right_x,          low_y_2,        half_w, zone_h_2),       # bottom-right
    ]
    return [zone_defs[i % len(zone_defs)] for i in range(n_dialogs)]


def _wrap_to_pixel_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width_px: int,
) -> str:
    """Wrap text so each rendered line stays within max pixel width."""
    words = text.split()
    if not words:
        return ""
    lines: list[str] = []
    current = words[0]
    for w in words[1:]:
        test = f"{current} {w}"
        if draw.textlength(test, font=font) <= max_width_px:
            current = test
        else:
            lines.append(current)
            current = w
    lines.append(current)
    return "\n".join(lines)


# ── Core drawing primitives ────────────────────────────────────────────────────

def _draw_oval_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    cx: int, cy: int,
    font: ImageFont.FreeTypeFont,
    tail_target: Tuple[int, int] | None = None,
    tail_base: Tuple[int, int] | None = None,
    fill: str = "white",
    outline: str = "black",
    text_color: str = "black",
):
    """Draw a classic speech bubble (oval) with optional tail pointing to speaker."""
    lines   = text.split("\n")
    line_h  = int(font.size * BUBBLE_LINE_HEIGHT)
    text_w  = max(draw.textlength(line, font=font) for line in lines) + 1
    text_h  = len(lines) * line_h

    bw = int(text_w + BUBBLE_PADDING * 2)
    bh = int(text_h + BUBBLE_PADDING * 2)
    rx, ry  = bw // 2, bh // 2

    x0, y0 = cx - rx, cy - ry
    x1, y1 = cx + rx, cy + ry

    # Bubble ellipse
    draw.ellipse([x0, y0, x1, y1], fill=fill, outline=outline, width=BORDER_WIDTH)

    # Tail: a triangular speech pointer. When an editor override supplies a
    # fixed base, the user moves only the tip while the bubble/body stays still.
    tx, ty = tail_target if tail_target else (cx, y1 + TAIL_SIZE)
    if tail_base:
        bx, by = tail_base
        dx, dy = tx - bx, ty - by
        dist = max(1.0, math.sqrt(dx * dx + dy * dy))
        perp = (-dy / dist, dx / dist)
        base_half = max(5, min(TAIL_SIZE, int(min(rx, ry) * 0.22)))
        lp = (bx + perp[0] * base_half, by + perp[1] * base_half)
        rp = (bx - perp[0] * base_half, by - perp[1] * base_half)
        tip = (tx, ty)
    else:
        # Compute tail base points on ellipse edge
        angle   = math.atan2(ty - cy, tx - cx)
        base_r  = min(rx, ry) * 0.6
        left_a  = angle - 0.45
        right_a = angle + 0.45
        lp = (cx + base_r * math.cos(left_a),  cy + base_r * math.sin(left_a))
        rp = (cx + base_r * math.cos(right_a), cy + base_r * math.sin(right_a))
        # Make sure tail tip is outside the bubble
        dist    = math.sqrt((tx - cx)**2 + (ty - cy)**2)
        tip_r   = max(dist, max(rx, ry) + TAIL_SIZE)
        tip     = (cx + tip_r * math.cos(angle), cy + tip_r * math.sin(angle))
    draw.polygon([lp, rp, tip], fill=fill, outline=outline)
    # Re-draw ellipse on top to clean up
    draw.ellipse([x0, y0, x1, y1], fill=fill, outline=outline, width=BORDER_WIDTH)

    # Text
    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text(
            (cx - lw / 2, y0 + BUBBLE_PADDING + i * line_h),
            line, font=font, fill=text_color,
        )


def _draw_oval_bubble_rect(
    draw: ImageDraw.ImageDraw,
    text: str,
    rect: tuple[int, int, int, int],
    font: ImageFont.FreeTypeFont,
    tail_target: Tuple[int, int] | None = None,
    fill: str = "white",
    outline: str = "black",
    text_color: str = "black",
):
    """Draw an editor-controlled speech bubble that exactly matches its rect."""
    x0, y0, bw, bh = rect
    x1, y1 = x0 + bw, y0 + bh
    cx, cy = x0 + bw // 2, y0 + bh // 2
    rx, ry = max(8, bw // 2), max(8, bh // 2)

    if tail_target:
        tx, ty = tail_target
        dx, dy = tx - cx, ty - cy
        if abs(dx) < 1 and abs(dy) < 1:
            dx, dy = 0, -ry
        scale = 1.0 / max(0.001, math.sqrt((dx * dx) / (rx * rx) + (dy * dy) / (ry * ry)))
        bx = cx + dx * scale * 0.98
        by = cy + dy * scale * 0.98
        dist = max(1.0, math.sqrt((tx - bx) ** 2 + (ty - by) ** 2))
        perp = (-(ty - by) / dist, (tx - bx) / dist)
        base_half = max(6, min(TAIL_SIZE, int(min(rx, ry) * 0.22)))
        lp = (bx + perp[0] * base_half, by + perp[1] * base_half)
        rp = (bx - perp[0] * base_half, by - perp[1] * base_half)
        draw.polygon([lp, rp, (tx, ty)], fill=fill, outline=outline)

    draw.ellipse([x0, y0, x1, y1], fill=fill, outline=outline, width=BORDER_WIDTH)

    lines = text.split("\n")
    line_h = int(font.size * BUBBLE_LINE_HEIGHT)
    text_h = len(lines) * line_h
    start_y = cy - text_h / 2
    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text((cx - lw / 2, start_y + i * line_h), line, font=font, fill=text_color)


def _draw_shout_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    cx: int, cy: int,
    font: ImageFont.FreeTypeFont,
    fill: str = "white",
    outline: str = "black",
    text_color: str = "black",
    spikes: int = 14,
):
    """Draw a jagged/spiky shout bubble for exclamations."""
    lines   = text.split("\n")
    line_h  = int(font.size * BUBBLE_LINE_HEIGHT)
    text_w  = max(draw.textlength(line, font=font) for line in lines) + 1
    text_h  = len(lines) * line_h

    base_rx = int(text_w / 2 + BUBBLE_PADDING * 2)
    base_ry = int(text_h / 2 + BUBBLE_PADDING * 2)
    spike_h = int(min(base_rx, base_ry) * 0.35)

    # Build spiked polygon
    points = []
    for i in range(spikes * 2):
        angle = math.pi * 2 * i / (spikes * 2) - math.pi / 2
        if i % 2 == 0:
            r = math.sqrt((base_rx * math.cos(angle))**2 + (base_ry * math.sin(angle))**2) + spike_h
        else:
            r = math.sqrt((base_rx * math.cos(angle))**2 + (base_ry * math.sin(angle))**2)
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))

    draw.polygon(points, fill=fill, outline=outline)
    # Outline spikes
    for j in range(len(points)):
        draw.line([points[j], points[(j+1) % len(points)]], fill=outline, width=BORDER_WIDTH)

    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text(
            (cx - lw / 2, cy - text_h / 2 + i * line_h),
            line, font=font, fill=text_color,
        )


def _draw_thought_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    cx: int, cy: int,
    font: ImageFont.FreeTypeFont,
    tail_target: Tuple[int, int] | None = None,
    fill: str = "white",
    outline: str = "black",
    text_color: str = "#222222",
):
    """Draw a cloud-shaped thought bubble using overlapping circles."""
    lines   = text.split("\n")
    line_h  = int(font.size * BUBBLE_LINE_HEIGHT)
    text_w  = max(draw.textlength(line, font=font) for line in lines) + 1
    text_h  = len(lines) * line_h

    rx = int(text_w / 2 + BUBBLE_PADDING * 2)
    ry = int(text_h / 2 + BUBBLE_PADDING * 2)

    # Cloud bumps around the perimeter
    bump_r = int(min(rx, ry) * 0.28)
    n_bumps = max(8, int(2 * math.pi * (rx + ry) / 2 / bump_r))
    for i in range(n_bumps):
        a = 2 * math.pi * i / n_bumps
        bx = cx + rx * math.cos(a)
        by = cy + ry * math.sin(a)
        draw.ellipse(
            [bx - bump_r, by - bump_r, bx + bump_r, by + bump_r],
            fill=fill, outline=outline, width=BORDER_WIDTH,
        )
    # Fill center
    draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill, outline=fill)

    # Thought dots leading to thinker
    if tail_target:
        tx, ty = tail_target
        for dot_i, frac in enumerate([0.5, 0.7, 0.9]):
            dx = cx + (tx - cx) * frac
            dy = cy + (ty - cy) * frac
            r  = int(bump_r * (1.0 - frac * 0.5))
            draw.ellipse([dx-r, dy-r, dx+r, dy+r], fill=fill, outline=outline, width=2)

    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text(
            (cx - lw / 2, cy - text_h / 2 + i * line_h),
            line, font=font, fill=text_color,
        )


def _draw_whisper_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    cx: int, cy: int,
    font: ImageFont.FreeTypeFont,
    fill: str = "#f0f0f0",
    outline: str = "#888888",
    text_color: str = "#444444",
):
    """Draw a dashed-outline bubble for whispered speech."""
    lines   = text.split("\n")
    line_h  = int(font.size * BUBBLE_LINE_HEIGHT)
    text_w  = max(draw.textlength(line, font=font) for line in lines) + 1
    text_h  = len(lines) * line_h
    rx = int(text_w / 2 + BUBBLE_PADDING * 2)
    ry = int(text_h / 2 + BUBBLE_PADDING * 2)
    x0, y0 = cx - rx, cy - ry
    x1, y1 = cx + rx, cy + ry

    # Solid fill, dashed outline simulation via short arc segments
    draw.ellipse([x0, y0, x1, y1], fill=fill)
    dash_n = 24
    for i in range(0, dash_n, 2):
        a0 = 360 * i       / dash_n
        a1 = 360 * (i + 1) / dash_n
        draw.arc([x0, y0, x1, y1], a0, a1, fill=outline, width=BORDER_WIDTH)

    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text(
            (cx - lw / 2, y0 + BUBBLE_PADDING + i * line_h),
            line, font=font, fill=text_color,
        )


def _draw_caption_box(
    draw: ImageDraw.ImageDraw,
    text: str,
    img_w: int,
    y_pos: int,
    font: ImageFont.FreeTypeFont,
    bg_color: str = "#1a1a2e",
    text_color: str = "#e0e0e0",
    accent: str = "#6C63FF",
    img_h: int = 0,
):
    """Draw a rectangular narrator caption box at the given y position."""
    margin = int(img_w * 0.04)
    max_box_w = min(int(img_w * 0.68), img_w - margin * 2)
    min_box_w = min(max_box_w, max(170, int(img_w * 0.32)))
    max_box_h = int(img_h * 0.22) if img_h > 0 else 240
    max_lines = 5 if img_h <= 0 or img_h < 1200 else 6

    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()
    clean_text = re.sub(r"(?:\.{3,}|…)+\s*$", "", clean_text).strip()
    current_font = font
    lines: list[str] = [clean_text]
    usable_w = max_box_w - BUBBLE_PADDING * 2 - 12  # accent bar + padding
    for _ in range(12):
        usable_w = max(80, max_box_w - BUBBLE_PADDING * 2 - 12)
        wrapped = _wrap_to_pixel_width(draw, clean_text, current_font, usable_w)
        lines = wrapped.split("\n") if wrapped else [clean_text]

        line_h = int(current_font.size * BUBBLE_LINE_HEIGHT)
        box_h = len(lines) * line_h + BUBBLE_PADDING * 2
        if len(lines) <= max_lines and (box_h <= max_box_h or current_font.size <= 10):
            break
        if current_font.size > 10:
            current_font = _load_font(FONT_CANDIDATES, size=current_font.size - 1)
            continue
        if len(lines) > max_lines:
            # Last-resort overflow guard. Keep the complete caption text rather
            # than cutting a phrase; these captions are already capped upstream.
            max_lines = len(lines)
            break

    line_h = int(current_font.size * BUBBLE_LINE_HEIGHT)
    text_w = max((draw.textlength(line, font=current_font) for line in lines), default=0)
    box_w = min(max_box_w, max(min_box_w, int(text_w + BUBBLE_PADDING * 2 + 12)))
    usable_w = max(80, box_w - BUBBLE_PADDING * 2 - 12)
    box_h = len(lines) * line_h + BUBBLE_PADDING * 2

    x0, y0 = margin, y_pos
    x1, y1 = x0 + box_w, y_pos + box_h

    # Clamp box to panel height if known
    if img_h > 0 and y1 > img_h - 4:
        y1 = img_h - 4
        box_h = y1 - y0

    draw.rectangle([x0, y0, x1, y1], fill=bg_color)
    draw.rectangle([x0, y0, x0 + 4, y1], fill=accent)
    draw.rectangle([x0, y0, x1, y1], outline=accent, width=1)

    for i, line in enumerate(lines):
        ty = y0 + BUBBLE_PADDING + i * line_h
        if img_h > 0 and ty + line_h > img_h - 4:
            break
        # Re-wrap individual line if it still overflows in pixels
        while draw.textlength(line, font=current_font) > usable_w and len(line) > 1:
            # Move last word to next line (only affects display, not storage)
            words = line.rsplit(" ", 1)
            if len(words) == 1:
                break  # single word — can't split further, just let it be
            line = words[0]
        draw.text(
            (x0 + BUBBLE_PADDING + 8, ty),
            line, font=current_font, fill=text_color,
        )
    return y1


def _override_hidden(override: Any) -> bool:
    if not isinstance(override, dict):
        return False
    val = override.get("hidden", override.get("hide", False))
    return str(val).strip().lower() in {"1", "true", "yes", "on"}


def _override_text(override: Any, fallback: str) -> str:
    if not isinstance(override, dict):
        return fallback
    if override.get("text") is None:
        return fallback
    return str(override.get("text") or "").strip()


def _override_rect_px(
    override: Any,
    img_w: int,
    img_h: int,
    default_rect: tuple[int, int, int, int] | None = None,
    box_key: str | None = None,
) -> tuple[int, int, int, int] | None:
    """Return an editable lettering rectangle in panel-local pixels."""
    if not isinstance(override, dict):
        return default_rect
    source = override
    if box_key and isinstance(override.get(box_key), dict):
        source = override[box_key]
    elif isinstance(override.get("box"), dict):
        source = override["box"]
    elif isinstance(override.get("bubble"), dict):
        source = override["bubble"]
    x = source.get("x", source.get("left"))
    y = source.get("y", source.get("top"))
    ww = source.get("w", source.get("width"))
    hh = source.get("h", source.get("height"))
    if x is None or y is None or ww is None or hh is None:
        return default_rect
    try:
        xf, yf, wf, hf = float(x), float(y), float(ww), float(hh)
    except (TypeError, ValueError):
        return default_rect
    # UI overrides are normalized 0..1. Pixel coordinates remain supported for
    # quick scripts and future native editors.
    if max(abs(xf), abs(yf), abs(wf), abs(hf)) <= 2.0:
        xf *= img_w
        wf *= img_w
        yf *= img_h
        hf *= img_h
    min_w = max(38, int(img_w * 0.12))
    min_h = max(28, int(img_h * 0.07))
    x0 = max(2, min(int(round(xf)), img_w - min_w - 2))
    y0 = max(2, min(int(round(yf)), img_h - min_h - 2))
    bw = max(min_w, int(round(wf)))
    bh = max(min_h, int(round(hf)))
    if x0 + bw > img_w - 2:
        bw = max(min_w, img_w - 2 - x0)
    if y0 + bh > img_h - 2:
        bh = max(min_h, img_h - 2 - y0)
    return (x0, y0, bw, bh)


def _override_tail_px(
    override: Any,
    img_w: int,
    img_h: int,
    default_target: tuple[int, int] | None = None,
) -> tuple[int, int] | None:
    """Return a user-editable speech-tail target in panel-local pixels."""
    if not isinstance(override, dict):
        return default_target
    tail = override.get("tail") if isinstance(override.get("tail"), dict) else override
    hidden = tail.get("hidden", tail.get("hide", False)) if isinstance(tail, dict) else False
    if str(hidden).strip().lower() in {"1", "true", "yes", "on"}:
        return None
    if not isinstance(tail, dict):
        return default_target
    tx = tail.get("targetX", tail.get("target_x", tail.get("x")))
    ty = tail.get("targetY", tail.get("target_y", tail.get("y")))
    if tx is None or ty is None:
        return default_target
    try:
        xf, yf = float(tx), float(ty)
    except (TypeError, ValueError):
        return default_target
    if max(abs(xf), abs(yf)) <= 2.0:
        xf *= img_w
        yf *= img_h
    return (
        max(8, min(int(round(xf)), img_w - 8)),
        max(8, min(int(round(yf)), img_h - 8)),
    )


def _override_tail_base_px(
    override: Any,
    img_w: int,
    img_h: int,
    default_base: tuple[int, int],
) -> tuple[int, int]:
    """Return a fixed user-editable triangle-tail base in panel-local pixels."""
    if not isinstance(override, dict):
        return default_base
    tail = override.get("tail") if isinstance(override.get("tail"), dict) else override
    if not isinstance(tail, dict):
        return default_base
    bx = tail.get("baseX", tail.get("base_x"))
    by = tail.get("baseY", tail.get("base_y"))
    if bx is None or by is None:
        return default_base
    try:
        xf, yf = float(bx), float(by)
    except (TypeError, ValueError):
        return default_base
    if max(abs(xf), abs(yf)) <= 2.0:
        xf *= img_w
        yf *= img_h
    return (
        max(8, min(int(round(xf)), img_w - 8)),
        max(8, min(int(round(yf)), img_h - 8)),
    )


def _indexed_override(overrides: Any, key: str, idx: int | None = None) -> Any:
    """Read overrides from either dict-by-index or list forms."""
    if not isinstance(overrides, dict):
        return None
    aliases = {
        "caption": ("caption", "context", "context_panel"),
        "dialog": ("dialog", "dialogs", "word_panels", "speech_bubbles", "bubbles"),
        "sfx": ("sfx", "sound_effects"),
    }.get(key, (key,))
    value = None
    for alias in aliases:
        if alias in overrides:
            value = overrides.get(alias)
            break
    if idx is None:
        return value if isinstance(value, dict) else None
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                try:
                    if int(item.get("index", value.index(item))) == idx:
                        return item
                except (TypeError, ValueError):
                    continue
        return None
    if isinstance(value, dict):
        return value.get(str(idx)) or value.get(idx)
    return None


def _wrap_fit_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_w: int,
    max_h: int,
    candidates: list[Path],
) -> tuple[ImageFont.FreeTypeFont, str]:
    current = font
    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()
    wrapped = clean_text
    for _ in range(12):
        wrapped = _wrap_to_pixel_width(draw, clean_text, current, max(32, max_w))
        lines = wrapped.split("\n") if wrapped else [""]
        line_h = int(current.size * BUBBLE_LINE_HEIGHT)
        text_h = len(lines) * line_h + BUBBLE_PADDING * 2
        text_w = max((draw.textlength(line, font=current) for line in lines), default=0) + BUBBLE_PADDING * 2
        if text_w <= max_w + BUBBLE_PADDING and text_h <= max_h + BUBBLE_PADDING:
            break
        if current.size <= 10:
            break
        current = _load_font(candidates, size=current.size - 1)
    return current, wrapped


def _draw_caption_box_rect(
    draw: ImageDraw.ImageDraw,
    text: str,
    rect: tuple[int, int, int, int],
    font: ImageFont.FreeTypeFont,
    bg_color: str = "#1a1a2e",
    text_color: str = "#e0e0e0",
    accent: str = "#6C63FF",
) -> int:
    """Draw a narrator/context box in a user-provided rectangle."""
    x0, y0, bw, bh = rect
    x1, y1 = x0 + bw, y0 + bh
    usable_w = max(32, bw - BUBBLE_PADDING * 2 - 12)
    usable_h = max(24, bh - BUBBLE_PADDING * 2)
    current_font, wrapped = _wrap_fit_text(draw, text, font, usable_w, usable_h, FONT_CANDIDATES)
    lines = wrapped.split("\n") if wrapped else [""]
    line_h = int(current_font.size * BUBBLE_LINE_HEIGHT)
    draw.rectangle([x0, y0, x1, y1], fill=bg_color)
    draw.rectangle([x0, y0, x0 + 4, y1], fill=accent)
    draw.rectangle([x0, y0, x1, y1], outline=accent, width=1)
    for i, line in enumerate(lines):
        ty = y0 + BUBBLE_PADDING + i * line_h
        if ty + line_h > y1 - 2:
            break
        draw.text((x0 + BUBBLE_PADDING + 8, ty), line, font=current_font, fill=text_color)
    return y1


def _draw_dialog_override(
    draw: ImageDraw.ImageDraw,
    text: str,
    d_type: str,
    rect: tuple[int, int, int, int],
    base_font: ImageFont.FreeTypeFont,
    tail_target: Tuple[int, int] | None = None,
    tail_base: Tuple[int, int] | None = None,
    offscreen: bool = False,
) -> None:
    x0, y0, bw, bh = rect
    candidates = FONT_BOLD_CANDIDATES if d_type == "shout" else FONT_CANDIDATES
    current_font, wrapped = _wrap_fit_text(
        draw,
        text,
        base_font,
        max(32, bw - BUBBLE_PADDING * 2),
        max(24, bh - BUBBLE_PADDING * 2),
        candidates,
    )
    cx = x0 + bw // 2
    cy = y0 + bh // 2
    if offscreen:
        if "!" in text:
            _draw_shout_bubble(draw, wrapped, cx, cy, current_font)
        else:
            _draw_whisper_bubble(draw, wrapped, cx, cy, current_font)
    elif d_type == "thought":
        _draw_thought_bubble(draw, wrapped, cx, cy, current_font, tail_target=tail_target)
    elif d_type == "shout":
        _draw_shout_bubble(draw, wrapped, cx, cy, current_font)
    elif d_type == "whisper":
        _draw_whisper_bubble(draw, wrapped, cx, cy, current_font)
    else:
        _draw_oval_bubble_rect(draw, wrapped, rect, current_font, tail_target=tail_target)


def _draw_sfx(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    text: str,
    cx: int, cy: int,
    bold_font: ImageFont.FreeTypeFont,
    rotation: float = SFX_ROTATION,
    fill: str = "#FF3B3B",
    outline: str = "black",
    scale: float = 1.0,
):
    """Draw large tilted SFX text with a thick outline for pop/impact."""
    text = str(text or "").strip()
    if not text:
        return
    if text.isascii():
        text = text.upper()
    if abs(scale - 1.0) > 0.05:
        try:
            bold_font = _load_font(FONT_JP_BOLD_CANDIDATES, size=max(16, int(bold_font.size * scale)))
        except Exception:
            pass
    # Create a temporary image to rotate
    probe = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(probe)
    bbox = pdraw.textbbox((0, 0), text, font=bold_font, stroke_width=3)
    tmp_w = max(80, int((bbox[2] - bbox[0]) + 56))
    tmp_h = max(48, int((bbox[3] - bbox[1]) + 40))
    tmp   = Image.new("RGBA", (tmp_w, tmp_h), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(tmp)

    # Thick outline
    text_x = 24 - bbox[0]
    text_y = 16 - bbox[1]
    for dx in [-3, -2, -1, 0, 1, 2, 3]:
        for dy in [-3, -2, -1, 0, 1, 2, 3]:
            if dx * dx + dy * dy <= 10:
                tdraw.text((text_x + dx, text_y + dy), text, font=bold_font, fill=outline)
    tdraw.text((text_x, text_y), text, font=bold_font, fill=fill)

    rotated = tmp.rotate(rotation, expand=True)
    x_paste = cx - rotated.width // 2
    y_paste = cy - rotated.height // 2
    img.paste(rotated, (x_paste, y_paste), rotated)


# ── Public API ────────────────────────────────────────────────────────────────

def _hyphenate_wrap(text: str, max_chars: int) -> str:
    """
    Word-wrap text respecting max_chars per line.
    - Breaks at spaces when possible.
    - When a single word exceeds max_chars, breaks it with a hyphen '-'
      at the end of the line, continuing on the next.
    - Never leaves a fragment on a new line without a preceding hyphen.
    """
    words = text.split()
    lines = []
    current_line = ""

    for word in words:
        # Would this word fit on the current line?
        test = f"{current_line} {word}".strip() if current_line else word

        if len(test) <= max_chars:
            current_line = test
        elif not current_line:
            # Word alone exceeds max_chars — break with hyphen
            while len(word) > max_chars:
                # Leave room for the hyphen
                chunk = word[:max_chars - 1] + "-"
                lines.append(chunk)
                word = word[max_chars - 1:]
            current_line = word
        else:
            # Flush current line, put word on next
            lines.append(current_line)
            # The new word itself might be too long
            while len(word) > max_chars:
                chunk = word[:max_chars - 1] + "-"
                lines.append(chunk)
                word = word[max_chars - 1:]
            current_line = word

    if current_line:
        lines.append(current_line)

    return "\n".join(lines)


# ── Public API ────────────────────────────────────────────────────────────────

def add_bubbles_to_panel(
    panel_img: Image.Image,
    dialog: list[dict],
    sfx: list[Any],
    caption: str | None,
    placement_hint: str = "auto",  # "auto" | "top" | "bottom"
    safe_inset: tuple[int, int, int, int] | None = None,
    lettering_overrides: dict | None = None,
) -> Image.Image:
    """
    Composite all dialog bubbles, SFX, and captions onto a panel image.

    panel_img: PIL Image (will be modified in-place, copy first if needed)
    dialog:    list of {character, type, text}
    sfx:       list of sound effect strings or structured SFX dicts
    caption:   narrator caption string or None
    lettering_overrides: optional post-production layer that can move, resize,
                         hide, or rewrite caption/dialog/SFX entries.

    Returns the composited PIL Image.
    """
    img  = panel_img.convert("RGBA")
    draw = ImageDraw.Draw(img)
    w, h = img.size

    # Guard against None values from planner
    dialog = dialog or []
    sfx_items = normalize_sfx_items(sfx)
    mode = sfx_mode()
    if mode == "off":
        sfx_items = []

    # Load fonts at appropriate sizes
    bubble_font = _load_font(FONT_CANDIDATES,      size=max(16, w // 52))
    bold_font   = _load_font(FONT_BOLD_CANDIDATES, size=max(20, w // 40))
    sfx_font    = _load_font(FONT_JP_BOLD_CANDIDATES, size=max(36, w // 18))

    # ── Caption boxes ─────────────────────────────────────────────────────────
    caption_bottom = 0
    caption_override = _indexed_override(lettering_overrides, "caption")
    caption_text = _override_text(caption_override, str(caption or "").strip())
    if caption_text and not _override_hidden(caption_override):
        caption_rect = _override_rect_px(caption_override, w, h)
        if caption_rect:
            caption_bottom = _draw_caption_box_rect(draw, caption_text, caption_rect, bubble_font)
        else:
            caption_bottom = _draw_caption_box(draw, caption_text, w, 8, bubble_font, img_h=h)

    # ── Dialog bubbles ────────────────────────────────────────────────────────
    zones = _get_bubble_zones(w, h, len(dialog), safe_inset=safe_inset)

    for idx, d in enumerate(dialog):
        dialog_override = _indexed_override(lettering_overrides, "dialog", idx)
        if _override_hidden(dialog_override):
            continue
        raw_text = _override_text(dialog_override, d.get("text", "").strip())
        if not raw_text:
            continue

        d_type   = d.get("type", "speech")
        speaker_name = str(d.get("character") or d.get("speaker") or "").strip().lower()
        is_offscreen = speaker_name.startswith("offscreen ")
        zone_x, zone_y, zone_mw, zone_mh = zones[idx]
        override_rect = _override_rect_px(dialog_override, w, h, box_key="bubble")
        if override_rect:
            tail_target = None
            if not is_offscreen:
                target_x = int(zone_x + zone_mw * 0.5)
                target_y = max(caption_bottom + 18, zone_y - max(24, int(h * 0.10)))
                default_tail_target = (
                    max(12, min(target_x, w - 12)),
                    max(12, min(target_y, h - 12)),
                )
                tail_target = _override_tail_px(dialog_override, w, h, default_tail_target)
            _draw_dialog_override(
                draw,
                raw_text,
                d_type,
                override_rect,
                bubble_font,
                tail_target=tail_target,
                offscreen=is_offscreen,
            )
            continue

        # Pixel-aware wrapping + font downscaling so text stays inside vignette area.
        current_font = bubble_font
        wrapped = raw_text
        for _ in range(6):
            max_line_px = max(80, zone_mw - BUBBLE_PADDING * 4)
            wrapped = _wrap_to_pixel_width(draw, raw_text, current_font, max_line_px)
            lines  = wrapped.split("\n")
            line_h = int(current_font.size * BUBBLE_LINE_HEIGHT)
            bub_h  = len(lines) * line_h + BUBBLE_PADDING * 2
            bub_w  = max(draw.textlength(ln, font=current_font) for ln in lines) + BUBBLE_PADDING * 2
            if bub_w <= zone_mw and bub_h <= zone_mh:
                break
            if current_font.size <= 12:
                break
            current_font = _load_font(
                FONT_BOLD_CANDIDATES if d_type == "shout" else FONT_CANDIDATES,
                size=current_font.size - 1
            )

        # Bubble center
        lines  = wrapped.split("\n")
        line_h = int(current_font.size * BUBBLE_LINE_HEIGHT)
        bub_h  = len(lines) * line_h + BUBBLE_PADDING * 2
        bub_w  = max(draw.textlength(ln, font=current_font) for ln in lines) + BUBBLE_PADDING * 2

        # Clamp bubble center inside zone
        cx = int(zone_x + min(bub_w / 2 + 4, zone_mw / 2))
        cy = int(zone_y + min(bub_h / 2 + 4, zone_mh / 2))
        cx = max(int(bub_w / 2) + 4, min(cx, w - int(bub_w / 2) - 4))
        cy = max(int(bub_h / 2) + 4, min(cy, h - int(bub_h / 2) - 4))

        if is_offscreen:
            # Keep the deterministic low/bottom safe-zone placement, but draw
            # offscreen voices without a tail. A tail visually attributes the
            # line to a visible character, while moving the bubble high can
            # cover faces under a caption box in narrow manga slots.
            if "!" in raw_text:
                _draw_shout_bubble(draw, wrapped, cx, cy, current_font)
            else:
                _draw_whisper_bubble(draw, wrapped, cx, cy, current_font)
            continue

        # Tail points toward the speaking side of the panel instead of the
        # dead center, which makes multi-character attribution read more cleanly.
        target_x = int(zone_x + zone_mw * 0.5)
        target_y = max(caption_bottom + 18, zone_y - max(24, int(h * 0.10)))
        tail_target = (
            max(12, min(target_x, w - 12)),
            max(12, min(target_y, h - 12)),
        )

        if d_type == "speech":
            _draw_oval_bubble(draw, wrapped, cx, cy, current_font,
                              tail_target=tail_target)
        elif d_type == "shout":
            _draw_shout_bubble(draw, wrapped, cx, cy, current_font)
        elif d_type == "thought":
            _draw_thought_bubble(draw, wrapped, cx, cy, current_font,
                                  tail_target=tail_target)
        elif d_type == "whisper":
            _draw_whisper_bubble(draw, wrapped, cx, cy, current_font)
        elif d_type == "narration":
            # Distinct from top `caption` bar (scene context) — slate, not navy
            _draw_caption_box(
                draw, raw_text, w,
                caption_bottom + 4 + idx * (bub_h + 6),
                bubble_font,
                bg_color="#3d415c",
                text_color="#f0f0f5",
                accent="#8b87c9",
                img_h=h,
            )
        else:
            # Default to speech
            _draw_oval_bubble(draw, wrapped, cx, cy, bubble_font,
                              tail_target=tail_target)

    # ── SFX overlays ─────────────────────────────────────────────────────────
    left_i, top_i, right_i, bottom_i = safe_inset or (0, 0, 0, 0)
    sfx_top_guard = max(top_i + 24, caption_bottom + 24 if caption_bottom else top_i + 24)
    placements = {
        "center": (w // 2, h // 2),
        "impact": (int(w * 0.54), int(h * 0.50)),
        "upper": (int(w * 0.54), max(caption_bottom + 44 if caption_bottom else top_i + 44, int(h * 0.24))),
        "side": (max(left_i + 52, int(w * 0.24)), int(h * 0.48)),
        "lower": (int(w * 0.54), min(h - bottom_i - 48, int(h * 0.72))),
    }
    for i, item in enumerate(sfx_items):
        sfx_override = _indexed_override(lettering_overrides, "sfx", i)
        if _override_hidden(sfx_override):
            continue
        sfx_text = visible_sfx_text(item, mode)
        sfx_text = _override_text(sfx_override, sfx_text)
        if not sfx_text:
            continue
        placement = str(item.get("placement") or "center").lower()
        base_x, base_y = placements.get(placement, placements["center"])
        offset_x = (i - len(sfx_items) // 2) * int(w * 0.14)
        offset_y = (i % 2) * int(h * 0.06) - int(h * 0.03)
        try:
            intensity = float(item.get("intensity") or 0.65)
        except (TypeError, ValueError):
            intensity = 0.65
        try:
            rotation = float(item.get("rotation") if item.get("rotation") is not None else SFX_ROTATION)
        except (TypeError, ValueError):
            rotation = SFX_ROTATION
        try:
            scale = float(item.get("scale") or 1.0)
        except (TypeError, ValueError):
            scale = 1.0
        scale = max(0.65, min(1.45, scale * (0.88 + intensity * 0.28)))
        sfx_rect = _override_rect_px(sfx_override, w, h)
        if sfx_rect:
            sx, sy, sw, sh = sfx_rect
            draw_x = sx + sw // 2
            draw_y = sy + sh // 2
        elif isinstance(sfx_override, dict) and sfx_override.get("x") is not None and sfx_override.get("y") is not None:
            try:
                draw_x = float(sfx_override.get("x"))
                draw_y = float(sfx_override.get("y"))
                if max(abs(draw_x), abs(draw_y)) <= 2.0:
                    draw_x *= w
                    draw_y *= h
                draw_x = int(draw_x)
                draw_y = int(draw_y)
            except (TypeError, ValueError):
                draw_x = max(left_i + 24, min(base_x + offset_x, w - right_i - 24))
                draw_y = max(sfx_top_guard, min(base_y + offset_y, h - bottom_i - 24))
        else:
            draw_x = max(left_i + 24, min(base_x + offset_x, w - right_i - 24))
            draw_y = max(sfx_top_guard, min(base_y + offset_y, h - bottom_i - 24))
        if isinstance(sfx_override, dict):
            try:
                rotation = float(sfx_override.get("rotation", rotation))
            except (TypeError, ValueError):
                pass
            try:
                scale = max(0.35, min(2.4, float(sfx_override.get("scale", scale))))
            except (TypeError, ValueError):
                pass
        _draw_sfx(img, draw, sfx_text, draw_x, draw_y, sfx_font, rotation=rotation, scale=scale)

    return img.convert("RGB")
