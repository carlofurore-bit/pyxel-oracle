"""
Pyxel Oracle — PromptBuilder  (v2 — WorldState-driven)
========================================================
Assembles image-generation prompts from PanelContext objects produced by
WorldState.get_panel_context().

Design philosophy
-----------------
- Characters described with FULL canonical identity every single panel
- Emotion mapped to concrete visual vocabulary (speed lines, aura, expression)
- Environment described with lighting, time-of-day, weather, atmosphere
- Fight panels get specialized direction (impact frames, speed lines, debris)
- Corrections deduplicated: max 6 per character, semantically merged
- No text/letters/numbers — enforced at every layer
- Identity anchor at END of prompt (highest attention weight for image models)

Public API
----------
  build_from_context(ctx: PanelContext, style: str, color_mode: str) → (pos, neg)
  build_panel_prompt(panel: dict, bible: dict, style: str, ...) → (pos, neg)  [legacy shim]
  get_image_size(style, importance) → (size_str, w, h)
"""

from __future__ import annotations

import re

from manga_agents.world_state import (
    PanelContext, CharacterPhysicalState, EnvironmentState,
    CharacterForm, Emotion, Lighting,
)
from manga_agents.panel_geometry import get_image_size as _geo_size
from manga_agents.character_bible import get_character_prompt_block, get_world_prompt_block

# ── Shot descriptions ─────────────────────────────────────────────────────────

SHOT_DESCRIPTIONS: dict[str, str] = {
    "ECU":   "extreme close-up filling the entire frame — single facial feature or fist or eye; "
             "massive emotional impact; grainy hyper-detail",
    "CU":    "close-up — face from chin to crown; intense personal emotion visible in every line",
    "MCU":   "medium close-up — chest and head; body language reinforces expression",
    "MS":    "medium shot — waist to crown; full upper body language readable",
    "MLS":   "medium long shot — full body plus immediate surroundings; action context clear",
    "LS":    "long shot — full body in environment; both character and setting significant",
    "ELS":   "extreme long shot — figure(s) tiny against vast environment; scale and atmosphere dominant",
    "OTS":   "over-the-shoulder — back of speaker's head foreground, listener facing camera; "
             "intimate conversation framing",
    "POV":   "point-of-view — camera IS the character's eyes; viewer sees exactly what they see",
    "DUTCH": "Dutch angle 20-30 degrees tilt; unease, instability, psychological tension",
    "BIRD":  "bird's eye view overhead; characters seen from above, environment map-like",
    "WORM":  "worm's eye view from below; subjects loom powerful and intimidating",
}

# ── Style blocks ──────────────────────────────────────────────────────────────

STYLE_BLOCKS: dict[str, str] = {
    "manga": (
        "single colored manga panel — clean precise ink linework, cel shading with crisp shadow edges, "
        "expressive Japanese manga character design, professional Shounen action style, "
        "dramatic rim lighting, high contrast shadows, rich color palette, "
        "Hirohiko Araki / Eiichiro Oda composition quality, detailed backgrounds, "
        "no western comic influence"
    ),
    "manhwa": (
        "single manhwa webtoon panel — vibrant full-color Korean comics, thick dynamic ink outlines, "
        "rich cel shading, highly detailed architecture and environment, "
        "Solo Leveling / Tower of God visual quality, cinematic wide-angle compositions, "
        "dramatic color grading, highly polished digital art"
    ),
    "comic_book": (
        "single American comic book panel — bold inked outlines, dynamic superhero compositions, "
        "vivid saturated colors, detailed muscular anatomy, dramatic foreshortening, "
        "Marvel / DC professional quality, Ben-Day dot shading on shadows"
    ),
    "childrens_book": (
        "single children's book illustration — warm inviting art, soft rounded character designs, "
        "gentle pastel and primary colors, whimsical storybook aesthetic, "
        "Studio Ghibli-inspired warmth, rich textured backgrounds"
    ),
}

STYLE_BLOCKS_BW: dict[str, str] = {
    "manga": (
        "single black-and-white manga panel — precise ink linework, screentone shading, "
        "hatching and cross-hatching, expressive manga character design, "
        "professional B&W manga quality, high contrast black ink, Berserk / Vagabond darkness"
    ),
    "manhwa": (
        "single black-and-white manhwa panel — thick dynamic ink outlines, "
        "screentone and halftone shading, professional monochrome webtoon quality"
    ),
    "comic_book": (
        "single black-and-white comic panel — bold outlines, cross-hatching, high contrast, "
        "Frank Miller / Sin City noir aesthetic, stippling for texture"
    ),
    "childrens_book": (
        "single black-and-white children's illustration — soft pencil and ink, "
        "Quentin Blake / E.H. Shepard pen-and-ink style, gentle hatching"
    ),
}

NO_TEXT_BLOCK = (
    "\n\nMANDATORY TEXT RULE: "
    "ZERO words, letters, numbers, speech bubbles, caption boxes, SFX text, "
    "logos, watermarks, or any written symbols. "
    "Pure artwork ONLY. Leave top and bottom margins visually simple for post-compositing; "
    "do not draw labels, signs, UI boxes, title cards, or placeholder text."
)


def _name_identity_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def _majority_vote(values: list[str]) -> str:
    if not values:
        return ""
    counts: dict[str, int] = {}
    for v in values:
        if not v:
            continue
        counts[v] = counts.get(v, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda item: (item[1], item[0]))[0]


def _infer_micro_env(text_low: str, macro: str) -> str:
    if any(k in text_low for k in ("cratere", "crater")):
        return "crater"
    if any(k in text_low for k in ("foresta", "forest", "giungla", "jungle")):
        return "forest"
    if any(k in text_low for k in ("strada", "street", "melegnano", "city", "citta", "città")):
        return "city_exterior"
    if any(k in text_low for k in ("tetto", "rooftop")):
        return "rooftop"
    if any(k in text_low for k in ("aula", "classroom", "lezione", "politecnico")):
        return "classroom"
    if any(k in text_low for k in ("laboratorio", "lab", "officina", "workshop")):
        return "lab"
    if any(k in text_low for k in ("corridoio", "corridor")):
        return "corridor"
    if any(k in text_low for k in ("camera", "stanza", "bedroom", "letto", "lavatrice", "casa", "house")):
        return "house_room"
    return "city_exterior" if macro == "outside" else "house_room"


