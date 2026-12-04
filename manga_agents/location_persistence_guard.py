"""Deterministic body-location persistence for manga panel contracts.

This pass is deliberately story-agnostic.  It keeps each visible character in
their last known physical location until the source text provides evidence for
a move or a new physical location.  Prompt prose, captions, and generated
settings are not allowed to create one-panel interior/exterior jumps.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


_INSIDE_MICROS = {
    "bedroom",
    "house_room",
    "house_interior",
    "interior",
    "room",
    "classroom",
    "school_interior",
    "hallway",
    "corridor",
    "kitchen",
    "bathroom",
    "window_area",
    "washing_machine_area",
}

_OUTSIDE_MICROS = {
    "city_exterior",
    "street",
    "road",
    "battlefield",
    "field",
    "courtyard",
    "rooftop",
    "sky",
    "forest",
    "outdoor",
    "exterior",
}

_INSIDE_RE = re.compile(
    r"\b(?:inside|indoors?|interior|room|bedroom|house|home|classroom|school|"
    r"hallway|corridor|kitchen|bathroom|window|"
    r"intern[oa]|dentro|stanza|camera|casa|scuola|classe|corridoio|cucina|"
    r"bagno|finestra|politecnico)\b",
    re.IGNORECASE,
)

_OUTSIDE_RE = re.compile(
    r"\b(?:outside|outdoors?|exterior|street|road|battlefield|field|courtyard|"
    r"rooftop|sky|forest|city|square|"
    r"fuori|estern[oa]|strada|campo|battaglia|cortile|tetto|cielo|foresta|"
    r"citt[àa]|piazza)\b",
    re.IGNORECASE,
)

_EXIT_RE = re.compile(
    r"\b(?:exit(?:s|ed|ing)?|leave(?:s|ing)?|left|go(?:es|ing)?\s+outside|"
    r"step(?:s|ped|ping)?\s+out|walk(?:s|ed|ing)?\s+out|run(?:s|ning)?\s+out|"
    r"open(?:s|ed|ing)?\s+(?:the\s+)?door.{0,80}?(?:exit|leave|left|outside)|"
    r"usc[ìiòo]|uscire|usciva|esce|uscendo|lasci[òo]\s+(?:la\s+)?(?:casa|stanza|camera)|"
    r"and[òo]\s+fuori|corse\s+fuori|si\s+precipit[òo]\s+fuori|"
    r"apr[ìi]\s+(?:la\s+)?porta.{0,80}?\busc[ìiòo])\b",
    re.IGNORECASE,
)

_ENTER_RE = re.compile(
    r"\b(?:enter(?:s|ed|ing)?|go(?:es|ing)?\s+inside|came\s+inside|come(?:s)?\s+inside|"
    r"step(?:s|ped|ping)?\s+(?:in|inside|into)|walk(?:s|ed|ing)?\s+(?:in|inside|into)|"
    r"return(?:s|ed|ing)?\s+(?:inside|home)|"
    r"entr[òo]|entra|entrare|entrando|rientr[òo]|rientra|rientrare|"
    r"torn[òo]\s+(?:dentro|in\s+casa|a\s+casa)|and[òo]\s+(?:dentro|in\s+casa|a\s+casa)|"
    r"varc[òo]\s+(?:la\s+)?soglia)\b",
    re.IGNORECASE,
)

_WINDOW_VIEW_RE = re.compile(
    r"\b(?:through\s+(?:the\s+)?window|through\s+glass|from\s+(?:the\s+)?window|"
    r"out\s+(?:of|the)\s+window|oltre\s+il\s+vetro|attraverso\s+(?:la\s+)?finestra|"
    r"dalla\s+finestra|alla\s+finestra|fuori\s+dalla\s+finestra)\b",
    re.IGNORECASE,
)

_EXPLICIT_OUTSIDE_PLACE_RE = re.compile(
    r"\b(?:outside\s+(?:the\s+)?(?:house|room|building|school)|out\s+of\s+(?:the\s+)?(?:house|room|building|school)|"
    r"fuori\s+(?:da|dalla|dalla\s+)?(?:casa|stanza|camera|scuola|edificio)|all['’]esterno)\b",
    re.IGNORECASE,
)

_EXPLICIT_INSIDE_PLACE_RE = re.compile(
    r"\b(?:inside\s+(?:the\s+)?(?:house|room|building|school)|in\s+(?:the\s+)?(?:house|room|building|school)|"
    r"dentro\s+(?:casa|la\s+casa|stanza|la\s+stanza|camera|la\s+camera|scuola|la\s+scuola)|"
    r"in\s+(?:casa|stanza|camera|classe|scuola))\b",
    re.IGNORECASE,
)

_LOCATION_ARTIFACT_PATTERNS = [
    r"\bExterior physical location:[^.]*\.?",
    r"\bInterior physical location:[^.]*\.?",
    r"\bKeep same environment continuity; no relocation without explicit transition\.?",
    r"\bNo bedroom,\s*no room interior,\s*no window-view framing\.?",
    r"\bDo not show indoor room,\s*house interior,\s*bedroom,\s*or window-view framing[^.]*\.?",
    r"\bPhysical location lock:[^.]*\.?",
    r"\bView mode lock:[^.]*\.?",
]


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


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


def _contract_evidence(panel: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("panel_contract", "narrative_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        parts.append(str(contract.get("evidence_quote") or ""))
        parts.append(str(contract.get("source_excerpt") or ""))
        for line in contract.get("speaker_lines") or []:
            if isinstance(line, dict):
                parts.append(str(line.get("evidence_quote") or ""))
                parts.append(str(line.get("source_excerpt") or ""))
    return _fold(" ".join(p for p in parts if p))


def source_location_signal(text: str) -> str:
    """Return inside/outside if the source itself supports that body location."""
    t = _fold(text)
    if _EXPLICIT_OUTSIDE_PLACE_RE.search(t):
        return "outside"
    if _EXPLICIT_INSIDE_PLACE_RE.search(t):
        return "inside"
    has_inside = bool(_INSIDE_RE.search(t))
    has_outside = bool(_OUTSIDE_RE.search(t))
    if _EXIT_RE.search(t):
        return "outside"
    if _ENTER_RE.search(t):
        return "inside"
    if has_inside and not has_outside:
        return "inside"
    if has_outside and not has_inside:
        return "outside"
    return ""


def source_supports_location_change(text: str, previous_macro: str, current_macro: str) -> bool:
    """True when source text can justify a macro body-location change."""
    previous_macro = str(previous_macro or "").lower()
    current_macro = str(current_macro or "").lower()
    if previous_macro == current_macro or current_macro not in {"inside", "outside"}:
        return True
    signal = source_location_signal(text)
    if signal == current_macro:
        # Looking through a window is a view mode, not proof that an outside
        # character moved indoors.
        if previous_macro == "outside" and current_macro == "inside" and _WINDOW_VIEW_RE.search(text) and not _ENTER_RE.search(text):
            return False
        return True
    return False


def source_has_window_view(text: str) -> bool:
    return bool(_WINDOW_VIEW_RE.search(text or ""))


def _visible_cast(panel: dict[str, Any]) -> list[str]:
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    panel_contract = panel.get("panel_contract") if isinstance(panel.get("panel_contract"), dict) else {}
    narrative_contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    raw = (
        payload.get("visible_cast")
        or panel_contract.get("visible_cast")
        or narrative_contract.get("visible_cast")
        or panel.get("characters_present")
        or []
    )
    out: list[str] = []
    seen: set[str] = set()
    for value in raw:
        name = str(value or "").strip()
        key = name.lower()
        if name and key not in seen and key not in {"narrator", "unknown", "offscreen voice", "offscreen"}:
            seen.add(key)
            out.append(name)
    return out


def _norm_loc(loc: Any) -> dict[str, str]:
    if not isinstance(loc, dict):
        return {}
    macro = str(loc.get("macro_env") or loc.get("macro") or "").strip().lower()
    micro = str(loc.get("micro_env") or loc.get("micro") or loc.get("location") or "").strip()
    if macro not in {"inside", "outside"}:
        micro_l = micro.lower()
        if micro_l in _INSIDE_MICROS:
            macro = "inside"
        elif micro_l in _OUTSIDE_MICROS:
            macro = "outside"
    if macro not in {"inside", "outside"}:
        return {}
    micro_l = micro.lower()
    if macro == "inside" and micro_l in _OUTSIDE_MICROS:
        micro = "house_room"
    elif macro == "outside" and micro_l in _INSIDE_MICROS:
        micro = "city_exterior"
    if not micro:
        micro = "house_room" if macro == "inside" else "city_exterior"
    return {"macro_env": macro, "micro_env": micro}


def _loc_for(panel: dict[str, Any], name: str) -> dict[str, str]:
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        body = contract.get("body_location_by_character")
        if isinstance(body, dict) and name in body:
            loc = _norm_loc(body.get(name))
            if loc:
                return loc
    env_map = panel.get("character_environment_map") if isinstance(panel.get("character_environment_map"), dict) else {}
    if name in env_map:
        loc = _norm_loc(env_map.get(name))
        if loc:
            return loc
    return {}


def _set_loc(panel: dict[str, Any], name: str, loc: dict[str, str]) -> None:
    loc = _norm_loc(loc)
    if not loc:
        return
    env_map = panel.get("character_environment_map") if isinstance(panel.get("character_environment_map"), dict) else {}
    env_map[name] = {**loc, "location_persistence_guard": True}
    panel["character_environment_map"] = env_map
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        body = contract.get("body_location_by_character") if isinstance(contract.get("body_location_by_character"), dict) else {}
        body[name] = dict(loc)
        contract["body_location_by_character"] = body
        panel[key] = contract
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    payload["body_location_summary"] = ", ".join(
        f"{ch}: {(_norm_loc(l) or {}).get('macro_env', '?')}/{(_norm_loc(l) or {}).get('micro_env', '?')}"
        for ch, l in (panel.get("character_environment_map") or {}).items()
        if ch in _visible_cast(panel)
    )
    panel["lettering_payload"] = payload


def _strip_location_artifacts(text: str) -> str:
    out = str(text or "")
    for pattern in _LOCATION_ARTIFACT_PATTERNS:
        out = re.sub(pattern, " ", out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip()


def _strip_conflicting_location_prose(text: str, desired_macro: str) -> str:
    out = _strip_location_artifacts(text)
    if not out:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+|\s*\|\s*", out)
    kept: list[str] = []
    for sentence in sentences:
        s = sentence.strip(" ;")
        if not s:
            continue
        inside = bool(_INSIDE_RE.search(s))
        outside = bool(_OUTSIDE_RE.search(s))
        window = bool(_WINDOW_VIEW_RE.search(s))
        if desired_macro == "outside" and (inside or window) and not outside:
            continue
        if desired_macro == "inside" and outside and not inside and not window:
            continue
        kept.append(s)
    return re.sub(r"\s+", " ", ". ".join(kept)).strip()


def _set_view_mode(panel: dict[str, Any], *, body_macro: str, source: str) -> None:
    window_view = source_has_window_view(source)
    mode = "through_window" if body_macro == "inside" and window_view else "direct"
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        contract["allowed_view_mode"] = mode
        if mode == "through_window":
            contract["view_target_location"] = {"macro_env": "outside", "micro_env": "viewed_scene"}
        elif not window_view:
            contract.pop("view_target_location", None)
        camera = contract.get("camera_location") if isinstance(contract.get("camera_location"), dict) else {}
        if body_macro in {"inside", "outside"}:
            camera["macro_env"] = body_macro
            if not camera.get("micro_env"):
                camera["micro_env"] = "house_room" if body_macro == "inside" else "city_exterior"
            contract["camera_location"] = camera
        panel[key] = contract


def _rewrite_prompt_location(panel: dict[str, Any], loc: dict[str, str], names: list[str]) -> None:
    loc = _norm_loc(loc)
    if not loc:
        return
    macro = loc["macro_env"]
    micro = loc["micro_env"]
    label = "Exterior" if macro == "outside" else "Interior"
    prefix = f"{label} physical location: {micro}. Keep same environment continuity; no relocation without explicit transition."
    for key in ("setting", "action"):
        cleaned = _strip_conflicting_location_prose(str(panel.get(key) or ""), macro)
        if key == "setting":
            panel[key] = f"{prefix} {cleaned}".strip()
        else:
            panel[key] = cleaned
    for contract_key in ("narrative_contract", "panel_contract"):
        contract = panel.get(contract_key) if isinstance(panel.get(contract_key), dict) else {}
        locks = [
            str(lock or "").strip()
            for lock in (contract.get("hard_prompt_locks") or [])
            if str(lock or "").strip()
        ]
        locks = [
            lock for lock in locks
            if not re.search(r"\b(?:physical location lock|view mode lock|bedroom|interior|window-view|relocation without explicit)\b", lock, re.IGNORECASE)
        ]
        who = ", ".join(names)
        locks.append(f"Physical location lock: {who} remains {macro}/{micro}; no relocation without explicit source transition.")
        if macro == "outside":
            locks.append("Do not show indoor room, house interior, bedroom, or window-view framing unless the source explicitly says the character re-entered.")
        contract["hard_prompt_locks"] = list(dict.fromkeys(locks))
        panel[contract_key] = contract


def apply_location_persistence_guard(
    panels: list[dict[str, Any]],
    source_text: str = "",
    bible: dict | None = None,
    *,
    mutate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Repair ungrounded body-location jumps across ordered panels."""
    del bible  # The guard is intentionally source/location based, not story-name based.
    out = panels if mutate else [deepcopy(p) for p in panels or []]
    last_loc: dict[str, dict[str, str]] = {}
    seeded = 0
    inherited_missing = 0
    repaired_jumps = 0
    view_mode_repairs = 0
    repaired_panel_ids: list[str] = []

    for idx, panel in enumerate(out):
        visible = _visible_cast(panel)
        if not visible:
            continue
        source = _fold(" ".join(p for p in (_source_span(panel, source_text), _contract_evidence(panel)) if p))
        changed_names: list[str] = []
        shared_rewrite_loc: dict[str, str] | None = None
        for name in visible:
            current = _loc_for(panel, name)
            previous = last_loc.get(name)
            if not current and previous:
                _set_loc(panel, name, previous)
                current = previous
                inherited_missing += 1
                changed_names.append(name)
                shared_rewrite_loc = previous
            elif current and not previous:
                seeded += 1
            elif current and previous:
                cur_macro = current.get("macro_env")
                prev_macro = previous.get("macro_env")
                cur_micro = str(current.get("micro_env") or "")
                prev_micro = str(previous.get("micro_env") or "")
                macro_changed = cur_macro != prev_macro
                micro_changed = cur_micro.lower() != prev_micro.lower()
                has_macro_support = source_supports_location_change(source, prev_macro or "", cur_macro or "")
                signal = source_location_signal(source)
                has_micro_support = bool(cur_micro and re.search(rf"\b{re.escape(cur_micro.replace('_', ' '))}\b", source, re.IGNORECASE))
                window_micro_supported = (
                    not macro_changed
                    and source_has_window_view(source)
                    and cur_micro.lower() in {"window_area", "window", "finestra"}
                )
                if (macro_changed and not has_macro_support) or (
                    not macro_changed and micro_changed and not signal and not has_micro_support and not window_micro_supported
                ):
                    _set_loc(panel, name, previous)
                    current = previous
                    repaired_jumps += 1
                    changed_names.append(name)
                    shared_rewrite_loc = previous
                elif source_has_window_view(source) and prev_macro == "outside" and cur_macro == "inside" and not _ENTER_RE.search(source):
                    _set_loc(panel, name, previous)
                    current = previous
                    repaired_jumps += 1
                    changed_names.append(name)
                    shared_rewrite_loc = previous
            if current:
                last_loc[name] = _norm_loc(current)

        if changed_names and shared_rewrite_loc:
            _rewrite_prompt_location(panel, shared_rewrite_loc, changed_names)
            _set_view_mode(panel, body_macro=shared_rewrite_loc["macro_env"], source=source)
            if shared_rewrite_loc["macro_env"] == "outside":
                view_mode_repairs += 1
            panel.setdefault("deterministic_repairs", [])
            if "location_persistence_guard" not in panel["deterministic_repairs"]:
                panel["deterministic_repairs"].append("location_persistence_guard")
            repaired_panel_ids.append(str(panel.get("panel_id") or f"panel_{idx + 1}"))
        else:
            visible_locs = [_loc_for(panel, name) for name in visible]
            macros = {loc.get("macro_env") for loc in visible_locs if loc.get("macro_env")}
            if len(macros) == 1:
                before = str((panel.get("narrative_contract") or {}).get("allowed_view_mode") or "")
                macro = next(iter(macros))
                _set_view_mode(panel, body_macro=macro, source=source)
                after = str((panel.get("narrative_contract") or {}).get("allowed_view_mode") or "")
                if before and before != after:
                    view_mode_repairs += 1

    meta = {
        "enabled": True,
        "panels": len(out),
        "locations_seeded": seeded,
        "missing_locations_inherited": inherited_missing,
        "ungrounded_location_jumps_repaired": repaired_jumps,
        "view_mode_repairs": view_mode_repairs,
        "repaired_panels": len(set(repaired_panel_ids)),
        "repaired_panel_ids": list(dict.fromkeys(repaired_panel_ids))[:40],
    }
    return out, meta
