"""Automatic pre-render repair for prompt/semantic blockers.

Preflight should be a product gate, not a request for an operator to patch
panels by hand.  This module takes the audit blockers, runs the existing
wide-context council on only the risky panels, merges repaired contracts back,
and re-audits before any paid image call is allowed.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from copy import deepcopy
from typing import Any

from manga_agents.deepseek_wide_planner import audit_panel_prompts, run_deepseek_wide_context_council
from manga_agents.lettering_payload import apply_lettering_payload_to_panels
from manga_agents.visual_state_ledger import apply_visual_state_ledger
from manga_agents.impact_event_guard import apply_impact_event_guard
from manga_agents.scene_object_ledger import apply_scene_object_ledger
from manga_agents.cast_presence_guard import apply_cast_presence_guard
from manga_agents.location_persistence_guard import apply_location_persistence_guard


def _env_on(name: str, default: str = "1") -> bool:
    return (os.getenv(name) or default).strip().lower() not in {"0", "false", "off", "no"}


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name) or default))
    except Exception:
        return default


@contextmanager
def _temporary_env(values: dict[str, str]):
    previous = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is not None:
                os.environ[key] = value
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _blocker_indexes(audit: dict, panel_count: int) -> list[int]:
    indexes: set[int] = set()
    for blocker in audit.get("render_blockers") or []:
        try:
            idx = int(blocker.get("index"))
        except Exception:
            continue
        if 0 <= idx < panel_count:
            indexes.add(idx)
    radius = _env_int("MANGA_PREFLIGHT_AUTOFIX_NEIGHBOR_RADIUS", 1)
    expanded: set[int] = set()
    for idx in indexes:
        for j in range(max(0, idx - radius), min(panel_count, idx + radius + 1)):
            expanded.add(j)
    max_panels = _env_int("MANGA_PREFLIGHT_AUTOFIX_MAX_PANELS", 36)
    ordered = sorted(expanded)
    if max_panels and len(ordered) > max_panels:
        blocker_set = set(sorted(indexes)[:max_panels])
        for idx in ordered:
            if len(blocker_set) >= max_panels:
                break
            blocker_set.add(idx)
        ordered = sorted(blocker_set)
    return ordered


def _merge_by_panel_id(original: list[dict], indexes: list[int], patched_subset: list[dict]) -> list[dict]:
    out = [deepcopy(p) for p in original]
    by_id = {
        str(panel.get("panel_id") or ""): panel
        for panel in patched_subset
        if str(panel.get("panel_id") or "").strip()
    }
    for offset, idx in enumerate(indexes):
        old = original[idx]
        pid = str(old.get("panel_id") or "")
        replacement = by_id.get(pid)
        if replacement is None and offset < len(patched_subset):
            replacement = patched_subset[offset]
        if replacement is not None:
            out[idx] = deepcopy(replacement)
    return out


async def autofix_prompt_audit_blockers(
    *,
    panels: list[dict],
    prompt_audit: dict,
    source_text: str,
    bible: dict | None,
    openai_api_key: str | None,
    style: str = "manga",
    color_mode: str = "color",
    spatial_meta: dict | None = None,
    comprehension: dict | None = None,
    adjacent_chapter_texts: list[str] | None = None,
    available_reference_sheets: set[str] | None = None,
) -> tuple[list[dict], dict, dict[str, Any]]:
    """Repair audited blockers automatically and return panels, audit, metadata."""
    before_summary = prompt_audit.get("summary") or {}
    before_blockers = len(prompt_audit.get("render_blockers") or [])
    before_issue_count = int(before_summary.get("blocker_count") or before_blockers)
    if not panels or not before_blockers:
        return panels, prompt_audit, {
            "enabled": False,
            "reason": "no_blockers",
            "before_blockers": before_blockers,
            "after_blockers": before_blockers,
        }
    if not _env_on("MANGA_PREFLIGHT_AUTOFIX", "1"):
        return panels, prompt_audit, {
            "enabled": False,
            "reason": "disabled",
            "before_blockers": before_blockers,
            "after_blockers": before_blockers,
        }

    indexes = _blocker_indexes(prompt_audit, len(panels))
    if not indexes:
        return panels, prompt_audit, {
            "enabled": False,
            "reason": "no_valid_blocker_indexes",
            "before_blockers": before_blockers,
            "after_blockers": before_blockers,
        }

    model = (os.getenv("MANGA_PREFLIGHT_AUTOFIX_MODEL") or os.getenv("MANGA_DEEPSEEK_MODEL") or "deepseek-v4-pro").strip()
    subset = [deepcopy(panels[i]) for i in indexes]
    repair_env = {
        "MANGA_DEEPSEEK_WIDE_CONTEXT": "1",
        "MANGA_DEEPSEEK_CONTEXT_MODE": "wide",
        "MANGA_DEEPSEEK_FOCUS_ON_AUDIT_BLOCKERS": "1",
        "MANGA_DEEPSEEK_MAX_RETRY_PACKETS": os.getenv("MANGA_PREFLIGHT_AUTOFIX_RETRY_PACKETS") or "1",
        "MANGA_DEEPSEEK_TARGETED_GPT54_FALLBACK": os.getenv("MANGA_PREFLIGHT_AUTOFIX_GPT54_FALLBACK") or "1",
        "MANGA_DEEPSEEK_WIDE_MAX_PANELS": str(max(1, len(subset))),
        "MANGA_DEEPSEEK_COUNCIL_ROLES": os.getenv("MANGA_DEEPSEEK_COUNCIL_ROLES") or "prompt_contract",
    }
    with _temporary_env(repair_env):
        patched_subset, council_meta = await run_deepseek_wide_context_council(
            panels=subset,
            source_text=source_text,
            bible=bible,
            openai_api_key=openai_api_key,
            profile_name="balanced",
            model=model,
            style=style,
            color_mode=color_mode,
            spatial_meta=spatial_meta,
            comprehension=comprehension,
            adjacent_chapter_texts=adjacent_chapter_texts,
            available_reference_sheets=available_reference_sheets,
        )

    repaired = _merge_by_panel_id(panels, indexes, patched_subset)
    repaired, lettering_meta = apply_lettering_payload_to_panels(repaired, source_text, bible)
    repaired, visual_state_meta = apply_visual_state_ledger(repaired, source_text, bible)
    repaired, impact_event_meta = apply_impact_event_guard(repaired, source_text, bible)
    repaired, scene_object_meta = apply_scene_object_ledger(repaired, source_text, bible)
    repaired, cast_presence_meta = apply_cast_presence_guard(repaired, source_text, bible)
    repaired, location_persistence_meta = apply_location_persistence_guard(repaired, source_text, bible)
    repaired, late_visual_state_meta = apply_visual_state_ledger(repaired, source_text, bible)
    after_audit = audit_panel_prompts(
        repaired,
        bible=bible,
        source_text=source_text,
        style=style,
        color_mode=color_mode,
        available_reference_sheets=available_reference_sheets,
        include_prompts=bool(prompt_audit.get("prompts")),
    )
    after_summary = after_audit.get("summary") or {}
    after_blockers = len(after_audit.get("render_blockers") or [])
    meta: dict[str, Any] = {
        "enabled": True,
        "model": model,
        "panels_submitted": len(subset),
        "panel_indexes": indexes,
        "before_blocker_panels": before_blockers,
        "before_blockers": before_issue_count,
        "after_blocker_panels": after_blockers,
        "after_blockers": int(after_summary.get("blocker_count") or after_blockers),
        "remaining_blockers": after_blockers,
        "lettering_repairs": lettering_meta.get("repaired_dialogue_count", 0),
        "visual_forms_carried": visual_state_meta.get("forms_carried"),
        "visual_injuries_carried": visual_state_meta.get("injuries_carried"),
        "late_visual_forms_carried": late_visual_state_meta.get("forms_carried"),
        "late_visual_injuries_carried": late_visual_state_meta.get("injuries_carried"),
        "impact_target_locks": impact_event_meta.get("target_locks_applied"),
        "object_locks_carried": scene_object_meta.get("object_locks_carried"),
        "nonphysical_refs_removed": cast_presence_meta.get("nonphysical_references_removed"),
        "offscreen_companions_pruned": cast_presence_meta.get("offscreen_companions_pruned"),
        "ungrounded_location_jumps_repaired": location_persistence_meta.get("ungrounded_location_jumps_repaired"),
        "missing_locations_inherited": location_persistence_meta.get("missing_locations_inherited"),
        "council": {
            "enabled": council_meta.get("enabled"),
            "reason": council_meta.get("reason"),
            "panel_scope": council_meta.get("panel_scope"),
            "adjudication_report": council_meta.get("adjudication_report"),
            "merge": council_meta.get("merge"),
        },
    }
    return repaired, after_audit, meta