def _infer_panel_environment(panel: dict) -> tuple[str, str, str, str, list[str], str]:
    contract = panel.get("narrative_contract") or {}
    if isinstance(contract, dict):
        camera = contract.get("camera_location") or {}
        macro = (camera.get("macro_env") or "").strip().lower()
        micro = (camera.get("micro_env") or "").strip()
        if macro in ("inside", "outside"):
            scene_text = " ".join(
                str(panel.get(key) or "")
                for key in (
                    "setting",
                    "action",
                    "caption",
                    "context_slice",
                    "environment_state",
                    "scene_understanding_llm",
                )
            )
            scene_low = scene_text.lower()
            if not micro:
                micro = _infer_micro_env(scene_low, macro)
            time_of_day = "night"
            if any(k in scene_low for k in ("mattina", "morning")):
                time_of_day = "morning"
            elif any(k in scene_low for k in ("pomeriggio", "afternoon")):
                time_of_day = "afternoon"
            elif any(k in scene_low for k in ("sera", "evening", "tramonto", "sunset")):
                time_of_day = "evening"

            weather = "clear"
            if any(k in scene_low for k in ("pioggia di sangue", "blood rain", "gocce di un liquido rosso", "era sangue")):
                weather = "blood_rain"
            elif any(k in scene_low for k in ("pioggia", "rain", "tempesta", "storm")):
                weather = "rain"

            special_fx: list[str] = []
            for fx, keywords in (
                ("fire", ("incend", "fiamm", "fire", "ember")),
                ("smoke", ("fumo", "smoke")),
                ("bee_swarm", ("sciame", "ape", "api", "bee", "bees")),
                ("purple_sky", ("cielo viola", "cielo nero-violaceo", "purple sky", "violace", "sky violet")),
                ("blood_rain", ("pioggia di sangue", "blood rain", "era sangue")),
            ):
                if any(k in scene_low for k in keywords):
                    special_fx.append(fx)

            atmosphere = "calm"
            if any(k in scene_low for k in ("orrore", "horror", "terribile", "ominous", "sinistro")):
                atmosphere = "ominous"
            elif any(k in scene_low for k in ("scontro", "fight", "combat", "battaglia", "chaos")):
                atmosphere = "chaotic"
            elif any(k in scene_low for k in ("tensione", "tense", "sfida")):
                atmosphere = "tense"
            return macro, micro, time_of_day, weather, special_fx, atmosphere

    char_env_map = panel.get("character_environment_map") or {}
    macro_votes: list[str] = []
    micro_votes: list[str] = []
    for data in char_env_map.values():
        if not isinstance(data, dict):
            continue
        macro = (data.get("macro_env") or "").strip().lower()
        micro = (data.get("micro_env") or "").strip()
        if macro in ("inside", "outside"):
            macro_votes.append(macro)
        if micro:
            micro_votes.append(micro)

    scene_text = " ".join(
        str(panel.get(key) or "")
        for key in (
            "setting",
            "action",
            "caption",
            "context_slice",
            "environment_state",
            "scene_understanding_llm",
        )
    )
    scene_low = scene_text.lower()

    macro = _majority_vote(macro_votes)
    if not macro:
        if (
            any(k in scene_low for k in ("interno", "inside", "indoor", "stanza", "camera", "bedroom"))
            and any(k in scene_low for k in ("porta", "door", "corridoio", "corridor"))
        ):
            macro = "inside"
        elif any(
            k in scene_low for k in (
                "esterno", "outside", "outdoor", "strada", "street", "cielo",
                "melegnano", "foresta", "forest", "giungla", "jungle",
                "cratere", "crater",
            )
        ):
            macro = "outside"
        elif any(
            k in scene_low for k in (
                "interno", "inside", "indoor", "stanza", "camera", "bedroom",
                "casa", "house", "aula", "classroom", "lab", "lavatrice",
            )
        ):
            macro = "inside"
        else:
            macro = "inside"

    micro = _majority_vote(micro_votes) or _infer_micro_env(scene_low, macro)

    time_of_day = "night"
    if any(k in scene_low for k in ("mattina", "morning")):
        time_of_day = "morning"
    elif any(k in scene_low for k in ("pomeriggio", "afternoon")):
        time_of_day = "afternoon"
    elif any(k in scene_low for k in ("sera", "evening", "tramonto", "sunset")):
        time_of_day = "evening"

    weather = "clear"
    if any(k in scene_low for k in ("pioggia di sangue", "blood rain", "gocce di un liquido rosso", "era sangue")):
        weather = "blood_rain"
    elif any(k in scene_low for k in ("pioggia", "rain", "tempesta", "storm")):
        weather = "rain"

    special_fx: list[str] = []
    for fx, keywords in (
        ("fire", ("incend", "fiamm", "fire", "ember")),
        ("smoke", ("fumo", "smoke")),
        ("bee_swarm", ("sciame", "ape", "api", "bee", "bees")),
        ("purple_sky", ("cielo viola", "cielo nero-violaceo", "purple sky", "violace", "sky violet")),
        ("blood_rain", ("pioggia di sangue", "blood rain", "era sangue")),
    ):
        if any(k in scene_low for k in keywords):
            special_fx.append(fx)

    if any(k in scene_low for k in ("esplos", "shockwave", "tornado", "vortice", "raffica", "battle", "battaglia", "fight")):
        atmosphere = "chaotic"
    elif any(k in scene_low for k in ("chimera", "malizia", "orrore", "blood_rain", "sangue", "ombra", "sinistro", "omin")):
        atmosphere = "ominous"
    elif any(k in scene_low for k in ("sfida", "duello", "faceoff", "tense", "teso")):
        atmosphere = "tense"
    else:
        atmosphere = "calm"

    return macro, micro, time_of_day, weather, special_fx, atmosphere


def _infer_form_from_state_label(label: str) -> CharacterForm | None:
    text = (label or "").strip().lower()
    if not text or text in ("default", "normal", "scene_default", "base"):
        return None
    if any(k in text for k in ("injur", "ferit", "wound", "hurt")):
        return CharacterForm.INJURED
    if any(k in text for k in ("exhaust", "stremat", "fatig")):
        return CharacterForm.EXHAUSTED
    if any(k in text for k in ("transform", "chimera", "centaur", "centauro", "berserk", "form", "metamorf")):
        return CharacterForm.TRANSFORMED
    if any(k in text for k in ("power", "super", "aura", "charged", "awaken")):
        return CharacterForm.POWERED_UP
    return None


def _build_story_alias_entries(
    bible: dict,
) -> tuple[dict[str, str], list[tuple[re.Pattern[str], str]], set[str]]:
    alias_map: dict[str, str] = {}
    visual_patterns: list[tuple[re.Pattern[str], str]] = []
    known: set[str] = set()
    chars = (bible.get("characters") or {}) if isinstance(bible, dict) else {}
    seen_pairs: set[tuple[str, str]] = set()
    for primary, meta in chars.items():
        if not isinstance(meta, dict):
            continue
        known.add(primary)
        pkey = _name_identity_key(primary)
        if pkey:
            alias_map[pkey] = primary
        visual_score = 0
        for key in (
            "hair", "eyes", "skin", "signature_outfit",
            "distinctive_features", "gender_presentation", "build",
        ):
            val = str(meta.get(key) or "").strip().lower()
            if val and val not in ("unspecified", "none", "null", "n/a"):
                visual_score += 1
        aliases = [primary] + list(meta.get("aliases") or [])
        for alias in aliases:
            alias_txt = str(alias or "").strip()
            if not alias_txt:
                continue
            alias_map[_name_identity_key(alias_txt)] = primary
            if visual_score <= 0:
                continue
            if primary.lower() == "la lavatrice" and alias_txt.lower() == "lavatrice":
                continue
            pair = (_name_identity_key(alias_txt), primary)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            visual_patterns.append((
                re.compile(
                    rf"(?<![A-Za-zÀ-ú0-9]){re.escape(alias_txt)}(?![A-Za-zÀ-ú0-9])",
                    re.IGNORECASE,
                ),
                primary,
            ))
    return alias_map, visual_patterns, known


def _derive_panel_characters(panel: dict, bible: dict) -> list[str]:
    alias_map, visual_patterns, known = _build_story_alias_entries(bible or {})
    recovered: list[str] = []
    offscreen_only = bool(panel.get("offscreen_environment_panel")) and not (panel.get("characters_present") or [])

    def _push(name: str) -> None:
        raw = str(name or "").strip()
        if not raw:
            return
        key = _name_identity_key(raw)
        canon = alias_map.get(key, raw)
        if canon.lower() in {"", "narrator", "scene", "unknown", "none"}:
            return
        if known and canon not in known:
            return
        if canon not in recovered:
            recovered.append(canon)

    for name in panel.get("characters_present") or []:
        _push(str(name))
    if offscreen_only:
        return recovered

    for name in list((panel.get("character_states") or {}).keys()) + list((panel.get("outfit_override") or {}).keys()):
        _push(str(name))
    for d in (panel.get("dialog") or []):
        if str(d.get("character") or "").strip().lower().startswith("offscreen "):
            continue
        _push(str(d.get("character") or ""))
    for field in ("subject_llm", "pov_character_llm"):
        _push(str(panel.get(field) or ""))
    if not bool(panel.get("offscreen_environment_panel")):
        for name in (panel.get("character_environment_map") or {}).keys():
            _push(str(name))

    blob = " ".join(
        str(panel.get(k) or "")
        for k in ("scene_understanding_llm", "setting", "action")
    )
    for pat, canonical in visual_patterns:
        if pat.search(blob):
            _push(canonical)

    return recovered


