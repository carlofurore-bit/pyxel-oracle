"""Deterministic narrative contracts for manga planning.

This module sits between broad LLM planning and prompt construction.  It turns
source-grounded movement/cast/dialogue events into hard panel contracts so
cheaper planners can draft freely without letting stale prose override physical
continuity.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any


CONTRACT_VERSION = "narrative-contract-v1"

OUTSIDE_MICRO_DEFAULT = "city_exterior"
INSIDE_MICRO_DEFAULT = "house_room"

VIEW_ONLY_MARKERS = (
    "view_only_no_relocation",
    "View-only beat through window; character location does not change.",
    "Window-view lock:",
    "Interior bedroom/window vantage:",
    "interior-to-exterior window coherence lock:",
)

INSIDE_WORDS = (
    "inside", "interior", "indoor", "bedroom", "room", "house", "window",
    "glass", "stanza", "camera", "casa", "interno", "finestra", "vetro",
)
OUTSIDE_WORDS = (
    "outside", "outdoor", "exterior", "street", "city", "sky", "battlefield",
    "esterno", "fuori", "strada", "cielo", "paesaggio", "battaglia",
)

AMBIGUOUS_CHARACTER_WORDS = {
    "felpa", "hoodie", "sweater", "maglione", "camicia", "shirt",
    "rosso", "rossa", "red", "lavatrice", "washing", "machine",
    "figura", "ragazzo", "ragazza", "uomo", "donna", "persona",
}

EVENT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("look_through_window", r"\b(?:guarda|guardo|guardava|fissa|fisso|osserva|osservo).{0,90}\b(?:fuori|finestra|vetro|cielo|esterno)\b|\b(?:oltre il vetro|dalla finestra|through (?:the )?window|look(?:s|ed)? out)\b"),
    ("exit_to_outside", r"\b(?:apre|apri|apri\w*|spalanca|spalanco).{0,90}\bporta\b.{0,120}\b(?:usci|esce|usciva|fuori)\b|\b(?:usci|esce|usciva|corse fuori|scappa fuori|steps outside|exits|leaves the house)\b"),
    ("enter_inside", r"\b(?:entra|entro|rientra|rientro|varca).{0,90}\b(?:casa|stanza|camera|interno|porta|soglia)\b|\b(?:goes inside|re-enters|enters the room|enters the house)\b"),
    ("cutaway", r"\b(?:intanto|nel frattempo|altrove|a scuola|in classe|meanwhile|elsewhere|cutaway)\b"),
    ("new_character_reveal", r"\b(?:si materializzo|apparve|appare|emerse|figura sottile|tra le ombre|in the shadows|revealed himself|revealed herself)\b"),
    ("flee_to_location", r"\b(?:fugge|fuggi|scappa|scappo|corre|corse|si volto|indietreggiare|cercare rifugio|seeks refuge|runs away)\b|(?:correndo|scappa|fugge|runs?)\s+.{0,60}\b(?:verso|toward|towards)\b"),
    ("fight_start", r"\b(?:attacca|attacco|colpisce|pugno|calcio|scontro|combatt|lotta|sfida|duello|fight|strike|hit|impact)\b"),
)


def _fold(text: str) -> str:
    """Lowercase and strip accents while preserving one codepoint per accent."""
    decomposed = unicodedata.normalize("NFD", text or "")
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").lower()


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _fold(name or ""))


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _bible_characters(bible: dict | None) -> dict[str, dict]:
    return dict(((bible or {}).get("characters") or {}))


def _build_alias_index(bible: dict | None) -> tuple[dict[str, str], dict[str, list[str]], set[str]]:
    chars = _bible_characters(bible)
    alias_to_primary: dict[str, str] = {}
    primary_to_aliases: dict[str, list[str]] = {}
    known = set(chars.keys())
    for primary, meta in chars.items():
        surfaces = [primary]
        surfaces.extend(str(a) for a in (meta.get("aliases") or []) if str(a or "").strip())
        surfaces.extend([primary.replace("_", " "), primary.replace("-", " ")])
        primary_to_aliases[primary] = list(dict.fromkeys(s.strip() for s in surfaces if s.strip()))
        for surface in primary_to_aliases[primary]:
            key = _name_key(surface)
            if not key:
                continue
            # Prefer the direct canonical name over aliases when aliases collide.
            if key in alias_to_primary and _name_key(alias_to_primary[key]) == key:
                continue
            alias_to_primary.setdefault(key, primary)
    return alias_to_primary, primary_to_aliases, known


def _canonical_name(name: str, alias_to_primary: dict[str, str], known: set[str]) -> str:
    raw = _clean_text(name)
    if not raw:
        return ""
    mapped = alias_to_primary.get(_name_key(raw), raw)
    if known and mapped not in known:
        return ""
    return mapped


def _is_case_valid_character_mention(match_text: str, surface: str) -> bool:
    folded_words = set(_fold(surface).replace("-", " ").replace("_", " ").split())
    if not folded_words.intersection(AMBIGUOUS_CHARACTER_WORDS):
        return True
    return match_text[:1].isupper() or match_text == surface


def _find_character_mentions(text: str, bible: dict | None) -> list[str]:
    alias_to_primary, primary_to_aliases, known = _build_alias_index(bible)
    if not known:
        return []
    found: list[str] = []
    for primary, aliases in primary_to_aliases.items():
        for surface in sorted(aliases, key=len, reverse=True):
            if not surface:
                continue
            pat = re.compile(rf"(?<![A-Za-z0-9À-ÿ]){re.escape(surface)}(?![A-Za-z0-9À-ÿ])", re.IGNORECASE)
            for match in pat.finditer(text or ""):
                if not _is_case_valid_character_mention(match.group(0), surface):
                    continue
                canonical = _canonical_name(primary, alias_to_primary, known)
                if canonical and canonical not in found:
                    found.append(canonical)
                break
    return found


def _first_character_offsets(source_text: str, bible: dict | None) -> dict[str, int]:
    first: dict[str, int] = {}
    _alias_to_primary, primary_to_aliases, known = _build_alias_index(bible)
    if not known:
        return first
    for primary, aliases in primary_to_aliases.items():
        best: int | None = None
        for surface in sorted(aliases, key=len, reverse=True):
            pat = re.compile(rf"(?<![A-Za-z0-9À-ÿ]){re.escape(surface)}(?![A-Za-z0-9À-ÿ])", re.IGNORECASE)
            for match in pat.finditer(source_text or ""):
                if not _is_case_valid_character_mention(match.group(0), surface):
                    continue
                best = match.start() if best is None else min(best, match.start())
                break
        if best is not None:
            first[primary] = best
    return first


def extract_narrative_events(source_text: str, bible: dict | None = None) -> list[dict]:
    """Extract source-offset narrative events without any model calls."""
    folded = _fold(source_text or "")
    events: list[dict] = []
    event_idx = 1
    for event_type, pattern in EVENT_PATTERNS:
        for match in re.finditer(pattern, folded, flags=re.IGNORECASE | re.DOTALL):
            start, end = match.span()
            snippet = (source_text or "")[max(0, start - 80):min(len(source_text or ""), end + 120)]
            events.append({
                "event_id": f"ev{event_idx:04d}",
                "type": event_type,
                "source_start": start,
                "source_end": end,
                "snippet": snippet.strip(),
                "characters": _find_character_mentions(snippet, bible),
            })
            event_idx += 1

    for match in re.finditer(r"[\"«“]([^\"»”]{1,320})[\"»”]", source_text or ""):
        snippet = match.group(1).strip()
        events.append({
            "event_id": f"ev{event_idx:04d}",
            "type": "speaker_line",
            "source_start": match.start(),
            "source_end": match.end(),
            "snippet": snippet,
            "characters": _find_character_mentions((source_text or "")[max(0, match.start() - 120):match.end() + 60], bible),
        })
        event_idx += 1

    events.sort(key=lambda e: (int(e.get("source_start") or 0), str(e.get("type") or "")))
    for i, event in enumerate(events, start=1):
        event["event_id"] = f"ev{i:04d}"
    return events


def _panel_span(panel: dict, source_text: str) -> tuple[int, int]:
    try:
        start = int(panel.get("source_start") or panel.get("_source_start") or -1)
        end = int(panel.get("source_end") or panel.get("_source_end") or -1)
        if start >= 0 and end >= start:
            return start, end
    except (TypeError, ValueError):
        pass
    excerpt = _clean_text(panel.get("_source_excerpt") or panel.get("context_slice") or panel.get("caption"))
    if excerpt and source_text:
        idx = source_text.find(excerpt[: min(len(excerpt), 120)])
        if idx >= 0:
            return idx, idx + len(excerpt)
    return -1, -1


def _panel_source_text(panel: dict, source_text: str) -> str:
    start, end = _panel_span(panel, source_text)
    if start >= 0 and end >= start and source_text:
        return source_text[max(0, start):min(len(source_text), end)]
    return " ".join(
        _clean_text(panel.get(k))
        for k in ("_source_excerpt", "context_slice", "caption", "action", "setting", "scene_understanding_llm")
        if _clean_text(panel.get(k))
    )


def _events_for_panel(panel: dict, source_text: str, events: list[dict]) -> list[dict]:
    start, end = _panel_span(panel, source_text)
    if start >= 0 and end >= start:
        pad = 18
        return [
            e for e in events
            if int(e.get("source_end") or 0) >= start - pad
            and int(e.get("source_start") or 0) <= end + pad
        ]
    local = _fold(_panel_source_text(panel, source_text))
    return [e for e in events if _fold(str(e.get("snippet") or ""))[:80] in local]


def _panel_cast(panel: dict, bible: dict | None) -> list[str]:
    alias_to_primary, _aliases, known = _build_alias_index(bible)
    cast: list[str] = []

    def push(raw: Any) -> None:
        canonical = _canonical_name(str(raw or ""), alias_to_primary, known)
        if canonical and canonical.lower() not in {"narrator", "unknown"} and canonical not in cast:
            cast.append(canonical)

    for name in panel.get("characters_present") or []:
        push(name)
    for name in (panel.get("character_environment_map") or {}).keys():
        push(name)
    for d in panel.get("dialog") or []:
        speaker = str(d.get("character") or "")
        if speaker.lower().startswith("offscreen "):
            continue
        push(speaker)
    return cast


def _micro_for_macro(macro: str, preferred: str = "") -> str:
    if preferred:
        low = preferred.lower()
        if macro == "outside" and not any(k in low for k in ("bedroom", "room", "house", "stanza", "camera")):
            return preferred
        if macro == "inside" and not any(k in low for k in ("street", "city", "outside", "strada", "esterno")):
            return preferred
    return OUTSIDE_MICRO_DEFAULT if macro == "outside" else INSIDE_MICRO_DEFAULT


def _dominant_camera(body_locations: dict[str, dict], fallback: dict | None = None) -> dict:
    macros = [str(v.get("macro_env") or "") for v in body_locations.values() if str(v.get("macro_env") or "") in {"inside", "outside"}]
    if macros:
        macro = Counter(macros).most_common(1)[0][0]
        micros = [str(v.get("micro_env") or "") for v in body_locations.values() if str(v.get("macro_env") or "") == macro and str(v.get("micro_env") or "")]
        return {"macro_env": macro, "micro_env": Counter(micros).most_common(1)[0][0] if micros else _micro_for_macro(macro)}
    if fallback:
        macro = str(fallback.get("macro_env") or "inside")
        return {"macro_env": macro, "micro_env": _micro_for_macro(macro, str(fallback.get("micro_env") or ""))}
    return {"macro_env": "inside", "micro_env": INSIDE_MICRO_DEFAULT}


def _text_has_inside_conflict(text: str) -> bool:
    low = _fold(text)
    return any(k in low for k in INSIDE_WORDS)


def _text_has_outside(text: str) -> bool:
    low = _fold(text)
    return any(k in low for k in OUTSIDE_WORDS)


def _strip_view_only_language(text: str) -> str:
    out = _clean_text(text)
    for marker in VIEW_ONLY_MARKERS:
        out = re.sub(re.escape(marker), "", out, flags=re.IGNORECASE)
    out = re.sub(
        r"Interior bedroom/window vantage:\s*indoor foreground with a visible window frame/glass,\s*outside landscape visible beyond the window\.\s*Original outside context:\s*",
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"[^.]*\bremains inside at the window\b[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"[^.]*\blooking out through\b[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"[^.]*\bindoors,\s*not standing outside\b[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bView-only beat[^.]*\.?", "", out, flags=re.IGNORECASE)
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
    out = re.sub(r"\bCONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNARRATIVE CONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDo not stage this as[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip(" .|")
    return out


def _mentions_destination_after_verso(text: str, cast: list[str], bible: dict | None) -> list[str]:
    if not cast:
        return []
    folded = _fold(text)
    destinations: list[str] = []
    _alias_to_primary, primary_to_aliases, _known = _build_alias_index(bible)
    for char in cast:
        aliases = primary_to_aliases.get(char, [char])
        for surface in aliases:
            surf = re.escape(_fold(surface))
            if re.search(
                rf"\b(?:verso|toward|towards)\s+(?:il|lo|la|l'|un|una|the)?\s*(?:[a-z0-9]+\s+){{0,3}}{surf}\b",
                folded,
            ):
                destinations.append(char)
                break
    return list(dict.fromkeys(destinations))


def _mentions_costume_reference(text: str, cast: list[str], bible: dict | None) -> list[str]:
    folded = _fold(text)
    costume_refs: list[str] = []
    _alias_to_primary, primary_to_aliases, _known = _build_alias_index(bible)
    for char in cast:
        for surface in primary_to_aliases.get(char, [char]):
            surf = re.escape(_fold(surface))
            if re.search(rf"\b(?:abito|vestito|costume|travestito|dressed)\s+(?:da|as)\s+(?:[a-z0-9]+\s+){{0,2}}{surf}\b", folded):
                costume_refs.append(char)
                break
    return list(dict.fromkeys(costume_refs))


def _last_actor_by_gender(recent_cast: list[str], bible: dict | None, gender_hint: str = "") -> str:
    chars = _bible_characters(bible)
    wanted = gender_hint.lower()
    for name in reversed(recent_cast):
        meta = chars.get(name) or {}
        gender = str(meta.get("gender_presentation") or "").lower()
        if wanted and wanted in gender:
            return name
    return recent_cast[-1] if recent_cast else ""


def _apply_contract_rewrite(panel: dict, contract: dict) -> None:
    body_locations = contract.get("body_location_by_character") or {}
    camera = contract.get("camera_location") or {}
    allowed_view = str(contract.get("allowed_view_mode") or "direct")
    outside_chars = [
        name for name, loc in body_locations.items()
        if isinstance(loc, dict) and loc.get("macro_env") == "outside"
    ]
    inside_chars = [
        name for name, loc in body_locations.items()
        if isinstance(loc, dict) and loc.get("macro_env") == "inside"
    ]
    setting = _clean_text(panel.get("setting"))
    action = _clean_text(panel.get("action"))
    camera_notes = _clean_text(panel.get("camera_notes"))
    repairs = contract.setdefault("repairs", [])
    contradictions = contract.setdefault("contradictions", [])
    hard_locks = contract.setdefault("hard_prompt_locks", [])

    if allowed_view != "through_window":
        new_setting = _strip_view_only_language(setting)
        new_action = _strip_view_only_language(action)
        new_camera = _strip_view_only_language(camera_notes)
        if "fight_start" not in set(contract.get("source_event_types") or []):
            new_action = re.sub(
                r"(?:Active fight choreography:[^.]*\.?\s*)+",
                "",
                new_action,
                flags=re.IGNORECASE,
            ).strip()
        if (new_setting, new_action, new_camera) != (setting, action, camera_notes):
            panel["setting"] = new_setting
            panel["action"] = new_action
            panel["camera_notes"] = new_camera
            repairs.append("removed_stale_window_view_language")
            contradictions.append("stale_window_view_language")

    if outside_chars and allowed_view != "through_window":
        mixed_text = " ".join([_clean_text(panel.get("setting")), _clean_text(panel.get("action")), _clean_text(panel.get("camera_notes"))])
        if _text_has_inside_conflict(mixed_text):
            names = ", ".join(outside_chars[:4])
            micro = camera.get("micro_env") or OUTSIDE_MICRO_DEFAULT
            panel["setting"] = (
                f"Exterior physical location: {micro}. Narrative contract: {names} "
                "is physically outside; camera is outside; no bedroom, no room interior, no window-view framing."
            )
            base_action = _strip_view_only_language(action)
            if "fight_start" not in set(contract.get("source_event_types") or []):
                base_action = re.sub(
                    r"(?:Active fight choreography:[^.]*\.?\s*)+",
                    "",
                    base_action,
                    flags=re.IGNORECASE,
                ).strip()
            if not base_action:
                source_hint = (
                    _clean_text(panel.get("caption"))
                    or _clean_text(panel.get("context_slice"))
                    or _clean_text(panel.get("_source_excerpt"))
                )
                if source_hint:
                    base_action = f"Render source action: {source_hint[:240]}"
            panel["action"] = (
                f"{base_action}. CONTRACT LOCK: {names} is physically outside in the scene. "
                "Do not stage this as an indoor observer looking through glass."
            ).strip(" .")
            panel["camera_notes"] = (
                (_strip_view_only_language(camera_notes) + " | ") if camera_notes else ""
            ) + "NARRATIVE_CONTRACT_ALLOWED_VIEW_MODE=direct | camera physically outside"
            repairs.append("rewrote_inside_outside_prompt_conflict")
            contradictions.append("exit_state_conflict")
        lock = f"{', '.join(outside_chars[:4])} physically outside; forbid bedroom/interior/window-view staging"
        if lock not in hard_locks:
            hard_locks.append(lock)

    if inside_chars and not outside_chars and allowed_view != "through_window":
        mixed_text = " ".join([_clean_text(panel.get("setting")), _clean_text(panel.get("action")), _clean_text(panel.get("camera_notes"))])
        if _text_has_outside(mixed_text):
            names = ", ".join(inside_chars[:4])
            micro = camera.get("micro_env") or INSIDE_MICRO_DEFAULT
            panel["setting"] = (
                f"Interior physical location: {micro}. Narrative contract: {names} "
                "is physically inside; environmental glow cues stay background-only unless the source exits."
            )
            panel["camera_notes"] = (
                (_strip_view_only_language(camera_notes) + " | ") if camera_notes else ""
            ) + "NARRATIVE_CONTRACT_ALLOWED_VIEW_MODE=direct | camera physically inside"
            repairs.append("rewrote_outside_prompt_for_inside_body")
            contradictions.append("inside_state_conflict")

    if allowed_view == "through_window":
        lock = "through-window observation: observer body remains inside; viewed scene remains outside beyond glass"
        if lock not in hard_locks:
            hard_locks.append(lock)

    if contract.get("forbidden_cast"):
        forbidden = ", ".join(str(x) for x in contract["forbidden_cast"][:6])
        lock = f"Do not show forbidden cast in this panel: {forbidden}"
        if lock not in hard_locks:
            hard_locks.append(lock)

    contract["contradictions"] = list(dict.fromkeys(contradictions))
    contract["repairs"] = list(dict.fromkeys(repairs))
    contract["hard_prompt_locks"] = list(dict.fromkeys(hard_locks))
    contract["requires_gpt54_audit"] = any(
        c in {
            "exit_state_conflict",
            "window_after_exit_conflict",
            "cast_early_appearance",
            "speaker_narrator_conflict",
            "cutaway_cast_leak",
            "fight_staging_risk",
        }
        for c in contract["contradictions"]
    )


def apply_narrative_contracts_to_panels(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> tuple[list[dict], dict]:
    """Attach authoritative panel contracts and repair contradicting prose."""
    events = extract_narrative_events(source_text, bible)
    first_offsets = _first_character_offsets(source_text, bible)
    _alias_to_primary, _aliases, known = _build_alias_index(bible)
    state_by_char: dict[str, dict] = {}
    recent_cast: list[str] = []
    repaired_panels = 0
    contradiction_count = 0
    audit_panels = 0
    out: list[dict] = []

    for idx, original in enumerate(panels or []):
        panel = dict(original)
        panel_events = _events_for_panel(panel, source_text, events)
        event_types = {str(e.get("type") or "") for e in panel_events}
        source_slice = _panel_source_text(panel, source_text)
        folded_slice = _fold(source_slice)
        cast = _panel_cast(panel, bible)
        mentions = _find_character_mentions(source_slice, bible)
        for name in mentions:
            if name not in cast:
                cast.append(name)
        cast = list(dict.fromkeys(cast))

        span_start, span_end = _panel_span(panel, source_text)
        forbidden_cast: list[str] = []
        visible_cast = list(dict.fromkeys(cast))
        contradictions: list[str] = []
        repairs: list[str] = []

        costume_refs = _mentions_costume_reference(source_slice, visible_cast, bible)
        if costume_refs:
            visible_cast = [name for name in visible_cast if name not in costume_refs]
            forbidden_cast.extend(costume_refs)
            repairs.append("removed_costume_reference_from_visible_cast")

        # First-appearance and lowercase clothing-as-character guard.
        if known and span_start >= 0:
            keep_visible: list[str] = []
            for name in visible_cast:
                first = first_offsets.get(name)
                if first is not None and span_end >= span_start and first > span_end + 8:
                    forbidden_cast.append(name)
                    contradictions.append("cast_early_appearance")
                    repairs.append("removed_future_character_from_visible_cast")
                    continue
                keep_visible.append(name)
            visible_cast = keep_visible

        # Fleeing toward a named destination: destination is not automatically on-screen.
        destinations = _mentions_destination_after_verso(source_slice, visible_cast, bible)
        if "flee_to_location" in event_types or re.search(r"\b(?:rifugio|fugg|scapp|corse|runs? away|seeks refuge)\b", folded_slice):
            gender_hint = "female" if re.search(r"\b(?:la|lei|her)\b", folded_slice) else ""
            actor = ""
            for name in mentions:
                if name not in destinations and name not in costume_refs:
                    actor = name
                    break
            if not actor:
                actor = _last_actor_by_gender(recent_cast, bible, gender_hint=gender_hint)
            if actor:
                visible_cast = list(dict.fromkeys([actor] + [c for c in visible_cast if c == actor]))
                state_by_char[actor] = {"macro_env": "outside", "micro_env": OUTSIDE_MICRO_DEFAULT, "source": "flee_to_location"}
                if actor not in recent_cast:
                    recent_cast.append(actor)
            for dest in destinations:
                if dest != actor and dest not in forbidden_cast:
                    forbidden_cast.append(dest)
            if destinations:
                repairs.append("kept_destination_character_offscreen_for_flee_beat")

        # Cutaways should not inherit adjacent-location cast unless explicitly named.
        if "cutaway" in event_types:
            explicit = [name for name in mentions if name in visible_cast]
            leaked = [name for name in visible_cast if name not in explicit]
            if leaked:
                forbidden_cast.extend(leaked)
                visible_cast = explicit
                contradictions.append("cutaway_cast_leak")
                repairs.append("removed_adjacent_scene_cast_from_cutaway")

        env_map = dict(panel.get("character_environment_map") or {})
        body_locations: dict[str, dict] = {}
        for name, loc in env_map.items():
            if known and name not in known:
                continue
            if not isinstance(loc, dict):
                continue
            macro = str(loc.get("macro_env") or "").lower()
            if macro not in {"inside", "outside"}:
                continue
            micro = _micro_for_macro(macro, str(loc.get("micro_env") or ""))
            body_locations[name] = {"macro_env": macro, "micro_env": micro, "source": "character_environment_map"}
            state_by_char[name] = {"macro_env": macro, "micro_env": micro, "source": "character_environment_map"}

        if "exit_to_outside" in event_types:
            targets = visible_cast or mentions or recent_cast[-1:]
            for name in targets:
                body_locations[name] = {"macro_env": "outside", "micro_env": OUTSIDE_MICRO_DEFAULT, "source": "exit_to_outside"}
                state_by_char[name] = dict(body_locations[name])
            repairs.append("applied_exit_to_outside_state")

        if "enter_inside" in event_types:
            targets = visible_cast or mentions or recent_cast[-1:]
            for name in targets:
                body_locations[name] = {"macro_env": "inside", "micro_env": INSIDE_MICRO_DEFAULT, "source": "enter_inside"}
                state_by_char[name] = dict(body_locations[name])
            repairs.append("applied_enter_inside_state")

        # Inherit finite-state location for visible characters when current panel is silent.
        for name in visible_cast:
            if name not in body_locations and name in state_by_char:
                inherited = dict(state_by_char[name])
                inherited["source"] = "inherited_finite_state"
                body_locations[name] = inherited

        # If the spatial ledger says a character is outside but prose says window/interior,
        # the contract trusts the body location and repairs the prompt prose.
        allowed_view = "direct"
        view_target: dict[str, str] = {}
        if ("look_through_window" in event_types or bool(panel.get("view_only_event"))) and not any(
            loc.get("macro_env") == "outside" for loc in body_locations.values()
        ):
            allowed_view = "through_window"
            view_target = {"macro_env": "outside", "micro_env": OUTSIDE_MICRO_DEFAULT}
            for name in visible_cast:
                body_locations[name] = {"macro_env": "inside", "micro_env": INSIDE_MICRO_DEFAULT, "source": "look_through_window_body"}
                state_by_char[name] = dict(body_locations[name])

        if allowed_view != "through_window" and any(
            loc.get("macro_env") == "outside" for loc in body_locations.values()
        ):
            mixed = " ".join(_clean_text(panel.get(k)) for k in ("setting", "action", "camera_notes"))
            if _text_has_inside_conflict(mixed):
                contradictions.append("exit_state_conflict")

        if allowed_view != "through_window" and "look_through_window" not in event_types:
            mixed = " ".join(_clean_text(panel.get(k)) for k in ("setting", "action", "camera_notes"))
            if ("window" in _fold(mixed) or "finestra" in _fold(mixed) or "view_only_no_relocation" in mixed) and any(
                loc.get("macro_env") == "outside" for loc in body_locations.values()
            ):
                contradictions.append("window_after_exit_conflict")

        if "fight_start" in event_types or str(panel.get("beat_type") or "").lower().startswith("fight"):
            if not panel.get("movement_intent") and not any(k in folded_slice for k in ("pugno", "calcio", "attacca", "dodge", "impact", "colpisce")):
                contradictions.append("fight_staging_risk")

        for name in list(dict.fromkeys(forbidden_cast)):
            if name not in visible_cast:
                body_locations.pop(name, None)

        camera = _dominant_camera(body_locations)
        contract = {
            "version": CONTRACT_VERSION,
            "authority_order": [
                "source_offsets",
                "narrative_contract",
                "spatial_ledger",
                "character_bible",
                "llm_prose",
                "cinematic_style",
            ],
            "body_location_by_character": body_locations,
            "camera_location": camera,
            "view_target_location": view_target,
            "visible_cast": visible_cast,
            "forbidden_cast": list(dict.fromkeys(forbidden_cast)),
            "allowed_view_mode": allowed_view,
            "source_event_ids": [str(e.get("event_id")) for e in panel_events],
            "source_event_types": sorted(event_types),
            "hard_prompt_locks": [],
            "contradictions": list(dict.fromkeys(contradictions)),
            "repairs": list(dict.fromkeys(repairs)),
            "requires_gpt54_audit": False,
        }

        if visible_cast or body_locations:
            # Make character maps subordinate to the contract.
            clean_env: dict[str, dict] = {}
            for name in visible_cast:
                loc = body_locations.get(name)
                if loc:
                    clean_env[name] = {
                        "macro_env": loc.get("macro_env"),
                        "micro_env": loc.get("micro_env"),
                        "narrative_contract": True,
                    }
            for name, loc in body_locations.items():
                if name not in clean_env and name not in contract["forbidden_cast"]:
                    clean_env[name] = {
                        "macro_env": loc.get("macro_env"),
                        "micro_env": loc.get("micro_env"),
                        "narrative_contract": True,
                    }
            if clean_env:
                panel["character_environment_map"] = clean_env
            panel["characters_present"] = visible_cast

        _apply_contract_rewrite(panel, contract)
        panel["narrative_contract"] = contract

        if contract["repairs"]:
            repaired_panels += 1
        contradiction_count += len(contract["contradictions"])
        if contract["requires_gpt54_audit"]:
            audit_panels += 1
        if visible_cast:
            for name in visible_cast:
                if name in recent_cast:
                    recent_cast.remove(name)
                recent_cast.append(name)
            recent_cast = recent_cast[-12:]
        out.append(panel)

    meta = {
        "version": CONTRACT_VERSION,
        "events": len(events),
        "contract_panels": len(out),
        "contradiction_count": contradiction_count,
        "repaired_panels": repaired_panels,
        "requires_gpt54_audit": audit_panels,
        "event_types": dict(Counter(str(e.get("type") or "") for e in events)),
    }
    return out, meta
