"""GPT-5.4 chapter master planner.

Balanced-master mode pays for one authoritative whole-chapter read, then lets
cheaper/local downstream steps obey those contracts instead of reinterpreting
the story from small slices.
"""

from __future__ import annotations

import json
import os
from typing import Any

from manga_agents.deepseek_wide_planner import (
    SYSTEM_PROMPT,
    apply_wide_context_contracts,
    audit_panel_prompts,
    build_wide_evidence_packet,
    reassert_panel_contract_authority,
)
from manga_agents.lettering_payload import apply_lettering_payload_to_panels
from manga_agents.llm_router import chat_json_any, resolve_api_key
from manga_agents.planning_profile import estimate_tokens_from_chars, provider_for_model


MASTER_MANDATE = (
    "You are the authoritative GPT-5.4 manga chapter master planner. Read the "
    "full evidence packet as one narrative, then return source-backed panel "
    "contracts. Your top priorities are: correct visible cast, forbidden cast, "
    "speaker/thought/narrator separation, body location, camera location, "
    "view target location, time-of-day continuity, entrance/exit timing, and "
    "primary actor/action/target. Do not preserve panel prose if it contradicts "
    "source evidence. If the current panel metadata is wrong but the source "
    "evidence is sufficient, output a corrected panel_contract; do not mark "
    "that panel unresolved. Use unresolved only when the source text itself "
    "does not identify the speaker, actor, cast, location, or time even after "
    "using the full chapter context. Quoted phrases that are not spoken "
    "dialogue must not become bubbles. If a panel is unsafe and source evidence "
    "cannot resolve it, mark it unresolved or emit a render_blocker instead of "
    "guessing."
)


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name) or default))
    except Exception:
        return default


def _master_system_prompt() -> str:
    return SYSTEM_PROMPT.replace(
        "You are a DeepSeek V4 Pro wide-context manga planning council member.",
        "You are a GPT-5.4 whole-chapter manga master planner.",
    )


async def run_chapter_master_planner(
    *,
    panels: list[dict],
    source_text: str,
    bible: dict | None,
    openai_api_key: str | None,
    model: str = "gpt-5.4",
    style: str = "manga",
    color_mode: str = "color",
    spatial_meta: dict | None = None,
    comprehension: dict | None = None,
    adjacent_chapter_texts: list[str] | None = None,
    available_reference_sheets: set[str] | None = None,
) -> tuple[list[dict], dict]:
    if not panels:
        return panels, {"enabled": False, "reason": "no_panels"}
    if not resolve_api_key(model, openai_api_key):
        patched, lettering_meta = apply_lettering_payload_to_panels(panels, source_text, bible)
        audit = audit_panel_prompts(
            patched,
            bible=bible,
            source_text=source_text,
            style=style,
            color_mode=color_mode,
            available_reference_sheets=available_reference_sheets,
        )
        return patched, {
            "enabled": False,
            "reason": "missing_api_key",
            "model": model,
            "provider": provider_for_model(model),
            "lettering_meta": lettering_meta,
            "prompt_audit": audit,
        }

    stable_prefix, packet_meta = build_wide_evidence_packet(
        panels=panels,
        source_text=source_text,
        bible=bible,
        spatial_meta=spatial_meta,
        comprehension=comprehension,
        adjacent_chapter_texts=adjacent_chapter_texts,
    )
    task = {
        "role": "chapter_master",
        "mandate": MASTER_MANDATE,
        "required_output": "json object with panel_contracts and render_blockers arrays",
        "contract_rules": [
            "Return contracts for every panel whose current prose, cast, speaker, location, caption, or time may be wrong.",
            "Do not use unresolved as a critique of the current panel. A note like 'current panel wrongly places X' means you must emit the corrected visible_cast, body_location_by_character, camera_location, and primary_action instead.",
            "Omit safe panels if no fields need correction; for unsafe panels, prefer concise corrected fields over prose explanation.",
            "Speaker lines must use exact source text and cite evidence.",
            "Body location changes only on explicit source entrance/exit events.",
            "A window/view target does not relocate the observer body.",
            "Time of day persists until source evidence changes it.",
            "Captions should be concise manga context captions, not long source copies.",
        ],
        "schema_example": {
            "panel_contracts": [
                {
                    "panel_id": "panel-id",
                    "visible_cast": ["Canonical Character"],
                    "forbidden_cast": ["Character not in this source beat"],
                    "speaker_lines": [
                        {
                            "character": "Canonical Character",
                            "text": "Exact source line",
                            "source_dialogue_id": "dlg0001",
                            "source_speaker": "Canonical Character",
                            "source_speaker_unknown": False,
                        }
                    ],
                    "narrator_caption": "Concise complete caption.",
                    "body_location_by_character": {
                        "Canonical Character": {"macro_env": "inside", "micro_env": "room"}
                    },
                    "camera_location": {"macro_env": "inside", "micro_env": "room"},
                    "view_target_location": {},
                    "primary_action": "Canonical Character does the source-backed visible action.",
                    "listener_or_target": "Target character or null",
                    "source_span": {"start": 0, "end": 1},
                    "evidence_quote": "Short exact source evidence.",
                    "confidence": 0.92,
                    "unresolved": [],
                }
            ],
            "render_blockers": [],
        },
    }
    result = await chat_json_any(
        model=model,
        system=_master_system_prompt(),
        user=stable_prefix + "\n\n### GPT54_CHAPTER_MASTER_TASK_JSON\n" + json.dumps(task, ensure_ascii=False),
        openai_api_key=openai_api_key,
        timeout_s=_env_int("MANGA_MASTER_PLANNER_TIMEOUT_S", 900),
        max_attempts=2,
        temperature=0.0,
        max_output_tokens=_env_int("MANGA_MASTER_PLANNER_MAX_OUTPUT_TOKENS", 65536),
        error_context="chapter-master-planner",
    )
    result["role"] = "chapter_master"
    patched, merge_meta = apply_wide_context_contracts(
        panels,
        [result],
        source_text=source_text,
        bible=bible,
    )
    for panel in patched:
        panel["master_plan_locked"] = True
    patched = reassert_panel_contract_authority(patched, bible)
    patched, lettering_meta = apply_lettering_payload_to_panels(patched, source_text, bible)
    audit = audit_panel_prompts(
        patched,
        bible=bible,
        source_text=source_text,
        style=style,
        color_mode=color_mode,
        available_reference_sheets=available_reference_sheets,
    )
    usage = result.get("_usage") or {}
    meta: dict[str, Any] = {
        "enabled": True,
        "model": model,
        "provider": provider_for_model(model),
        "wide_context_packet_meta": packet_meta,
        "estimated_input_tokens": packet_meta.get("estimated_input_tokens") or estimate_tokens_from_chars(len(stable_prefix)),
        "max_output_tokens": _env_int("MANGA_MASTER_PLANNER_MAX_OUTPUT_TOKENS", 65536),
        "usage": usage,
        "merge": merge_meta,
        "lettering_meta": lettering_meta,
        "prompt_audit": audit,
        "adjudication_report": {
            "remaining_blockers": len(audit.get("render_blockers") or []),
            "semantic_failures": (audit.get("summary") or {}).get("semantic_failure_count", 0),
        },
    }
    return patched, meta