_HYBRID_KEYWORDS = (
    "chimera", "hybrid creature", "creatura ibrida",
)
_HYBRID_REVEAL_KEYWORDS = (
    "appare", "apparve", "appears", "appeared", "emerge", "emerges",
    "materializza", "materialized", "si dissolse", "dissolved",
    "reveal", "revealed",
)
_HYBRID_OBSERVER_VERBS = (
    "fissa", "fissò", "guarda", "guardò", "osserva", "osservò",
    "vede", "vide", "percepisce", "percepì", "nota", "notò",
    "stares at", "looks at", "watches", "observes", "sees",
)


def _scene_mentions_hybrid(scene_low: str) -> bool:
    return any(k in scene_low for k in _HYBRID_KEYWORDS)


def _scene_name_pattern(name: str) -> str:
    raw = (name or "").strip().lower()
    if not raw:
        return ""
    return rf"(?<![a-z0-9-]){re.escape(raw)}(?![a-z0-9-])"


def _resolve_hybrid_focus_from_text(
    scene_text: str,
    names: list[str],
    subject_hint: str = "",
    pov_hint: str = "",
    ordered_names: list[str] | None = None,
) -> dict[str, object]:
    scene_low = (scene_text or "").lower()
    if not _scene_mentions_hybrid(scene_low):
        return {"is_hybrid": False, "target": None, "observers": [], "focus_only": False}

    ordered = list(ordered_names or names or [])
    canonical_names: list[str] = []
    for name in ordered:
        if name and name not in canonical_names:
            canonical_names.append(name)

    observer_blob = "|".join(re.escape(v) for v in _HYBRID_OBSERVER_VERBS)
    scores: dict[str, int] = {}
    for name in canonical_names:
        pat = _scene_name_pattern(name)
        if not pat:
            continue
        score = 0
        if re.search(rf"hybrid target\s*:\s*{pat}", scene_low):
            score += 50
        if re.search(
            rf"(chimera|creatura|hybrid creature|creatura ibrida)[^.!?\n]{{0,48}}{pat}",
            scene_low,
        ):
            score += 9
        if re.search(
            rf"{pat}[^.!?\n]{{0,48}}(chimera|creatura|hybrid creature|creatura ibrida|trasformat|fused|fusa|fusione)",
            scene_low,
        ):
            score += 10
        if re.search(
            rf"{pat}[^.!?\n]{{0,28}}(hybrid creature|creatura ibrida)",
            scene_low,
        ):
            score += 10
        if re.search(rf"{pat}[^.!?\n]{{0,18}}(?:{observer_blob})", scene_low):
            score -= 6
        if _name_identity_key(subject_hint) == _name_identity_key(name):
            score += 6
        if _name_identity_key(pov_hint) == _name_identity_key(name):
            score -= 2
        if ordered and ordered[-1] == name:
            score += 1
        scores[name] = score

    target = None
    if scores:
        best_name, best_score = max(scores.items(), key=lambda item: (item[1], item[0]))
        if best_score > 0:
            target = best_name

    if not target:
        clean_subject = (subject_hint or "").strip()
        if clean_subject and clean_subject.lower() not in {"scene", "narrator", "unknown", "none"}:
            target = clean_subject
        elif len(canonical_names) == 1:
            target = canonical_names[0]
        elif canonical_names:
            target = canonical_names[-1]

    observers: list[str] = []
    if target:
        target_pat = _scene_name_pattern(target)
        for name in canonical_names:
            if name == target:
                continue
            pat = _scene_name_pattern(name)
            if not pat:
                continue
            if re.search(
                rf"{pat}[^.!?\n]{{0,24}}(?:{observer_blob})[^.!?\n]{{0,56}}{target_pat}",
                scene_low,
            ):
                observers.append(name)
            elif _name_identity_key(pov_hint) == _name_identity_key(name):
                observers.append(name)

    focus_only = bool(target) and not observers and not (subject_hint or "").strip()
    if any(k in scene_low for k in _HYBRID_REVEAL_KEYWORDS) and not observers:
        focus_only = True

    return {
        "is_hybrid": True,
        "target": target,
        "observers": observers,
        "focus_only": focus_only,
    }


def _detect_hybrid_panel_focus(panel: dict, bible: dict | None = None) -> dict[str, object]:
    alias_map, _, _ = _build_story_alias_entries(bible or {})
    names = _derive_panel_characters(panel, bible or {})

    def _canon(name: str) -> str:
        raw = str(name or "").strip()
        if not raw:
            return ""
        return alias_map.get(_name_identity_key(raw), raw)

    scene_text = " ".join(
        str(panel.get(k) or "")
        for k in (
            "scene_understanding_llm",
            "setting",
            "action",
            "caption",
            "context_slice",
            "camera_notes",
        )
    )
    subject_hint = _canon(str(panel.get("subject_llm") or ""))
    pov_hint = _canon(str(panel.get("pov_character_llm") or ""))
    return _resolve_hybrid_focus_from_text(
        scene_text=scene_text,
        names=names,
        subject_hint=subject_hint,
        pov_hint=pov_hint,
        ordered_names=names,
    )


def _build_hybrid_creature_block(ctx: PanelContext) -> str:
    scene_text = " ".join(
        part for part in (
            ctx.action,
            ctx.caption,
            ctx.camera_notes,
            *[(d.get("text") or "") for d in (ctx.dialog or [])],
        )
        if part
    )
    scene_low = scene_text.lower()
    if not _scene_mentions_hybrid(scene_low):
        return ""

    focus = _resolve_hybrid_focus_from_text(
        scene_text=scene_text,
        names=list(ctx.characters.keys()),
        ordered_names=list(ctx.characters.keys()),
    )
    target = str(focus.get("target") or "").strip()
    observers = [str(x).strip() for x in (focus.get("observers") or []) if str(x).strip()]

    lines = ["HYBRID CREATURE LOCK:"]
    lines.append(
        "Render the hybrid as ONE SINGLE fused organism with one continuous body,"
        " never as two separate beings standing next to each other."
    )
    lines.append(
        "If a transformed named character is present, preserve that character's established"
        " face and hair identity while changing the body according to the transformation."
    )
    if target:
        lines.append(
            f"Primary transformed subject is {target}; keep that character as the visual focus."
        )
    if observers:
        lines.append(
            f"Observer-only characters ({', '.join(observers[:2])}) remain fully human and secondary in frame."
        )
    return "\n".join(lines)


def _hybrid_transformed_characters(ctx: PanelContext) -> set[str]:
    scene_text = " ".join(
        part for part in (
            ctx.action,
            ctx.caption,
            ctx.camera_notes,
            *[(d.get("text") or "") for d in (ctx.dialog or [])],
        )
        if part
    )
    scene_low = scene_text.lower()
    if not _scene_mentions_hybrid(scene_low):
        return set()
    focus = _resolve_hybrid_focus_from_text(
        scene_text=scene_text,
        names=list(ctx.characters.keys()),
        ordered_names=list(ctx.characters.keys()),
    )
    target = str(focus.get("target") or "").strip()
    if target and target in ctx.characters:
        return {target}
    return set()

# ── Emotion → visual vocabulary ────────────────────────────────────────────────

