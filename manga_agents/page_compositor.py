"""
Pyxel Oracle — PageCompositor
Assembles individual panel artwork + bubbles into complete manga/manhwa pages.

Manga:  A4-portrait pages (2480×3508 px at 300dpi, or 800×1130 for web)
Manhwa: Infinite-scroll vertical strips (800px wide × variable height)

Panel layout templates are selected based on panel count and importance flags.
Each page is returned as JPEG bytes.
"""

import io
import math
import os
import random
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pathlib import Path
from manga_agents.bubble_engine import add_bubbles_to_panel
from manga_agents.lettering_payload import build_complete_caption
from manga_agents.sfx_engine import infer_sfx_for_panel
from manga_agents.panel_geometry import (
    PanelShape,
    PanelSlot,
    group_panels_into_pages as group_panels_dynamic,
    select_layout as select_dynamic_layout,
)

# ── Page dimensions ────────────────────────────────────────────────────────────
MANGA_PAGE_W  = 800
MANGA_PAGE_H  = 1130
MANHWA_STRIP_W = 800    # Height is computed dynamically per strip

PAGE_BG       = (255, 255, 255)   # white
GUTTER        = 6                  # gap between panels in pixels
BORDER_COLOR  = (20, 20, 20)
BORDER_WIDTH  = 2

FONT_DIR = Path(__file__).parent.parent / "assets" / "fonts"

# ── Manga layout templates ────────────────────────────────────────────────────
# Each layout is a list of (x_frac, y_frac, w_frac, h_frac) in 0..1 space.
# We pick based on (panel count, which panels are splash/wide).

MANGA_LAYOUTS: dict[int, list] = {
    1: [
        (0.0, 0.0, 1.0, 1.0),
    ],
    2: [
        (0.0, 0.0, 1.0, 0.50),
        (0.0, 0.50, 1.0, 0.50),
    ],
    3: [
        (0.0, 0.0, 1.0, 0.50),       # wide top
        (0.0, 0.50, 0.50, 0.50),
        (0.50, 0.50, 0.50, 0.50),
    ],
    4: [
        (0.0, 0.0, 0.55, 0.50),
        (0.55, 0.0, 0.45, 0.50),
        (0.0, 0.50, 0.45, 0.50),
        (0.45, 0.50, 0.55, 0.50),
    ],
    5: [
        (0.0, 0.0, 1.0,  0.42),       # splash top
        (0.0, 0.42, 0.34, 0.58),
        (0.34, 0.42, 0.33, 0.58),
        (0.67, 0.42, 0.33, 0.29),
        (0.67, 0.71, 0.33, 0.29),
    ],
    6: [
        (0.0,  0.0,  0.34, 0.50),
        (0.34, 0.0,  0.33, 0.50),
        (0.67, 0.0,  0.33, 0.50),
        (0.0,  0.50, 0.34, 0.50),
        (0.34, 0.50, 0.33, 0.50),
        (0.67, 0.50, 0.33, 0.50),
    ],
}

# Splash override: when a panel has layout_importance="splash", give it top full-width
SPLASH_LAYOUTS: dict[int, list] = {
    # n_panels → layout with first slot being full-width splash
    2: [(0.0, 0.0, 1.0, 0.60), (0.0, 0.60, 1.0, 0.40)],
    3: [(0.0, 0.0, 1.0, 0.55), (0.0, 0.55, 0.50, 0.45), (0.50, 0.55, 0.50, 0.45)],
    4: [(0.0, 0.0, 1.0, 0.50), (0.0, 0.50, 0.34, 0.50), (0.34, 0.50, 0.33, 0.50), (0.67, 0.50, 0.33, 0.50)],
}


def _rect_to_slot(rect: tuple[int, int, int, int], shape: str = PanelShape.RECT.value) -> PanelSlot:
    x, y, w, h = rect
    return PanelSlot(x=x, y=y, w=w, h=h, shape=shape)


