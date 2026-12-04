"""Rolling page-window helpers for manga planning and preflight.

The chapter master plan remains canonical, but paid rendering should operate
through an explicit context window.  A page slice such as 36-40 should be
checked with neighboring pages around it, so state, injuries, objects, time,
and cutaway timing cannot drift silently outside the immediate render range.
"""

from __future__ import annotations

import os
from typing import Iterable


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return max(minimum, default)


def default_window_pages() -> int:
    return _env_int("MANGA_ROLLING_PLAN_WINDOW_PAGES", 30, minimum=1)


def default_overlap_pages() -> int:
    return _env_int("MANGA_ROLLING_PLAN_OVERLAP_PAGES", 3, minimum=0)


def rolling_window_enabled() -> bool:
    return (os.getenv("MANGA_ROLLING_PLAN_WINDOWS", "1") or "1").strip().lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def compute_rolling_plan_window(
    *,
    start_page: int,
    page_count: int,
    total_pages: int,
    window_pages: int | None = None,
    overlap_pages: int | None = None,
) -> dict:
    """Return the audited context window for a requested render range."""
    total = max(0, int(total_pages or 0))
    if total <= 0:
        return {
            "enabled": rolling_window_enabled(),
            "target_start_page": max(1, int(start_page or 1)),
            "target_end_page": max(1, int(start_page or 1)),
            "window_start_page": 0,
            "window_end_page": 0,
            "window_pages": 0,
            "overlap_before_pages": 0,
            "overlap_after_pages": 0,
            "configured_window_pages": int(window_pages or default_window_pages()),
            "configured_overlap_pages": int(overlap_pages if overlap_pages is not None else default_overlap_pages()),
            "target_page_numbers": [],
            "context_before_page_numbers": [],
            "context_after_page_numbers": [],
        }

    target_start = min(max(1, int(start_page or 1)), total)
    target_count = max(1, int(page_count or 1))
    target_end = min(total, target_start + target_count - 1)
    configured_window = max(1, int(window_pages if window_pages is not None else default_window_pages()))
    configured_overlap = max(0, int(overlap_pages if overlap_pages is not None else default_overlap_pages()))

    min_window = max(configured_window, (target_end - target_start + 1) + (configured_overlap * 2))
    window_start = max(1, target_start - configured_overlap)
    window_end = min(total, max(target_end + configured_overlap, window_start + min_window - 1))
    current_len = window_end - window_start + 1
    if current_len < min_window:
        window_start = max(1, window_end - min_window + 1)

    target_numbers = list(range(target_start, target_end + 1))
    before_numbers = list(range(window_start, target_start))
    after_numbers = list(range(target_end + 1, window_end + 1))
    return {
        "enabled": rolling_window_enabled(),
        "target_start_page": target_start,
        "target_end_page": target_end,
        "window_start_page": window_start,
        "window_end_page": window_end,
        "window_pages": window_end - window_start + 1,
        "overlap_before_pages": len(before_numbers),
        "overlap_after_pages": len(after_numbers),
        "configured_window_pages": configured_window,
        "configured_overlap_pages": configured_overlap,
        "target_page_numbers": target_numbers,
        "context_before_page_numbers": before_numbers,
        "context_after_page_numbers": after_numbers,
    }


def slice_page_groups_for_window(
    page_groups: list[list[dict]],
    *,
    start_page: int,
    page_count: int,
    window_pages: int | None = None,
    overlap_pages: int | None = None,
) -> tuple[list[tuple[int, list[dict]]], list[tuple[int, list[dict]]], dict]:
    """Return ``(window_page_infos, target_page_infos, meta)`` from page groups."""
    total_pages = len(page_groups or [])
    meta = compute_rolling_plan_window(
        start_page=start_page,
        page_count=page_count,
        total_pages=total_pages,
        window_pages=window_pages,
        overlap_pages=overlap_pages,
    )
    if not meta.get("enabled"):
        target_start = int(meta.get("target_start_page") or 1)
        target_end = int(meta.get("target_end_page") or target_start)
        page_infos = [
            (idx + 1, page)
            for idx, page in enumerate(page_groups or [])
            if target_start <= idx + 1 <= target_end
        ]
        return page_infos, page_infos, meta

    window_start = int(meta.get("window_start_page") or 0)
    window_end = int(meta.get("window_end_page") or 0)
    target_start = int(meta.get("target_start_page") or 1)
    target_end = int(meta.get("target_end_page") or target_start)
    window_infos = [
        (idx + 1, page)
        for idx, page in enumerate(page_groups or [])
        if window_start <= idx + 1 <= window_end
    ]
    target_infos = [
        (num, page)
        for num, page in window_infos
        if target_start <= num <= target_end
    ]
    return window_infos, target_infos, meta


def flatten_page_infos(page_infos: Iterable[tuple[int, list[dict]]]) -> list[dict]:
    return [panel for _, page in page_infos for panel in (page or [])]


def annotate_window_panels(
    window_page_infos: Iterable[tuple[int, list[dict]]],
    target_page_infos: Iterable[tuple[int, list[dict]]],
    meta: dict,
) -> dict:
    """Attach lightweight window metadata to panels and return panel counts."""
    all_panel_objs: list[dict] = []
    seen_obj_ids: set[int] = set()
    for _, page in window_page_infos:
        for panel in page or []:
            ident = id(panel)
            if ident not in seen_obj_ids:
                all_panel_objs.append(panel)
                seen_obj_ids.add(ident)
    for _, page in target_page_infos:
        for panel in page or []:
            ident = id(panel)
            if ident not in seen_obj_ids:
                all_panel_objs.append(panel)
                seen_obj_ids.add(ident)
    for panel in all_panel_objs:
        panel.pop("rolling_plan_window", None)
    target_ids = {
        str(panel.get("panel_id") or "")
        for panel in flatten_page_infos(target_page_infos)
        if str(panel.get("panel_id") or "").strip()
    }
    window_count = 0
    target_count = 0
    for page_no, page in window_page_infos:
        for panel in page or []:
            window_count += 1
            pid = str(panel.get("panel_id") or "")
            is_target = pid in target_ids
            if is_target:
                target_count += 1
            panel["rolling_plan_window"] = {
                "window_start_page": meta.get("window_start_page"),
                "window_end_page": meta.get("window_end_page"),
                "target_start_page": meta.get("target_start_page"),
                "target_end_page": meta.get("target_end_page"),
                "page_number": page_no,
                "is_target_page": is_target,
            }
    return {
        "window_panel_count": window_count,
        "target_panel_count": target_count,
    }


def build_chapter_windows(
    total_pages: int,
    *,
    window_pages: int | None = None,
    overlap_pages: int | None = None,
) -> list[dict]:
    """Describe the rolling windows that cover a full chapter."""
    total = max(0, int(total_pages or 0))
    if total <= 0:
        return []
    configured_window = max(1, int(window_pages if window_pages is not None else default_window_pages()))
    configured_overlap = max(0, int(overlap_pages if overlap_pages is not None else default_overlap_pages()))
    stride = max(1, configured_window - configured_overlap)
    windows: list[dict] = []
    start = 1
    while start <= total:
        end = min(total, start + configured_window - 1)
        windows.append(
            {
                "window_index": len(windows) + 1,
                "window_start_page": start,
                "window_end_page": end,
                "window_pages": end - start + 1,
                "context_overlap_pages": configured_overlap if windows else 0,
            }
        )
        if end >= total:
            break
        start += stride
    return windows