_EMOTION_VISUAL: dict[Emotion, str] = {
    Emotion.NEUTRAL:      "calm composed expression, relaxed brow, neutral mouth",
    Emotion.DETERMINED:   "jaw set, eyes narrowed and forward-locked, fists clenched, "
                          "confident upright posture, slight forward lean",
    Emotion.FOCUSED:      "eyes razor-sharp, every other muscle still, predator stillness, "
                          "slight squint, vein faint on temple",
    Emotion.ANGRY:        "brow sharply furrowed, jaw clenched, teeth showing, "
                          "vein on forehead, glowing eyes, skin flushed",
    Emotion.FURIOUS:      "EXTREME FURY: face contorted, teeth bared in full snarl, "
                          "veins prominent on forehead and neck, eyes glowing or bloodshot, "
                          "hair standing / energy crackling around body",
    Emotion.MANIC:        "unhinged wide grin, eyes open too wide with tiny pupils, "
                          "head slightly tilted, laughter lines, unsettling energy",
    Emotion.SINISTER:     "half-lidded eyes with gleam, slow cold smile, eyebrow raised, "
                          "shadow cast dramatically over face, aura of menace",
    Emotion.SHOCKED:      "eyes wide open, pupils small, mouth open in O, "
                          "sweat drops, background impact lines",
    Emotion.SURPRISED:    "eyes and mouth open, eyebrows raised high, step back posture",
    Emotion.FEARFUL:      "eyes wide, pupils dilated, body shrinking backward, "
                          "cold sweat, lip quivering",
    Emotion.DESPERATE:    "eyes wild and pleading, reaching gesture, hair disheveled, "
                          "shadows under eyes, mouth open in silent scream",
    Emotion.SAD:          "downcast eyes, slightly trembling lip, hunched shoulders",
    Emotion.GRIEVING:     "tears streaming, eyes red-rimmed, hand to face or mouth, "
                          "body crumpled or sagging",
    Emotion.HAPPY:        "bright smile reaching eyes, relaxed open posture, slight sparkle",
    Emotion.JOYFUL:       "radiant wide smile, eyes closed in joy or sparkling open, "
                          "energy exuberant, fist raised or arms wide",
    Emotion.SMUG:         "one corner of mouth raised, arms crossed or hand on chin, "
                          "half-lidded superior look",
    Emotion.CONTEMPTUOUS: "full sneer, turned-away head, looking down nose at subject",
    Emotion.CONFUSED:     "head tilted, eyes uneven, question-mark energy, finger to chin",
}

# ── Lighting → scene direction ─────────────────────────────────────────────────

_LIGHTING_DIRECTIVE: dict[Lighting, str] = {
    Lighting.DAYLIGHT:     "bright natural daylight, soft shadows, warm white light, blue sky",
    Lighting.GOLDEN_HOUR:  "golden hour orange-amber sunlight, long dramatic shadows, warm tones",
    Lighting.OVERCAST:     "flat diffuse grey light, muted colors, no harsh shadows",
    Lighting.NIGHT:        "deep night darkness, stars or moonlight, high contrast shadows, "
                           "cool blue ambient",
    Lighting.NIGHT_CITY:   "night city scene, warm orange streetlight glow from below, "
                           "neon color splashes, deep shadows between lights",
    Lighting.DIM_INDOOR:   "dim interior lighting, lamp or window light source, warm pool of light "
                           "with surrounding shadow, intimate atmosphere",
    Lighting.BRIGHT_INDOOR:"bright interior, overhead lighting, clean even illumination",
    Lighting.MAGICAL:      "supernatural glow from below/above, magical particle effects, "
                           "spectral colors, atmosphere of power",
    Lighting.FIRE_LIT:     "flickering fire-orange light from below, dancing shadows, "
                           "deep reds and blacks, ember sparks",
    Lighting.OMINOUS:      "oppressive shadow with sliver of light, single harsh rim light, "
                           "heavy atmospheric foreboding",
    Lighting.COMBAT_FLASH: "energy burst light source mid-panel, ki/aura glow illuminates fighters, "
                           "multiple colored light sources competing",
}

# ── Atmosphere → background direction ────────────────────────────────────────

_ATMOSPHERE_DIRECTIVE: dict[str, str] = {
    "calm":      "peaceful background, clean environment, no dust or debris",
    "tense":     "cracked ground, dust particles hanging, ominous sky, "
                 "debris frozen mid-air as if time slowing",
    "chaotic":   "destruction everywhere, rubble flying, dust clouds, "
                 "shockwave ripples in the environment",
    "ominous":   "dark swirling sky, unnatural colors, oppressive atmosphere, "
                 "environment itself seems hostile",
    "mystical":  "ethereal particles, glowing runes or patterns in air, "
                 "space between physical reality bending",
}


# ── Core build functions ───────────────────────────────────────────────────────

def build_from_context(
    ctx: PanelContext,
    style: str,
    color_mode: str = "color",
    reader_states: dict | None = None,
) -> tuple[str, str]:
    """
    Primary entry point: builds (positive_prompt, negative_prompt) from PanelContext.

    reader_states (optional): dict[char_name → PanelCharacterState-like dict]
        When provided (from ChapterReader), these LLM-verified states are used
        to strengthen the environment and character descriptions in the prompt,
        overriding ambiguous WorldState-derived values.
    """
    style_block = (STYLE_BLOCKS_BW if color_mode == "bw" else STYLE_BLOCKS).get(
        style, STYLE_BLOCKS["manga"]
    )
    shot_desc = SHOT_DESCRIPTIONS.get(ctx.shot_type, SHOT_DESCRIPTIONS["MS"])

    # ── Character block ──────────────────────────────────────────────────────
    char_block = _build_character_block(ctx, reader_states=reader_states)

    # ── Environment block ────────────────────────────────────────────────────
    env_block = _build_environment_block(ctx.environment, reader_states=reader_states)

    # ── Emotion block ────────────────────────────────────────────────────────
    emotion_block = _build_emotion_block(ctx)

    # ── Action block ─────────────────────────────────────────────────────────
    action_block = _build_action_block(ctx)
    staging_block = _build_staging_block(ctx)
    hybrid_block = _build_hybrid_creature_block(ctx)

    # ── Importance hints ─────────────────────────────────────────────────────
    detail_hint = {
        "splash": "MAXIMUM DETAIL — landmark chapter splash panel; treat this as a poster-quality piece",
        "wide":   "HIGH DETAIL — wide important panel; every element sharp and readable",
        "normal": "STANDARD DETAIL — clean, well-composed, professionally rendered",
        "small":  "FOCUSED INSERT — tight framing, crisp detail on primary subject only",
    }.get(ctx.layout_importance, "STANDARD DETAIL")

    occupancy_hint = {
        "splash": "COMPOSITION: key subject occupies 40-60% of panel; dramatic silhouette; "
                  "environment fully rendered behind",
        "wide":   "COMPOSITION: main subject occupies 55-70%; environment clearly readable",
        "normal": "COMPOSITION: main subject occupies 65-80%; clear body language readable",
        "small":  "COMPOSITION: main subject occupies 80-92%; tight frame, minimal background",
    }.get(ctx.layout_importance, "COMPOSITION: keep subject large and clearly readable.")

    framing_safety = (
        "FRAMING SAFETY: every visible face, head, and speaking expression must be fully inside "
        "the panel with clear breathing room; no cut-off foreheads, chins, eyes, or mouths. "
        "Keep the upper-left corner as simple background only, free of important faces and free of writing."
    )

    # ── Corrections ──────────────────────────────────────────────────────────
    corrections_block = _build_corrections_block(ctx.corrections)

    # ── Identity anchor (end of prompt = highest attention) ──────────────────
    identity_anchor = _build_identity_anchor(ctx)

    # ── Flashback annotation ─────────────────────────────────────────────────
    flashback_block = ""
    if ctx.is_flashback:
        label = ctx.flashback_label or "Past"
        flashback_block = (
            f"\nFLASHBACK PANEL ({label}): "
            "add subtle vignette darkening at edges, slightly desaturated color palette, "
            "soft hazy focus at borders while center remains sharp"
        )

    # ── Chapter palette lock ─────────────────────────────────────────────────
    palette_block = (
        f"\n{ctx.chapter_palette}" if ctx.chapter_palette else ""
    )

    # ── AI-reader continuity lock (when available) ────────────────────────────
    reader_lock = _build_reader_lock_block(reader_states)

    # ── Assemble ─────────────────────────────────────────────────────────────
    positive = f"""STYLE: {style_block}
{detail_hint}
{occupancy_hint}
{framing_safety}
{palette_block}

ENVIRONMENT:
{env_block}

SCENE:
- Shot: {shot_desc}
- Action: {action_block}
{f"- Camera: {ctx.camera_notes}" if ctx.camera_notes else ""}
{staging_block}

{char_block}
{hybrid_block}

{emotion_block}
{flashback_block}
{reader_lock}
{corrections_block}
{identity_anchor}
{NO_TEXT_BLOCK}"""

    negative = _build_negative(color_mode)
    return positive.strip(), negative