def _select_slots(panel_specs: list[dict], page_w: int, page_h: int) -> list[PanelSlot]:
    """Choose the best layout slots for this set of panels."""
    n = min(len(panel_specs), 6)
    if n == 0:
        return []

    stored_slots: list[PanelSlot] = []
    for spec in panel_specs[:n]:
        rect = spec.get("_layout_slot_rect_frac") if isinstance(spec, dict) else None
        shape = str(spec.get("_layout_slot_shape") or PanelShape.RECT.value) if isinstance(spec, dict) else PanelShape.RECT.value
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            stored_slots = []
            break
        try:
            xf, yf, wf, hf = (float(v) for v in rect)
        except (TypeError, ValueError):
            stored_slots = []
            break
        x = int(xf * page_w) + GUTTER // 2
        y = int(yf * page_h) + GUTTER // 2
        w = max(20, int(wf * page_w) - GUTTER)
        h = max(20, int(hf * page_h) - GUTTER)
        stored_slots.append(PanelSlot(x=x, y=y, w=w, h=h, shape=shape))
    if len(stored_slots) == n:
        return stored_slots

    # Prefer the newer PanelGeometry system: it classifies page energy
    # (dialog/action/fight/cutaway/calm) and picks asymmetric manga layouts.
    # The local MANGA_LAYOUTS table stays only as a fallback for unusual input.
    try:
        seed_src = "|".join(
            str(p.get("panel_id") or p.get("source_text") or idx)
            for idx, p in enumerate(panel_specs[:n])
        )
        seed = sum((idx + 1) * ord(ch) for idx, ch in enumerate(seed_src))
        page_spec = select_dynamic_layout(
            panel_specs[:n],
            page_number=max(1, seed % 997),
            rng=random.Random(seed),
        )
        slots = page_spec.to_pixel_slots(page_w, page_h, GUTTER)
        if slots:
            return slots
    except Exception as exc:
        print(f"[page_compositor] Dynamic layout fallback: {exc}")

    # Check if first panel is splash
    has_splash = any(
        p.get("layout_importance") == "splash" for p in panel_specs[:n]
    )

    if has_splash and n in SPLASH_LAYOUTS:
        fracs = SPLASH_LAYOUTS[n]
    else:
        fracs = MANGA_LAYOUTS.get(n, MANGA_LAYOUTS[6][:n])

    # Convert fractions to pixel rects, accounting for gutters
    slots = []
    for (xf, yf, wf, hf) in fracs:
        x = int(xf * (page_w - GUTTER)) + GUTTER // 2
        y = int(yf * (page_h - GUTTER)) + GUTTER // 2
        w = max(10, int(wf * page_w) - GUTTER)
        h = max(10, int(hf * page_h) - GUTTER)
        slots.append(PanelSlot(x=x, y=y, w=w, h=h, shape=PanelShape.RECT.value))
    return slots


