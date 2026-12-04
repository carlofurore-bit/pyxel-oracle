"""Persistent visual state overlays for manga panels.

Character sheets define the stable identity.  This module tracks story-current
states such as transformations, injuries, and battle damage, then writes them
onto every later visible panel until the source explicitly clears them.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


_OFFSCREEN = {"offscreen parent", "offscreen voice", "narrator", "unknown"}


def _normalize_state_desc(desc: str) -> str:
    text = re.sub(r"\s+", " ", str(desc or "")).strip()
    text = re.sub(
        r"this\s+temporary\s+form\s+overrides\s+the\s+normal\s+outfit/body\s+where\s+they\s+conflict",
        "this story-current form overrides the normal outfit/body where they conflict until the source explicitly changes or clears it",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"this\s+temporary\s+form",
        "this story-current form",
        text,
        flags=re.IGNORECASE,
    )
    return _strip_state_prompt_artifacts(text)


def _strip_state_prompt_artifacts(text: str) -> str:
    """Keep visual state memory free of prompt/QA/environment lock prose."""
    out = str(text or "")
    artifact_patterns = [
        r"\b(?:High-impact|Catastrophic|Violent|Destructive)[^.]{0,80}target lock:[^.]*\.?",
        r"\b(?:CONTRACT|NARRATIVE CONTRACT) LOCK:[^.]*\.?",
        r"\bExterior physical location:[^.]*\.?",
        r"\bInterior physical location:[^.]*\.?",
        r"\bNo bedroom,\s*no room interior,\s*no window-view framing\.?",
        r"\bDo not stage this as[^.]*\.?",
        r"\bRender exact sentence moment:[^.]*\.?",
        r"\bKeep same environment continuity; no relocation without explicit transition\.?",
        r"\bsubject=[^.;]*[.;]?",
        r"\bobject=[^.;]*[.;]?",
        r"\bother visible characters are observers[^.]*\.?",
        r"\bstage this as the focal impact[^.]*\.?",
    ]
    for pattern in artifact_patterns:
        out = re.sub(pattern, " ", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip(" ;.").strip()
    if not out:
        return ""
    pieces = [
        re.sub(r"\s+", " ", piece).strip(" ;")
        for piece in re.split(r"(?<=[.!?])\s+", out)
        if piece.strip(" ;")
    ]
    deduped: list[str] = []
    seen: set[str] = set()
    for piece in pieces:
        key = re.sub(r"[^a-z0-9à-ú]+", "", piece.lower())[:180]
        if key and key not in seen:
            seen.add(key)
            deduped.append(piece)
    return " ".join(deduped).strip()


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9à-ú]+", "", (name or "").strip().lower())


def _surface_pattern(surface: str) -> str:
    escaped = re.escape(surface or "")
    escaped = escaped.replace("\\'", "__APOS__").replace("'", "__APOS__").replace("’", "__APOS__")
    escaped = escaped.replace("__APOS__", r"['’]")
    escaped = re.sub(r"\\\s+", r"\\s+", escaped)
    return rf"(?<![\wÀ-ÖØ-öø-ÿ-]){escaped}(?![\wÀ-ÖØ-öø-ÿ-])"


def _alias_surfaces(bible: dict | None) -> list[tuple[str, str]]:
    surfaces: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        aliases = [primary, primary.replace("-", " ")]
        aliases.extend(str(a or "") for a in (meta or {}).get("aliases") or [])
        for surface in aliases:
            s = re.sub(r"\s+", " ", surface).strip()
            if not s:
                continue
            key = (_name_key(s), primary)
            if key not in seen:
                seen.add(key)
                surfaces.append((s, primary))
    surfaces.sort(key=lambda item: len(item[0]), reverse=True)
    return surfaces


def _source_span(panel: dict[str, Any], source_text: str) -> str:
    try:
        raw_start = panel.get("source_start")
        if raw_start is None:
            raw_start = panel.get("_source_start")
        raw_end = panel.get("source_end")
        if raw_end is None:
            raw_end = panel.get("_source_end")
        start = int(raw_start if raw_start is not None else -1)
        end = int(raw_end if raw_end is not None else -1)
    except (TypeError, ValueError):
        start, end = -1, -1
    if source_text and start >= 0 and end >= start:
        return source_text[start:min(end, len(source_text))]
    return str(panel.get("_source_excerpt") or panel.get("context_slice") or "")


def _panel_text(panel: dict[str, Any], source_text: str) -> str:
    parts = [
        _source_span(panel, source_text),
        str(panel.get("caption") or ""),
        str(panel.get("action") or ""),
        str(panel.get("setting") or ""),
    ]
    contract = panel.get("panel_contract")
    if isinstance(contract, dict):
        parts.append(str(contract.get("primary_action") or ""))
        parts.append(str(contract.get("evidence_quote") or ""))
        for line in contract.get("speaker_lines") or []:
            if isinstance(line, dict):
                parts.append(str(line.get("text") or ""))
                parts.append(str(line.get("evidence_quote") or ""))
    return _strip_state_prompt_artifacts(" ".join(p for p in parts if p))


def _visible_cast(panel: dict[str, Any]) -> list[str]:
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    panel_contract = panel.get("panel_contract") if isinstance(panel.get("panel_contract"), dict) else {}
    raw = (
        payload.get("visible_cast")
        or panel_contract.get("visible_cast")
        or contract.get("visible_cast")
        or panel.get("characters_present")
        or []
    )
    return [
        str(x).strip()
        for x in raw
        if str(x).strip() and str(x).strip().lower() not in _OFFSCREEN
    ]


def _mentioned_characters(text: str, bible: dict | None) -> list[str]:
    found: list[str] = []
    for surface, primary in _alias_surfaces(bible):
        if primary in found:
            continue
        if re.search(_surface_pattern(surface), text or "", re.IGNORECASE):
            found.append(primary)
    return found


def _mentioned_visible_names(text: str, visible: list[str]) -> list[str]:
    found: list[str] = []
    for name in visible:
        clean = str(name or "").strip()
        if not clean or clean in found:
            continue
        surfaces = [clean, clean.replace("-", " ")]
        for surface in surfaces:
            if surface and re.search(_surface_pattern(surface), text or "", re.IGNORECASE):
                found.append(clean)
                break
    return found


def _has_transform_cue(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:trasform[a-zà-ú]*|metamorf[a-zà-ú]*|forma|form|transformed|transformation|"
            r"chimera|creatura|creature|ibrid[ao]|hybrid|met[aà]|half|ali|wings|coda|tail|"
            r"corna|horns|zampe|claws|artigli)\b",
            text or "",
            re.IGNORECASE,
        )
    )


def _is_non_body_transformation(text: str) -> bool:
    sentence = _sentence_with_cue(text, r"\b(?:trasform[a-zà-ú]*|transformed|transformation)\b")
    if not sentence:
        return False
    physical = re.search(
        r"\b(?:corpo|body|forma|form|creatura|creature|chimera|ibrid[ao]|hybrid|met[aà]|half|"
        r"ali|wings|coda|tail|corna|horns|zampe|claws|artigli|braccio|arm|mano|hand|"
        r"pelle|skin|volto|face|occhi|eyes)\b",
        sentence,
        re.IGNORECASE,
    )
    if physical:
        return False
    non_body = re.search(
        r"\b(?:lacrim[a-zà-ú]*|tear(?:s)?|risat[a-zà-ú]*|laugh(?:ter)?|sorris[a-zà-ú]*|smile|"
        r"voce|voice|tono|tone|parol[a-zà-ú]*|words|sguardo|gaze|espression[a-zà-ú]*|"
        r"paura|fear|rabbia|anger|dolore|pain|silenzio|silence)\b",
        sentence,
        re.IGNORECASE,
    )
    return bool(non_body)


def _has_form_clear_cue(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:torn[oòa]\s+normal[ea]|ritorn[oòa]\s+normal[ea]|normal form|back to normal|"
            r"forma\s+normal[ea]|si\s+separ[oò]|separated|fusione\s+si\s+sciolse|"
            r"trasformazione\s+fin[iì]|transformation ended|"
            r"senza\s+(?:pi[uù]\s+)?(?:ali|wings|coda|tail|corna|horns|artigli|claws))\b",
            text or "",
            re.IGNORECASE,
        )
    )


def _sentence_with_cue(text: str, pattern: str) -> str:
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        if re.search(pattern, sentence, re.IGNORECASE):
            return re.sub(r"\s+", " ", sentence).strip()
    return re.sub(r"\s+", " ", text or "").strip()


def _transformation_description(name: str, panel: dict[str, Any], text: str, bible: dict | None) -> str:
    active = panel.get("active_form_locks")
    if not isinstance(active, dict):
        payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
        active = payload.get("active_form_locks") if isinstance(payload.get("active_form_locks"), dict) else {}
    desc = str((active or {}).get(name) or "").strip()
    if desc:
        return _normalize_state_desc(desc)

    meta = ((bible or {}).get("characters") or {}).get(name) or {}
    transforms = meta.get("transformations") or {}
    if isinstance(transforms, dict):
        for state, data in transforms.items():
            blob = " ".join(
                str(x or "")
                for x in (
                    state,
                    data.get("trigger") if isinstance(data, dict) else "",
                    data.get("visual") if isinstance(data, dict) else data,
                    data.get("appearance") if isinstance(data, dict) else "",
                )
            )
            if blob and any(w in text.lower() for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]{5,}", blob.lower())[:6]):
                return _normalize_state_desc(blob)[:420]
    elif isinstance(transforms, list):
        for data in transforms:
            if not isinstance(data, dict):
                continue
            blob = " ".join(str(data.get(k) or "") for k in ("form_name", "appearance", "visual", "trigger_evidence"))
            if blob and any(w in text.lower() for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]{5,}", blob.lower())[:6]):
                return _normalize_state_desc(blob)[:420]

    if _has_transform_cue(text):
        sentence = _sentence_with_cue(
            text,
            r"\b(?:chimera|creatura|ibrid[ao]|hybrid|met[aà]|half|ali|wings|trasform)\b",
        )
        if sentence:
            return _normalize_state_desc(
                sentence[:360]
                + "; this story-current form overrides normal outfit/body where they conflict; preserve the named character's face identity"
            )
    return ""


def _transformation_targets(panel: dict[str, Any], text: str, bible: dict | None) -> list[str]:
    active = panel.get("active_form_locks")
    if not isinstance(active, dict):
        payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
        active = payload.get("active_form_locks") if isinstance(payload.get("active_form_locks"), dict) else {}
    targets = [str(name).strip() for name in (active or {}).keys() if str(name).strip()]
    if targets:
        return targets

    visible = _visible_cast(panel)
    cue_sentence = _sentence_with_cue(
        text,
        r"\b(?:chimera|creatura|ibrid[ao]|hybrid|met[aà]|half|ali|wings|trasform|"
        r"braccio|arm|mano|hand|artigli|claws|coda|tail|corna|horns)\b",
    )
    cue_mentioned_all = _mentioned_characters(cue_sentence, bible)
    mentioned = [name for name in cue_mentioned_all if name in visible]
    if mentioned:
        return mentioned
    if cue_mentioned_all:
        return []
    if len(visible) == 1 and _has_transform_cue(text):
        return visible
    return []


def _injury_cue(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:ferit[oaie]|colpit[oaie]|trafitt[oaie]|trapass[a-zà-ú]*|tagli[oa]|taglio|"
            r"fendente|lama|spada|sword|blade|stabbed|cut|wound(?:ed)?|injur(?:y|ed)|"
            r"bleed(?:ing)?|sanguin[a-zà-ú]*|senza\s+fiato|dolore|pain)\b",
            text or "",
            re.IGNORECASE,
        )
    )


def _environmental_cut_not_character_injury(text: str) -> bool:
    sentence = _sentence_with_cue(
        text,
        r"\b(?:fendente|fendette|fendere|cut|split|cleave|squarci[aò]|squarciate)\b",
    )
    if not sentence:
        return False
    if re.search(
        r"\b(?:nuvol[ae]|clouds?|cielo|sky|tenebr[ae]|darkness|aria|air|luce|light|orizzonte|horizon)\b",
        sentence,
        re.IGNORECASE,
    ) and not re.search(
        r"\b(?:ferit[oaie]|colpit[oaie]|trafitt[oaie]|trapass|sanguin|blood|wound|injur|stabbed)\b",
        sentence,
        re.IGNORECASE,
    ):
        return True
    return False


def _injury_clear_cue(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:guar[iì]|guarit[oaie]|ferita\s+chius[ae]|wound\s+closed|healed|recovered|"
            r"senza\s+(?:ferite|dolore|sangue|tagli)|no\s+longer\s+(?:wounded|bleeding))\b",
            text or "",
            re.IGNORECASE,
        )
    )


def _injury_targets(panel: dict[str, Any], text: str, bible: dict | None) -> list[str]:
    visible = _visible_cast(panel)
    cue_sentence = _sentence_with_cue(
        text,
        r"\b(?:ferit[oaie]?|colpit[oaie]?|trafitt[oaie]?|trapass[a-zà-ú]*|tagli[oa]?|"
        r"fendente|lama|spada|stabbed|struck|blade|wound|injur|bleed|sanguin|dolore|pain)\b",
    )
    cue_mentioned_all = _mentioned_characters(cue_sentence, bible)
    cue_mentioned_visible = [name for name in cue_mentioned_all if name in visible]
    if not cue_mentioned_visible:
        cue_mentioned_visible = _mentioned_visible_names(cue_sentence, visible)
    if cue_mentioned_all and not cue_mentioned_visible:
        return []
    mentioned = (
        cue_mentioned_visible
        or [name for name in _mentioned_characters(text, bible) if name in visible]
        or _mentioned_visible_names(text, visible)
    )
    if mentioned:
        victims = [
            name for name in mentioned
            if re.search(rf"{_surface_pattern(name)}[^.?!]{{0,120}}\b(?:fu|viene|venne|was)\s+(?:colpit|trafitt|stabbed|struck)", text, re.IGNORECASE)
            or re.search(rf"\b(?:colp[iì]|trafisse|stabbed|struck)[^.?!]{{0,120}}{_surface_pattern(name)}", text, re.IGNORECASE)
        ]
        if victims:
            return victims
        if len(mentioned) == 1:
            return mentioned
    if len(visible) == 1:
        return visible
    return []


def _injury_description(text: str, target_name: str = "") -> str:
    sentence = _sentence_with_cue(
        text,
        r"\b(?:ferit[oaie]?|colpit[oaie]?|trafitt[oaie]?|trapass[a-zà-ú]*|tagli[oa]?|"
        r"fendente|lama|spada|stabbed|struck|blade|wound|injur|bleed|sanguin|dolore|pain)\b",
    )
    if not sentence:
        base = "visible battle injury and torn/damaged clothing from the earlier hit"
    else:
        low = sentence.lower()
        details: list[str] = []
        if any(k in low for k in ("spalla", "shoulder")):
            details.append("shoulder wound")
        if any(k in low for k in ("braccio", "arm")):
            details.append("arm wound")
        if any(k in low for k in ("petto", "chest", "torso")):
            details.append("torso wound")
        if any(k in low for k in ("sangue", "blood", "sanguin")):
            details.append("dark red marks / bleeding")
        if any(k in low for k in ("senza fiato", "fiato corto", "breathless")):
            details.append("breathless, weakened posture")
        if any(k in low for k in ("taglio", "cut")):
            details.append("visible cut")
        if any(k in low for k in ("trafitt", "trapass", "stabbed", "impal")):
            details.append("piercing/stabbing injury")
        if target_name:
            base = f"{target_name}: visible battle damage"
            if details:
                base += " (" + ", ".join(dict.fromkeys(details)) + ")"
        else:
            base = sentence[:180]
    desc = base[:260]
    low = desc.lower()
    if not any(k in low for k in ("same", "stesso", "consistent", "persist")):
        desc += "; persist this visible wound/battle damage consistently in later panels until healed"
    return desc


def _append_unique(items: list[str], value: str) -> None:
    key = re.sub(r"[^a-z0-9à-ú]+", "", value.lower())[:160]
    existing = {re.sub(r"[^a-z0-9à-ú]+", "", item.lower())[:160] for item in items}
    if key and key not in existing:
        items.append(value)


def apply_visual_state_ledger(
    panels: list[dict[str, Any]],
    source_text: str = "",
    bible: dict | None = None,
    *,
    mutate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Attach persistent form/injury overlays to every visible character panel."""
    out = panels if mutate else [deepcopy(p) for p in panels or []]
    active_forms: dict[str, str] = {}
    active_injuries: dict[str, list[str]] = {}
    form_started = 0
    form_carried = 0
    injuries_started = 0
    injuries_carried = 0
    cleared = 0

    for panel in out:
        text = _panel_text(panel, source_text)
        visible = _visible_cast(panel)
        if not visible:
            continue

        form_clear = _has_form_clear_cue(text)
        injury_clear = _injury_clear_cue(text)

        if form_clear:
            mentioned = _mentioned_characters(text, bible) or visible
            for name in mentioned:
                if active_forms.pop(name, None) is not None:
                    cleared += 1

        if injury_clear:
            mentioned = _mentioned_characters(text, bible) or visible
            for name in mentioned:
                if active_injuries.pop(name, None) is not None:
                    cleared += 1

        if not form_clear and _has_transform_cue(text) and not _is_non_body_transformation(text):
            for name in _transformation_targets(panel, text, bible):
                if name not in visible:
                    continue
                desc = _transformation_description(name, panel, text, bible)
                if desc:
                    if active_forms.get(name) != desc:
                        form_started += 1
                    active_forms[name] = desc

        if not injury_clear and _injury_cue(text) and not _environmental_cut_not_character_injury(text):
            for name in _injury_targets(panel, text, bible):
                if name not in visible:
                    continue
                desc = _injury_description(text, name)
                injuries = active_injuries.setdefault(name, [])
                before = len(injuries)
                _append_unique(injuries, desc)
                if len(injuries) > before:
                    injuries_started += 1

        visual_states: dict[str, dict[str, Any]] = {}
        active_form_locks = {
            str(name).strip(): _normalize_state_desc(desc)
            for name, desc in dict(panel.get("active_form_locks") or {}).items()
            if str(name).strip()
        }
        for name in visible:
            state: dict[str, Any] = {}
            if name in active_forms:
                state["form"] = active_forms[name]
                active_form_locks[name] = active_forms[name]
                if not panel.get("active_form_locks") or name not in (panel.get("active_form_locks") or {}):
                    form_carried += 1
            if active_injuries.get(name):
                state["injuries"] = list(active_injuries[name])
                injuries_carried += 1
            if state:
                visual_states[name] = state

        if active_form_locks:
            panel["active_form_locks"] = active_form_locks
        if visual_states:
            panel["visual_state_locks"] = visual_states
            payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
            payload["visual_state_locks"] = visual_states
            if active_form_locks:
                payload["active_form_locks"] = active_form_locks
            panel["lettering_payload"] = payload
            states = dict(panel.get("character_states") or {})
            for name, state in visual_states.items():
                if state.get("form"):
                    states[name] = "transformed"
                elif state.get("injuries"):
                    states[name] = "injured"
            panel["character_states"] = states
        else:
            panel.pop("visual_state_locks", None)
            panel.pop("active_form_locks", None)
            payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
            if payload:
                payload.pop("visual_state_locks", None)
                payload.pop("active_form_locks", None)
                panel["lettering_payload"] = payload

    return out, {
        "panels": len(out),
        "forms_started": form_started,
        "forms_carried": form_carried,
        "injuries_started": injuries_started,
        "injuries_carried": injuries_carried,
        "states_cleared": cleared,
        "characters_with_active_forms_at_end": sorted(active_forms),
        "characters_with_active_injuries_at_end": sorted(active_injuries),
    }