def _build_character_block(
    ctx: PanelContext,
    reader_states: dict | None = None,
) -> str:
    if not ctx.characters:
        return "CHARACTER BLOCK: No characters — environment/establishing panel only."

    lines: list[str] = ["CHARACTERS (STRICT VISUAL IDENTITY — do NOT deviate):"]
    transformed_names = _hybrid_transformed_characters(ctx)
    for name, cps in ctx.characters.items():
        lines.append(f"\n  ► {name}")
        # Apply canonical stabilizers so wrong bible data never reaches the prompt
        stable_outfit = _stabilise_outfit(name, cps.effective_outfit)
        stable_hair, stable_eyes = _stabilise_hair_eyes(
            name, cps.effective_hair, cps.canonical_eyes
        )
        transformed_hybrid = name in transformed_names
        # Reader override: if AI confirmed an explicit outfit change, use it
        # (but still run through the stabiliser so red-hoodie lock is preserved)
        if reader_states:
            rstate = (reader_states or {}).get(name) or {}
            if (
                rstate.get("outfit_explicitly_changed")
                and rstate.get("outfit")
                and rstate["outfit"].lower() not in ("canonical", "unchanged", "")
            ):
                stable_outfit = _stabilise_outfit(name, rstate["outfit"])
        parts = []
        if cps.canonical_gender:     parts.append(f"gender={cps.canonical_gender}")
        if cps.canonical_age:        parts.append(f"age={cps.canonical_age}")
        if cps.canonical_skin:       parts.append(f"skin={cps.canonical_skin}")
        if stable_hair:              parts.append(f"hair={stable_hair}")
        if stable_eyes:              parts.append(f"eyes={stable_eyes}")
        if stable_outfit and not transformed_hybrid:
            parts.append(f"outfit={stable_outfit[:80]}")
        if cps.distinctive_features: parts.append(f"features={cps.distinctive_features[:50]}")
        if cps.current_form != CharacterForm.NORMAL:
            parts.append(f"FORM={cps.current_form.value}")
        if cps.aura_active:          parts.append(f"aura={cps.aura_active}")
        if cps.injuries:             parts.append(f"injuries={','.join(cps.injuries[:3])}")
        lines.append(f"    Identity: {', '.join(p for p in parts if p)}")

        # Reference sheet instruction
        if name in ctx.available_sheets or cps.name in ctx.available_sheets:
            lines.append(
                f"    REFERENCE LOCK: match saved character sheet for {name} exactly; "
                "same face, hair, body type, and clothing silhouette."
            )
        else:
            lines.append(f"    FACE LOCK: preserve identical face structure, hairline, "
                         f"jaw shape as established — no drift.")
        if stable_outfit and not transformed_hybrid:
            lines.append(
                f"    CLOTHING LOCK: {name} wears exactly this outfit in this panel: "
                f"{stable_outfit[:120]}. No jacket swaps, no shirt color swaps, no random logos."
            )

        if transformed_hybrid:
            lines.append(
                "    TRANSFORMATION OVERRIDE: hybrid/transformed anatomy replaces the"
                " normal clothing silhouette where necessary, but the face identity"
                " and hair identity must stay recognizable."
            )

        # Form-specific additions
        if cps.current_form == CharacterForm.POWERED_UP:
            lines.append(f"    POWER-UP STATE: aura={cps.aura_active or 'golden'}; "
                         "hair may stand/float; energy crackling; eyes glowing")
        elif cps.current_form == CharacterForm.INJURED:
            inj = ", ".join(cps.injuries[:3]) if cps.injuries else "visible battle damage"
            lines.append(f"    INJURY STATE: {inj}; torn clothing, dust, fatigue visible")
        elif cps.current_form == CharacterForm.TRANSFORMED:
            lines.append("    TRANSFORMED STATE: significantly altered appearance as described")

        # Props
        if cps.props_held:
            lines.append(f"    HOLDING: {', '.join(cps.props_held[:3])}")

    if len(ctx.characters) > 1:
        names = list(ctx.characters.keys())
        lines.append(
            f"\n  CROSS-CHARACTER LOCK: Do NOT transfer face, hair, outfit, or traits "
            f"between {' and '.join(names)}. Each character is visually distinct."
        )
    return "\n".join(lines)


def _build_environment_block(
    env: "EnvironmentState",
    reader_states: dict | None = None,
) -> str:
    # Use reader-confirmed location if available with sufficient confidence
    macro = env.macro
    micro = env.micro
    if reader_states:
        # Take the majority vote of present characters' reader locations
        macros: list[str] = []
        micros: list[str] = []
        for rstate in reader_states.values():
            rm = (rstate or {}).get("macro_env", "")
            if rm in ("inside", "outside"):
                macros.append(rm)
            rmi = (rstate or {}).get("micro_env", "")
            if rmi:
                micros.append(rmi)
        if macros:
            # Majority wins; tie → keep WorldState value
            outside_votes = macros.count("outside")
            inside_votes  = macros.count("inside")
            if outside_votes > inside_votes:
                macro = "outside"
            elif inside_votes > outside_votes:
                macro = "inside"
        if micros:
            # Use most-common micro location
            micro = max(set(micros), key=micros.count)

    # Re-derive lighting if reader overrode macro (avoid "dim_indoor" for outdoor panels)
    lighting_src = env.lighting
    if macro != env.macro:
        # Macro was overridden by reader — infer appropriate lighting
        from manga_agents.world_state import Lighting as _Lighting
        if macro == "outside":
            if env.time_of_day == "night":
                lighting_src = _Lighting.NIGHT_CITY if "city" in micro else _Lighting.NIGHT
            elif env.time_of_day in ("morning", "afternoon"):
                lighting_src = _Lighting.DAYLIGHT
            else:
                lighting_src = _Lighting.GOLDEN_HOUR
        else:
            lighting_src = _Lighting.DIM_INDOOR
    lighting = _LIGHTING_DIRECTIVE.get(lighting_src, lighting_src.value if hasattr(lighting_src, 'value') else str(lighting_src))
    atmosphere = _ATMOSPHERE_DIRECTIVE.get(env.atmosphere, env.atmosphere)
    parts = [
        f"- Location: {macro}/{micro}",
        f"- Lighting: {lighting}",
        f"- Time: {env.time_of_day}",
        f"- Atmosphere: {atmosphere}",
    ]
    if env.weather != "clear":
        if env.weather == "blood_rain":
            parts.append(
                "- Weather: BLOOD RAIN — thick red droplets falling from dark sky, "
                "surfaces stained red, surreal horror atmosphere"
            )
        else:
            parts.append(f"- Weather: {env.weather}")
    if env.special_fx:
        fx_desc = {
            "fire": "active fire burning in scene, flickering orange-red flames, "
                    "smoke rising, ember particles",
            "blood_rain": "crimson rain falling, surfaces wet with red",
            "purple_sky": "sky turned unnatural deep violet, oppressive and supernatural",
            "bee_swarm":  "dense swarm of bees spiraling in background, ominous",
            "smoke":      "thick smoke drifting through scene",
        }
        for fx in env.special_fx:
            parts.append(f"- FX: {fx_desc.get(fx, fx)}")
    return "\n".join(parts)


