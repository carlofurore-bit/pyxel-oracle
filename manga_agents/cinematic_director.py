"""
Visual direction helpers for manga panel planning.

This pass is deliberately visual-only. It enriches panel contracts with camera,
motion, emotional weight, and layout importance, but it must never rewrite the
story facts established by the planner.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Iterable


VISUAL_FIELDS = {
    "shot_type",
    "camera_angle",
    "camera_distance",
    "motion_type",
    "layout_importance",
    "emotional_intensity",
    "spectacle_score",
    "render_quality_hint",
    "cinematic_tags",
    "cinematic_reason",
    "layout_role",
}

PROTECTED_FIELDS = {
    "panel_id",
    "characters_present",
    "dialog",
    "caption",
    "setting",
    "action",
    "source_start",
    "source_end",
    "_source_excerpt",
    "source_text",
    "narrative_contract",
    "panel_contract",
    "character_environment_map",
    "lettering_payload",
    "time_of_day_lock",
    "lighting_lock",
    "active_form_locks",
    "persistent_object_locks",
    "catastrophic_event_lock",
    "violent_event_lock",
}


EMOTION_TERMS = {
    "fear", "afraid", "terror", "horror", "panic", "shock", "cry", "tears",
    "rage", "anger", "grief", "despair", "silent", "stare", "eyes",
    "gaze", "face", "reaction", "recoil", "hesitation", "malicious", "sinister",
    "expression", "grimace", "shiver", "tremble", "doubt",
    "paura", "terrore", "orrore", "panico", "shock", "lacrim", "rabbia",
    "dolore", "disperazione", "silenzio", "sguardo", "occhi", "trem",
    "volto", "viso", "faccia", "reazione", "indietregg", "esit",
    "malizia", "sinistro", "sorriso", "espressione", "brivido", "dubbio",
}

CLOSEUP_TERMS = {
    "close", "close-up", "eye", "eyes", "gaze", "face", "expression",
    "reaction", "silent", "malicious", "sinister", "horror", "fear",
    "occhio", "occhi", "sguardo", "volto", "viso", "faccia",
    "espressione", "reazione", "silenzio", "malizia", "sinistro", "orrore",
}

COMBAT_TERMS = {
    "fight", "combat", "punch", "kick", "strike", "impact", "clash",
    "attack", "battle", "duel", "blood", "wound", "explosion",
    "lotta", "scontro", "pugno", "calcio", "colpo", "impatto",
    "attacc", "battaglia", "duello", "ferita", "esplos",
}

PURSUIT_TERMS = {
    "run", "running", "flee", "escape", "chase", "dash", "pursuit",
    "corre", "correndo", "fug", "scappa", "insegu", "rifugio", "scatto",
}

REVEAL_TERMS = {
    "reveal", "appears", "emerges", "shadow", "silhouette", "backlit",
    "materializes", "unveil", "appar", "emerge", "ombra", "sagoma",
    "controluce", "materializz", "rivel",
}

MASSIVE_EVENT_TERMS = {
    "meteor", "comet", "asteroid", "colossal", "massive", "gigantic",
    "citywide", "catastrophe", "apocalypse", "black hole", "tornado",
    "earthquake", "tsunami", "army", "fleet", "sky opens", "destruction",
    "meteora", "cometa", "asteroide", "colossale", "enorme", "gigantesc",
    "catastrofe", "apocalisse", "buco nero", "terremoto", "distruzione",
    "cielo si apre", "esercito", "flotta", "masso", "blocco", "grande quanto",
    "giudizio universale", "violenza divina", "ledeburite",
}

MEGA_SCALE_TERMS = {
    "city", "citywide", "world", "planet", "sky", "horizon", "continent",
    "civilization", "apocalypse", "catastrophe", "destruction", "colossal",
    "massive", "gigantic", "enormous", "meteor", "asteroid", "black hole",
    "città", "citta", "mondo", "pianeta", "cielo", "orizzonte",
    "continente", "apocalisse", "catastrofe", "distruzione", "colossale",
    "enorme", "gigantesc", "meteora", "asteroide", "buco nero",
    "masso", "blocco", "luna", "giudizio universale", "violenza divina",
}


def _panel_blob(panel: dict) -> str:
    parts: list[str] = []
    for key in (
        "beat_type",
        "action",
        "caption",
        "setting",
        "_source_excerpt",
        "source_text",
        "scene_understanding_llm",
    ):
        value = panel.get(key)
        if value:
            parts.append(str(value))
    for item in panel.get("dialog") or []:
        if isinstance(item, dict):
            parts.append(str(item.get("text") or ""))
    return " ".join(parts).lower()


def _score_terms(blob: str, terms: Iterable[str]) -> int:
    return sum(1 for term in terms if term and term in blob)


def _has_closeup_cue(blob: str) -> bool:
    return _score_terms(blob, CLOSEUP_TERMS) > 0


def _is_true_mega_event(blob: str, massive_score: int, spectacle_score: float) -> bool:
    if spectacle_score >= 0.85:
        return True
    if massive_score >= 2 and _score_terms(blob, MEGA_SCALE_TERMS) >= 2:
        return True
    return False


def direct_panel(panel: dict) -> dict:
    """Return a copy of one panel with visual direction fields added."""
    next_panel = deepcopy(panel)
    next_panel.pop("layout_role", None)
    blob = _panel_blob(next_panel)
    payload = next_panel.get("lettering_payload") if isinstance(next_panel.get("lettering_payload"), dict) else {}
    visible_cast = payload.get("visible_cast") or next_panel.get("characters_present") or []
    has_visible_cast = any(str(c).strip() for c in visible_cast)
    emotion = _score_terms(blob, EMOTION_TERMS)
    combat = _score_terms(blob, COMBAT_TERMS)
    pursuit = _score_terms(blob, PURSUIT_TERMS)
    reveal = _score_terms(blob, REVEAL_TERMS)
    massive = _score_terms(blob, MASSIVE_EVENT_TERMS)
    closeup_cue = _has_closeup_cue(blob)

    tags: list[str] = []
    if emotion:
        tags.append("emotion")
    if combat:
        tags.append("combat")
    if pursuit:
        tags.append("pursuit")
    if reveal:
        tags.append("reveal")
    if massive:
        tags.append("massive_event")

    emotional_intensity = min(1.0, emotion * 0.22 + combat * 0.08 + reveal * 0.1)
    spectacle_score = min(1.0, massive * 0.32 + combat * 0.12 + reveal * 0.12)

    shot_type = str(next_panel.get("shot_type") or "").strip() or "MS"
    camera_angle = str(next_panel.get("camera_angle") or "").strip() or "three-quarter"
    camera_distance = str(next_panel.get("camera_distance") or "").strip() or "medium"
    motion_type = str(next_panel.get("motion_type") or "").strip() or "still"
    incoming_layout = str(next_panel.get("layout_importance") or "").strip()
    layout_importance = incoming_layout if incoming_layout == "wide" else "normal"
    reason = "readable default staging"
    high_quality_hint = "default"

    if _is_true_mega_event(blob, massive, spectacle_score):
        shot_type = "WS"
        camera_angle = "low-angle wide scale"
        camera_distance = "extreme-wide"
        motion_type = "scale contrast"
        layout_importance = "splash"
        reason = "massive event needs scale, tiny character contrast, and page space"
        high_quality_hint = "gpt-image-2-high"
        next_panel["layout_role"] = "mega_splash"
    elif combat:
        shot_type = "dynamic MS"
        camera_angle = "low-angle or over-shoulder"
        camera_distance = "medium-close"
        motion_type = "impact diagonal with speed-line motion"
        layout_importance = "wide" if combat + pursuit >= 3 else layout_importance
        reason = "action beat needs diagonal staging and contact/motion clarity"
        next_panel["layout_role"] = "action"
    elif pursuit:
        shot_type = "tracking MS"
        camera_angle = "tilted pursuit angle"
        camera_distance = "medium-wide"
        motion_type = "running direction with destination framing"
        reason = "movement beat needs clear direction and foreground/background depth"
        next_panel["layout_role"] = "motion"
    elif reveal:
        shot_type = "reveal MS"
        camera_angle = "backlit silhouette angle"
        camera_distance = "medium-wide"
        motion_type = "delayed reveal"
        layout_importance = "wide" if layout_importance == "normal" else layout_importance
        reason = "reveal beat benefits from silhouette and negative space"
        next_panel["layout_role"] = "reveal"
    elif has_visible_cast and (emotional_intensity >= 0.35 or closeup_cue):
        shot_type = "ECU" if closeup_cue and emotional_intensity >= 0.35 else "CU"
        camera_angle = "tight reaction angle"
        camera_distance = "extreme-close-up" if shot_type == "ECU" else "close-up"
        motion_type = "silent reaction/detail insert"
        layout_importance = "small_insert" if layout_importance == "normal" else layout_importance
        reason = "emotional beat needs a close reaction or eye insert"
        next_panel["layout_role"] = "emotion_insert"

    if not has_visible_cast and shot_type in {"ECU", "CU", "MCU"}:
        shot_type = "LS"
        camera_angle = "three-quarter"
        camera_distance = "medium"
        motion_type = "still"
        if layout_importance == "small_insert":
            layout_importance = "normal"
        reason = "environment beat stays readable; no character face is available for close-up"

    next_panel.update({
        "shot_type": shot_type,
        "camera_angle": camera_angle,
        "camera_distance": camera_distance,
        "motion_type": motion_type,
        "layout_importance": layout_importance,
        "emotional_intensity": round(emotional_intensity, 3),
        "spectacle_score": round(spectacle_score, 3),
        "cinematic_tags": tags,
        "cinematic_reason": reason,
        "render_quality_hint": high_quality_hint,
    })
    return next_panel


def _cast_key(panel: dict) -> tuple[str, ...]:
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    visible = payload.get("visible_cast") or panel.get("characters_present") or []
    return tuple(sorted(str(c).strip().lower() for c in visible if str(c).strip()))


def _location_key(panel: dict) -> str:
    env_map = panel.get("character_environment_map") if isinstance(panel.get("character_environment_map"), dict) else {}
    locs: list[str] = []
    for value in env_map.values():
        if isinstance(value, dict):
            macro = str(value.get("macro_env") or "").strip().lower()
            micro = str(value.get("micro_env") or "").strip().lower()
            if macro or micro:
                locs.append(f"{macro}/{micro}")
    if locs:
        return sorted(locs)[0]
    contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    camera = contract.get("camera_location") if isinstance(contract.get("camera_location"), dict) else {}
    if camera:
        return f"{camera.get('macro_env') or ''}/{camera.get('micro_env') or ''}".lower()
    return str(panel.get("setting") or "").strip().lower()[:80]


def _looks_redundant(prev: dict, panel: dict) -> bool:
    if panel.get("layout_importance") in {"splash", "small_insert"}:
        return False
    if prev.get("layout_importance") == "small_insert":
        return False
    if not _cast_key(panel) or _cast_key(panel) != _cast_key(prev):
        return False
    if _location_key(panel) != _location_key(prev):
        return False
    blob = _panel_blob(panel)
    prev_blob = _panel_blob(prev)
    same_source = (
        panel.get("source_start") is not None
        and prev.get("source_start") is not None
        and panel.get("source_start") == prev.get("source_start")
    )
    if not same_source and not (_has_closeup_cue(blob) or _has_closeup_cue(prev_blob)):
        return False
    cue_overlap = _score_terms(blob + " " + prev_blob, EMOTION_TERMS | REVEAL_TERMS | COMBAT_TERMS)
    return same_source or cue_overlap >= 1 or panel.get("shot_type") == prev.get("shot_type")


def _persistent_object_id(panel: dict) -> str:
    for item in panel.get("persistent_object_locks") or []:
        if isinstance(item, dict):
            object_id = str(item.get("object_id") or "").strip()
            if object_id:
                return object_id
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    for item in payload.get("persistent_object_locks") or []:
        if isinstance(item, dict):
            object_id = str(item.get("object_id") or "").strip()
            if object_id:
                return object_id
    return ""


def _has_catastrophic_object_lock(panel: dict) -> bool:
    for source in (panel.get("persistent_object_locks") or []):
        if isinstance(source, dict):
            if "catastrophic" in str(source.get("kind") or source.get("object_id") or "").lower():
                return True
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    for source in (payload.get("persistent_object_locks") or []):
        if isinstance(source, dict):
            if "catastrophic" in str(source.get("kind") or source.get("object_id") or "").lower():
                return True
    return False


def _is_catastrophe_panel(panel: dict) -> bool:
    tags = set(panel.get("cinematic_tags") or [])
    role = str(panel.get("layout_role") or "")
    if panel.get("catastrophic_event_lock") or role == "mega_splash":
        return True
    if _has_catastrophic_object_lock(panel):
        return True
    return "massive_event" in tags and float(panel.get("spectacle_score") or 0.0) >= 0.75


def _set_catastrophe_perspective(panel: dict, sequence_index: int) -> None:
    """Keep repeated catastrophic beats visually distinct without changing story facts."""
    variants = [
        ("WS", "low-angle wide scale", "extreme-wide", "scale contrast", "catastrophe_splash"),
        ("POV", "target POV looking upward", "wide", "looming descent", "catastrophe_target_pov"),
        ("OTS", "over-shoulder observer view", "medium-wide", "reaction plus scale", "catastrophe_observer_ots"),
        ("CU", "impact detail angle", "close-up", "falling debris/detail motion", "catastrophe_detail_insert"),
    ]
    shot, angle, distance, motion, role = variants[min(sequence_index, len(variants) - 1)]
    panel["shot_type"] = shot
    panel["camera_angle"] = angle
    panel["camera_distance"] = distance
    panel["motion_type"] = motion
    panel["layout_role"] = role
    tags = list(panel.get("cinematic_tags") or [])
    for tag in ("catastrophe_sequence", "perspective_shift"):
        if tag not in tags:
            tags.append(tag)
    panel["cinematic_tags"] = tags
    if sequence_index == 0:
        panel["layout_importance"] = "splash"
        panel["render_quality_hint"] = panel.get("render_quality_hint") or "gpt-image-2-high"
        panel["cinematic_reason"] = "first catastrophic beat gets the full scale splash"
    else:
        # Subsequent panels should extend the scene, not repeat the same full-page shot.
        panel["layout_importance"] = "wide" if sequence_index <= 2 else "small_insert"
        panel["render_quality_hint"] = "default"
        panel["cinematic_reason"] = (
            "same catastrophic event continued from a new perspective; avoid repeating the previous splash"
        )


def _break_catastrophe_repetition(panels: list[dict]) -> int:
    changed = 0
    active_key = ""
    sequence_index = -1
    seen_splash_by_key: dict[str, int] = {}
    for panel in panels:
        if not _is_catastrophe_panel(panel):
            active_key = ""
            sequence_index = -1
            continue
        key = _persistent_object_id(panel) or f"catastrophe@{panel.get('source_start')}"
        if key == active_key:
            sequence_index += 1
        else:
            active_key = key
            sequence_index = seen_splash_by_key.get(key, 0)
        before = (
            panel.get("layout_importance"),
            panel.get("shot_type"),
            panel.get("camera_angle"),
            panel.get("render_quality_hint"),
        )
        _set_catastrophe_perspective(panel, sequence_index)
        if panel.get("layout_importance") == "splash":
            seen_splash_by_key[key] = max(seen_splash_by_key.get(key, 0), sequence_index + 1)
        else:
            seen_splash_by_key[key] = max(seen_splash_by_key.get(key, 0), sequence_index + 1)
        after = (
            panel.get("layout_importance"),
            panel.get("shot_type"),
            panel.get("camera_angle"),
            panel.get("render_quality_hint"),
        )
        if after != before:
            changed += 1
    return changed


def apply_cinematic_direction(panels: list[dict]) -> tuple[list[dict], dict]:
    """Apply visual direction to a panel list and return metadata."""
    directed = [direct_panel(panel) for panel in panels]
    catastrophe_perspective_shifts = _break_catastrophe_repetition(directed)
    redundancy_inserts = 0
    for idx in range(1, len(directed)):
        panel = directed[idx]
        prev = directed[idx - 1]
        if _looks_redundant(prev, panel):
            panel["shot_type"] = "CU"
            panel["camera_angle"] = "tight reaction/detail angle"
            panel["camera_distance"] = "close-up"
            panel["motion_type"] = "reaction/detail insert"
            panel["layout_importance"] = "small_insert"
            panel["layout_role"] = "redundancy_break_insert"
            tags = list(panel.get("cinematic_tags") or [])
            if "detail_insert" not in tags:
                tags.append("detail_insert")
            panel["cinematic_tags"] = tags
            panel["cinematic_reason"] = "adjacent similar beat converted into a close-up/detail insert for page rhythm"
            panel["emotional_intensity"] = max(float(panel.get("emotional_intensity") or 0.0), 0.35)
            redundancy_inserts += 1
    meta = {
        "panels": len(directed),
        "emotion_inserts": sum(1 for p in directed if p.get("layout_importance") == "small_insert"),
        "redundancy_inserts": redundancy_inserts,
        "action_panels": sum(1 for p in directed if "combat" in (p.get("cinematic_tags") or [])),
        "reveal_panels": sum(1 for p in directed if "reveal" in (p.get("cinematic_tags") or [])),
        "splash_panels": sum(1 for p in directed if p.get("layout_importance") == "splash"),
        "high_quality_hints": sum(1 for p in directed if p.get("render_quality_hint") == "gpt-image-2-high"),
        "catastrophe_perspective_shifts": catastrophe_perspective_shifts,
    }
    return directed, meta
