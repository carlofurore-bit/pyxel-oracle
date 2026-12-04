"""
Panel-level artwork repair contracts.

Repairs are visual overlays on top of the canonical chapter plan. They preserve
source spans, dialogue, cast contracts, and planner facts, then add one concise
correction lock for the renderer.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any


ALLOWED_ERROR_TYPES = {
    "wrong_character": "Wrong character",
    "wrong_place": "Wrong place/environment",
    "wrong_time_of_day": "Wrong time of day",
    "wrong_held_object": "Wrong held object",
    "unnatural_pose": "Unnatural pose/staging",
    "wrong_character_consistency": "Wrong character consistency",
    "other_visual_issue": "Other visual issue",
}

ALLOWED_RENDERER_QUALITY = {"default", "low", "medium", "high"}

PROTECTED_SEMANTIC_FIELDS = {
    "panel_id",
    "characters_present",
    "dialog",
    "caption",
    "source_start",
    "source_end",
    "_source_excerpt",
    "source_text",
    "narrative_contract",
    "panel_contract",
    "lettering_payload",
    "character_environment_map",
    "time_of_day_lock",
    "lighting_lock",
    "active_form_locks",
}

GPT_IMAGE_2_QUALITY_COST = {
    "low": 0.006,
    "medium": 0.053,
    "high": 0.211,
}


def _clean_text(value: Any, max_len: int = 900) -> str:
    text = " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())
    return text[:max_len].strip()


def validate_panel_repair_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Repair payload must be an object.")
    panel_id = _clean_text(payload.get("panel_id"), 160)
    if not panel_id:
        raise ValueError("panel_id is required.")
    error_type = _clean_text(payload.get("error_type"), 80)
    if error_type not in ALLOWED_ERROR_TYPES:
        raise ValueError("Unsupported repair error type.")
    correction = _clean_text(payload.get("user_correction"), 900)
    if not correction:
        raise ValueError("Describe what should be corrected.")
    renderer_quality = _clean_text(payload.get("renderer_quality") or "default", 20).lower()
    if renderer_quality not in ALLOWED_RENDERER_QUALITY:
        raise ValueError("Unsupported repair renderer quality.")
    return {
        "panel_id": panel_id,
        "error_type": error_type,
        "user_correction": correction,
        "renderer_quality": renderer_quality,
    }


def build_panel_repair_contract(panel: dict, normalized_payload: dict) -> dict:
    panel_contract = panel.get("panel_contract") if isinstance(panel.get("panel_contract"), dict) else {}
    narrative_contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    visible_cast = (
        payload.get("visible_cast")
        or panel_contract.get("visible_cast")
        or narrative_contract.get("visible_cast")
        or panel.get("characters_present")
        or []
    )
    forbidden_cast = (
        payload.get("forbidden_cast")
        or panel_contract.get("forbidden_cast")
        or narrative_contract.get("forbidden_cast")
        or []
    )
    body_locations = (
        panel_contract.get("body_location_by_character")
        or narrative_contract.get("body_location_by_character")
        or {}
    )
    camera_location = panel_contract.get("camera_location") or narrative_contract.get("camera_location") or {}
    action = panel_contract.get("primary_action") or panel.get("action") or ""
    listener = panel_contract.get("listener_or_target") or ""
    time_lighting = panel.get("time_of_day_lock") or panel.get("lighting_lock") or ""

    return {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "panel_id": normalized_payload["panel_id"],
        "error_type": normalized_payload["error_type"],
        "error_label": ALLOWED_ERROR_TYPES[normalized_payload["error_type"]],
        "user_correction": normalized_payload["user_correction"],
        "renderer_quality": normalized_payload["renderer_quality"],
        "preserve": {
            "visible_cast": visible_cast,
            "forbidden_cast": forbidden_cast,
            "body_location_by_character": body_locations,
            "camera_location": camera_location,
            "primary_action": action,
            "listener_or_target": listener,
            "time_lighting": time_lighting,
            "dialogue_owner_summary": payload.get("dialogue_owner_summary") or "",
        },
    }


def repair_prompt_lock(contract: dict) -> str:
    preserve = contract.get("preserve") if isinstance(contract.get("preserve"), dict) else {}
    visible = ", ".join(str(c) for c in preserve.get("visible_cast") or [] if str(c).strip())
    forbidden = ", ".join(str(c) for c in preserve.get("forbidden_cast") or [] if str(c).strip())
    parts = [
        "PANEL REPAIR LOCK:",
        f"- Fix visual issue: {contract.get('error_label')}: {contract.get('user_correction')}",
    ]
    if visible:
        parts.append(f"- Preserve visible cast exactly: {visible}.")
    if forbidden:
        parts.append(f"- Still do not show forbidden cast: {forbidden}.")
    if preserve.get("primary_action"):
        parts.append(f"- Preserve original action ownership: {preserve.get('primary_action')}.")
    if preserve.get("dialogue_owner_summary"):
        parts.append(f"- Preserve speaker/listener staging: {preserve.get('dialogue_owner_summary')}.")
    if preserve.get("body_location_by_character"):
        parts.append(f"- Preserve body locations: {preserve.get('body_location_by_character')}.")
    if preserve.get("camera_location"):
        parts.append(f"- Preserve camera location: {preserve.get('camera_location')}.")
    if preserve.get("time_lighting"):
        parts.append(f"- Preserve time/lighting: {preserve.get('time_lighting')}.")
    parts.extend([
        "- Do not change dialogue, captions, story event, source span, cast contract, or layout slot.",
        "- Draw artwork only; no letters, bubbles, captions, logos, labels, or watermark.",
    ])
    return "\n".join(parts)


def apply_repair_contract_to_panel(panel: dict, repair_contract: dict) -> dict:
    patched = deepcopy(panel)
    preserved = {field: deepcopy(panel.get(field)) for field in PROTECTED_SEMANTIC_FIELDS if field in panel}
    patched["user_repair_contract"] = repair_contract
    patched["repair_prompt_lock"] = repair_prompt_lock(repair_contract)
    patched["visual_correction_notes"] = repair_contract.get("user_correction") or ""
    notes = str(patched.get("camera_notes") or "").strip()
    correction_line = f"Repair note: {repair_contract.get('user_correction')}"
    patched["camera_notes"] = f"{notes}\n{correction_line}".strip() if notes else correction_line
    for field, value in preserved.items():
        patched[field] = value
    return patched


def estimate_repair_cost_usd(renderer_quality: str, fallback_cost: float = 0.006) -> float:
    quality = (renderer_quality or "default").strip().lower()
    if quality == "default":
        quality = "low"
    return float(GPT_IMAGE_2_QUALITY_COST.get(quality, fallback_cost))