def _build_emotion_block(ctx: PanelContext) -> str:
    em = ctx.emotion_dominant
    intensity = ctx.emotion_intensity
    visual = _EMOTION_VISUAL.get(em, "neutral expression")

    intensity_mod = ""
    if intensity > 0.85:
        intensity_mod = " — MAXIMUM INTENSITY, exaggerate every expression cue"
    elif intensity > 0.6:
        intensity_mod = " — strong, clearly readable emotion"
    elif intensity < 0.3:
        intensity_mod = " — subtle, understated emotion"

    lines = [f"EMOTIONAL TONE: {em.value.upper()}{intensity_mod}",
             f"Expression guide: {visual}"]

    if ctx.emotion_transition:
        lines.append(f"Emotion arc: {ctx.emotion_transition}")

    # Per-character mouth cues from dialog
    for d in (ctx.dialog or []):
        ch = (d.get("character") or "").strip()
        if not ch or ch.lower() in ("narrator", "unknown"):
            continue
        t = (d.get("type") or "speech").lower()
        if t in ("speech", "shout"):
            lines.append(f"  {ch}: mouth OPEN mid-speech, speaking expression")
        elif t == "thought":
            lines.append(f"  {ch}: mouth closed, introspective inward gaze")
        elif t == "whisper":
            lines.append(f"  {ch}: lips barely parted, leaning forward slightly")

    return "\n".join(lines)


def _build_action_block(ctx: PanelContext) -> str:
    action = ctx.action
    bt = ctx.beat_type

    # Fight-specific enhancements
    if "fight" in bt:
        return _enhance_fight_action(action, bt, ctx)

    # Transition
    if bt == "transition":
        return action + " — show character in motion through doorway or threshold; body mid-stride"

    # Thought
    if bt == "thought":
        return action + " — internal thought; character's face dominates, introspective expression; "  \
                        "optional: thought bubble space left at top margin"

    # Revelation
    if bt == "revelation":
        return action + " — REVELATION MOMENT: dramatic lighting shift, character's face in shock/wonder, "  \
                        "subject of revelation clearly visible"

    # Flashback boundary
    if bt in ("flashback_start", "flashback_end"):
        return action + " — TEMPORAL SHIFT panel; vignette effect, cross-fade implied"

    return action


def _build_staging_block(ctx: PanelContext) -> str:
    """Panel-level composition guard against passive lineup staging."""
    scene = " ".join(
        str(x or "")
        for x in (
            ctx.action,
            ctx.caption,
            ctx.camera_notes,
            ctx.environment.micro,
            ctx.environment.macro,
        )
    )
    low = scene.lower()
    chars = list(ctx.characters.keys())
    lines: list[str] = ["STAGING LOCK:"]
    dynamic = any(k in low for k in (
        "corre", "correndo", "fuga", "rifugio", "scappa", "indietreg",
        "sobbalz", "orrore", "terror", "paura", "spavent", "fight",
        "scontro", "duello", "sfida", "attacc", "reaction", "reazione",
    ))

    lines.append(
        "- Integrate characters into the environment: feet contact the ground, cast shadows, "
        "body overlaps foreground/background objects, and camera perspective matches the room/street. "
        "No cutout sticker figures pasted onto a backdrop."
    )
    lines.append(
        "- Avoid straight-on centered full-body posing unless the action explicitly calls for a portrait. "
        "Prefer 3/4 angle, profile, over-the-shoulder, low angle, Dutch angle, or foreground/background depth."
    )

    if any(k in low for k in ("bussare", "porta chiusa", "voce del padre", "voce di suo padre", "offscreen parent")):
        lines.append(
            "- Door/voice beat: show a closed or cracked bedroom door and corridor light; "
            "the parent voice is offscreen. Do NOT show anyone talking on a phone. "
            "Do NOT draw speech balloons or text inside the artwork; bubbles are added later."
        )

    contract_mode_match = re.search(r"NARRATIVE_CONTRACT_ALLOWED_VIEW_MODE=([a-z_]+)", scene)
    contract_view_mode = contract_mode_match.group(1) if contract_mode_match else ""
    window_view = (
        any(k in low for k in (
            "finestra", "window", "vetro", "oltre il vetro", "through the window",
            "through window", "guardò fuori", "guardo fuori", "guarda fuori",
            "looked out", "looking out", "looks out", "window-view lock",
        ))
        and any(k in low for k in (
            "fuori", "outside", "esterno", "battle", "battaglia", "scontro",
            "battlefield", "campo di battaglia", "incendio", "cielo", "paesaggio",
            "landscape", "sangue", "aura",
        ))
    )
    if contract_view_mode and contract_view_mode != "through_window":
        window_view = False
    if window_view:
        lines.append(
            "- Window observation beat: the observer remains INSIDE the room, framed by a visible "
            "window frame/glass in the foreground or midground, looking out at the exterior scene. "
            "The outside landscape is beyond the glass only. Do NOT place the observer outdoors."
        )

    shadow_reveal = (
        any(k in low for k in ("nemesis", "tra le ombre", "shadow", "figura sottile", "malizia", "sinistro"))
        and any(k in low for k in ("solo", "offscreen", "materializz", "reveal", "appar"))
    )
    if shadow_reveal:
        lines.append(
            "- Nemesis reveal: isolate the named nemesis alone in the shadows, partly silhouetted, looming from darkness; "
            "do NOT place the nemesis shoulder-to-shoulder with the protagonist or allies. "
            "The nemesis is the single visible human figure; do not add a second shadow person."
        )

    if any(k in low for k in ("dietro", "behind")):
        lines.append(
            "- Honor spatial words exactly: if someone is 'dietro/behind' another character, draw them behind, "
            "smaller or partially occluded, not standing frontally in front."
        )
    if any(k in low for k in ("orrore", "terror", "paura", "spavent", "sobbalz")):
        lines.append(
            "- Fear reaction: wide eyes, hunched shoulders, recoiling step, hands tense near chest or mouth, "
            "weight shifted backward. Do NOT use a calm confident stance."
        )
    if any(k in low for k in ("corre", "correndo", "fuga", "rifugio", "scappa")):
        lines.append(
            "- Running/fleeing beat: body leaning into motion, one foot off the ground, hair/clothes trailing, "
            "motion lines or blur, frightened expression, looking back or toward refuge. No happy jogging pose."
        )
    if (
        any(k in low for k in ("corre", "correndo", "fuga", "rifugio", "scappa", "flee", "running away"))
        and any(k in low for k in ("verso ", "toward ", "towards ", "casa di ", "'s house", "refuge", "rifugio"))
    ):
        lines.append(
            "- Refuge-destination rule: if the source says a character runs/flees toward a named person, "
            "house, or refuge, the runner is the active subject. Do not reverse the direction, and do not "
            "show the destination person on-screen unless the source explicitly says the runner has reached them."
        )

    if len(chars) >= 2:
        lines.append(
            "- Multi-character staging must show a story relationship: foreground/background depth, "
            "reaction, movement, eye-lines, or confrontation. Avoid group-photo lineup."
        )
        if any(k in low for k in ("nemesis", "enemy", "nemico", "minaccia", "threat", "malizia", "sinistro", "fight", "duel")):
            lines.append(
                "- Hostile characters must not stand peacefully side by side facing camera; use distance, "
                "shadow, opposing angles, or an observer-reaction composition."
            )

    if not dynamic and len(lines) <= 3:
        lines.append(
            "- Pose characters in an active story beat, not neutral mannequin standing. "
            "Use clear gesture, gaze direction, body turn, and environmental interaction."
        )
    return "\n".join(lines)