def _subject_aware_crop_origin(
    resized: Image.Image,
    target_w: int,
    target_h: int,
    fallback_x: int,
    fallback_y: int,
) -> tuple[int, int]:
    """
    Pick a cover-crop origin that favors character/face contours.

    This stays renderer-agnostic: it uses edge/saturation saliency as a cheap
    proxy for character outlines and facial detail, then moves the crop window
    toward that focus. Background can be cropped; dense character contours
    should remain in-frame whenever the generated image contains them.
    """
    new_w, new_h = resized.size
    max_x = max(0, new_w - target_w)
    max_y = max(0, new_h - target_h)
    if max_x == 0 and max_y == 0:
        return fallback_x, fallback_y
    try:
        scale = min(1.0, 220 / max(new_w, new_h))
        sw = max(24, int(round(new_w * scale)))
        sh = max(24, int(round(new_h * scale)))
        small = resized.resize((sw, sh), Image.BILINEAR)
        edges = small.convert("L").filter(ImageFilter.FIND_EDGES)
        saturation = small.convert("HSV").split()[1]
        edge_px = list(edges.getdata())
        sat_px = list(saturation.getdata())
        if not edge_px:
            return fallback_x, fallback_y

        # Keep only meaningful contour/detail pixels. Percentile thresholding
        # avoids being fooled by flat walls/sky while still working on manga art.
        ordered = sorted(edge_px)
        threshold = max(18, ordered[int(len(ordered) * 0.72)])
        total = 0.0
        sum_x = 0.0
        sum_y = 0.0
        xs: list[int] = []
        ys: list[int] = []
        center_x = (sw - 1) / 2
        center_y = (sh - 1) / 2
        for idx, edge in enumerate(edge_px):
            if edge < threshold:
                continue
            x = idx % sw
            y = idx // sw
            # Favor central character masses and upper/middle detail where
            # faces usually sit, but keep the signal generic for any story.
            cx_bias = 1.0 - min(1.0, abs(x - center_x) / max(1.0, center_x)) * 0.28
            upper_bias = 1.12 if y < sh * 0.68 else 0.94
            weight = (float(edge) + float(sat_px[idx]) * 0.22) * cx_bias * upper_bias
            if weight <= 0:
                continue
            total += weight
            sum_x += x * weight
            sum_y += y * weight
            xs.append(x)
            ys.append(y)
        if total <= 0 or len(xs) < 20:
            return fallback_x, fallback_y

        focus_x = (sum_x / total) / scale
        focus_y = (sum_y / total) / scale
        crop_x = int(round(focus_x - target_w / 2))
        crop_y = int(round(focus_y - target_h / 2))

        # Also try to keep the robust contour bbox inside the crop window.
        xs.sort()
        ys.sort()
        lo = max(0, int(len(xs) * 0.08))
        hi = min(len(xs) - 1, int(len(xs) * 0.92))
        bbox_l = int(xs[lo] / scale)
        bbox_r = int(xs[hi] / scale)
        bbox_t = int(ys[lo] / scale)
        bbox_b = int(ys[hi] / scale)
        if bbox_r - bbox_l <= target_w:
            crop_x = min(crop_x, bbox_l)
            crop_x = max(crop_x, bbox_r - target_w)
        if bbox_b - bbox_t <= target_h:
            crop_y = min(crop_y, bbox_t)
            crop_y = max(crop_y, bbox_b - target_h)

        return (
            max(0, min(crop_x, max_x)),
            max(0, min(crop_y, max_y)),
        )
    except Exception:
        return fallback_x, fallback_y


