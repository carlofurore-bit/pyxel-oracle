"""Semantic pre-render QA for manga panel plans.

This gate is deliberately stricter than API/render health checks. A panel can
be perfectly renderable and still be unsafe because the wrong character speaks,
the body location contradicts the source, or the caption is too verbose for a
manga context window.
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from typing import Any

from manga_agents.lettering_payload import (
    CAPTION_MAX_CHARS,
    caption_is_complete,
    classify_source_quote,
    extract_source_dialogue,
    normalize_dialog_text,
)
from manga_agents.cast_presence_guard import reveal_visibility_requirements
from manga_agents.location_persistence_guard import source_supports_location_change


OFFSCREEN_OK = {"offscreen", "offscreen parent", "offscreen voice", "narrator", "chorus", "crowd", "voices", "voice"}


def _env_on(name: str, default: str = "1") -> bool:
    return (os.getenv(name) or default).strip().lower() not in {"0", "false", "off", "no"}


def _panel_id(panel: dict, idx: int) -> str:
    return str(panel.get("panel_id") or f"panel_{idx + 1}")


def _panel_span(panel: dict, source_text: str) -> tuple[int, int]:
    try:
        raw_start = panel.get("source_start")
        if raw_start is None:
            raw_start = panel.get("_source_start")
        raw_end = panel.get("source_end")
        if raw_end is None:
            raw_end = panel.get("_source_end")
        start = int(raw_start if raw_start is not None else -1)
        end = int(raw_end if raw_end is not None else -1)
        if start >= 0 and end >= start:
            return start, min(end, len(source_text or ""))
    except Exception:
        pass
    return -1, -1


def _source_slice(panel: dict, source_text: str) -> str:
    start, end = _panel_span(panel, source_text)
    if start >= 0 and end >= start:
        return source_text[start:end]
    return str(panel.get("_source_excerpt") or panel.get("context_slice") or "")


def _visual_blob(panel: dict) -> str:
    return " ".join(
        str(panel.get(k) or "")
        for k in (
            "setting",
            "action",
            "camera_notes",
            "scene_understanding_llm",
            "caption",
        )
        if str(panel.get(k) or "").strip()
    )


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("\u2019", "'")).strip()


def _surface_pattern(surface: str) -> str:
    escaped = re.escape(surface or "")
    escaped = escaped.replace("\\'", "__APOS__").replace("'", "__APOS__").replace("’", "__APOS__")
    escaped = escaped.replace("__APOS__", r"['’]")
    escaped = re.sub(r"\\\s+", r"\\s+", escaped)
    return rf"(?<![\wÀ-ÖØ-öø-ÿ-]){escaped}(?![\wÀ-ÖØ-öø-ÿ-])"


def _aliases_by_primary(bible: dict | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        values = [primary, primary.replace("-", " ")]
        values.extend(str(x or "") for x in (meta or {}).get("aliases") or [])
        clean: list[str] = []
        for value in values:
            value = re.sub(r"\s+", " ", str(value or "")).strip()
            if value and value not in clean:
                clean.append(value)
        out[str(primary)] = clean
    return out


def _has_inside(text: str) -> bool:
    low = _fold(text)
    return bool(re.search(r"\b(?:inside|interior|indoor|bedroom|room|house_room|stanza|camera|interno|casa)\b", low))


def _has_outside(text: str) -> bool:
    low = _fold(text)
    low = re.sub(r"\bsi\s+fa\s+strada\b", "", low)
    low = re.sub(r"\bfarsi\s+strada\b", "", low)
    low = re.sub(r"\b(?:da\s+)?fuori\s+campo\b", "", low)
    low = re.sub(r"\bfuoricampo\b", "", low)
    low = re.sub(r"\boffscreen\b", "", low)
    return bool(re.search(r"\b(?:outside|exterior|outdoor|street|city_exterior|strada|esterno|fuori|cielo)\b", low))


def _has_window_view(text: str) -> bool:
    low = _fold(text)
    return any(
        k in low
        for k in (
            "window", "windows", "finestra", "finestre", "vetro", "glass",
            "through glass", "through the window", "through the windows",
            "oltre il vetro", "attraverso le finestre",
        )
    )


def _strip_contract_artifacts(text: str) -> str:
    out = str(text or "")
    out = re.sub(r"\bCONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNARRATIVE CONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDo not stage this as[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNo bedroom,\s*no room interior,\s*no window-view framing\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(
        r"\bno\s+(?:bedroom|room|interior|indoor|window(?:-view)?|finestra|interno|camera)(?:\s*,?\s*no\s+(?:bedroom|room|interior|indoor|window(?:-view)?|finestra|interno|camera))*\.?",
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\bforbid bedroom/interior/window-view staging\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bKeep the character physically indoors unless the source explicitly exits\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\benvironmental glow cues stay background-only unless the source exits\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bexterior light,\s*weather,\s*fire,\s*or sky cues are offscreen/background only unless the source exits\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(
        r"(?:\|\s*)?interior foreground,\s*visible frame/glass,\s*exterior beyond",
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(?:\|\s*)?interior window viewpoint with exterior visible beyond glass\.?",
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"(?:Original outside context:\s*){1,}", "", out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip()


def _body_locations(panel: dict) -> dict[str, str]:
    contract = panel.get("narrative_contract") or {}
    body = contract.get("body_location_by_character") if isinstance(contract, dict) else {}
    out: dict[str, str] = {}
    if isinstance(body, dict):
        for name, loc in body.items():
            if isinstance(loc, dict):
                macro = str(loc.get("macro_env") or "").lower()
                if macro in {"inside", "outside"}:
                    out[str(name)] = macro
    cem = panel.get("character_environment_map") or {}
    if isinstance(cem, dict):
        for name, loc in cem.items():
            if str(name) not in out and isinstance(loc, dict):
                macro = str(loc.get("macro_env") or "").lower()
                if macro in {"inside", "outside"}:
                    out[str(name)] = macro
    return out


def _visible_cast(panel: dict) -> list[str]:
    payload = panel.get("lettering_payload") or {}
    cast = payload.get("visible_cast") or panel.get("characters_present") or []
    return [str(x).strip() for x in cast if str(x).strip()]


def _negative_visibility_cast(panel: dict) -> set[str]:
    out: set[str] = set()
    for key in ("forbidden_characters", "forbidden_cast", "offscreen_only_cast"):
        out.update(str(x).strip().lower() for x in (panel.get(key) or []) if str(x).strip())
    for container_key in ("lettering_payload", "narrative_contract", "panel_contract"):
        container = panel.get(container_key) if isinstance(panel.get(container_key), dict) else {}
        for key in ("forbidden_cast", "offscreen_only_cast"):
            out.update(str(x).strip().lower() for x in (container.get(key) or []) if str(x).strip())
        for lock in container.get("hard_prompt_locks") or []:
            lock_s = str(lock or "").strip().lower()
            if "is offscreen" in lock_s or "written_reference" in lock_s or "physically present" in lock_s:
                for name in _visible_cast(panel):
                    if lock_s.startswith(name.lower()):
                        out.add(name.lower())
    return out


def _contract_speaker_for_text(panel: dict, text: str) -> str:
    norm = normalize_dialog_text(text)
    if not norm:
        return ""
    for key in ("panel_contract", "narrative_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        for line in (contract.get("speaker_lines") or []):
            if not isinstance(line, dict):
                continue
            if normalize_dialog_text(str(line.get("text") or "")) == norm:
                return str(line.get("speaker") or line.get("character") or line.get("source_speaker") or "").strip()
    return ""


def _contract_evidence(panel: dict) -> str:
    parts: list[str] = []
    for key in ("panel_contract", "narrative_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        parts.append(str(contract.get("evidence_quote") or ""))
        parts.append(str(contract.get("source_excerpt") or ""))
        for line in contract.get("speaker_lines") or []:
            if isinstance(line, dict):
                parts.append(str(line.get("evidence_quote") or ""))
                parts.append(str(line.get("source_excerpt") or ""))
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()


def _visual_state_owner_issues(panel: dict, bible: dict | None) -> list[str]:
    aliases = _aliases_by_primary(bible)
    if not aliases:
        return []
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    states = panel.get("visual_state_locks") or payload.get("visual_state_locks") or {}
    if not isinstance(states, dict):
        return []
    issues: list[str] = []
    for owner, state in states.items():
        if not isinstance(state, dict):
            continue
        text = " ".join(
            str(x or "")
            for x in (
                state.get("form"),
                " ".join(str(v or "") for v in (state.get("injuries") or [])),
            )
        )
        if not text.strip():
            continue
        owner_s = str(owner or "")
        for primary, surfaces in aliases.items():
            if primary == owner_s:
                continue
            # If the owner is an alias of this primary, do not flag it.
            if any(re.fullmatch(_surface_pattern(surface), owner_s, re.IGNORECASE) for surface in surfaces):
                continue
            if any(re.search(_surface_pattern(surface), text, re.IGNORECASE) for surface in surfaces):
                issues.append(f"visual_state_owner_mismatch:{owner_s}_contains_{primary}")
                break
    return issues


_IMPACT_TARGET_LOCK_RE = re.compile(
    r"\b(?:Catastrophic descending-object target lock|High-impact event target lock):[^.;]*?"
    r"(?:toward/above|affects)\s+([^.;]+?);",
    re.IGNORECASE,
)


def _impact_lock_issues(panel: dict, visible: set[str]) -> list[str]:
    visual = _visual_blob(panel)
    targets = [
        re.sub(r"\s+", " ", m.group(1)).strip(" .")
        for m in _IMPACT_TARGET_LOCK_RE.finditer(visual)
        if re.sub(r"\s+", " ", m.group(1)).strip(" .")
    ]
    if not targets:
        return []
    issues: list[str] = []
    normalized = [target.lower() for target in targets]
    if len(targets) > 1:
        issues.append("impact_target_lock_repeated")
    if len(set(normalized)) > 1:
        issues.append("impact_target_lock_conflict:" + "|".join(targets[:4]))
    forbidden = {
        str(x or "").strip().lower()
        for key in ("lettering_payload", "narrative_contract", "panel_contract")
        for x in ((panel.get(key) or {}).get("forbidden_cast") if isinstance(panel.get(key), dict) else []) or []
        if str(x or "").strip()
    }
    for target in targets:
        target_l = target.lower()
        if target_l in forbidden or (visible and target_l not in visible):
            issues.append(f"impact_target_not_visible:{target}")
    return issues


def _first_exit_offset(source_text: str) -> int:
    patterns = [
        r"\bapr[ìi]\s+la\s+porta[^.]{0,80}\busc[ìi]\b",
        r"\busc[ìi]\s+(?:di\s+)?casa\b",
        r"\bleft\s+the\s+house\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, source_text or "", re.IGNORECASE)
        if m:
            return m.start()
    return -1


def _time_signal(text: str) -> str:
    low = _fold(text)
    if re.search(r"\b(?:notte|night|oscurita|oscurità|buio|dark sky)\b", low):
        return "night"
    if re.search(r"\b(?:daylight|luce del giorno|pieno giorno|morning|mattina|sunlit day|bright day)\b", low):
        return "day"
    return ""


def _quote_type_by_norm(source_text: str, bible: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in re.finditer(r"[\"«“]([^\"»”]{1,360})[\"»”]", source_text or ""):
        text = re.sub(r"\s+", " ", match.group(1)).strip()
        if not text:
            continue
        meta = classify_source_quote(source_text, match.start(), match.end(), text, bible)
        out[normalize_dialog_text(text)] = str(meta.get("quote_type") or "unresolved")
    return out


def _quote_norms_in_text(text: str) -> set[str]:
    out: set[str] = set()
    for match in re.finditer(r"[\"«“]([^\"»”]{1,360})[\"»”]", text or ""):
        quote = re.sub(r"\s+", " ", match.group(1)).strip()
        if quote:
            out.add(normalize_dialog_text(quote))
    return out


def audit_semantic_panels(
    panels: list[dict],
    *,
    source_text: str = "",
    bible: dict | None = None,
) -> dict:
    """Return semantic blockers keyed by panel before any image render."""
    if not _env_on("MANGA_SEMANTIC_QA_GATE", "1"):
        return {"enabled": False, "records": [], "summary": {}, "render_blockers": []}

    spoken_norms = {d["norm"] for d in extract_source_dialogue(source_text, bible)}
    quote_types = _quote_type_by_norm(source_text, bible)
    first_exit = _first_exit_offset(source_text)
    records: list[dict] = []
    blockers: list[dict] = []
    active_time = ""
    previous_source_start: int | None = None
    previous_panel_id = ""

    seen_dialogue: dict[tuple[str, str, str], str] = {}
    last_body_location: dict[str, str] = {}
    for idx, panel in enumerate(panels or []):
        issues: list[str] = []
        pid = _panel_id(panel, idx)
        src = _source_slice(panel, source_text)
        start, end = _panel_span(panel, source_text)
        if start >= 0:
            if previous_source_start is not None and start < previous_source_start:
                issues.append(f"source_order_inversion:{previous_panel_id}->{pid}:{previous_source_start}>{start}")
            previous_source_start = max(previous_source_start, start) if previous_source_start is not None else start
            previous_panel_id = pid
        src_time = _time_signal(src)
        visual = _visual_blob(panel)
        clean_visual = _strip_contract_artifacts(visual)
        visual_time = _time_signal(clean_visual)
        if src_time:
            active_time = src_time
        if visual_time and active_time and visual_time != active_time and not src_time:
            issues.append(f"time_of_day_flip:{active_time}_to_{visual_time}")

        caption = str(panel.get("caption") or "")
        if caption:
            if len(caption) > CAPTION_MAX_CHARS:
                issues.append(f"caption_too_long:{len(caption)}>{CAPTION_MAX_CHARS}")
            if not caption_is_complete(caption):
                issues.append("caption_incomplete")
            if re.search(r"Original outside context|CONTRACT LOCK|NARRATIVE CONTRACT LOCK", caption, re.IGNORECASE):
                issues.append("caption_contains_prompt_artifact")

        if re.search(r"CONTRACT LOCK:.*CONTRACT LOCK:", clean_visual, re.IGNORECASE | re.DOTALL):
            issues.append("prompt_contract_repeated")
        if "Original outside context:" in clean_visual and clean_visual.count("Original outside context:") > 1:
            issues.append("recursive_outside_context")

        body = _body_locations(panel)
        allowed_view = str((panel.get("narrative_contract") or {}).get("allowed_view_mode") or "")
        if body:
            evidence_text = " ".join(p for p in (src, _contract_evidence(panel)) if p)
            for name, macro in body.items():
                previous_macro = last_body_location.get(name)
                if previous_macro and macro != previous_macro and not source_supports_location_change(evidence_text, previous_macro, macro):
                    issues.append(f"location_unbacked_jump:{name}:{previous_macro}->{macro}")
                last_body_location[name] = macro
            macros = set(body.values())
            if "outside" in macros and allowed_view != "through_window" and _has_inside(clean_visual) and _has_window_view(clean_visual):
                issues.append("location_conflict:outside_body_with_window_or_interior_prompt")
            if "inside" in macros and allowed_view != "through_window" and _has_outside(clean_visual) and not _has_window_view(clean_visual) and "outside" not in macros:
                issues.append("location_conflict:inside_body_with_direct_outside_prompt")
            if {"inside", "outside"}.issubset(macros):
                src_low = _fold(src)
                if not any(k in src_low for k in ("telefono", "phone", "dalla porta", "behind the door", "finestra", "window")):
                    issues.append("location_conflict:visible_cast_split_inside_outside_without_source")

        if first_exit >= 0 and start >= 0 and start < first_exit:
            src_low = _fold(src)
            inside_cued = _has_inside(src_low) or any(k in src_low for k in ("door", "porta", "room", "stanza", "bedroom", "camera"))
            getting_up = bool(re.search(r"\b(?:si\s+alz[oò]|alz[oò]\s+di\s+scatto|stood\s+up|got\s+up)\b", src_low, re.IGNORECASE))
            explicit_exit_in_panel = bool(re.search(r"\b(?:usc[ìi]|exited|left\s+the\s+room|left\s+the\s+house)\b", src_low, re.IGNORECASE))
            if not explicit_exit_in_panel and any(macro == "outside" for macro in body.values()) and (inside_cued or getting_up):
                issues.append("pre_exit_location_conflict:outside_before_explicit_exit")
        if re.search(r"\b(?:si\s+alz[oò]\s+di\s+scatto|stood\s+up|got\s+up)\b", src, re.IGNORECASE):
            if any(macro == "outside" for macro in body.values()) and not re.search(r"\b(?:usc[ìi]|exited|left)\b", src, re.IGNORECASE):
                issues.append("pre_exit_location_conflict:getting_up_before_exit")

        visible = {c.lower() for c in _visible_cast(panel)}
        negative_visible = visible.intersection(_negative_visibility_cast(panel))
        for name in sorted(negative_visible):
            issues.append(f"visible_cast_marked_forbidden_or_offscreen:{name}")
        issues.extend(_impact_lock_issues(panel, visible))
        reveal_required = reveal_visibility_requirements(
            panel,
            source_text,
            bible,
            lookahead_panels=(panels or [])[idx + 1:idx + 3],
        )
        for name, reason in reveal_required.items():
            if name.lower() not in visible:
                issues.append(f"reveal_cast_missing:{name}:{reason}")
        issues.extend(_visual_state_owner_issues(panel, bible))
        local_quote_norms = _quote_norms_in_text(src)
        for d in panel.get("dialog") or []:
            text = str(d.get("text") or "")
            norm = normalize_dialog_text(text)
            speaker = str(d.get("character") or "").strip()
            speaker_l = speaker.lower()
            contract_speaker = _contract_speaker_for_text(panel, text)
            if contract_speaker and contract_speaker.lower() not in OFFSCREEN_OK and speaker_l != contract_speaker.lower():
                issues.append(f"dialogue_contract_speaker_mismatch:{speaker}->{contract_speaker}")
            qtype = str(d.get("quote_type") or quote_types.get(norm) or "").strip()
            if qtype and qtype != "spoken_dialogue":
                if not (qtype == "unresolved" and norm in local_quote_norms):
                    issues.append(f"dialogue_false_positive:{qtype}:{text[:60]}")
            elif norm and norm not in spoken_norms and norm in quote_types and quote_types[norm] != "spoken_dialogue":
                if not (quote_types[norm] == "unresolved" and norm in local_quote_norms):
                    issues.append(f"dialogue_false_positive:{quote_types[norm]}:{text[:60]}")
            if speaker_l and speaker_l not in visible and speaker_l not in OFFSCREEN_OK:
                issues.append(f"dialogue_speaker_not_visible:{speaker}")
            if norm and speaker_l:
                did = str(d.get("source_dialogue_id") or "")
                evidence = normalize_dialog_text(str(d.get("evidence_quote") or ""))
                span = f"{start}:{end}"
                key = (norm, speaker_l, did or evidence or span)
                prior = seen_dialogue.get(key)
                if prior:
                    issues.append(f"dialogue_duplicate:{prior}->{pid}:{text[:60]}")
                else:
                    seen_dialogue[key] = pid

        record = {
            "index": idx,
            "panel_id": pid,
            "status": "fail" if issues else "pass",
            "issues": issues,
        }
        records.append(record)
        if issues:
            blockers.append({"index": idx, "panel_id": pid, "issues": issues})

    all_issues = [issue for rec in records for issue in rec["issues"]]
    counts = Counter(issue.split(":", 1)[0] for issue in all_issues)
    summary = {
        "panels": len(panels or []),
        "semantic_failed_panels": len(blockers),
        "semantic_failure_count": len(all_issues),
        "dialogue_failures": sum(v for k, v in counts.items() if k.startswith("dialogue")),
        "location_failures": sum(v for k, v in counts.items() if k.startswith("location") or k.startswith("pre_exit")),
        "time_failures": counts.get("time_of_day_flip", 0),
        "caption_failures": sum(v for k, v in counts.items() if k.startswith("caption")),
        "prompt_contract_failures": counts.get("prompt_contract_repeated", 0) + counts.get("recursive_outside_context", 0),
        "source_order_failures": counts.get("source_order_inversion", 0),
        "visual_state_failures": counts.get("visual_state_owner_mismatch", 0),
    }
    return {
        "enabled": True,
        "records": records,
        "summary": summary,
        "render_blockers": blockers,
    }


def validate_semantic_qa_or_raise(report: dict) -> dict:
    summary = report.get("summary") or {}
    failed = int(summary.get("semantic_failed_panels") or 0)
    blockers = int(summary.get("semantic_failure_count") or 0)
    if failed or blockers:
        raise RuntimeError(
            "Semantic pre-render QA failed: "
            f"failed_panels={failed}, semantic_failures={blockers}"
        )
    return summary