def _enhance_fight_action(action: str, bt: str, ctx: PanelContext) -> str:
    base = action
    chars = list(ctx.characters.keys())
    attacker = chars[0] if chars else "attacker"
    defender = chars[1] if len(chars) > 1 else "defender"

    if "impact" in bt:
        return (
            base + f"\n    ► IMPACT FRAME: show the split-second of contact. "
            f"Radial speed lines from point of impact. Shockwave rings. "
            f"Debris/dust burst perpendicular to strike. {defender}'s clothing and pose "
            f"reacting at the contact point. Motion blur on striking limb. "
            "Camera locks on impact zone — this is the money shot."
        )
    if "exchange" in bt:
        return (
            base + f"\n    ► DYNAMIC EXCHANGE: both {attacker} and {defender} in motion simultaneously. "
            "Multiple speed-line layers at different directions. "
            f"{attacker} and {defender} MUST be facing each other — NEVER side-by-side posing. "
            "Show clear spatial relationship: who is attacking, who defending. "
            "At least one figure should have a limb blurred by motion."
        )
    if "power_up" in bt:
        chars_str = attacker
        return (
            base + f"\n    ► POWER-UP: {chars_str} surrounded by expanding aura. "
            "Energy crackles like lightning. Ground cracks beneath feet. "
            "Loose debris orbits the character. Hair floating upward. "
            "Camera low angle to make figure look massive and powerful. "
            "Atmospheric shockwave ripple expanding outward."
        )
    if "reaction" in bt:
        return (
            base + f"\n    ► REACTION SHOT: {defender} recoiling from impact. "
            "Body in involuntary motion — head snapping, torso twisting. "
            "Pain/shock expression. Sweat drops scattering. Motion blur on body."
        )
    # fight_open or fight_pause
    return (
        base + f"\n    ► FIGHT SCENE: {attacker} and {defender} are ENEMIES — "
        "show fierce eye contact, aggressive body language. "
        "NEVER peaceful side-by-side. NEVER both facing camera."
    )


