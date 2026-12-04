"""
High-accuracy manga planning specialists.

This module adds a council-style audit after the normal chapter/context
planner and before deterministic repair/page grouping. Each specialist sees
the full chapter, the bible, the spatial/comprehension summaries, and the
current panel plan, then proposes tightly scoped patches for one concern.

The merge is conservative: unknown characters are discarded, speakers already
present in dialog are preserved, and every patch needs confidence.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

from manga_agents.llm_router import chat_json_any
from manga_agents.planning_profile import high_risk_panels, provider_for_model


DEFAULT_SPECIALIST_MODEL = "gpt-5.4"
SPECIALIST_ROLES: tuple[tuple[str, str], ...] = (
    (
        "environment",
        "You audit locations, entrances/exits, inside/outside state, cutaways, "
        "scene boundaries, and prop/micro-location continuity. Prevent teleporting "
        "characters back inside after a physical exit, and prevent interior props "
        "from becoming outdoor/battlefield locations.",
    ),
    (
        "character_identity",
        "You audit canonical identity, aliases, wardrobe, transformation state, "
        "who is physically present, who is offscreen, and whether a named form "
        "belongs to the correct character. Preserve the bible and source text.",
    ),
    (
        "action_choreography",
        "You audit action causality, pursuit/flee direction, combat blocking, "
        "body language, gaze, camera angle, and dynamism. Remove static lineup "
        "staging when the source describes motion, menace, or combat.",
    ),
    (
        "dialogue_caption",
        "You audit speaker attribution, narrator-vs-dialogue separation, missing "
        "spoken lines, wrong captions, and captions placed on the wrong beat. "
        "Narration remains caption; spoken/thought lines stay in dialog.",
    ),
)


def specialist_agents_enabled() -> bool:
    v = (os.getenv("MANGA_SPECIALIST_AGENTS") or "1").strip().lower()
    return v not in {"0", "false", "off", "no"}


def specialist_model() -> str:
    return (
        os.getenv("MANGA_SPECIALIST_MODEL")
        or os.getenv("MANGA_PLAN_MODEL")
        or DEFAULT_SPECIALIST_MODEL
    ).strip()


def _coerce_text(value: Any) -> str:
    return str(value or "").strip()


def _norm_name(value: str) -> str:
    return re.sub(r"[^a-z0-9à-ú]+", "", (value or "").lower())


def _norm_dialog(value: str) -> str:
    t = (value or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"[^a-z0-9à-ú']+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _resolve_alias_map(bible: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for canon, meta in ((bible or {}).get("characters") or {}).items():
        out[_norm_name(canon)] = canon
        for alias in (meta or {}).get("aliases") or []:
            if str(alias).strip():
                out[_norm_name(str(alias))] = canon
    return out


def _compact_bible(bible: dict | None) -> dict:
    chars = {}
    for name, meta in ((bible or {}).get("characters") or {}).items():
        d = meta or {}
        chars[name] = {
            "aliases": d.get("aliases") or [],
            "role": d.get("role") or d.get("presence") or "",
            "gender": d.get("gender_presentation") or "",
            "age": d.get("age_appearance") or "",
            "hair": d.get("hair") or "",
            "eyes": d.get("eyes") or "",
            "skin": d.get("skin") or "",
            "signature_outfit": d.get("signature_outfit") or "",
            "distinctive_features": d.get("distinctive_features") or "",
            "forms": d.get("forms") or {},
        }
    return {"characters": chars}


def _source_excerpt(panel: dict, source_text: str) -> str:
    start = panel.get("source_start")
    end = panel.get("source_end")
    try:
        s = max(0, int(start))
        e = max(s, int(end))
    except (TypeError, ValueError):
        s = e = -1
    if s >= 0 and e > s and source_text:
        pad = 260
        return source_text[max(0, s - pad): min(len(source_text), e + pad)]
    return _coerce_text(panel.get("_source_excerpt") or panel.get("context_slice"))[:900]


def _panel_payload(panels: list[dict], source_text: str) -> list[dict]:
    payload: list[dict] = []
    for p in panels:
        payload.append(
            {
                "panel_id": p.get("panel_id"),
                "source_start": p.get("source_start"),
                "source_end": p.get("source_end"),
                "source_scene_id": p.get("source_scene_id"),
                "characters_present": p.get("characters_present") or [],
                "subject_llm": p.get("subject_llm") or "",
                "pov_character_llm": p.get("pov_character_llm") or "",
                "setting": p.get("setting") or "",
                "environment_state": p.get("environment_state") or "",
                "action": p.get("action") or "",
                "camera_notes": p.get("camera_notes") or "",
                "caption": p.get("caption"),
                "dialog": p.get("dialog") or [],
                "shot_type": p.get("shot_type") or "",
                "layout_importance": p.get("layout_importance") or "",
                "movement_intent": p.get("movement_intent") or "",
                "transition_event": p.get("transition_event") or "",
                "source_excerpt": _source_excerpt(p, source_text),
            }
        )
    return payload


def _compact_spatial(spatial_meta: dict | None) -> dict:
    if not spatial_meta:
        return {}
    inner = spatial_meta.get("spatial_ledger") if isinstance(spatial_meta, dict) else None
    if not isinstance(inner, dict):
        return {
            "notes": (spatial_meta or {}).get("spatial_ledger_notes") or [],
            "warnings": (spatial_meta or {}).get("spatial_ledger_warnings") or [],
        }
    out = {"chapter_label": inner.get("chapter_label"), "timelines": {}}
    timelines = inner.get("timelines") or {}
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
                    "transition_at_start": s.get("transition_at_start"),
                    "evidence": _coerce_text(s.get("evidence"))[:160],
                }
                for s in segs[:24]
                if isinstance(s, dict)
            ]
    return out


def _compact_comprehension(comprehension: dict | None) -> dict:
    if not comprehension:
        return {}
    return {
        "scene_breakdown": (comprehension.get("scene_breakdown") or [])[:80],
        "character_visual_locks": comprehension.get("character_visual_locks") or {},
        "reference_resolution": (comprehension.get("reference_resolution") or [])[:160],
        "continuity_contracts": (comprehension.get("continuity_contracts") or [])[:120],
        "chapter_arc_summary": comprehension.get("chapter_arc_summary") or "",
    }


def _build_system(role: str, mandate: str) -> str:
    return (
        "You are a high-accuracy manga planning specialist in a multi-agent "
        f"planning council. Your role is {role!r}.\n"
        f"{mandate}\n\n"
        "You are auditing panel plans BEFORE image generation. Fix the plan, "
        "not the prose. Never hallucinate. Every patch must be grounded in "
        "CHAPTER_TEXT, SOURCE_EXCERPT, CHARACTER_BIBLE, SPATIAL_LEDGER, or "
        "CHAPTER_COMPREHENSION.\n\n"
        "Rules:\n"
        "- Do not invent characters, outfits, locations, props, or dialogue.\n"
        "- If a character's body is elsewhere, mark them offscreen or remove "
        "them from characters_present; do not stage them in the panel.\n"
        "- If the source says one character flees/runs/attacks, preserve that "
        "subject. Do not transfer the action to another character.\n"
        "- If the beat is a cutaway, only characters actually in that cutaway "
        "may appear.\n"
        "- Keep captions as complete sentences. No ellipsis endings or hanging "
        "connectors.\n"
        "- For combat/action, specify who acts on whom, foreground/background, "
        "motion vector, and camera angle.\n"
        "- Return only JSON. Patch only fields you are confident about.\n\n"
        "Output schema:\n"
        "{\n"
        '  "summary": "short council note",\n'
        '  "patches": [\n'
        "    {\n"
        '      "panel_id": "existing id",\n'
        '      "confidence": 0.0,\n'
        '      "issue": "what was wrong",\n'
        '      "evidence": "short source/ledger evidence",\n'
        '      "characters_present": ["canonical names"],\n'
        '      "subject_llm": "canonical name or Scene",\n'
        '      "pov_character_llm": "canonical name or Narrator",\n'
        '      "setting": "grounded setting",\n'
        '      "environment_state": "grounded continuity state",\n'
        '      "action": "grounded panel action",\n'
        '      "camera_notes": "grounded camera/staging note",\n'
        '      "caption": "complete narrator caption or null",\n'
        '      "dialog": [{"text":"existing or missing source line","character":"canonical/Narrator/Offscreen parent","type":"speech|thought|shout|whisper|narration"}],\n'
        '      "shot_type": "CU|MS|WS|OTS|DUTCH|LOW|HIGH|SPLASH",\n'
        '      "layout_importance": "small|normal|wide|splash"\n'
        "    }\n"
        "  ],\n"
        '  "unresolved": [{"panel_id":"id","issue":"why no safe patch"}]\n'
        "}"
    )


async def _run_specialist(
    *,
    role: str,
    mandate: str,
    model: str,
    openai_api_key: str,
    source_text: str,
    bible: dict | None,
    spatial_meta: dict | None,
    comprehension: dict | None,
    panels: list[dict],
    book_language: str,
) -> dict:
    user_obj = {
        "BOOK_LANGUAGE": book_language,
        "ROLE": role,
        "CHAPTER_TEXT": source_text[:65000],
        "CHARACTER_BIBLE": _compact_bible(bible),
        "SPATIAL_LEDGER": _compact_spatial(spatial_meta),
        "CHAPTER_COMPREHENSION": _compact_comprehension(comprehension),
        "PANELS": _panel_payload(panels, source_text),
    }
    return await chat_json_any(
        openai_api_key=openai_api_key,
        system=_build_system(role, mandate),
        user=json.dumps(user_obj, ensure_ascii=False),
        model=model,
        timeout_s=360,
        max_attempts=4,
        temperature=0.0,
        max_output_tokens=18000,
        error_context=f"manga-planning-specialist-{role}",
    )


def _append_note(existing: str, note: str, cap: int = 900) -> str:
    existing = _coerce_text(existing)
    note = _coerce_text(note)
    if not note:
        return existing
    if note.lower() in existing.lower():
        return existing[:cap]
    combined = f"{existing} | {note}" if existing else note
    return combined[:cap]


def _clean_caption(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    text = re.sub(r"(?:\.{3,}|…)+\s*$", "", text).strip(" ,;:-")
    if not text:
        return None
    bad = {"e", "ed", "ma", "che", "di", "a", "da", "con", "per", "in", "su", "to", "of", "and"}
    words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text.lower())
    if words and words[-1] in bad:
        return None
    if text[-1] not in ".!?":
        text += "."
    return text


def _apply_dialog_patch(panel: dict, patch_dialog: Any, alias_map: dict[str, str], known: set[str], source_text: str) -> int:
    if not isinstance(patch_dialog, list):
        return 0
    existing = list(panel.get("dialog") or [])
    changed = 0
    by_text = {_norm_dialog(d.get("text") or ""): d for d in existing if _norm_dialog(d.get("text") or "")}
    source_norm = _norm_dialog(source_text)
    for entry in patch_dialog:
        if not isinstance(entry, dict):
            continue
        text = _coerce_text(entry.get("text"))
        if not text:
            continue
        key = _norm_dialog(text)
        if not key:
            continue
        speaker = _coerce_text(entry.get("character"))
        canon = alias_map.get(_norm_name(speaker), speaker)
        typ = _coerce_text(entry.get("type")).lower()
        if typ not in {"speech", "thought", "shout", "whisper", "narration"}:
            typ = "speech"
        if canon not in known and canon.lower() not in {"narrator", "offscreen parent", "unknown"}:
            continue
        if key in by_text:
            cur = by_text[key]
            if canon and canon != cur.get("character"):
                cur["character"] = canon
                changed += 1
            if typ and typ != cur.get("type"):
                cur["type"] = typ
                changed += 1
        elif key in source_norm:
            existing.append({"character": canon or "Unknown", "text": text, "type": typ})
            changed += 1
    if changed:
        panel["dialog"] = existing
    return changed


def _apply_patches(
    panels: list[dict],
    results: list[dict],
    bible: dict | None,
    source_text: str,
) -> tuple[list[dict], dict]:
    alias_map = _resolve_alias_map(bible)
    known = set((bible or {}).get("characters") or {})
    known.update({"Narrator", "Offscreen parent", "Unknown", "Scene"})
    out = [dict(p) for p in panels]
    by_id = {p.get("panel_id"): i for i, p in enumerate(out)}
    stats = {
        "agents": 0,
        "patches_seen": 0,
        "patches_applied": 0,
        "dialog_patches": 0,
        "unresolved": 0,
        "failed_agents": 0,
    }

    allowed_text_fields = {
        "setting",
        "environment_state",
        "action",
        "camera_notes",
        "scene_understanding_llm",
        "subject_llm",
        "pov_character_llm",
        "shot_type",
        "layout_importance",
    }

    for result in results:
        if not isinstance(result, dict) or result.get("_error"):
            stats["failed_agents"] += 1
            continue
        stats["agents"] += 1
        stats["unresolved"] += len(result.get("unresolved") or [])
        for patch in result.get("patches") or []:
            if not isinstance(patch, dict):
                continue
            pid = patch.get("panel_id")
            if pid not in by_id:
                continue
            try:
                confidence = float(patch.get("confidence") or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            if confidence < 0.72:
                continue
            stats["patches_seen"] += 1
            panel = out[by_id[pid]]
            applied = False

            chars = patch.get("characters_present")
            if isinstance(chars, list) and confidence >= 0.78:
                speakers = {
                    alias_map.get(_norm_name(_coerce_text(d.get("character"))), _coerce_text(d.get("character")))
                    for d in (panel.get("dialog") or [])
                    if _coerce_text(d.get("character")).lower() not in {"", "narrator", "unknown", "offscreen parent"}
                }
                clean: list[str] = []
                for raw in chars:
                    canon = alias_map.get(_norm_name(str(raw)), str(raw).strip())
                    if canon in known and canon not in clean and canon not in {"Narrator", "Unknown"}:
                        clean.append(canon)
                for sp in speakers:
                    if sp in known and sp not in clean:
                        clean.append(sp)
                if clean != (panel.get("characters_present") or []):
                    panel["characters_present"] = clean
                    applied = True

            for field in allowed_text_fields:
                value = patch.get(field)
                if value is None:
                    continue
                text = _coerce_text(value)
                if not text:
                    continue
                if field in {"subject_llm", "pov_character_llm"}:
                    text = alias_map.get(_norm_name(text), text)
                    if text not in known:
                        continue
                if field == "camera_notes":
                    text = _append_note(panel.get(field) or "", text)
                if text and text != panel.get(field):
                    panel[field] = text
                    applied = True

            if "caption" in patch:
                cleaned = _clean_caption(patch.get("caption"))
                if cleaned != panel.get("caption"):
                    panel["caption"] = cleaned
                    applied = True

            dialog_changed = _apply_dialog_patch(panel, patch.get("dialog"), alias_map, known, source_text)
            if dialog_changed:
                stats["dialog_patches"] += dialog_changed
                applied = True

            issue = _coerce_text(patch.get("issue"))
            evidence = _coerce_text(patch.get("evidence"))
            if issue or evidence:
                note = f"specialist lock: {issue or evidence}"
                if evidence and evidence.lower() not in note.lower():
                    note += f" evidence={evidence[:120]}"
                panel["scene_understanding_llm"] = _append_note(panel.get("scene_understanding_llm") or "", note, cap=1200)
                applied = True

            if applied:
                panel.setdefault("planning_specialist_patches", []).append(
                    {
                        "confidence": confidence,
                        "issue": issue[:240],
                        "evidence": evidence[:240],
                    }
                )
                stats["patches_applied"] += 1

    return out, stats


async def run_planning_specialists(
    *,
    panels: list[dict],
    source_text: str,
    bible: dict | None,
    openai_api_key: str,
    book_language: str,
    spatial_meta: dict | None = None,
    comprehension: dict | None = None,
    model: str | None = None,
) -> tuple[list[dict], dict]:
    if not panels:
        return panels, {"enabled": False, "reason": "no_panels"}
    if not openai_api_key:
        return panels, {"enabled": False, "reason": "no_openai_api_key"}
    if not specialist_agents_enabled():
        return panels, {"enabled": False, "reason": "MANGA_SPECIALIST_AGENTS=off"}

    model = model or specialist_model()
    max_panels = int(os.getenv("MANGA_SPECIALIST_MAX_PANELS") or "220")
    risk_only = (os.getenv("MANGA_SPECIALIST_RISK_ONLY") or "").strip().lower() in {"1", "true", "yes", "on"}
    if risk_only:
        audit_panels = high_risk_panels(panels)[:max_panels]
        if not audit_panels:
            audit_panels = panels[: min(max_panels, 24)]
    else:
        audit_panels = panels[:max_panels]
    tasks = [
        _run_specialist(
            role=role,
            mandate=mandate,
            model=model,
            openai_api_key=openai_api_key,
            source_text=source_text,
            bible=bible,
            spatial_meta=spatial_meta,
            comprehension=comprehension,
            panels=audit_panels,
            book_language=book_language,
        )
        for role, mandate in SPECIALIST_ROLES
    ]
    raw_results = await asyncio.gather(*tasks, return_exceptions=True)
    results: list[dict] = []
    for role_meta, raw in zip(SPECIALIST_ROLES, raw_results):
        role = role_meta[0]
        if isinstance(raw, Exception):
            results.append({"_error": f"{type(raw).__name__}: {str(raw)[:220]}", "role": role})
        else:
            raw["role"] = role
            results.append(raw)

    patched, merge_stats = _apply_patches(audit_panels, results, bible, source_text)
    if risk_only:
        patched_by_id = {p.get("panel_id"): p for p in patched}
        out = [
            dict(patched_by_id.get(p.get("panel_id")) or p)
            for p in panels
        ]
    else:
        out = list(patched) + [dict(p) for p in panels[max_panels:]]
    stats = {
        **merge_stats,
        "enabled": True,
        "model": model,
        "provider": provider_for_model(model),
        "roles": [r for r, _ in SPECIALIST_ROLES],
        "audited_panels": len(audit_panels),
        "risk_only": risk_only,
    }
    return out, stats
