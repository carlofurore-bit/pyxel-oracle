"""Wide-context DeepSeek planning council and pre-render prompt audit.

Balanced manga planning should use DeepSeek V4 Pro's large context window as
an architectural aide: every agent receives the same stable evidence packet,
then returns strict JSON contracts for panels.  This module also exposes the
image-free prompt audit used by render gates.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections import Counter, defaultdict
from typing import Any

from manga_agents.lettering_payload import (
    apply_lettering_payload_to_panels,
    extract_source_dialogue,
    validate_lettering_payload_or_raise,
)
from manga_agents.llm_router import chat_json_any, resolve_api_key
from manga_agents.panel_director import (
    _build_low_intent_prompt,
    _qa_low_intent_prompt,
    _renderer_prompt_safety_issues,
    _sanitize_prompt,
)
from manga_agents.planning_profile import estimate_tokens_from_chars, provider_for_model
from manga_agents.prompt_builder import get_image_size
from manga_agents.semantic_qa import audit_semantic_panels, validate_semantic_qa_or_raise


OFFSCREEN_SPEAKERS = {"offscreen parent", "offscreen voice", "narrator"}
_AMBIGUOUS_OBJECT_NAME_WORDS = {
    "lavatrice", "washing", "machine", "felpa", "hoodie", "sweater",
    "rosso", "rossa", "red", "nero", "nera", "black", "bianco", "white",
    "clio", "ferrari", "alfa", "romeo",
}


def _annotate_render_size_for_audit(panel: dict, style: str) -> None:
    """Mirror render-time aspect sizing so image-free audits see the real canvas."""
    if panel.get("render_size"):
        return
    size_str, width, height = get_image_size(
        style,
        panel.get("layout_importance", "normal"),
        shot_type=panel.get("shot_type") or "MS",
        slot_aspect=panel.get("_slot_aspect_hint"),
    )
    panel["render_size"] = size_str
    panel["render_target_aspect"] = round(width / height, 3) if height else None

COUNCIL_ROLES: tuple[tuple[str, str], ...] = (
    (
        "macro_reader",
        "Read the whole evidence packet and produce scene/cutaway/timing facts. "
        "Focus on new-character timing, forms, and where each scene begins and ends.",
    ),
    (
        "dialogue_ledger",
        "Attribute every quoted line and thought to the correct speaker/listener. "
        "Separate narrator prose from speech and thought.",
    ),
    (
        "spatial_cast",
        "Track body location, visible cast, forbidden cast, offscreen speakers, "
        "entrances, exits, and cutaway isolation.",
    ),
    (
        "action_staging",
        "Resolve actor, target/listener, movement direction, fight choreography, "
        "camera, eyelines, and dynamic staging.",
    ),
    (
        "prompt_contract",
        "Compile final panel contracts that the image prompt must obey. Use only "
        "source-backed facts and cite evidence.",
    ),
    (
        "verifier",
        "Find contradictions in dialogue, cast, location, action, prompt wording, "
        "and future-character leakage. Return blockers when a panel is unsafe.",
    ),
)


def _selected_council_roles() -> tuple[tuple[str, str], ...]:
    requested = (os.getenv("MANGA_DEEPSEEK_COUNCIL_ROLES") or "").strip()
    if not requested:
        return COUNCIL_ROLES
    wanted = {
        item.strip().lower()
        for item in requested.split(",")
        if item.strip()
    }
    selected = tuple((role, mandate) for role, mandate in COUNCIL_ROLES if role.lower() in wanted)
    return selected or COUNCIL_ROLES


SYSTEM_PROMPT = (
    "You are a DeepSeek V4 Pro wide-context manga planning council member. "
    "You receive a stable evidence packet and one role-specific task. Return "
    "strict json only. Do not invent characters, locations, dialogue, or forms. "
    "Every changed speaker, visible cast, forbidden cast, body location, camera, "
    "primary action, listener/target, or caption must cite source evidence. If "
    "evidence is missing, mark the panel unresolved instead of guessing.\n\n"
    "JSON schema example:\n"
    "{\n"
    '  "panel_contracts": [\n'
    "    {\n"
    '      "panel_id": "existing id",\n'
    '      "visible_cast": ["canonical names"],\n'
    '      "forbidden_cast": ["canonical names"],\n'
    '      "speaker_lines": [{"text":"source line","speaker":"canonical/offscreen/narrator","type":"speech|thought|shout|whisper|narration","listener":"canonical/offscreen/unknown","evidence_quote":"short source quote","confidence":0.0}],\n'
    '      "narrator_caption": "complete sentence caption or empty string",\n'
    '      "body_location_by_character": {"Name":{"macro_env":"inside|outside","micro_env":"short location"}},\n'
    '      "camera_location": {"macro_env":"inside|outside","micro_env":"short location"},\n'
    '      "primary_action": "one clear image action",\n'
    '      "listener_or_target": "canonical/offscreen/scene",\n'
    '      "source_span": {"start":0,"end":0},\n'
    '      "evidence_quote": "short exact-ish source quote",\n'
    '      "confidence": 0.0,\n'
    '      "unresolved": []\n'
    "    }\n"
    "  ],\n"
    '  "render_blockers": [{"panel_id":"id","reason":"why unsafe","evidence_quote":"source quote"}],\n'
    '  "notes": "short summary"\n'
    "}"
)


def _env_on(name: str, default: str = "1") -> bool:
    return (os.getenv(name) or default).strip().lower() not in {"0", "false", "off", "no"}


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name) or default))
    except Exception:
        return default


def _norm_name(value: str) -> str:
    return re.sub(r"[^a-z0-9à-ú]+", "", (value or "").lower())


def _norm_text(value: str) -> str:
    t = (value or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"[^a-z0-9à-ú']+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _alias_map(bible: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, meta in ((bible or {}).get("characters") or {}).items():
        out[_norm_name(name)] = name
        for alias in (meta or {}).get("aliases") or []:
            if str(alias or "").strip():
                out[_norm_name(str(alias))] = name
    return out


def _canonical(value: str, bible: dict | None) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in OFFSCREEN_SPEAKERS or low == "scene":
        return raw
    return _alias_map(bible).get(_norm_name(raw), raw)


def _known_names(bible: dict | None) -> set[str]:
    return set(((bible or {}).get("characters") or {}).keys()) | {
        "Narrator", "Offscreen parent", "Offscreen voice", "Scene", "Unknown"
    }


def _surfaces_for_character(name: str, bible: dict | None) -> list[str]:
    meta = ((bible or {}).get("characters") or {}).get(name) or {}
    return [name] + [str(a or "") for a in meta.get("aliases") or []]


def _needs_case_sensitive_source(name: str, bible: dict | None) -> bool:
    for surface in _surfaces_for_character(name, bible):
        words = [w.lower() for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", surface or "")]
        if not words:
            continue
        if words[0] in {"il", "lo", "la", "l", "the"}:
            return True
        if any(w in _AMBIGUOUS_OBJECT_NAME_WORDS for w in words):
            return True
    return False


def _has_exact_case_surface(name: str, text: str, bible: dict | None) -> bool:
    for surface in _surfaces_for_character(name, bible):
        surface = re.sub(r"\s+", " ", surface).strip()
        if surface and re.search(rf"(?<![\wÀ-ÖØ-öø-ÿ-]){re.escape(surface)}(?![\wÀ-ÖØ-öø-ÿ-])", text or ""):
            return True
    return False


def _looks_like_lowercase_object_name(name: str, text: str, bible: dict | None) -> bool:
    return _needs_case_sensitive_source(name, bible) and not _has_exact_case_surface(name, text, bible)


def _object_position_characters(text: str, chars: list[str], bible: dict | None) -> set[str]:
    out: set[str] = set()
    for name in chars:
        for surface in _surfaces_for_character(name, bible):
            surface = re.sub(r"\s+", " ", surface).strip()
            if not surface:
                continue
            pattern = rf"\b(?:ignorando|guardando|fissando|chiamando|verso|accanto\s+a(?:l|llo|lla|i|gli|lle)?|passando\s+accanto\s+a(?:l|llo|lla|i|gli|lle)?)\s+{re.escape(surface)}\b"
            if re.search(pattern, text or "", re.IGNORECASE):
                out.add(name)
    return out


def _strip_prompt_repairs(text: str) -> str:
    out = str(text or "")
    out = re.sub(r"\bsubject\s*=\s*Narrator;\s*object\s*=\s*scene\.?\s*", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bEnvironment-only panel;\s*no visible characters\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bCONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNARRATIVE CONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDo not stage this as[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"(?:Original outside context:\s*){1,}", "", out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip(" .;")


def _source_excerpt(panel: dict, source_text: str, pad: int = 360) -> str:
    try:
        raw_start = panel.get("source_start")
        if raw_start is None:
            raw_start = panel.get("_source_start")
        raw_end = panel.get("source_end")
        if raw_end is None:
            raw_end = panel.get("_source_end")
        start = int(raw_start if raw_start is not None else -1)
        end = int(raw_end if raw_end is not None else -1)
    except Exception:
        start = end = -1
    if start >= 0 and end >= start and source_text:
        return source_text[max(0, start - pad): min(len(source_text), end + pad)]
    return str(panel.get("_source_excerpt") or panel.get("context_slice") or "")[:900]


def _compact_dialog(lines: Any) -> list[dict]:
    out: list[dict] = []
    for raw in lines or []:
        if not isinstance(raw, dict):
            continue
        out.append(
            {
                "character": raw.get("character") or raw.get("speaker"),
                "text": str(raw.get("text") or "")[:220],
                "type": raw.get("type") or "speech",
                "source_dialogue_id": raw.get("source_dialogue_id"),
                "source_speaker": raw.get("source_speaker"),
                "source_speaker_unknown": raw.get("source_speaker_unknown"),
            }
        )
    return out


def _compact_lettering_payload(payload: Any) -> dict:
    if not isinstance(payload, dict):
        return {}
    return {
        "dialogue_owner_summary": str(payload.get("dialogue_owner_summary") or "")[:240],
        "narrator_caption": str(payload.get("narrator_caption") or "")[:260],
        "visible_cast": payload.get("visible_cast") or [],
        "forbidden_cast": payload.get("forbidden_cast") or [],
        "body_location_summary": str(payload.get("body_location_summary") or "")[:220],
        "camera_location": str(payload.get("camera_location") or "")[:140],
        "missing_dialogue_ids": payload.get("missing_dialogue_ids") or [],
    }


def _source_span_ok(span: Any, source_text: str) -> bool:
    if not isinstance(span, dict):
        return False
    try:
        start = int(span.get("start"))
        end = int(span.get("end"))
    except Exception:
        return False
    return 0 <= start <= end <= len(source_text or "")


def _evidence_ok(contract: dict, source_text: str) -> bool:
    quote = str(contract.get("evidence_quote") or "").strip()
    if quote and _norm_text(quote) and _norm_text(quote) in _norm_text(source_text):
        return True
    return _source_span_ok(contract.get("source_span"), source_text)


def _compact_bible(bible: dict | None) -> dict:
    chars = {}
    for name, meta in ((bible or {}).get("characters") or {}).items():
        d = meta or {}
        chars[name] = {
            "aliases": d.get("aliases") or [],
            "role": d.get("role") or d.get("presence") or "",
            "gender": d.get("gender_presentation") or "",
            "outfit": d.get("signature_outfit") or "",
            "features": d.get("distinctive_features") or "",
            "forms": d.get("forms") or d.get("transformations") or {},
        }
    return {"characters": chars}


def _compact_spatial(spatial_meta: dict | None) -> dict:
    if not isinstance(spatial_meta, dict):
        return {}
    inner = spatial_meta.get("spatial_ledger") if isinstance(spatial_meta.get("spatial_ledger"), dict) else spatial_meta
    timelines = inner.get("timelines") or {}
    out = {"chapter_label": inner.get("chapter_label"), "timelines": {}}
    if isinstance(timelines, dict):
        for name, tl in timelines.items():
            segs = (tl or {}).get("segments") or []
            out["timelines"][name] = [
                {
                    "start": s.get("start"),
                    "end": s.get("end"),
                    "macro_env": s.get("macro_env"),
                    "micro_env": s.get("micro_env"),
                    "mode": s.get("mode"),
                    "evidence": str(s.get("evidence") or "")[:160],
                }
                for s in segs[:40]
                if isinstance(s, dict)
            ]
    return out


def _compact_comprehension(comprehension: dict | None) -> dict:
    if not isinstance(comprehension, dict):
        return {}
    return {
        "scene_breakdown": (comprehension.get("scene_breakdown") or [])[:120],
        "reference_resolution": (comprehension.get("reference_resolution") or [])[:240],
        "continuity_contracts": (comprehension.get("continuity_contracts") or [])[:160],
        "chapter_arc_summary": comprehension.get("chapter_arc_summary") or "",
    }


def _panel_payload(panels: list[dict], source_text: str) -> list[dict]:
    out: list[dict] = []
    total = len(panels)
    source_pad = _env_int("MANGA_DEEPSEEK_PANEL_SOURCE_PAD", 90)
    for idx, panel in enumerate(panels):
        prev_panel = panels[idx - 1] if idx > 0 else {}
        next_panel = panels[idx + 1] if idx + 1 < total else {}
        out.append(
            {
                "index": idx,
                "panel_id": panel.get("panel_id"),
                "source_start": panel.get("source_start"),
                "source_end": panel.get("source_end"),
                "source_excerpt": _source_excerpt(panel, source_text, pad=source_pad)[:420],
                "previous_panel": {
                    "panel_id": prev_panel.get("panel_id"),
                    "characters_present": prev_panel.get("characters_present") or [],
                    "action": str(prev_panel.get("action") or "")[:120],
                    "dialog": _compact_dialog(prev_panel.get("dialog")),
                },
                "current_panel": {
                    "characters_present": panel.get("characters_present") or [],
                    "visible_cast": (panel.get("narrative_contract") or {}).get("visible_cast") if isinstance(panel.get("narrative_contract"), dict) else [],
                    "forbidden_cast": (panel.get("narrative_contract") or {}).get("forbidden_cast") if isinstance(panel.get("narrative_contract"), dict) else [],
                    "setting": str(panel.get("setting") or "")[:220],
                    "action": str(panel.get("action") or "")[:260],
                    "caption": str(panel.get("caption") or "")[:260],
                    "dialog": _compact_dialog(panel.get("dialog")),
                    "lettering_payload": _compact_lettering_payload(panel.get("lettering_payload")),
                    "shot_type": panel.get("shot_type") or "",
                    "movement_intent": panel.get("movement_intent") or "",
                    "transition_event": panel.get("transition_event") or "",
                },
                "next_panel": {
                    "panel_id": next_panel.get("panel_id"),
                    "characters_present": next_panel.get("characters_present") or [],
                    "action": str(next_panel.get("action") or "")[:120],
                    "dialog": _compact_dialog(next_panel.get("dialog")),
                },
            }
        )
    return out


def build_wide_evidence_packet(
    *,
    panels: list[dict],
    source_text: str,
    bible: dict | None,
    spatial_meta: dict | None = None,
    comprehension: dict | None = None,
    adjacent_chapter_texts: list[str] | None = None,
) -> tuple[str, dict]:
    """Return a cache-friendly stable prefix and packet metadata."""
    quote_ledger = [
        {
            "id": d.get("id"),
            "text": d.get("text"),
            "speaker": d.get("speaker"),
            "start": d.get("start"),
            "end": d.get("end"),
        }
        for d in extract_source_dialogue(source_text, bible)
    ]
    chapter_tokens = estimate_tokens_from_chars(len(source_text or ""))
    scope = "full_chapter" if chapter_tokens < 850_000 else "wide_half_chapter"
    packet = {
        "packet_version": "deepseek-wide-context-v1",
        "scope": scope,
        "character_bible": _compact_bible(bible),
        "chapter_text": source_text,
        "adjacent_chapter_summaries": [
            str(t or "")[:6000] for t in (adjacent_chapter_texts or [])[:2]
        ],
        "quote_ledger": quote_ledger,
        "scene_map": _compact_comprehension(comprehension),
        "spatial_ledger": _compact_spatial(spatial_meta),
        "panel_plan": _panel_payload(panels, source_text),
    }
    stable_prefix = (
        "### WIDE_CONTEXT_EVIDENCE_PACKET_JSON\n"
        + json.dumps(packet, ensure_ascii=False, sort_keys=True)
    )
    meta = {
        "packet_version": packet["packet_version"],
        "scope": scope,
        "input_chars": len(stable_prefix),
        "estimated_input_tokens": estimate_tokens_from_chars(len(stable_prefix)),
        "panels": len(panels),
        "source_dialogue_count": len(quote_ledger),
        "context_mode": os.getenv("MANGA_DEEPSEEK_CONTEXT_MODE") or "wide",
        "packet_scope": os.getenv("MANGA_DEEPSEEK_PACKET_SCOPE") or "chapter_or_half_chapter",
    }
    return stable_prefix, meta


def _task_suffix(role: str, mandate: str, blockers: list[dict] | None = None) -> str:
    blocker_text = ""
    if blockers:
        blocker_text = "\n### CURRENT_RENDER_BLOCKERS_JSON\n" + json.dumps(blockers, ensure_ascii=False)
    return (
        f"\n\n### ROLE_TASK\nrole={role}\nmandate={mandate}\n"
        "Return json using the exact schema from the system prompt. "
        "panel_id values must match the input exactly. If you change a field, "
        "include source_span or evidence_quote. Do not write prose outside json."
        + blocker_text
    )


async def _run_council_role(
    *,
    role: str,
    mandate: str,
    model: str,
    openai_api_key: str | None,
    stable_prefix: str,
    blockers: list[dict] | None = None,
) -> dict:
    result = await chat_json_any(
        model=model,
        system=SYSTEM_PROMPT,
        user=stable_prefix + _task_suffix(role, mandate, blockers),
        openai_api_key=openai_api_key,
        timeout_s=int(os.getenv("MANGA_DEEPSEEK_WIDE_TIMEOUT_S") or "420"),
        max_attempts=3,
        temperature=0.0,
        max_output_tokens=_env_int("MANGA_DEEPSEEK_WIDE_MAX_OUTPUT_TOKENS", 32768),
        error_context=f"deepseek-wide-{role}",
    )
    result["role"] = role
    return result


def _valid_cast_list(value: Any, bible: dict | None) -> list[str]:
    known = _known_names(bible)
    out: list[str] = []
    for item in value or []:
        canon = _canonical(str(item), bible)
        if canon in known and canon not in {"Narrator", "Unknown", "Scene"} and canon not in out:
            out.append(canon)
    return out


def _clean_speaker_lines(lines: Any, bible: dict | None, source_text: str) -> list[dict]:
    known = _known_names(bible)
    out: list[dict] = []
    source_norm = _norm_text(source_text)
    for raw in lines or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        speaker = _canonical(str(raw.get("speaker") or raw.get("character") or ""), bible)
        if not text or speaker not in known:
            continue
        if source_norm and _norm_text(text) and _norm_text(text) not in source_norm:
            continue
        try:
            conf = float(raw.get("confidence") or 0.0)
        except Exception:
            conf = 0.0
        dtype = str(raw.get("type") or "speech").strip().lower()
        if dtype not in {"speech", "thought", "shout", "whisper", "narration"}:
            dtype = "speech"
        out.append(
            {
                "character": speaker,
                "source_speaker": speaker,
                "source_speaker_unknown": False,
                "type": dtype,
                "text": text,
                "listener": _canonical(str(raw.get("listener") or ""), bible) or "unknown",
                "evidence_quote": str(raw.get("evidence_quote") or "")[:260],
                "confidence": round(max(0.0, min(1.0, conf)), 3),
            }
        )
    return out


def _contract_signature(contract: dict) -> str:
    speakers = [
        (_norm_text(line.get("text", "")), _norm_name(line.get("speaker") or line.get("character") or ""))
        for line in (contract.get("speaker_lines") or [])
        if isinstance(line, dict)
    ]
    payload = {
        "visible": sorted(_norm_name(x) for x in (contract.get("visible_cast") or [])),
        "forbidden": sorted(_norm_name(x) for x in (contract.get("forbidden_cast") or [])),
        "speakers": sorted(speakers),
        "action": _norm_text(str(contract.get("primary_action") or ""))[:140],
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _collect_contracts(results: list[dict], source_text: str) -> tuple[dict[str, list[dict]], list[dict], dict]:
    by_panel: dict[str, list[dict]] = defaultdict(list)
    blockers: list[dict] = []
    usage: list[dict] = []
    failed_agents = 0
    for result in results:
        if not isinstance(result, dict) or result.get("_error"):
            failed_agents += 1
            continue
        if result.get("_usage"):
            usage.append(
                {
                    "role": result.get("role"),
                    "usage": result.get("_usage"),
                    "provider": result.get("_provider"),
                    "model": result.get("_model"),
                    "thinking_effort": result.get("_thinking_effort"),
                }
            )
        for blocker in result.get("render_blockers") or []:
            if isinstance(blocker, dict):
                b = dict(blocker)
                b["role"] = result.get("role")
                blockers.append(b)
        for contract in result.get("panel_contracts") or []:
            if not isinstance(contract, dict):
                continue
            pid = str(contract.get("panel_id") or "").strip()
            if not pid:
                continue
            try:
                confidence = float(contract.get("confidence") or 0.0)
            except Exception:
                confidence = 0.0
            contract = dict(contract)
            contract["_role"] = result.get("role")
            contract["_confidence"] = confidence
            contract["_has_evidence"] = _evidence_ok(contract, source_text)
            contract["_signature"] = _contract_signature(contract)
            by_panel[pid].append(contract)
    return by_panel, blockers, {"failed_agents": failed_agents, "usage": usage}


def _choose_contract(candidates: list[dict]) -> tuple[dict | None, dict]:
    if not candidates:
        return None, {"votes": 0, "agreement": 0}
    counts = Counter(c["_signature"] for c in candidates if c.get("_has_evidence"))
    best_sig, best_count = ("", 0)
    if counts:
        best_sig, best_count = counts.most_common(1)[0]
    ranked = sorted(
        candidates,
        key=lambda c: (
            c.get("_signature") == best_sig,
            c.get("_has_evidence"),
            float(c.get("_confidence") or 0.0),
            c.get("_role") == "prompt_contract",
        ),
        reverse=True,
    )
    chosen = ranked[0]
    if not chosen.get("_has_evidence") or float(chosen.get("_confidence") or 0.0) < 0.72:
        return None, {"votes": len(candidates), "agreement": best_count}
    return chosen, {"votes": len(candidates), "agreement": best_count}


def apply_wide_context_contracts(
    panels: list[dict],
    agent_results: list[dict],
    *,
    source_text: str,
    bible: dict | None,
) -> tuple[list[dict], dict]:
    """Conservatively merge source-backed wide-context contracts into panels."""
    by_panel, blockers, result_meta = _collect_contracts(agent_results, source_text)
    out = [dict(p) for p in panels]
    applied = 0
    unresolved: list[dict] = []
    known = _known_names(bible)
    for panel in out:
        pid = str(panel.get("panel_id") or "")
        chosen, vote_meta = _choose_contract(by_panel.get(pid) or [])
        panel["planner_agent_votes"] = {
            "contracts": [
                {
                    "role": c.get("_role"),
                    "confidence": c.get("_confidence"),
                    "has_evidence": c.get("_has_evidence"),
                    "signature": c.get("_signature"),
                }
                for c in (by_panel.get(pid) or [])
            ],
            **vote_meta,
        }
        if not chosen:
            continue
        if chosen.get("unresolved"):
            has_corrective_fields = any(
                chosen.get(field)
                for field in (
                    "visible_cast",
                    "forbidden_cast",
                    "speaker_lines",
                    "narrator_caption",
                    "body_location_by_character",
                    "camera_location",
                    "primary_action",
                )
            )
            if not has_corrective_fields:
                unresolved.append({"panel_id": pid, "unresolved": chosen.get("unresolved")})
                continue
            unresolved.append({"panel_id": pid, "unresolved_note_applied_with_contract": chosen.get("unresolved")})
        has_visible_field = "visible_cast" in chosen
        visible = _valid_cast_list(chosen.get("visible_cast"), bible)
        forbidden = _valid_cast_list(chosen.get("forbidden_cast"), bible)
        if has_visible_field:
            panel["characters_present"] = visible
        if chosen.get("primary_action"):
            panel["action"] = str(chosen.get("primary_action"))[:900]
        if chosen.get("narrator_caption") is not None:
            panel["caption"] = str(chosen.get("narrator_caption") or "").strip()
        speaker_lines = _clean_speaker_lines(chosen.get("speaker_lines"), bible, source_text)
        if speaker_lines:
            panel["dialog"] = speaker_lines
            for line in speaker_lines:
                speaker = line.get("character")
                if speaker in known and speaker.lower() not in OFFSCREEN_SPEAKERS and speaker not in panel.get("characters_present", []):
                    panel.setdefault("characters_present", []).append(speaker)
                if speaker in known and speaker.lower() not in OFFSCREEN_SPEAKERS and speaker not in visible:
                    visible.append(speaker)
            forbidden = [name for name in forbidden if name not in visible]
            chosen["visible_cast"] = visible
            chosen["forbidden_cast"] = forbidden
        contract = dict(panel.get("narrative_contract") or {})
        if visible:
            contract["visible_cast"] = visible
        if forbidden:
            contract["forbidden_cast"] = forbidden
        body = chosen.get("body_location_by_character")
        if isinstance(body, dict):
            clean_body = {}
            for name, loc in body.items():
                canon = _canonical(str(name), bible)
                if canon in known and isinstance(loc, dict):
                    clean_body[canon] = {
                        "macro_env": str(loc.get("macro_env") or "").lower(),
                        "micro_env": str(loc.get("micro_env") or ""),
                    }
            if clean_body:
                contract["body_location_by_character"] = clean_body
        camera = chosen.get("camera_location")
        if isinstance(camera, dict):
            contract["camera_location"] = {
                "macro_env": str(camera.get("macro_env") or "").lower(),
                "micro_env": str(camera.get("micro_env") or ""),
            }
        panel["narrative_contract"] = contract
        panel["panel_contract_authoritative"] = True
        panel["panel_contract"] = {
            k: v for k, v in chosen.items()
            if not str(k).startswith("_")
        }
        applied += 1
    return out, {
        "contracts_received": sum(len(v) for v in by_panel.values()),
        "contracts_applied": applied,
        "render_blockers": blockers,
        "unresolved": unresolved,
        **result_meta,
    }


def reassert_panel_contract_authority(
    panels: list[dict],
    bible: dict | None,
) -> list[dict]:
    """
    Re-apply authoritative panel_contract fields after older deterministic
    repair passes run.

    Balanced-master mode intentionally lets GPT-5.4 own cast, speaker, body
    location, camera, and action. Legacy repairs may still rebuild
    character_environment_map / narrative_contract from local heuristics, so
    this function makes the master contract the final source of truth before
    lettering and prompt audit.
    """
    known = _known_names(bible)
    out: list[dict] = []
    for panel in panels or []:
        p = dict(panel)
        chosen = p.get("panel_contract") or {}
        if not isinstance(chosen, dict) or not chosen:
            source_excerpt = str(p.get("_source_excerpt") or p.get("context_slice") or "")
            chars = [
                c for c in (p.get("characters_present") or [])
                if str(c).strip() and not _looks_like_lowercase_object_name(str(c).strip(), source_excerpt, bible)
            ]
            prev_visible = []
            if out:
                prev_visible = [
                    str(c).strip()
                    for c in (out[-1].get("characters_present") or [])
                    if str(c).strip() and str(c).strip() in known and str(c).strip().lower() not in OFFSCREEN_SPEAKERS
                ]
            implicit_prev_speaker = ""
            if (
                len(prev_visible) == 1
                and re.search(r"^[\s\"«“][^\"»”]{1,180}[\"»”]\s*(?:disse|said|sussurr[oò]|whispered|grid[oò]|shouted)\b", source_excerpt, re.IGNORECASE)
            ):
                implicit_prev_speaker = prev_visible[0]
                chars = [implicit_prev_speaker]
            object_chars = _object_position_characters(source_excerpt, chars, bible)
            for d in p.get("dialog") or []:
                speaker = str(d.get("character") or "").strip()
                if speaker.lower() in {"", "unknown", "narrator"}:
                    candidates = [c for c in chars if c not in object_chars and c.lower() not in OFFSCREEN_SPEAKERS]
                    if implicit_prev_speaker and implicit_prev_speaker not in candidates:
                        candidates = [implicit_prev_speaker]
                    if len(candidates) == 1:
                        d["character"] = candidates[0]
                        d["source_speaker"] = candidates[0]
                        d["source_speaker_unknown"] = False
                elif _looks_like_lowercase_object_name(speaker, source_excerpt, bible):
                    candidates = [c for c in chars if c not in object_chars and c.lower() not in OFFSCREEN_SPEAKERS]
                    if implicit_prev_speaker and implicit_prev_speaker not in candidates:
                        candidates = [implicit_prev_speaker]
                    if len(candidates) == 1:
                        d["character"] = candidates[0]
                        d["source_speaker"] = candidates[0]
                        d["source_speaker_unknown"] = False
                    else:
                        d["character"] = "Unknown"
                        d["source_speaker"] = "Unknown"
                        d["source_speaker_unknown"] = True
            p["characters_present"] = chars
            if p.get("setting"):
                p["setting"] = _strip_prompt_repairs(str(p.get("setting") or ""))
            if p.get("action"):
                p["action"] = _strip_prompt_repairs(str(p.get("action") or ""))
            if not str(p.get("action") or "").strip():
                fallback = str(p.get("caption") or p.get("_source_excerpt") or p.get("context_slice") or "").strip()
                if fallback:
                    p["action"] = fallback[:900]
            src_low = source_excerpt.lower()
            got_up = bool(re.search(r"\b(?:si\s+alz[oò]|stood\s+up|got\s+up)\b", src_low, re.IGNORECASE))
            explicit_exit = bool(re.search(r"\b(?:usc[ìi]|exited|left\s+the\s+(?:room|house)|apr[ìi]\s+la\s+porta[^.]{0,80}\busc[ìi])\b", src_low, re.IGNORECASE))
            if got_up and not explicit_exit:
                visible = [c for c in chars if c in known and c.lower() not in OFFSCREEN_SPEAKERS]
                body = {
                    c: {"macro_env": "inside", "micro_env": "room", "source": "pre_exit_getting_up_contract"}
                    for c in visible
                }
                contract = dict(p.get("narrative_contract") or {})
                contract["body_location_by_character"] = body
                contract["camera_location"] = {"macro_env": "inside", "micro_env": "room"}
                contract["visible_cast"] = visible
                p["narrative_contract"] = contract
                p["character_environment_map"] = body
                p["setting"] = "Interior physical location: room. The character has not exited yet."
                p["camera_notes"] = "camera physically inside at the room"
            elif implicit_prev_speaker:
                prev_contract = out[-1].get("narrative_contract") if out else {}
                prev_body = (
                    (prev_contract or {}).get("body_location_by_character") or {}
                    if isinstance(prev_contract, dict)
                    else {}
                )
                speaker_loc = prev_body.get(implicit_prev_speaker) if isinstance(prev_body, dict) else None
                if not isinstance(speaker_loc, dict):
                    speaker_loc = {"macro_env": "outside", "micro_env": "scene", "source": "implicit_previous_speaker"}
                camera = (
                    (prev_contract or {}).get("camera_location") or {}
                    if isinstance(prev_contract, dict)
                    else {}
                )
                if not isinstance(camera, dict) or not camera.get("macro_env"):
                    camera = {
                        "macro_env": speaker_loc.get("macro_env") or "outside",
                        "micro_env": speaker_loc.get("micro_env") or "scene",
                    }
                contract = dict(p.get("narrative_contract") or {})
                contract["visible_cast"] = [implicit_prev_speaker]
                contract["forbidden_cast"] = [
                    c for c in (contract.get("forbidden_cast") or []) if c != implicit_prev_speaker
                ]
                contract["body_location_by_character"] = {
                    implicit_prev_speaker: {
                        "macro_env": speaker_loc.get("macro_env") or "outside",
                        "micro_env": speaker_loc.get("micro_env") or "scene",
                        "source": "implicit_previous_speaker",
                    }
                }
                contract["camera_location"] = {
                    "macro_env": camera.get("macro_env") or speaker_loc.get("macro_env") or "outside",
                    "micro_env": camera.get("micro_env") or speaker_loc.get("micro_env") or "scene",
                }
                p["narrative_contract"] = contract
                p["character_environment_map"] = contract["body_location_by_character"]
                macro = contract["camera_location"]["macro_env"]
                micro = contract["camera_location"]["micro_env"]
                if macro == "inside":
                    p["setting"] = f"Interior physical location: {micro or 'scene'}."
                    p["camera_notes"] = f"camera physically inside at {micro or 'the scene'}"
                else:
                    p["setting"] = f"Exterior physical location: {micro or 'scene'}."
                    p["camera_notes"] = f"camera physically outside at {micro or 'the scene'}"
            out.append(p)
            continue

        contract = dict(p.get("narrative_contract") or {})

        visible = _valid_cast_list(chosen.get("visible_cast"), bible)
        forbidden = _valid_cast_list(chosen.get("forbidden_cast"), bible)

        speaker_lines = _clean_speaker_lines(chosen.get("speaker_lines"), bible, "")
        if speaker_lines:
            p["dialog"] = speaker_lines
            for line in speaker_lines:
                speaker = line.get("character")
                if speaker in known and speaker.lower() not in OFFSCREEN_SPEAKERS and speaker not in visible:
                    visible.append(speaker)
        forbidden = [name for name in forbidden if name not in visible]

        if "visible_cast" in chosen:
            p["characters_present"] = visible
            contract["visible_cast"] = visible
        if "forbidden_cast" in chosen:
            contract["forbidden_cast"] = forbidden

        if chosen.get("primary_action"):
            p["action"] = str(chosen.get("primary_action"))[:900]
        elif not str(p.get("action") or "").strip():
            fallback = str(chosen.get("narrator_caption") or p.get("caption") or p.get("_source_excerpt") or "").strip()
            if fallback:
                p["action"] = fallback[:900]

        if chosen.get("narrator_caption") is not None:
            p["caption"] = str(chosen.get("narrator_caption") or "").strip()

        clean_body: dict[str, dict] = {}
        body = chosen.get("body_location_by_character")
        if isinstance(body, dict):
            for name, loc in body.items():
                canon = _canonical(str(name), bible)
                if canon in known and isinstance(loc, dict):
                    macro = str(loc.get("macro_env") or "").lower()
                    if macro in {"inside", "outside"}:
                        clean_body[canon] = {
                            "macro_env": macro,
                            "micro_env": str(loc.get("micro_env") or ""),
                            "source": "panel_contract",
                        }
            contract["body_location_by_character"] = clean_body
            p["character_environment_map"] = dict(clean_body)

        camera = chosen.get("camera_location")
        camera_macro = ""
        camera_micro = ""
        if isinstance(camera, dict):
            camera_macro = str(camera.get("macro_env") or "").lower()
            camera_micro = str(camera.get("micro_env") or "")
            if camera_macro in {"inside", "outside"}:
                contract["camera_location"] = {
                    "macro_env": camera_macro,
                    "micro_env": camera_micro,
                }
                if camera_macro == "outside":
                    p["setting"] = (
                        f"Exterior physical location: {camera_micro or 'outside scene'}. "
                        "No bedroom, no room interior, no window-view framing."
                    )
                    p["camera_notes"] = f"camera physically outside at {camera_micro or 'the scene'}"
                else:
                    p["setting"] = (
                        f"Interior physical location: {camera_micro or 'inside scene'}. "
                        "Keep the character physically indoors unless the source explicitly exits."
                    )
                    p["camera_notes"] = f"camera physically inside at {camera_micro or 'the scene'}"

        p["narrative_contract"] = contract
        p["panel_contract_authoritative"] = True
        out.append(p)
    return _apply_time_lighting_ledger(out)


def _panel_time_signal(panel: dict) -> str:
    text = " ".join(
        str(panel.get(k) or "")
        for k in ("_source_excerpt", "context_slice", "caption", "setting", "action")
    ).lower()
    if re.search(r"\b(notte|night|late night)\b", text) or any(
        word in text for word in ("oscurità", "oscurita", "buio", "darkness")
    ):
        return "night"
    if re.search(r"\b(mattina|morning)\b", text):
        return "morning"
    if re.search(r"\b(pomeriggio|afternoon)\b", text):
        return "afternoon"
    if re.search(r"\b(sera|tramonto|evening|sunset|dusk)\b", text):
        return "evening"
    if re.search(r"\b(daylight|pieno giorno)\b", text) or re.search(r"\bluce\s+del\s+giorno\b", text):
        return "daylight"
    return ""


def _apply_time_lighting_ledger(panels: list[dict]) -> list[dict]:
    """
    Persist time-of-day until the source explicitly changes it.

    Low-cost image models tend to invent daylight when local panel prose only
    says "bedroom" or "window". The planner already has the ordered panel
    stream, so write a generic lock that prompt builders can place near the top.
    """
    active = ""
    out: list[dict] = []
    for panel in panels or []:
        p = dict(panel)
        signal = _panel_time_signal(p)
        if signal:
            active = signal
        if active:
            p["time_of_day_lock"] = active
            blob = " ".join(
                str(p.get(k) or "")
                for k in ("_source_excerpt", "context_slice", "caption", "setting", "action")
            ).lower()
            if active == "night":
                if any(k in blob for k in ("incendio", "fire", "fiamme", "flames", "bagliore", "glow")):
                    p["lighting_lock"] = "night continuity with red/orange fire glow; do not show daylight or blue-sky window light"
                else:
                    p["lighting_lock"] = "night continuity; do not show daylight or blue-sky window light"
            elif active == "evening":
                p["lighting_lock"] = "evening continuity; do not jump to bright daylight"
            elif active in {"morning", "afternoon", "daylight"}:
                p["lighting_lock"] = "daylight continuity"
        out.append(p)
    return out


def audit_panel_prompts(
    panels: list[dict],
    *,
    bible: dict | None,
    source_text: str = "",
    style: str = "manga",
    color_mode: str = "color",
    available_reference_sheets: set[str] | None = None,
    include_prompts: bool = False,
) -> dict:
    """Build the would-be low-mode prompts and report semantic blockers."""
    ref_names = available_reference_sheets or set()
    semantic = audit_semantic_panels(panels, source_text=source_text, bible=bible)
    semantic_by_id = {
        str(rec.get("panel_id") or ""): list(rec.get("issues") or [])
        for rec in (semantic.get("records") or [])
    }
    records: list[dict] = []
    blockers: list[dict] = []
    for idx, panel in enumerate(panels):
        _annotate_render_size_for_audit(panel, style)
        payload = panel.get("lettering_payload") or {}
        visible = {
            str(x).strip().lower()
            for x in (payload.get("visible_cast") or panel.get("characters_present") or [])
            if str(x).strip()
        }
        issues: list[str] = []
        for missing_id in payload.get("missing_dialogue_ids") or []:
            issues.append(f"missing_dialogue:{missing_id}")
        for dialog in panel.get("dialog") or []:
            did = str(dialog.get("source_dialogue_id") or "")
            speaker = str(dialog.get("character") or "").strip()
            speaker_l = speaker.lower()
            if did and dialog.get("source_speaker_unknown") is True:
                issues.append(f"unresolved_source_speaker:{did}:{speaker}")
            if did and speaker_l in {"", "unknown", "narrator"}:
                issues.append(f"unsafe_speaker:{did}:{speaker or 'Unknown'}")
            if did and visible and speaker_l not in visible and speaker_l not in OFFSCREEN_SPEAKERS:
                issues.append(f"speaker_not_visible:{did}:{speaker}")
        contract = panel.get("panel_contract") or {}
        for unresolved in contract.get("unresolved") or []:
            unresolved_text = str(unresolved or "")
            unresolved_l = unresolved_text.lower()
            is_close_insert = (
                str(panel.get("layout_importance") or "").lower() == "small_insert"
                or str(panel.get("shot_type") or "").upper() in {"ECU", "CU"}
            )
            location_only = any(
                key in unresolved_l
                for key in ("physical location", "exact location", "where", "somewhere", "da qualche parte")
            )
            dialogue_removed_or_repaired = (
                "dialogue is unsupported" in unresolved_l
                and not any(str(d.get("text") or "").strip() for d in (panel.get("dialog") or []))
            )
            written_read_resolved = (
                any(
                    key in unresolved_l
                    for key in ("written text", "read aloud", "live speaker bubble", "quoted sentence")
                )
                and not any(
                    str(d.get("character") or "").strip().lower() in {"", "unknown", "narrator"}
                    or d.get("source_speaker_unknown") is True
                    for d in (panel.get("dialog") or [])
                )
            )
            if is_close_insert and location_only:
                panel["location_ambiguity_mode"] = "neutral_closeup_background"
            elif dialogue_removed_or_repaired:
                panel.setdefault("panel_contract_repaired_notes", []).append(unresolved_text)
            elif written_read_resolved:
                panel.setdefault("panel_contract_repaired_notes", []).append(unresolved_text)
            else:
                issues.append(f"panel_contract_unresolved:{unresolved}")
        action = str(panel.get("action") or "").strip().lower()
        if action.startswith("null") or action in {"", "none"}:
            issues.append("empty_or_null_action")
        issues.extend(f"semantic:{item}" for item in semantic_by_id.get(str(panel.get("panel_id") or ""), []))
        prompt = _sanitize_prompt(_build_low_intent_prompt(
            panel=panel,
            bible=bible,
            style=style,
            color_mode=color_mode,
            prompt="",
            available_reference_sheets=ref_names,
        ))
        qa = _qa_low_intent_prompt(prompt, panel, ref_names)
        issues.extend(f"prompt_qa:{item}" for item in qa)
        safety_issues = _renderer_prompt_safety_issues(prompt)
        issues.extend(safety_issues)
        record = {
            "index": idx,
            "panel_id": panel.get("panel_id"),
            "status": "fail" if issues else "pass",
            "issues": issues,
            "visible_cast": payload.get("visible_cast") or panel.get("characters_present") or [],
            "dialogue_owner_summary": payload.get("dialogue_owner_summary"),
            "low_prompt_chars": len(prompt),
            "renderer_prompt_safety_issues": safety_issues,
        }
        if include_prompts:
            record["prompt"] = prompt
        records.append(record)
        if issues:
            blockers.append(
                {
                    "panel_id": panel.get("panel_id"),
                    "index": idx,
                    "issues": issues,
                }
            )
    return {
        "enabled": True,
        "records": records,
        "summary": {
            "panels": len(panels),
            "failed_panels": len(blockers),
            "blocker_count": sum(len(b["issues"]) for b in blockers),
            "render_failures": 0,
            "renderer_prompt_safety_failures": sum(
                len(r.get("renderer_prompt_safety_issues") or [])
                for r in records
            ),
            **(semantic.get("summary") or {}),
        },
        "render_blockers": blockers,
        "semantic_qa": semantic,
    }


def validate_prompt_audit_or_raise(audit: dict) -> dict:
    summary = audit.get("summary") or {}
    failed = int(summary.get("failed_panels") or 0)
    blockers = int(summary.get("blocker_count") or 0)
    validate_semantic_qa_or_raise(audit.get("semantic_qa") or {"summary": {}})
    if failed or blockers:
        raise RuntimeError(
            "Pre-render prompt audit failed: "
            f"failed_panels={failed}, blockers={blockers}"
        )
    return summary


def wide_context_enabled(profile_name: str, model: str) -> bool:
    override = (os.getenv("MANGA_DEEPSEEK_WIDE_CONTEXT") or "").strip().lower()
    if override in {"0", "false", "off", "no"}:
        return False
    if override in {"1", "true", "yes", "on"}:
        return True
    return (
        (profile_name or "").lower() == "balanced"
        and (model or "").lower().startswith("deepseek")
        and (os.getenv("MANGA_DEEPSEEK_CONTEXT_MODE") or "wide").lower() == "wide"
    )


async def run_deepseek_wide_context_council(
    *,
    panels: list[dict],
    source_text: str,
    bible: dict | None,
    openai_api_key: str | None,
    profile_name: str,
    model: str,
    style: str = "manga",
    color_mode: str = "color",
    spatial_meta: dict | None = None,
    comprehension: dict | None = None,
    adjacent_chapter_texts: list[str] | None = None,
    available_reference_sheets: set[str] | None = None,
) -> tuple[list[dict], dict]:
    """Run DeepSeek council, repair panels, then produce a render gate audit."""
    if not panels:
        return panels, {"enabled": False, "reason": "no_panels"}
    max_panels = _env_int("MANGA_DEEPSEEK_WIDE_MAX_PANELS", 0)
    council_panels = panels
    panel_scope = "all"
    if max_panels > 0 and len(panels) > max_panels:
        council_panels = panels[:max_panels]
        panel_scope = f"first_{max_panels}"
    if not wide_context_enabled(profile_name, model):
        repaired, lettering_meta = apply_lettering_payload_to_panels(panels, source_text, bible)
        audit_panels = repaired[:max_panels] if max_panels > 0 else repaired
        audit = audit_panel_prompts(
            audit_panels,
            bible=bible,
            source_text=source_text,
            style=style,
            color_mode=color_mode,
            available_reference_sheets=available_reference_sheets,
        )
        return repaired, {"enabled": False, "reason": "disabled", "lettering_meta": lettering_meta, "prompt_audit": audit}
    if provider_for_model(model) != "deepseek" or not resolve_api_key(model, openai_api_key):
        repaired, lettering_meta = apply_lettering_payload_to_panels(panels, source_text, bible)
        audit_panels = repaired[:max_panels] if max_panels > 0 else repaired
        audit = audit_panel_prompts(
            audit_panels,
            bible=bible,
            source_text=source_text,
            style=style,
            color_mode=color_mode,
            available_reference_sheets=available_reference_sheets,
        )
        return repaired, {"enabled": False, "reason": "no_deepseek_key_or_model", "lettering_meta": lettering_meta, "prompt_audit": audit}

    preflight_repaired, _preflight_lettering_meta = apply_lettering_payload_to_panels(
        list(council_panels), source_text, bible
    )
    preflight_audit = audit_panel_prompts(
        preflight_repaired,
        bible=bible,
        source_text=source_text,
        style=style,
        color_mode=color_mode,
        available_reference_sheets=available_reference_sheets,
    )
    focus_on_blockers = _env_on("MANGA_DEEPSEEK_FOCUS_ON_AUDIT_BLOCKERS", "1")
    if focus_on_blockers and preflight_audit.get("render_blockers"):
        radius = _env_int("MANGA_DEEPSEEK_BLOCKER_NEIGHBOR_RADIUS", 1)
        indexes: set[int] = set()
        for blocker in preflight_audit.get("render_blockers") or []:
            try:
                idx = int(blocker.get("index"))
            except Exception:
                continue
            for j in range(max(0, idx - radius), min(len(council_panels), idx + radius + 1)):
                indexes.add(j)
        if indexes:
            council_panels = [council_panels[i] for i in sorted(indexes)]
            panel_scope += f"_blockers_{len(council_panels)}"
    elif focus_on_blockers:
        repaired, lettering_meta = apply_lettering_payload_to_panels(panels, source_text, bible)
        audit_panels = repaired[:max_panels] if max_panels > 0 else repaired
        audit = audit_panel_prompts(
            audit_panels,
            bible=bible,
            source_text=source_text,
            style=style,
            color_mode=color_mode,
            available_reference_sheets=available_reference_sheets,
        )
        return repaired, {
            "enabled": True,
            "model": model,
            "provider": provider_for_model(model),
            "reason": "preflight_audit_clean",
            "panel_scope": panel_scope,
            "panels_total": len(panels),
            "panels_audited": len(audit_panels),
            "wide_context_packet_meta": {"panels": 0, "estimated_input_tokens": 0, "source_dialogue_count": len(extract_source_dialogue(source_text, bible))},
            "agents": [],
            "agent_results": [],
            "merge": {"contracts_received": 0, "contracts_applied": 0, "failed_agents": 0},
            "lettering_meta": lettering_meta,
            "prompt_audit": audit,
            "adjudication_report": {"retries": 0, "remaining_blockers": 0},
        }

    stable_prefix, packet_meta = build_wide_evidence_packet(
        panels=council_panels,
        source_text=source_text,
        bible=bible,
        spatial_meta=spatial_meta,
        comprehension=comprehension,
        adjacent_chapter_texts=adjacent_chapter_texts,
    )
    selected_roles = _selected_council_roles()
    role_timeout_s = _env_int(
        "MANGA_DEEPSEEK_WIDE_ROLE_TIMEOUT_S",
        _env_int("MANGA_DEEPSEEK_WIDE_TIMEOUT_S", 240),
    )
    overall_timeout_s = _env_int(
        "MANGA_DEEPSEEK_WIDE_OVERALL_TIMEOUT_S",
        max(role_timeout_s + 20, 260),
    )
    task_by_role: dict[asyncio.Task, str] = {}
    for role, mandate in selected_roles:
        task = asyncio.create_task(
            asyncio.wait_for(
                _run_council_role(
                    role=role,
                    mandate=mandate,
                    model=model,
                    openai_api_key=openai_api_key,
                    stable_prefix=stable_prefix,
                ),
                timeout=role_timeout_s,
            )
        )
        task_by_role[task] = role
    done, pending = await asyncio.wait(set(task_by_role.keys()), timeout=overall_timeout_s)
    for task in pending:
        task.cancel()
    results: list[dict] = []
    done_by_role = {task_by_role[task]: task for task in done}
    for role, _mandate in selected_roles:
        task = done_by_role.get(role)
        if task is None:
            results.append({"role": role, "_error": f"TimeoutError: exceeded {overall_timeout_s}s overall council timeout"})
            continue
        try:
            results.append(task.result())
        except Exception as item:
            results.append({"role": role, "_error": f"{type(item).__name__}: {str(item)[:240]}"})
    patched, merge_meta = apply_wide_context_contracts(
        panels,
        results,
        source_text=source_text,
        bible=bible,
    )
    patched, lettering_meta = apply_lettering_payload_to_panels(patched, source_text, bible)
    audit_panels = patched[:max_panels] if max_panels > 0 else patched
    audit = audit_panel_prompts(
        audit_panels,
        bible=bible,
        source_text=source_text,
        style=style,
        color_mode=color_mode,
        available_reference_sheets=available_reference_sheets,
    )
    retries = 0
    max_retries = _env_int("MANGA_DEEPSEEK_MAX_RETRY_PACKETS", 1)
    while audit.get("render_blockers") and retries < max_retries:
        retries += 1
        retry_tasks = [
            _run_council_role(
                role="adjudicator_retry",
                mandate=(
                    "Resolve only the listed blockers. Use the same evidence packet. "
                    "Return corrected contracts for unsafe panels, or leave them unresolved."
                ),
                model=model,
                openai_api_key=openai_api_key,
                stable_prefix=stable_prefix,
                blockers=audit.get("render_blockers") or [],
            )
        ]
        retry_raw = await asyncio.gather(*retry_tasks, return_exceptions=True)
        retry_results = [
            {"role": "adjudicator_retry", "_error": f"{type(x).__name__}: {str(x)[:240]}"}
            if isinstance(x, Exception) else x
            for x in retry_raw
        ]
        patched, retry_meta = apply_wide_context_contracts(
            patched,
            retry_results,
            source_text=source_text,
            bible=bible,
        )
        merge_meta["retry"] = retry_meta
        patched, lettering_meta = apply_lettering_payload_to_panels(patched, source_text, bible)
        audit_panels = patched[:max_panels] if max_panels > 0 else patched
        audit = audit_panel_prompts(
            audit_panels,
            bible=bible,
            source_text=source_text,
            style=style,
            color_mode=color_mode,
            available_reference_sheets=available_reference_sheets,
        )

    fallback_report: dict[str, Any] = {"used": False}
    fallback_enabled = _env_on("MANGA_DEEPSEEK_TARGETED_GPT54_FALLBACK", True)
    if audit.get("render_blockers") and fallback_enabled:
        fallback_model = (os.getenv("MANGA_DEEPSEEK_GPT54_FALLBACK_MODEL") or "gpt-5.4").strip()
        fallback_key = resolve_api_key(fallback_model, openai_api_key)
        if fallback_key:
            blocker_indexes = {
                int(b.get("index"))
                for b in audit.get("render_blockers") or []
                if str(b.get("index", "")).isdigit()
            }
            affected_source_panels = [
                panel
                for idx, panel in enumerate(audit_panels)
                if idx in blocker_indexes
            ]
            affected_panels = _panel_payload(affected_source_panels, source_text)
            starts = [
                int(((panel.get("source_span") or {}).get("start") if isinstance(panel.get("source_span"), dict) else None) or panel.get("source_start") or 0)
                for panel in affected_source_panels
            ]
            ends = [
                int(((panel.get("source_span") or {}).get("end") if isinstance(panel.get("source_span"), dict) else None) or panel.get("source_end") or 0)
                for panel in affected_source_panels
            ]
            targeted_packet = {
                "json_instruction": "Return JSON only using the panel_contracts schema.",
                "agent": "targeted_gpt54_fallback",
                "purpose": "Audit only unresolved critical blockers after DeepSeek wide-context planning.",
                "known_characters": sorted(_known_names(bible)),
                "source_excerpt": source_text[
                    max(0, (min(starts) if starts else 0) - 1400):
                    min(len(source_text), (max(ends) if ends else min(len(source_text), 2200)) + 1400)
                ],
                "render_blockers": audit.get("render_blockers") or [],
                "affected_panels": affected_panels,
                "schema_example": {
                    "role": "targeted_gpt54_fallback",
                    "panel_contracts": [
                        {
                            "panel_id": "panel-id",
                            "visible_cast": ["Canonical Character"],
                            "forbidden_cast": ["Character not in scene"],
                            "speaker_lines": [
                                {
                                    "character": "Canonical Character",
                                    "text": "Exact source line",
                                    "source_dialogue_id": "dlg_0001",
                                    "source_speaker": "Canonical Character",
                                    "source_speaker_unknown": False,
                                }
                            ],
                            "narrator_caption": "Complete caption sentence.",
                            "body_location_by_character": {"Canonical Character": {"macro_env": "outside", "micro_env": "street"}},
                            "camera_location": {"macro_env": "outside", "micro_env": "street"},
                            "primary_action": "Specific actor does specific action.",
                            "listener_or_target": "Target/listener or null",
                            "source_span": {"start": 0, "end": 1},
                            "evidence_quote": "Short exact source evidence",
                            "confidence": 0.91,
                            "unresolved": [],
                        }
                    ],
                    "render_blockers": [],
                },
            }
            try:
                fallback_result = await _run_council_role(
                    role="targeted_gpt54_fallback",
                    mandate=(
                        "Resolve only the provided critical blockers. Use exact source evidence. "
                        "Do not rewrite safe panels. If evidence is insufficient, mark unresolved."
                    ),
                    model=fallback_model,
                    openai_api_key=openai_api_key,
                    stable_prefix=json.dumps(targeted_packet, ensure_ascii=False, indent=2),
                    blockers=audit.get("render_blockers") or [],
                )
                patched, fallback_merge = apply_wide_context_contracts(
                    patched,
                    [fallback_result],
                    source_text=source_text,
                    bible=bible,
                )
                patched, lettering_meta = apply_lettering_payload_to_panels(patched, source_text, bible)
                audit_panels = patched[:max_panels] if max_panels > 0 else patched
                audit = audit_panel_prompts(
                    audit_panels,
                    bible=bible,
                    source_text=source_text,
                    style=style,
                    color_mode=color_mode,
                    available_reference_sheets=available_reference_sheets,
                )
                fallback_report = {
                    "used": True,
                    "model": fallback_model,
                    "provider": provider_for_model(fallback_model),
                    "reason": "remaining_deepseek_blockers",
                    "affected_panels": len(affected_panels),
                    "contracts_received": fallback_merge.get("contracts_received", 0),
                    "contracts_applied": fallback_merge.get("contracts_applied", 0),
                    "usage": fallback_result.get("_usage"),
                }
                merge_meta["gpt54_targeted_fallback"] = fallback_merge
            except Exception as exc:
                fallback_report = {
                    "used": False,
                    "model": fallback_model,
                    "error": f"{type(exc).__name__}: {str(exc)[:240]}",
                }
        else:
            fallback_report = {
                "used": False,
                "model": fallback_model,
                "reason": "missing_api_key",
            }

    meta = {
        "enabled": True,
        "model": model,
        "provider": provider_for_model(model),
        "thinking_effort": os.getenv("MANGA_DEEPSEEK_THINKING_EFFORT") or "max",
        "wide_context_packet_meta": packet_meta,
        "panel_scope": panel_scope,
        "panels_total": len(panels),
        "panels_audited": len(audit_panels),
        "agents": [role for role, _ in selected_roles],
        "agent_timeouts": {
            "role_timeout_s": role_timeout_s,
            "overall_timeout_s": overall_timeout_s,
            "timed_out_roles": [r.get("role") for r in results if "TimeoutError" in str(r.get("_error") or "")],
        },
        "agent_results": [
            {
                "role": r.get("role"),
                "error": r.get("_error"),
                "contracts": len(r.get("panel_contracts") or []),
                "blockers": len(r.get("render_blockers") or []),
                "usage": r.get("_usage"),
            }
            for r in results
        ],
        "merge": merge_meta,
        "lettering_meta": lettering_meta,
        "prompt_audit": audit,
        "adjudication_report": {
            "retries": retries,
            "remaining_blockers": len(audit.get("render_blockers") or []),
            "gpt54_fallback": fallback_report,
        },
    }
    return patched, meta