def _build_reader_lock_block(reader_states: dict | None) -> str:
    """
    Emit a compact 'AI-VERIFIED STORY STATE' block when ChapterReader data
    is available.  This tells the image model the exact confirmed location
    and physical state of each character, derived from multiple LLM reads
    of the source text — not heuristics.

    The block is intentionally terse to avoid prompt bloat.
    """
    if not reader_states:
        return ""
    lines: list[str] = ["AI-VERIFIED STORY STATE (from multi-pass chapter analysis):"]
    for char, st in reader_states.items():
        macro = st.get("macro_env", "")
        micro = st.get("micro_env", "")
        phys  = st.get("physical_state", "normal")
        emo   = st.get("emotional_state", "")
        conf  = float(st.get("confidence") or 0.0)
        if conf < 0.40:
            continue   # skip low-confidence entries
        parts: list[str] = []
        if macro and micro:
            parts.append(f"location={macro}/{micro}")
        elif macro:
            parts.append(f"location={macro}")
        if phys and phys != "normal":
            parts.append(f"state={phys}")
        if emo:
            parts.append(f"emotion={emo}")
        if parts:
            lines.append(f"  • {char}: {', '.join(parts)}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def _build_corrections_block(corrections: dict[str, list[str]]) -> str:
    if not corrections:
        return ""
    lines = ["CONTINUITY CORRECTIONS (APPLY STRICTLY):"]
    for char, char_corrections in corrections.items():
        if char_corrections:
            for c in char_corrections[-4:]:  # last 4 per character
                lines.append(f"  • {char}: {c}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def _build_identity_anchor(ctx: PanelContext) -> str:
    """
    End-of-prompt identity anchor. Image models give highest attention to
    what appears near the end — so we repeat all critical identity locks here.
    """
    if not ctx.characters:
        return ""
    lines = ["\n── IDENTITY ANCHOR (highest priority — override any conflicting instruction) ──"]
    transformed_names = _hybrid_transformed_characters(ctx)
    for name, cps in ctx.characters.items():
        # Use stabilized values so wrong bible data can't override canonical appearance
        stable_outfit = _stabilise_outfit(name, cps.effective_outfit)
        stable_hair, stable_eyes = _stabilise_hair_eyes(
            name, cps.effective_hair, cps.canonical_eyes
        )
        anchor_parts = []
        if cps.canonical_gender: anchor_parts.append(f"GENDER={cps.canonical_gender}")
        if cps.canonical_age:    anchor_parts.append(f"AGE_LOOK={cps.canonical_age}")
        if cps.canonical_skin:   anchor_parts.append(f"SKIN={cps.canonical_skin}")
        if stable_hair:          anchor_parts.append(f"HAIR={stable_hair}")
        if stable_eyes:          anchor_parts.append(f"EYES={stable_eyes}")
        if cps.canonical_build:  anchor_parts.append(f"BUILD={cps.canonical_build}")
        if stable_outfit and name not in transformed_names:
            anchor_parts.append(f"OUTFIT={stable_outfit[:70]}")
        if cps.distinctive_features: anchor_parts.append(f"MARK={cps.distinctive_features[:50]}")
        lines.append(f"  {name}: {' | '.join(anchor_parts)}")
        if name in transformed_names:
            lines.append(
                f"  TRANSFORMATION PRIORITY: {name} is in a hybrid/transformed form;"
                " preserve face identity and hair identity, but transformation anatomy"
                " overrides normal outfit/body silhouette."
            )
        elif stable_outfit:
            lines.append(f"  OUTFIT LOCK: {name} wears EXACTLY: {stable_outfit[:80]}. "
                         "Do NOT invent variations, extra logos, or pattern changes.")
    lines.append("  ANTI-DRIFT: same face shape, jawline, nose, eye shape as all previous panels.")
    lines.append("  ANTI-SWAP: DO NOT swap gender or age between characters.")
    return "\n".join(lines)


def _build_negative(color_mode: str) -> str:
    base = (
        "text, words, letters, numbers, speech bubbles, dialog boxes, "
        "thought clouds, caption boxes, watermark, signature, logo text, "
        "subtitle, title card, location label, UI label, placeholder text, "
        "onomatopoeia, sound effect text, "
        "blurry, low quality, poorly drawn, bad anatomy, extra limbs, extra fingers, "
        "duplicate characters, inconsistent character design, "
        "deformed faces, deformed hands, ugly, artifacts, overexposed, washed out, "
        "inconsistent outfit, changed clothes, different hairstyle, altered hair length, "
        "changed face shape, different jawline, different nose, different eye shape, "
        "gender swap, wrong gender, female when male, male when female, "
        "two fighters side by side posing, both fighters facing camera, "
        "static duel pose, action figures, mannequin pose, group photo lineup, "
        "characters standing shoulder-to-shoulder without interaction, "
        "sticker-like character pasted on background, cutout figure, flat character overlay, "
        "front-facing centered full-body pose, calm pose during fear scene, happy running during danger scene, "
        "phone call during door knock scene, smartphone when door voice is specified, "
        "wall phone during door knock scene, telephone handset, extra in-art speech bubble, "
        "blank white rectangle, empty white box, placeholder panel, UI box, "
        "age drift, child face on adult, random unnamed background fighters, "
        "white hoodie when red specified, dark hoodie when red specified, "
        "black hoodie when red specified, wrong hoodie color, "
        "wrong outfit, changed jacket, changed pants, random jacket logo, "
        "orange hair when not specified, black hair when brown specified, "
        "green eyes when brown specified, blue eyes when brown specified, "
        "eye color cross-contamination between characters, "
        "character trait cross-contamination, multiple versions of same character, "
        "extra silhouette person, duplicate silhouette, second copy of same character, "
        "hybrid creature split into separate beings"
    )
    if color_mode == "bw":
        return base + ", color, vibrant colors, saturation, colorful"
    return base


def _stabilise_outfit(name: str, outfit: str) -> str:
    """
    Canonicalise known vague outfit descriptions to stable reproducible wording
    without adding project-specific costume overrides.
    """
    o = (outfit or "").strip()
    if not o:
        return o
    return o


def _stabilise_hair_eyes(name: str, hair: str, eyes: str) -> tuple[str, str]:
    """
    Return (stable_hair, stable_eyes), preserving bible/reference facts.
    Prevents LLM hallucinations ("dark → black", green-eye cross-contamination).
    """
    return hair, eyes


# ── Legacy shim ───────────────────────────────────────────────────────────────

def build_panel_prompt(
    panel: dict,
    bible: dict,
    style: str,
    corrections_buffer: list[str] | None = None,
    color_mode: str = "color",
    available_reference_sheets: set[str] | None = None,
) -> tuple[str, str]:
    """
    Backward-compatible shim.  Constructs a minimal PanelContext from a
    raw panel dict + bible dict and delegates to build_from_context.

    Used by any code that hasn't yet been updated to pass PanelContext.
    """
    from manga_agents.world_state import (
        WorldState, Emotion,
    )

    ws = WorldState.from_bible(bible)
    chars_present = _derive_panel_characters(panel, bible)
    contract = panel.get("narrative_contract") or {}
    if isinstance(contract, dict):
        known_names = set((bible or {}).get("characters", {}).keys())
        visible = contract.get("visible_cast")
        if isinstance(visible, list):
            locked_chars = [
                str(name).strip()
                for name in visible
                if str(name).strip() and (not known_names or str(name).strip() in known_names)
            ]
            chars_present = list(dict.fromkeys(locked_chars))
        forbidden = {
            str(name).strip()
            for name in (contract.get("forbidden_cast") or [])
            if str(name).strip()
        }
        if forbidden:
            chars_present = [name for name in chars_present if name not in forbidden]
    hybrid_focus = _detect_hybrid_panel_focus(panel, bible)
    hybrid_target = str(hybrid_focus.get("target") or "").strip()
    if hybrid_target and hybrid_target in chars_present:
        focused_chars: list[str] = [hybrid_target]
        if not bool(hybrid_focus.get("focus_only")):
            for observer in hybrid_focus.get("observers") or []:
                obs_name = str(observer or "").strip()
                if obs_name and obs_name in chars_present and obs_name not in focused_chars:
                    focused_chars.append(obs_name)
        if focused_chars:
            chars_present = focused_chars
    panel_spec = dict(panel)
    if isinstance(contract, dict) and contract:
        body_locations = contract.get("body_location_by_character") or {}
        if isinstance(body_locations, dict) and body_locations:
            locked_env = dict(panel_spec.get("character_environment_map") or {})
            for name, loc in body_locations.items():
                if not isinstance(loc, dict):
                    continue
                macro_loc = (loc.get("macro_env") or "").strip().lower()
                micro_loc = (loc.get("micro_env") or "").strip()
                if macro_loc in ("inside", "outside"):
                    locked_env[str(name)] = {
                        "macro_env": macro_loc,
                        "micro_env": micro_loc,
                        "narrative_contract": True,
                    }
            panel_spec["character_environment_map"] = locked_env
        locks = [
            str(lock).strip()
            for lock in (contract.get("hard_prompt_locks") or [])
            if str(lock).strip()
        ]
        mode = str(contract.get("allowed_view_mode") or "direct").strip() or "direct"
        if locks:
            base_action = (panel_spec.get("action") or "").strip()
            lock_text = "; ".join(locks[:5])
            panel_spec["action"] = (
                f"{base_action.rstrip('. ')}. NARRATIVE CONTRACT LOCK: {lock_text}"
            ).strip(". ")
        camera = contract.get("camera_location") or {}
        camera_macro = (camera.get("macro_env") or "").strip().lower()
        camera_micro = (camera.get("micro_env") or "").strip()
        if camera_macro in ("inside", "outside"):
            panel_spec["setting"] = (
                f"Narrative contract location: {camera_macro}/{camera_micro or 'scene'}; "
                "prompt prose is subordinate to body_location_by_character."
            )
        notes = (panel_spec.get("camera_notes") or "").strip()
        contract_note = f"NARRATIVE_CONTRACT_ALLOWED_VIEW_MODE={mode}"
        panel_spec["camera_notes"] = f"{notes} | {contract_note}" if notes else contract_note
    if hybrid_target:
        hybrid_visual_lock = (
            f"{hybrid_target} is shown as one continuous hybrid body, "
            "with anatomy drawn from this panel's description."
        )
        base_action = (panel_spec.get("action") or "").strip()
        if hybrid_visual_lock.lower() not in base_action.lower():
            panel_spec["action"] = (
                f"{base_action.rstrip('. ')}. {hybrid_visual_lock}".strip(". ")
            )

    # Inject flat corrections into each character
    if corrections_buffer:
        for name in chars_present:
            cps = ws._get_char(name)
            if cps:
                for c in corrections_buffer[-6:]:
                    cps.add_correction(c)

    macro, micro, time_of_day, weather, special_fx, atmosphere = _infer_panel_environment(panel_spec)
    ws.update_environment(macro, micro, reason="legacy panel prompt seed")
    ws.environment.time_of_day = time_of_day
    ws.environment.weather = weather
    ws.environment.special_fx = special_fx
    ws.environment.atmosphere = atmosphere
    ws.environment._update_lighting()

    # Use the panel environment as the default for everyone present, then let
    # per-character mappings refine it when the planner provided them.
    for name in chars_present:
        ws.relocate_character(name, macro, micro)
    for name, loc in (panel_spec.get("character_environment_map") or {}).items():
        if not isinstance(loc, dict):
            continue
        char_macro = (loc.get("macro_env") or macro).strip().lower()
        char_micro = (loc.get("micro_env") or micro).strip() or micro
        if char_macro not in ("inside", "outside"):
            char_macro = macro
        ws.relocate_character(name, char_macro, char_micro)

    for name, outfit in (panel.get("outfit_override") or {}).items():
        if (outfit or "").strip() and (outfit or "").strip().lower() != "default":
            ws.set_outfit(name, outfit)

    for name, state_label in (panel.get("character_states") or {}).items():
        form = _infer_form_from_state_label(str(state_label or ""))
        if form is not None:
            ws.set_character_form(name, form)

    emotion_str = (panel.get("emotion_dominant") or "neutral").lower()
    try:
        emotion = Emotion(emotion_str)
    except ValueError:
        emotion = Emotion.NEUTRAL

    setting = (panel_spec.get("setting") or "").strip()
    camera_notes = (panel_spec.get("camera_notes") or "").strip()
    if setting:
        setting_note = f"SETTING LOCK: {setting[:220]}"
        panel_spec["camera_notes"] = (
            f"{camera_notes} | {setting_note}" if camera_notes else setting_note
        )
    if hybrid_target:
        focus_notes = [f"HYBRID TARGET: {hybrid_target}"]
        observers = [str(x).strip() for x in (hybrid_focus.get("observers") or []) if str(x).strip()]
        if observers:
            focus_notes.append(f"HYBRID OBSERVER: {', '.join(observers[:2])}")
        if bool(hybrid_focus.get("focus_only")):
            focus_notes.append("HYBRID FOCUS: transformed subject dominates frame")
        existing_notes = (panel_spec.get("camera_notes") or "").strip()
        panel_spec["camera_notes"] = (
            f"{existing_notes} | {' | '.join(focus_notes)}" if existing_notes else " | ".join(focus_notes)
        )

    ctx = ws.get_panel_context(
        panel_spec        = panel_spec,
        chars_present     = chars_present,
        beat_type         = panel.get("beat_type") or "action",
        emotion_dominant  = emotion,
        emotion_intensity = 0.5,
        emotion_transition= panel.get("emotion_transition") or "",
        available_sheets  = available_reference_sheets or set(),
    )
    return build_from_context(ctx, style, color_mode)


def get_image_size(style: str, importance: str,
                   shot_type: str = "MS",
                   slot_aspect: float | None = None) -> tuple[str, int, int]:
    return _geo_size(
        shot_type=shot_type,
        layout_importance=importance,
        style=style,
        slot_aspect=slot_aspect,
    )
