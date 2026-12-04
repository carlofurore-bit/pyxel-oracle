"""Source-backed targeting for catastrophic descending events.

This guard is intentionally generic: when the text describes a massive object
descending from the sky, nearby source evidence often identifies the character
who looks up, fears it, or is framed as the enemy target.  The image prompt must
make that target relationship explicit, otherwise low-cost renderers tend to
place the nearest protagonist directly under the object.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


_DESCENT_RE = re.compile(
    r"\b(?:meteor|meteora|asteroid|asteroide|comet|cometa|masso|boulder|block|blocco|"
    r"projectile|proiettile)[^.?!]{0,220}\b(?:fall|falls|falling|descend|descends|"
    r"descending|cad[ea]|scend[ea]|discend\w*|precipit[aò]|piomb[aò]|abbatt\w*)",
    re.IGNORECASE,
)
_CATASTROPHE_RE = re.compile(
    r"\b(?:gigantic|gigantesc[oa]|enorm[eo]|colossal|colossale|moon|luna|catastroph|"
    r"catastrof|apocali|giudizio\s+universale|divina|divine|sky|cielo)\b",
    re.IGNORECASE,
)
_TARGET_CUE_RE = re.compile(
    r"\b(?:alz[oò]\s+lo\s+sguardo|look(?:ed|s)?\s+up|comprese|realized|sussurr[oò]|"
    r"whisper(?:ed|s)?|timore|fear|terror|nemic[io]|enemy|enemies)\b",
    re.IGNORECASE,
)
_VIOLENT_EVENT_RE = re.compile(
    r"\b(?:explosion|blast|detonation|projectile|beam|lightning|blade|sword|spear|"
    r"stab(?:bed|s|bing)?|pierc(?:e|es|ed|ing)|impal(?:e|es|ed|ing)|crush(?:es|ed|ing)?|"
    r"shatter(?:s|ed|ing)?|tear(?:s|ing)?\s+open|falling\s+weapon|"
    r"esplos(?:e|ero|ione|ioni)|proiettile|raggio|fulmine|lama|spada|lancia|"
    r"pugnal|trafiss|perfor|impal|schiacci|frantum|squarci|fendente)\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_SCALE_RE = re.compile(
    r"\b(?:catastroph|catastrof|apocali|destruction|destroy(?:s|ed|ing)?|"
    r"distruzione|distrugg|giudizio\s+universale|violenza\s+divina|divine\s+violence|"
    r"colossal|colossale|gigantic|gigantesc[oa]|moon|luna)\b",
    re.IGNORECASE,
)
_MELEE_ONLY_RE = re.compile(
    r"\b(?:punch|kick|pugno|calcio)\b",
    re.IGNORECASE,
)
_VIOLENT_TARGET_CUE_RE = re.compile(
    r"\b(?:toward|towards|against|onto|at|into|target(?:s|ed)?|hit(?:s)?|strike(?:s)?|"
    r"stab(?:s|bed)?|pierc(?:es|ed)?|impal(?:es|ed)?|crush(?:es|ed)?|"
    r"verso|contro|addosso|su|bersagli|colp|trafiss|perfor|impal|schiacci)\b",
    re.IGNORECASE,
)
_EVENT_LOCK_TEXT_RE = re.compile(
    r"\b(?:Catastrophic descending-object target lock|High-impact event target lock):\s*.*?(?=\s+(?:Render|Separate|Active|subject=|object=)|$)",
    re.IGNORECASE | re.DOTALL,
)
_FIXED_EVENT_LOCK_SENTENCE_RE = re.compile(
    r"\bCatastrophic descending-object target lock:\s*the massive falling object descends toward/above\s+[^.;]+;\s*"
    r"other visible characters are observers outside the impact path,\s*not the target\.\s*"
    r"|\bHigh-impact event target lock:\s*the destructive non-melee event is aimed at/affects\s+[^.;]+;\s*"
    r"stage this as the focal impact,\s*not as calm front-facing posing\.\s*",
    re.IGNORECASE,
)
_CATASTROPHIC_LOCK_TEXT_RE = re.compile(
    r"\bCatastrophic descending-object target lock:\s*.*?(?=\s+(?:Render|Separate|Active|subject=|object=|High-impact)|$)",
    re.IGNORECASE | re.DOTALL,
)
_VIOLENT_LOCK_TEXT_RE = re.compile(
    r"\bHigh-impact event target lock:\s*.*?(?=\s+(?:Render|Separate|Active|subject=|object=|Catastrophic)|$)",
    re.IGNORECASE | re.DOTALL,
)
_ANOMALOUS_VIOLENCE_RE = re.compile(
    r"\b(?:spada|sword|blade|lama|fendente|stab(?:bed|s|bing)?|pugnal|"
    r"trafiss|trapass|impal(?:e|es|ed|ing)|perfor)\b",
    re.IGNORECASE,
)
_DIRECT_VICTIM_VERB_RE = re.compile(
    r"\b(?:hit(?:s)?|strike(?:s)?|struck|stab(?:s|bed)?|pierc(?:es|ed)?|"
    r"impal(?:es|ed)?|crush(?:es|ed)?|colp\w*|trafiss\w*|perfor\w*|"
    r"impal\w*|schiacci\w*)\s*$",
    re.IGNORECASE,
)


def _surface_pattern(surface: str) -> str:
    escaped = re.escape(surface or "")
    escaped = escaped.replace("\\'", "__APOS__").replace("'", "__APOS__").replace("’", "__APOS__")
    escaped = escaped.replace("__APOS__", r"['’]")
    escaped = re.sub(r"\\\s+", r"\\s+", escaped)
    return rf"(?<![\wÀ-ÖØ-öø-ÿ-]){escaped}(?![\wÀ-ÖØ-öø-ÿ-])"


def _aliases(bible: dict | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        for surface in [primary, primary.replace("-", " "), *[str(a or "") for a in (meta or {}).get("aliases") or []]]:
            surface = re.sub(r"\s+", " ", surface).strip()
            if not surface:
                continue
            key = (surface.lower(), primary)
            if key not in seen:
                seen.add(key)
                out.append((surface, primary))
    return sorted(out, key=lambda item: len(item[0]), reverse=True)


def _panel_source(panel: dict, source_text: str, *, pad_after: int = 900, pad_before: int = 120) -> str:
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
    if source_text and start >= 0 and end >= start:
        return source_text[max(0, start - pad_before):min(len(source_text), end + pad_after)]
    return " ".join(str(panel.get(k) or "") for k in ("_source_excerpt", "context_slice", "caption", "action"))


def _panel_local_event_blob(panel: dict, source_text: str) -> str:
    core = _panel_source(panel, source_text, pad_after=0, pad_before=0)
    if source_text and core:
        fields = " ".join(str(panel.get(k) or "") for k in ("caption",) if panel.get(k))
        return f"{core} {fields}".strip()
    fields = " ".join(
        str(panel.get(k) or "")
        for k in ("_source_excerpt", "context_slice", "caption")
        if panel.get(k)
    )
    return fields.strip()


def _clear_stale_event_lock(panel: dict) -> None:
    panel.pop("catastrophic_event_lock", None)
    panel.pop("violent_event_lock", None)
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    payload.pop("impact_target_summary", None)
    payload.pop("violent_event_summary", None)
    if payload:
        panel["lettering_payload"] = payload
    action = str(panel.get("action") or "")
    if action:
        panel["action"] = _strip_event_lock_text(action)
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            continue
        locks = [
            str(x)
            for x in (contract.get("hard_prompt_locks") or [])
            if not str(x).startswith(("Catastrophic descending-object target lock:", "High-impact event target lock:"))
        ]
        contract["hard_prompt_locks"] = locks
        panel[key] = contract


def _remove_lock_prefix(panel: dict, prefix: str, pattern: re.Pattern[str]) -> None:
    action = str(panel.get("action") or "")
    if action:
        panel["action"] = _strip_event_lock_text(pattern.sub("", action))
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            continue
        contract["hard_prompt_locks"] = [
            str(x)
            for x in (contract.get("hard_prompt_locks") or [])
            if not str(x).startswith(prefix)
        ]
        panel[key] = contract


def _strip_event_lock_text(text: str) -> str:
    out = _FIXED_EVENT_LOCK_SENTENCE_RE.sub("", str(text or ""))
    out = _EVENT_LOCK_TEXT_RE.sub("", out)
    return re.sub(r"\s+", " ", out).strip(" .")


def _is_catastrophic_descent(text: str) -> bool:
    return bool(_DESCENT_RE.search(text or "") and _CATASTROPHE_RE.search(text or ""))


def _catastrophic_action_from_source(text: str, target: str) -> str:
    if target and re.search(r"\b(?:abbatt|crash|strike|schiacci|crush|resist|oppose|oppor|trem)\w*", text or "", re.IGNORECASE):
        return (
            f"Massive descending object crashes down toward {target}; "
            f"{target} is the focal impact/resistance point under the force."
        )
    if target:
        return f"Massive descending object descends toward/above {target}; other visible cast only observe from outside the impact path."
    return "Massive descending object dominates the panel; show the catastrophic descent as the focal action."


def _is_violent_non_melee_event(text: str) -> bool:
    blob = text or ""
    if _VIOLENT_EVENT_RE.search(blob):
        return True
    return bool(_DESTRUCTIVE_SCALE_RE.search(blob) and not _MELEE_ONLY_RE.search(blob))


def _is_anomalous_violent_event(text: str) -> bool:
    return bool(_ANOMALOUS_VIOLENCE_RE.search(text or ""))


def _find_descent_target(text: str, bible: dict | None) -> str:
    # Prefer explicit impact grammar ("the mass fell/descended/struck onto X")
    # over later reaction cues.  A nearby protagonist thanking someone must not
    # become the target of a catastrophic object that the source says hits a
    # different character.
    for surface, primary in _aliases(bible):
        for match in re.finditer(_surface_pattern(surface), text or "", re.IGNORECASE):
            before = text[max(0, match.start() - 220):match.start()]
            if re.search(
                r"\b(?:si\s+abbatt\w*|abbatt[eé]|cad\w*|fall(?:s|ing|en)?|descend\w*|"
                r"scend\w*|discend\w*|piomb\w*|crash(?:es|ed|ing)?|strike(?:s|ing|uck)?)"
                r"[^.?!]{0,180}\b(?:su|onto|on|against|addosso|contro|verso)\s*$",
                before,
                re.IGNORECASE,
            ):
                return primary
    best: tuple[int, str] | None = None
    for surface, primary in _aliases(bible):
        for match in re.finditer(_surface_pattern(surface), text or "", re.IGNORECASE):
            window = text[match.start():min(len(text), match.end() + 180)]
            if not _TARGET_CUE_RE.search(window):
                continue
            score = match.start()
            if best is None or score < best[0]:
                best = (score, primary)
    return best[1] if best else ""


def _find_violent_target(text: str, bible: dict | None) -> str:
    best: tuple[int, str] | None = None
    for surface, primary in _aliases(bible):
        for match in re.finditer(_surface_pattern(surface), text or "", re.IGNORECASE):
            before = text[max(0, match.start() - 120):match.start()]
            # Keep target cues inside the current sentence/clause.  Loose
            # prepositions from a previous sentence must not retarget the
            # impact to a later bystander.
            same_sentence = re.split(r"[.!?;:\n]", before)[-1]
            cue_tail = same_sentence[-80:]
            score_bonus = 0
            if _DIRECT_VICTIM_VERB_RE.search(cue_tail):
                score_bonus -= 600
            elif _VIOLENT_TARGET_CUE_RE.search(cue_tail):
                score_bonus -= 300
            if score_bonus == 0:
                continue
            score = match.start() + score_bonus
            if best is None or score < best[0]:
                best = (score, primary)
    return best[1] if best else ""


def _body_location_like(panel: dict, target: str) -> dict[str, str]:
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        body = contract.get("body_location_by_character") if isinstance(contract, dict) else {}
        if isinstance(body, dict):
            for loc in body.values():
                if isinstance(loc, dict) and loc.get("macro_env"):
                    return dict(loc)
    return {"macro_env": "outside", "micro_env": "battlefield"}


def _remove_target_from_negative_visibility(panel: dict, target: str) -> None:
    if not target:
        return
    for key in ("forbidden_characters", "forbidden_cast", "offscreen_only_cast"):
        values = [str(c).strip() for c in (panel.get(key) or []) if str(c).strip()]
        if values:
            panel[key] = [c for c in values if c != target]
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    if isinstance(payload, dict):
        for key in ("forbidden_cast", "offscreen_only_cast"):
            values = [str(c).strip() for c in (payload.get(key) or []) if str(c).strip()]
            if values:
                payload[key] = [c for c in values if c != target]
        panel["lettering_payload"] = payload
    stale_prefixes = (
        f"{target} is offscreen",
        f"{target} is a written_reference",
        f"{target} is passive",
    )
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            continue
        for list_key in ("forbidden_cast", "offscreen_only_cast"):
            values = [str(c).strip() for c in (contract.get(list_key) or []) if str(c).strip()]
            if values:
                contract[list_key] = [c for c in values if c != target]
        locks = [
            str(x)
            for x in (contract.get("hard_prompt_locks") or [])
            if not str(x).startswith(stale_prefixes)
        ]
        contract["hard_prompt_locks"] = locks
        panel[key] = contract


def apply_impact_event_guard(
    panels: list[dict[str, Any]],
    source_text: str = "",
    bible: dict | None = None,
    *,
    mutate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    out = panels if mutate else [deepcopy(p) for p in panels or []]
    repaired = 0
    mega_events = 0
    violent_events = 0
    violent_locks = 0
    for panel in out:
        local_blob = _panel_local_event_blob(panel, source_text)
        catastrophic_descent = _is_catastrophic_descent(local_blob)
        violent_event = _is_violent_non_melee_event(local_blob)
        anomalous_violence = bool(violent_event and _is_anomalous_violent_event(local_blob))
        if catastrophic_descent:
            violent_event = False
        if catastrophic_descent:
            _remove_lock_prefix(panel, "Catastrophic descending-object target lock:", _CATASTROPHIC_LOCK_TEXT_RE)
        if violent_event:
            _remove_lock_prefix(panel, "High-impact event target lock:", _VIOLENT_LOCK_TEXT_RE)
        if not catastrophic_descent:
            panel.pop("catastrophic_event_lock", None)
            payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
            if payload:
                payload.pop("impact_target_summary", None)
                panel["lettering_payload"] = payload
            _remove_lock_prefix(panel, "Catastrophic descending-object target lock:", _CATASTROPHIC_LOCK_TEXT_RE)
        if not violent_event:
            panel.pop("violent_event_lock", None)
            panel.pop("anomalous_event_lock", None)
            payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
            if payload:
                payload.pop("violent_event_summary", None)
                panel["lettering_payload"] = payload
            _remove_lock_prefix(panel, "High-impact event target lock:", _VIOLENT_LOCK_TEXT_RE)
        if not catastrophic_descent and not violent_event:
            if source_text:
                _clear_stale_event_lock(panel)
            continue
        blob = _panel_source(panel, source_text)
        target = _find_descent_target(blob, bible) if catastrophic_descent else ""
        if not target and violent_event:
            target = _find_violent_target(blob, bible)
        if catastrophic_descent:
            mega_events += 1
            panel["spectacle_score"] = max(float(panel.get("spectacle_score") or 0), 0.92)
            panel["layout_importance"] = "splash"
            panel["layout_role"] = "mega_splash"
            panel["render_quality_hint"] = panel.get("render_quality_hint") or "gpt-image-2-high"
            panel["catastrophic_event_lock"] = {
                "type": "descending_massive_object",
                "target": target or None,
                "source": "nearby_source_target_cue" if target else "catastrophic_descent_only",
            }
        elif violent_event:
            violent_events += 1
            panel["spectacle_score"] = max(float(panel.get("spectacle_score") or 0), 0.72)
            if str(panel.get("layout_importance") or "").lower() not in {"splash", "small_insert"}:
                panel["layout_importance"] = "wide"
            panel["layout_role"] = "anomalous_impact" if anomalous_violence else (panel.get("layout_role") or "violent_event")
            if anomalous_violence:
                panel["anomalous_event_lock"] = {
                    "type": "impalement_or_blade_impact",
                    "layout_policy": "dominant wide panel unless explicitly upgraded",
                }
            panel["violent_event_lock"] = {
                "type": "high_impact_non_melee_violence",
                "target": target or None,
                "source": "nearby_source_target_cue" if target else "violent_event_only",
            }
        if not target:
            continue
        _remove_target_from_negative_visibility(panel, target)
        chars = [str(c).strip() for c in (panel.get("characters_present") or []) if str(c).strip()]
        if target not in chars:
            chars.insert(0, target)
            panel["characters_present"] = chars
        action = str(panel.get("action") or panel.get("caption") or "").strip()
        if catastrophic_descent:
            lock = (
                f"Catastrophic descending-object target lock: the massive falling object descends toward/above {target}; "
                "other visible characters are observers outside the impact path, not the target."
            )
        else:
            lock = (
                f"High-impact event target lock: the destructive non-melee event is aimed at/affects {target}; "
                "stage this as the focal impact, not as calm front-facing posing."
            )
        action = _strip_event_lock_text(action)
        if catastrophic_descent and not _DESCENT_RE.search(action or ""):
            action = _catastrophic_action_from_source(local_blob, target)
        if lock not in action:
            panel["action"] = f"{lock} {action}".strip()
        for key in ("narrative_contract", "panel_contract"):
            contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
            if not isinstance(contract, dict):
                contract = {}
            visible = [str(c).strip() for c in (contract.get("visible_cast") or chars) if str(c).strip()]
            if target not in visible:
                visible.insert(0, target)
            contract["visible_cast"] = visible
            contract["listener_or_target"] = target
            contract["primary_action"] = panel["action"]
            body = contract.get("body_location_by_character") if isinstance(contract.get("body_location_by_character"), dict) else {}
            body = dict(body)
            body.setdefault(target, _body_location_like(panel, target))
            contract["body_location_by_character"] = body
            locks = list(contract.get("hard_prompt_locks") or [])
            locks.append(lock)
            contract["hard_prompt_locks"] = list(dict.fromkeys(locks))
            panel[key] = contract
        payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
        visible = [str(c).strip() for c in (payload.get("visible_cast") or chars) if str(c).strip()]
        if target not in visible:
            visible.insert(0, target)
        payload["visible_cast"] = visible
        payload["dialogue_owner_summary"] = payload.get("dialogue_owner_summary") or "no spoken dialogue"
        if catastrophic_descent:
            payload["impact_target_summary"] = f"massive falling object targets {target}; other cast observes"
        else:
            payload["violent_event_summary"] = f"destructive non-melee event affects {target}; stage as high-impact action"
        panel["lettering_payload"] = payload
        if catastrophic_descent:
            repaired += 1
        else:
            violent_locks += 1
    return out, {
        "enabled": True,
        "mega_events_detected": mega_events,
        "target_locks_applied": repaired,
        "violent_events_detected": violent_events,
        "violent_event_locks_applied": violent_locks,
    }