def _resize_panel(
    panel_bytes: bytes,
    target_w: int,
    target_h: int,
    top_safe_px: int = 0,
) -> Image.Image:
    """Resize panel image to fill target dimensions without dead matte bands."""
    img = Image.open(io.BytesIO(panel_bytes)).convert("RGB")
    src_w, src_h = img.size

    resize_mode = (os.getenv("MANGA_PANEL_RESIZE_MODE") or "cover").strip().lower()
    top_safe_px = max(0, min(top_safe_px, int(target_h * 0.10)))

    if resize_mode not in {"fit", "contain"}:
        # Manga slots are often wide, tall, or slanted. Cover-crop makes the
        # artwork occupy the real panel shape instead of floating as a square
        # inside a large blank rectangle.
        scale = max(target_w / src_w, target_h / src_h)
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))
        resized = img.resize((new_w, new_h), Image.LANCZOS)

        crop_x = max(0, (new_w - target_w) // 2)
        crop_y = max(0, (new_h - target_h) // 2)
        if (os.getenv("MANGA_SUBJECT_AWARE_CROP") or "1").strip().lower() not in {"0", "false", "off", "no"}:
            crop_x, crop_y = _subject_aware_crop_origin(
                resized,
                target_w,
                target_h,
                crop_x,
                crop_y,
            )
        if top_safe_px and new_h > target_h:
            crop_y = max(0, crop_y - int(top_safe_px * 0.90))
        crop_x = min(crop_x, max(0, new_w - target_w))
        crop_y = min(crop_y, max(0, new_h - target_h))
        return resized.crop((crop_x, crop_y, crop_x + target_w, crop_y + target_h))

    # Opt-in legacy contain mode: keep the full generated artwork visible.
    # This can create matte bands, so the production default is cover.
    try:
        matte = img.resize((1, 1), Image.LANCZOS).getpixel((0, 0))
        matte = tuple(max(18, min(245, int(c))) for c in matte)
    except Exception:
        matte = (245, 245, 245)
    canvas = Image.new("RGB", (target_w, target_h), matte)

    usable_h = max(1, target_h - top_safe_px)
    scale = min(target_w / src_w, usable_h / src_h)
    new_w = max(1, int(src_w * scale))
    new_h = max(1, int(src_h * scale))
    img = img.resize((new_w, new_h), Image.LANCZOS)

    left = (target_w - new_w) // 2
    top = top_safe_px + (usable_h - new_h) // 2
    canvas.paste(img, (left, top))
    return canvas


def _slot_mask(slot: PanelSlot, scale: int = 4) -> Image.Image:
    """Anti-aliased local polygon mask for a slot."""
    sw = max(1, slot.w * scale)
    sh = max(1, slot.h * scale)
    mask = Image.new("L", (sw, sh), 0)
    draw = ImageDraw.Draw(mask)
    pts = [(int(x * scale), int(y * scale)) for x, y in slot.polygon_local()]
    draw.polygon(pts, fill=255)
    return mask.resize((slot.w, slot.h), Image.LANCZOS)


def _paste_panel_slot(page: Image.Image, panel_img: Image.Image, slot: PanelSlot) -> None:
    if (slot.shape or PanelShape.RECT.value) == PanelShape.RECT.value:
        page.paste(panel_img, (slot.x, slot.y))
        return
    fill_corners = (os.getenv("MANGA_FILL_POLYGON_CORNERS") or "1").strip().lower() not in {"0", "false", "off", "no"}
    if fill_corners:
        # The diagonal border gives the manga-panel read; leaving the clipped
        # slot corners as page background creates large white holes in varied
        # layouts. Fill the full slot with the same artwork as bleed first.
        page.paste(panel_img, (slot.x, slot.y))
    mask = _slot_mask(slot)
    page.paste(panel_img, (slot.x, slot.y), mask)


def _draw_slot_border(draw: ImageDraw.ImageDraw, slot: PanelSlot) -> None:
    pts = slot.polygon_absolute()
    if len(pts) < 3:
        draw.rectangle([slot.x, slot.y, slot.x + slot.w, slot.y + slot.h],
                       outline=BORDER_COLOR, width=BORDER_WIDTH)
        return
    draw.line(pts + [pts[0]], fill=BORDER_COLOR, width=BORDER_WIDTH, joint="curve")


def _draw_placeholder(draw: ImageDraw.ImageDraw, slot: PanelSlot) -> None:
    pts = slot.polygon_absolute()
    if len(pts) >= 3:
        draw.polygon(pts, fill=(60, 60, 80))
        draw.line(pts + [pts[0]], fill=BORDER_COLOR, width=BORDER_WIDTH)
    else:
        draw.rectangle([slot.x, slot.y, slot.x + slot.w, slot.y + slot.h],
                       fill=(60, 60, 80), outline=BORDER_COLOR, width=BORDER_WIDTH)


def _caption_safe_top_padding(spec: dict, panel_h: int) -> int:
    """Small crop bias for captions; do not reserve large blank art space."""
    caption = str(spec.get("caption") or "").strip()
    if not caption:
        return 0
    mode = (os.getenv("MANGA_CAPTION_ART_PADDING") or "compact").strip().lower()
    if mode in {"0", "off", "none", "false", "no"}:
        return 0
    if mode in {"legacy", "large"}:
        return min(int(panel_h * 0.24), max(58, int(panel_h * 0.18)))
    return min(64, max(18, int(panel_h * 0.08)))


def _caption_for_slot(spec: dict, slot: PanelSlot, page_w: int, page_h: int) -> str:
    """Return display caption text for this slot without mutating plan data."""
    caption = str(spec.get("caption") or "").strip()
    if not caption:
        return ""
    suppress_small = (os.getenv("MANGA_SUPPRESS_SMALL_PANEL_CAPTIONS") or "1").strip().lower() not in {"0", "false", "off", "no"}
    page_area = max(1, page_w * page_h)
    slot_area = (slot.w * slot.h) / page_area
    try:
        small_threshold = float(os.getenv("MANGA_SMALL_CAPTION_AREA_THRESHOLD") or "0.16")
    except ValueError:
        small_threshold = 0.16
    if suppress_small and (slot_area < small_threshold or min(slot.w, slot.h) < 255):
        return ""
    max_chars = max(40, int(os.getenv("MANGA_VISUAL_CAPTION_MAX_CHARS") or "92"))
    if len(caption) <= max_chars:
        return caption
    shortened = build_complete_caption(caption, target_chars=max(56, max_chars - 18), max_chars=max_chars)
    return shortened or ""


def _panel_lettering_override(overrides: dict | None, panel_id: str | None) -> dict | None:
    if not isinstance(overrides, dict) or not panel_id:
        return None
    panels = overrides.get("panels") if isinstance(overrides.get("panels"), dict) else overrides
    item = panels.get(panel_id) if isinstance(panels, dict) else None
    return item if isinstance(item, dict) else None


def _normalized_box_from_override(override: dict | None) -> list[float] | None:
    """Read a normalized 0..1 box from old flat or new nested override shapes."""
    if not isinstance(override, dict):
        return None
    box = override.get("box") if isinstance(override.get("box"), dict) else override
    try:
        x = float(box.get("x", box.get("left")))
        y = float(box.get("y", box.get("top")))
        w = float(box.get("w", box.get("width")))
        h = float(box.get("h", box.get("height")))
    except (AttributeError, TypeError, ValueError):
        return None
    x = max(0.0, min(0.98, x))
    y = max(0.0, min(0.98, y))
    w = max(0.02, min(1.0 - x, w))
    h = max(0.02, min(1.0 - y, h))
    return [x, y, w, h]


def _panel_layout_override(overrides: dict | None, panel_id: str | None) -> dict | None:
    if not isinstance(overrides, dict) or not panel_id:
        return None
    panels = overrides.get("panels") if isinstance(overrides.get("panels"), dict) else overrides
    item = panels.get(panel_id) if isinstance(panels, dict) else None
    return item if isinstance(item, dict) else None


def apply_layout_overrides_to_page_groups(
    page_groups: list[list[dict]],
    layout_overrides: dict | None,
) -> list[list[dict]]:
    """
    Return copied page groups with user-edited panel slot rectangles applied.

    The override is purely post-production: it changes composition slots but
    does not mutate planner semantics, source spans, dialogue, or raw artwork.
    """
    out: list[list[dict]] = []
    for group in page_groups:
        next_group: list[dict] = []
        for spec in group:
            panel = dict(spec)
            panel_id = str(panel.get("panel_id") or "")
            override = _panel_layout_override(layout_overrides, panel_id)
            box = _normalized_box_from_override(override)
            if box:
                panel["_layout_slot_rect_frac"] = box
                if isinstance(override, dict) and override.get("shape"):
                    panel["_layout_slot_shape"] = str(override.get("shape"))
            next_group.append(panel)
        out.append(next_group)
    return out


def _draw_page_border(page: Image.Image):
    """Draw thin border around the full page."""
    draw = ImageDraw.Draw(page)
    w, h = page.size
    draw.rectangle([0, 0, w - 1, h - 1], outline=(180, 180, 180), width=1)


def compose_manga_page(
    panel_data: list[dict],  # {spec: panel dict, artwork_bytes: bytes}
    style: str = "manga",
    lettering_overrides: dict | None = None,
    layout_overrides: dict | None = None,
) -> bytes:
    """
    Compose a single manga page from up to 6 panels.

    panel_data: list of dicts, each with:
        - spec: the panel spec dict (from planner, contains dialog/sfx/caption)
        - artwork_bytes: raw image bytes from PanelDirector
    style: "manga" | "manhwa"
    lettering_overrides: optional post-production overrides keyed by panel_id.

    Returns JPEG bytes of the completed page.
    """
    if style == "manhwa":
        return _compose_manhwa_strip(panel_data, lettering_overrides=lettering_overrides)

    page_w, page_h = MANGA_PAGE_W, MANGA_PAGE_H
    page = Image.new("RGB", (page_w, page_h), PAGE_BG)
    draw = ImageDraw.Draw(page)

    # Page already grouped correctly by group_panels_into_pages (4-6 based on density)
    # Hard cap at 6 as safety net only
    panel_data = panel_data[:6]
    if layout_overrides:
        panel_data = [
            {
                **pd,
                "spec": apply_layout_overrides_to_page_groups(
                    [[pd["spec"]]],
                    layout_overrides,
                )[0][0],
            }
            for pd in panel_data
        ]
    specs      = [pd["spec"] for pd in panel_data]
    slots      = _select_slots(specs, page_w, page_h)

    for i, pd in enumerate(panel_data):
        if i >= len(slots):
            break
        slot          = slots[i]
        x, y, pw, ph = slot.rect()
        spec          = pd["spec"]
        art_bytes     = pd["artwork_bytes"]

        try:
            display_caption = _caption_for_slot(spec, slot, page_w, page_h)
            # Resize artwork to panel slot
            panel_img = _resize_panel(
                art_bytes,
                pw,
                ph,
                top_safe_px=_caption_safe_top_padding({"caption": display_caption}, ph),
            )

            # Composite bubbles + SFX + captions onto the panel
            panel_img = add_bubbles_to_panel(
                panel_img,
                dialog  = spec.get("dialog", []),
                sfx     = infer_sfx_for_panel(spec),
                caption = display_caption,
                safe_inset=slot.safe_inset(),
                lettering_overrides=_panel_lettering_override(
                    lettering_overrides,
                    str(spec.get("panel_id") or ""),
                ),
            )

            # Paste panel onto page
            _paste_panel_slot(page, panel_img, slot)

            # Panel border
            _draw_slot_border(draw, slot)
        except Exception as e:
            print(f"[page_compositor] Panel {i} failed: {e}")
            # Draw a placeholder rectangle so layout stays intact
            _draw_placeholder(draw, slot)

    _draw_page_border(page)

    buf = io.BytesIO()
    page.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _compute_manhwa_strip_height(panel_data: list[dict]) -> int:
    """
    For manhwa, each panel is full-width. Height is proportional to artwork.
    Average ~420px per panel with some variation by importance.
    """
    total = 0
    for pd in panel_data:
        importance = pd["spec"].get("layout_importance", "normal")
        h = {"splash": 680, "wide": 520, "normal": 420, "small": 280}.get(importance, 420)
        total += h + GUTTER
    return max(total, 100)


def _compose_manhwa_strip(panel_data: list[dict], lettering_overrides: dict | None = None) -> bytes:
    """
    Compose a manhwa vertical strip: all panels stacked full-width.
    Returns JPEG bytes.
    """
    strip_w = MANHWA_STRIP_W
    strip_h = _compute_manhwa_strip_height(panel_data)
    strip   = Image.new("RGB", (strip_w, strip_h), PAGE_BG)
    draw    = ImageDraw.Draw(strip)

    y_cursor = 0
    for pd in panel_data:
        spec        = pd["spec"]
        art_bytes   = pd["artwork_bytes"]
        importance  = spec.get("layout_importance", "normal")
        panel_h     = {"splash": 680, "wide": 520, "normal": 420, "small": 280}.get(importance, 420)

        slot = PanelSlot(0, y_cursor, strip_w, panel_h, PanelShape.RECT.value)
        display_caption = _caption_for_slot(spec, slot, strip_w, strip_h)
        panel_img = _resize_panel(
            art_bytes,
            strip_w,
            panel_h,
            top_safe_px=_caption_safe_top_padding({"caption": display_caption}, panel_h),
        )
        panel_img = add_bubbles_to_panel(
            panel_img,
            dialog  = spec.get("dialog", []),
            sfx     = infer_sfx_for_panel(spec),
            caption = display_caption,
            lettering_overrides=_panel_lettering_override(
                lettering_overrides,
                str(spec.get("panel_id") or ""),
            ),
        )

        strip.paste(panel_img, (0, y_cursor))
        draw.rectangle([0, y_cursor, strip_w - 1, y_cursor + panel_h],
                        outline=BORDER_COLOR, width=BORDER_WIDTH)
        y_cursor += panel_h + GUTTER

    buf = io.BytesIO()
    strip.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def group_panels_into_pages(
    panel_specs: list[dict],
    style: str,
) -> list[list[dict]]:
    """
    Group panels into pages and annotate each panel with its planned slot.

    The geometry module owns the real manga layout selection. This wrapper
    preserves the historical list[list[dict]] return shape used by routers and
    test scripts while carrying slot shape/aspect metadata to the renderer and
    compositor.
    """
    try:
        page_specs = group_panels_dynamic(panel_specs, style)
    except Exception as exc:
        print(f"[page_compositor] Dynamic grouping fallback: {exc}")
        page_specs = []

    if page_specs:
        out: list[list[dict]] = []
        for page in page_specs:
            shapes = page.panel_shapes or [PanelShape.RECT.value] * len(page.panels)
            annotated: list[dict] = []
            for idx, spec in enumerate(page.panel_specs):
                panel = dict(spec)
                if idx < len(page.panels):
                    rect = page.panels[idx]
                    shape = shapes[idx] if idx < len(shapes) else PanelShape.RECT.value
                    panel["_layout_page_number"] = page.page_number
                    panel["_layout_page_energy"] = page.energy.value
                    panel["_layout_name"] = page.layout_name
                    panel["_layout_slot_index"] = idx
                    panel["_layout_slot_shape"] = shape
                    panel["_layout_slot_rect_frac"] = [rect.x, rect.y, rect.w, rect.h]
                    if rect.h > 0:
                        panel["_slot_aspect_hint"] = round((rect.w * MANGA_PAGE_W) / (rect.h * MANGA_PAGE_H), 3)
                annotated.append(panel)
            out.append(annotated)
        return out

    # Conservative fallback mirrors the old behavior but caps normal manga
    # pages at five panels so text and faces have room.
    max_per_page = {"manhwa": 4, "childrens_book": 3}.get(style, 5)
    pages: list[list[dict]] = []
    current_page: list[dict] = []
    for spec in panel_specs:
        is_splash = spec.get("layout_importance") in ("splash", "wide")
        if is_splash and current_page:
            pages.append(current_page)
            current_page = [spec]
            continue
        page_dialog = sum(len(p.get("dialog", []) or []) for p in current_page) + len(spec.get("dialog", []) or [])
        effective_max = min(4, max_per_page) if page_dialog > 5 else max_per_page
        if len(current_page) >= effective_max:
            pages.append(current_page)
            current_page = []
        current_page.append(spec)
    if current_page:
        pages.append(current_page)
    return pages
