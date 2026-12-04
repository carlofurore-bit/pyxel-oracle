"""
Cheap storyboard preview renderer for manga planning.

This module deliberately does not call image APIs. It renders schematic panel
art locally, then runs the normal page compositor so dialogue bubbles and
captions are tested in the same layout path as final manga pages.
"""

from __future__ import annotations

import io
import math
import re
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from manga_agents.page_compositor import compose_manga_page


PANEL_W = 900
PANEL_H = 1200
FONT_DIR = Path(__file__).parent.parent / "assets" / "fonts"

SCENE_COLORS = {
    "battle": ((40, 36, 52), (110, 45, 60), (235, 82, 78)),
    "school": ((216, 221, 226), (188, 198, 205), (64, 82, 96)),
    "home": ((58, 48, 44), (120, 86, 62), (246, 188, 105)),
    "window_view": ((42, 38, 42), (96, 68, 58), (246, 188, 105)),
    "street": ((50, 54, 64), (83, 100, 116), (255, 178, 91)),
    "shadow": ((14, 15, 22), (33, 30, 44), (140, 85, 160)),
    "generic": ((48, 50, 58), (94, 105, 116), (180, 192, 205)),
}

CHAR_COLORS = [
    (102, 185, 255),
    (255, 123, 123),
    (112, 214, 153),
    (255, 199, 89),
    (193, 143, 255),
    (255, 151, 89),
]

FIGHT_WORDS = (
    "fight", "battle", "combat", "duel", "scontro", "battaglia", "duello",
    "colpo", "pugno", "calcio", "attacc", "schiv", "impatto", "aura",
    "nemico", "enemy", "minaccia", "threat", "blood", "sangue",
)

DYNAMIC_WORDS = (
    "run", "running", "flee", "charge", "lunge", "leap", "jump", "dodge",
    "strike", "punch", "kick", "impact", "collide", "blast", "throw",
    "corre", "correndo", "fuga", "scappa", "slancia", "scatto", "balza",
    "schiva", "colpis", "pugno", "calcio", "impatto", "scaraventa",
    "travolge", "esplode", "spinge", "sfonda", "proietta",
)

TRANSITION_WORDS = (
    "enters", "exits", "leaves", "arrives", "meanwhile", "cutaway",
    "nel frattempo", "intanto", "entra", "esce", "lascia", "raggiunge",
    "si sposta", "porta", "door", "threshold", "soglia", "casa di",
)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = [
        FONT_DIR / ("AnimeAce3BB_Bold.otf" if bold else "AnimeAce3BB_Regular.otf"),
        Path("C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf"),
    ]
    for path in candidates:
        try:
            if path.exists():
                return ImageFont.truetype(str(path), size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _strip_accents(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in text if not unicodedata.combining(c))


def _norm(text: str) -> str:
    text = _strip_accents(text).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _strip_accents(name).lower())


def _panel_blob(panel: dict) -> str:
    fields = [
        "setting",
        "action",
        "caption",
        "context_slice",
        "environment_evidence_window",
        "scene_understanding_llm",
        "camera_notes",
        "emotion_dominant",
    ]
    chunks = [str(panel.get(k) or "") for k in fields]
    for d in panel.get("dialog") or []:
        chunks.append(str(d.get("text") or ""))
    return " ".join(chunks)


def _clean_visual_field(text: object) -> str:
    clean = str(text or "")
    clean = re.sub(r"\bEnvironment continuity:[^.]*\.?", "", clean, flags=re.IGNORECASE)
    clean = re.sub(
        r"\b(?:speaker_macro_env|tracked_micro_env|continuity_env|location|macro_env|micro_env)=[^\s.]+",
        "",
        clean,
        flags=re.IGNORECASE,
    )
    return clean


def _visual_blob(panel: dict) -> str:
    """Fields that should influence the schematic drawing itself."""
    fields = (
        "setting",
        "action",
        "caption",
        "context_slice",
        "_source_excerpt",
        "scene_understanding_llm",
        "camera_notes",
        "emotion_dominant",
    )
    chunks = [_clean_visual_field(panel.get(k)) for k in fields]
    for d in panel.get("dialog") or []:
        chunks.append(str(d.get("text") or ""))
    return " ".join(chunks)


def _source_window(panel: dict, source_text: str = "", radius: int = 280) -> str:
    for key in ("context_slice", "environment_evidence_window", "_source_excerpt", "source_excerpt"):
        value = str(panel.get(key) or "").strip()
        if value:
            return value[:900]
    start = panel.get("source_start")
    end = panel.get("source_end")
    if isinstance(start, int) and isinstance(end, int) and source_text:
        lo = max(0, start - radius)
        hi = min(len(source_text), end + radius)
        return source_text[lo:hi]
    return _panel_blob(panel)[:900]


def _is_window_observation_panel(panel: dict) -> bool:
    if panel.get("window_view_lock"):
        return True
    # Do not use environment_evidence_window here: that field is a technical
    # continuity radius and contains the word "window" even when no physical
    # window appears in the story.
    low = _strip_accents(" ".join(
        str(panel.get(k) or "")
        for k in (
            "setting",
            "action",
            "caption",
            "context_slice",
            "_source_excerpt",
            "scene_understanding_llm",
            "camera_notes",
        )
    )).lower()
    has_window = any(k in low for k in (
        "finestra", "window", "vetro", "glass",
    ))
    has_observe = any(k in low for k in (
        "oltre il vetro", "through the window", "through window",
        "through glass", "guarda fuori", "guardo fuori", "guardava fuori",
        "looked out", "looking out", "looks out", "vede fuori",
        "osserva fuori", "sguardo oltre",
    ))
    has_outside = any(k in low for k in (
        "fuori", "outside", "esterno", "battle", "battaglia", "scontro",
        "battlefield", "campo di battaglia", "incendio", "cielo", "paesaggio",
        "landscape", "sangue", "aura",
    ))
    has_inside = any(k in low for k in (
        "inside", "interno", "stanza", "camera", "bedroom", "casa", "home",
    ))
    return has_window and has_observe and (has_outside or has_inside)


def _scene_kind(panel: dict) -> str:
    low = _visual_blob(panel).lower()
    if _is_window_observation_panel(panel):
        return "window_view"
    if any(k in low for k in ("ombra", "shadow", "silhouette", "nemesis", "lurking")):
        return "shadow"
    if any(k in low for k in ("aula", "school", "politecnico", "lezione", "professor", "professore", "classroom")):
        return "school"
    if any(k in low for k in ("battaglia", "scontro", "fight", "aura", "blood", "sangue", "cratere", "battlefield")):
        return "battle"
    outside_low = low.replace("si fece strada", "").replace("fece strada", "")
    if any(k in outside_low for k in ("strada", "street", "city_exterior", "outside", "outdoor", "esterno", "fuori", "cortile")):
        return "street"
    if any(k in low for k in ("camera", "stanza", "bedroom", "letto", "casa", "house", "garage", "lavatrice")):
        return "home"
    return "generic"


def _scene_macro(panel: dict) -> str:
    low = _panel_blob(panel).lower()
    env_map = panel.get("character_environment_map") or {}
    if isinstance(env_map, dict):
        macros = []
        micros = []
        for item in env_map.values():
            if isinstance(item, dict):
                macros.append(str(item.get("macro_env") or "").lower())
                micros.append(str(item.get("micro_env") or "").lower())
        joined = " ".join(macros + micros)
        if "school" in joined or "classroom" in joined:
            return "school"
        if "house" in joined or "room" in joined or "bedroom" in joined:
            return "home"
        if "outside" in joined or "street" in joined:
            return "outside"
    if any(k in low for k in ("aula", "school", "politecnico", "lezione", "professor", "classroom")):
        return "school"
    if any(k in low for k in ("camera", "stanza", "bedroom", "letto", "casa", "house", "garage", "lavatrice")):
        return "home"
    if any(k in low for k in ("outside", "esterno", "strada", "street", "citta", "melegnano", "battlefield", "campo di battaglia")):
        return "outside"
    return "unknown"


def _is_fightish(panel: dict) -> bool:
    low = _panel_blob(panel).lower()
    return any(k in low for k in FIGHT_WORDS)


def _has_dynamic_action(panel: dict) -> bool:
    low = _panel_blob(panel).lower()
    return any(k in low for k in DYNAMIC_WORDS)


def _has_transition_cue(panel: dict) -> bool:
    low = _panel_blob(panel).lower()
    return any(k in low for k in TRANSITION_WORDS)


def _known_aliases(bible: dict | None, panels: list[dict]) -> tuple[dict[str, str], set[str]]:
    alias_to_primary: dict[str, str] = {}
    known: set[str] = set()
    chars = (bible or {}).get("characters") or {}
    for name, meta in chars.items():
        if not name:
            continue
        primary = str(name)
        known.add(primary)
        alias_to_primary[_name_key(primary)] = primary
        if isinstance(meta, dict):
            for alias in meta.get("aliases") or []:
                if str(alias).strip():
                    alias_to_primary[_name_key(str(alias))] = primary
    for p in panels:
        for name in p.get("characters_present") or []:
            if str(name).strip():
                known.add(str(name).strip())
                alias_to_primary.setdefault(_name_key(str(name)), str(name).strip())
        for d in p.get("dialog") or []:
            speaker = str(d.get("character") or "").strip()
            if speaker and speaker.lower() not in ("narrator", "unknown", "scene"):
                known.add(speaker)
                alias_to_primary.setdefault(_name_key(speaker), speaker)
    return alias_to_primary, known


def _canon(name: str, alias_to_primary: dict[str, str]) -> str:
    raw = str(name or "").strip()
    return alias_to_primary.get(_name_key(raw), raw)


def _speaker_candidates_near(source_text: str, line: str, alias_to_primary: dict[str, str]) -> list[str]:
    if not source_text or not line:
        return []
    source_norm = _norm(source_text)
    line_norm = _norm(line)
    if not line_norm:
        return []
    idx = source_norm.find(line_norm[: min(70, len(line_norm))])
    if idx < 0:
        idx = source_norm.find(line_norm[: min(32, len(line_norm))])
    if idx < 0:
        return []

    # Work with original text approximately by searching the first raw token.
    token = re.escape(str(line).strip()[:20])
    raw_match = re.search(token, source_text, re.IGNORECASE) if token else None
    raw_idx = raw_match.start() if raw_match else min(len(source_text), idx)
    window = source_text[max(0, raw_idx - 260): min(len(source_text), raw_idx + len(line) + 260)]
    low = _strip_accents(window).lower()

    verbs = (
        "disse", "dice", "rispose", "rispon", "grido", "urlo", "sussurro",
        "mormoro", "penso", "pensava", "chiese", "domando", "ringhio",
        "esclamo", "ribatte", "fece", "continuo",
    )
    found: list[str] = []
    for alias_key, primary in alias_to_primary.items():
        if not alias_key:
            continue
        alias_words = re.escape(_strip_accents(primary).lower())
        aliases = {alias_words}
        for raw_key, raw_primary in alias_to_primary.items():
            if raw_primary == primary and raw_key:
                aliases.add(re.escape(raw_key))
        for alias in aliases:
            before = rf"({alias})[^.!?\n]{{0,55}}({'|'.join(verbs)})"
            after = rf"({'|'.join(verbs)})[^.!?\n]{{0,55}}({alias})"
            if re.search(before, low) or re.search(after, low):
                if primary not in found:
                    found.append(primary)
                break
    return found


def _is_offscreen_dialog(panel: dict, speaker: str) -> bool:
    low = _panel_blob(panel).lower() + " " + str(speaker or "").lower()
    return any(k in low for k in ("offscreen", "voice", "voce", "door", "porta", "telefono", "phone", "genitori", "parents"))


def _mentions_name(text: str, name: str, alias_to_primary: dict[str, str]) -> bool:
    low_key = _name_key(text)
    if _name_key(name) in low_key:
        return True
    for alias_key, primary in alias_to_primary.items():
        if primary == name and alias_key and alias_key in low_key:
            return True
    return False


def audit_panel_plan(
    panels: list[dict],
    source_text: str = "",
    bible: dict | None = None,
) -> dict:
    """Return generic QA flags for story logic before expensive rendering."""
    alias_to_primary, known_names = _known_aliases(bible, panels)
    source_norm = _norm(source_text)
    issues_by_panel: dict[str, list[str]] = {}
    prev_macro = "unknown"
    summary = {
        "panels": len(panels),
        "issues": 0,
        "dialogue_issues": 0,
        "cutscene_issues": 0,
        "fight_issues": 0,
        "environment_issues": 0,
        "staging_issues": 0,
    }

    for idx, panel in enumerate(panels):
        pid = str(panel.get("panel_id") or f"panel_{idx + 1:03d}")
        issues: list[str] = []
        local = _source_window(panel, source_text)
        local_low = local.lower()
        chars = [_canon(c, alias_to_primary) for c in (panel.get("characters_present") or [])]
        dialogs = panel.get("dialog") or []
        caption = str(panel.get("caption") or "").strip()
        action = str(panel.get("action") or "").strip()

        if len(dialogs) + (1 if caption else 0) > 3:
            issues.append("Too many text windows for one panel; split or shorten before final render.")
            summary["dialogue_issues"] += 1

        for d in dialogs:
            speaker = _canon(str(d.get("character") or "").strip(), alias_to_primary)
            text = str(d.get("text") or "").strip()
            dtype = str(d.get("type") or "speech").lower()
            text_norm = _norm(text)
            if not text:
                issues.append("Empty dialogue bubble.")
                summary["dialogue_issues"] += 1
                continue
            if dtype in ("narration", "narrator") or speaker.lower() == "narrator":
                issues.append("Narrator prose is in dialog[]; it should be a caption.")
                summary["dialogue_issues"] += 1
            elif speaker.lower() in ("", "unknown", "scene"):
                issues.append(f"Dialogue has unresolved speaker: {text[:48]}")
                summary["dialogue_issues"] += 1
            elif speaker not in chars and not _is_offscreen_dialog(panel, speaker):
                issues.append(f"Speaker '{speaker}' is not in characters_present for this bubble.")
                summary["dialogue_issues"] += 1
            if source_norm and text_norm and text_norm not in source_norm:
                issues.append(f"Dialogue text not found verbatim in source: {text[:48]}")
                summary["dialogue_issues"] += 1
            candidates = _speaker_candidates_near(source_text, text, alias_to_primary)
            if candidates and speaker not in candidates and not _is_offscreen_dialog(panel, speaker):
                issues.append(f"Likely speaker mismatch: '{speaker}' vs source cue {', '.join(candidates[:2])}.")
                summary["dialogue_issues"] += 1

        cutaway = any(k in local_low for k in ("nel frattempo", "intanto", "meanwhile", "cutaway", "a scuola", "politecnico", "lezione", "a casa di"))
        if cutaway:
            speaking = {_canon(str(d.get("character") or ""), alias_to_primary) for d in dialogs}
            for ch in chars:
                if ch in speaking:
                    continue
                if known_names and ch not in known_names:
                    continue
                if not _mentions_name(local, ch, alias_to_primary):
                    issues.append(f"Cutscene cast leak risk: '{ch}' is visible but not called in local reference.")
                    summary["cutscene_issues"] += 1

        macro = _scene_macro(panel)
        if prev_macro != "unknown" and macro != "unknown" and macro != prev_macro and not _has_transition_cue(panel):
            issues.append(f"Environment jump {prev_macro} -> {macro} without a visible transition cue.")
            summary["environment_issues"] += 1
        if macro != "unknown":
            prev_macro = macro

        if _is_fightish(panel):
            if not _has_dynamic_action(panel):
                issues.append("Fight/threat beat lacks explicit motion, impact, dodge, or power staging.")
                summary["fight_issues"] += 1
            low = _panel_blob(panel).lower()
            if any(k in low for k in ("side by side", "shoulder-to-shoulder", "frontally", "frontal", "in posa", "standing calmly")):
                issues.append("Threat/fight staging reads like a calm lineup; force depth, angles, or motion.")
                summary["fight_issues"] += 1

        if chars and (not action or action.lower() in ("null", "none", "n/a")):
            issues.append("Weak action field: characters are present but the intended visual beat is empty.")
            summary["staging_issues"] += 1
        elif len(chars) >= 2 and not _has_dynamic_action(panel) and any(k in _panel_blob(panel).lower() for k in ("looks", "guarda", "osserv", "fissa", "tension", "minaccia", "nemico")):
            issues.append("Multi-character beat needs spatial relationship, gaze direction, or body movement.")
            summary["staging_issues"] += 1

        if issues:
            issues_by_panel[pid] = issues

    summary["issues"] = sum(len(v) for v in issues_by_panel.values())
    return {"issues_by_panel": issues_by_panel, "summary": summary}


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, width: int, max_lines: int = 8) -> list[str]:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return []
    words = clean.split(" ")
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = word if not cur else f"{cur} {word}"
        if _text_size(draw, trial, font)[0] <= width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    width: int,
    max_lines: int = 8,
    line_gap: int = 4,
) -> int:
    x, y = xy
    for line in _wrap(draw, text, font, width, max_lines=max_lines):
        draw.text((x, y), line, font=font, fill=fill)
        y += _text_size(draw, line, font)[1] + line_gap
    return y


def _draw_scene_background(draw: ImageDraw.ImageDraw, panel: dict, w: int, h: int) -> str:
    kind = _scene_kind(panel)
    top, mid, accent = SCENE_COLORS.get(kind, SCENE_COLORS["generic"])
    for y in range(h):
        ratio = y / max(1, h - 1)
        if ratio < 0.55:
            t = ratio / 0.55
            color = tuple(int(top[i] * (1 - t) + mid[i] * t) for i in range(3))
        else:
            t = (ratio - 0.55) / 0.45
            color = tuple(int(mid[i] * (1 - t) + max(18, mid[i] - 36) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=color)

    if kind == "school":
        draw.rectangle([80, 120, w - 80, 360], fill=(48, 78, 72), outline=(230, 235, 222), width=4)
        for x in range(110, w - 110, 130):
            draw.rectangle([x, 700, x + 90, 750], fill=(122, 92, 66), outline=(55, 45, 40), width=3)
    elif kind == "home":
        draw.rectangle([90, 230, w - 90, 760], outline=(180, 140, 100), width=6)
        draw.rectangle([w - 260, 210, w - 110, 520], fill=(70, 82, 100), outline=(230, 190, 120), width=5)
    elif kind == "window_view":
        draw.rectangle([70, 150, w - 70, 805], fill=(86, 64, 55), outline=(190, 145, 95), width=6)
        wx0, wy0, wx1, wy1 = 145, 190, w - 145, 650
        draw.rectangle([wx0, wy0, wx1, wy1], fill=(52, 56, 78), outline=(242, 205, 135), width=9)
        draw.rectangle([wx0 + 14, wy0 + 14, wx1 - 14, wy1 - 14], fill=(66, 50, 70))
        for i in range(20):
            angle = (i / 20) * math.tau
            cx, cy = (wx0 + wx1) // 2, (wy0 + wy1) // 2
            draw.line(
                [(cx, cy), (cx + math.cos(angle) * 430, cy + math.sin(angle) * 300)],
                fill=(205, 76, 92),
                width=2,
            )
        draw.polygon([(wx0 + 5, wy1 - 80), (340, wy1 - 150), (520, wy1 - 72), (wx1 - 5, wy1 - 165), (wx1 - 5, wy1 - 5), (wx0 + 5, wy1 - 5)], fill=(36, 34, 43))
        draw.line([(w // 2, wy0), (w // 2, wy1)], fill=(242, 205, 135), width=7)
        draw.line([(wx0, (wy0 + wy1) // 2), (wx1, (wy0 + wy1) // 2)], fill=(242, 205, 135), width=7)
        draw.rectangle([wx0 - 18, wy1, wx1 + 18, wy1 + 38], fill=(122, 84, 58), outline=(45, 32, 28), width=4)
        draw.rectangle([0, 805, w, h], fill=(54, 40, 36))
    elif kind == "battle":
        draw.polygon([(0, 780), (260, 620), (510, 760), (900, 580), (900, h), (0, h)], fill=(42, 35, 42))
        for i in range(26):
            angle = (i / 26) * math.tau
            draw.line([(w / 2, h / 2), (w / 2 + math.cos(angle) * 640, h / 2 + math.sin(angle) * 640)], fill=accent, width=2)
    elif kind == "shadow":
        draw.rectangle([0, 0, w, h], fill=(12, 13, 20))
        for i in range(8):
            x = 100 + i * 100
            draw.polygon([(x, 0), (x + 70, 0), (x - 40, h)], fill=(22, 21, 30))
    else:
        draw.rectangle([0, 760, w, h], fill=(45, 48, 52))
        draw.line([(0, 760), (w, 740)], fill=accent, width=5)
    return kind


def _draw_character(
    draw: ImageDraw.ImageDraw,
    name: str,
    x: int,
    y: int,
    scale: float,
    color: tuple[int, int, int],
    pose: str = "standing",
    shadow: bool = False,
) -> None:
    body_w = int(70 * scale)
    body_h = int(190 * scale)
    head_r = int(34 * scale)
    ink = (10, 10, 16) if not shadow else (0, 0, 0)
    fill = tuple(max(0, int(c * (0.35 if shadow else 1))) for c in color)
    draw.ellipse([x - head_r, y - body_h - head_r * 2, x + head_r, y - body_h], fill=fill, outline=ink, width=max(2, int(4 * scale)))
    torso = [(x - body_w // 2, y - body_h), (x + body_w // 2, y - body_h), (x + body_w // 3, y - 45), (x - body_w // 3, y - 45)]
    draw.polygon(torso, fill=fill, outline=ink)
    if pose == "run":
        draw.line([(x - 20, y - 75), (x - 105, y - 10)], fill=ink, width=int(10 * scale))
        draw.line([(x + 22, y - 75), (x + 105, y - 10)], fill=ink, width=int(10 * scale))
        draw.line([(x - 18, y - 48), (x - 105, y + 25)], fill=ink, width=int(11 * scale))
        draw.line([(x + 18, y - 48), (x + 95, y - 8)], fill=ink, width=int(11 * scale))
    elif pose == "attack":
        draw.line([(x - 25, y - 78), (x - 120, y - 130)], fill=ink, width=int(10 * scale))
        draw.line([(x + 25, y - 78), (x + 130, y - 80)], fill=ink, width=int(10 * scale))
        draw.line([(x - 18, y - 48), (x - 90, y + 22)], fill=ink, width=int(11 * scale))
        draw.line([(x + 18, y - 48), (x + 90, y + 20)], fill=ink, width=int(11 * scale))
    else:
        draw.line([(x - 25, y - 80), (x - 85, y - 20)], fill=ink, width=int(9 * scale))
        draw.line([(x + 25, y - 80), (x + 85, y - 20)], fill=ink, width=int(9 * scale))
        draw.line([(x - 18, y - 48), (x - 42, y + 24)], fill=ink, width=int(11 * scale))
        draw.line([(x + 18, y - 48), (x + 42, y + 24)], fill=ink, width=int(11 * scale))

    label_font = _font(max(16, int(24 * scale)), bold=True)
    label = str(name or "?")[:18]
    tw, th = _text_size(draw, label, label_font)
    draw.rounded_rectangle([x - tw // 2 - 10, y + 30, x + tw // 2 + 10, y + 30 + th + 8], radius=6, fill=(245, 245, 242), outline=ink, width=2)
    draw.text((x - tw // 2, y + 34), label, font=label_font, fill=(24, 24, 28))


def _draw_action_marks(draw: ImageDraw.ImageDraw, panel: dict, chars: list[str]) -> None:
    low = _panel_blob(panel).lower()
    if _is_fightish(panel) and len(chars) >= 2:
        cx, cy = PANEL_W // 2, 540
        for r in (28, 52, 78, 108):
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 230, 92), width=4)
        for angle in range(0, 360, 30):
            rad = math.radians(angle)
            draw.line([(cx, cy), (cx + math.cos(rad) * 170, cy + math.sin(rad) * 170)], fill=(255, 245, 135), width=3)
    if any(k in low for k in ("run", "corre", "flee", "scappa", "fuga", "rifugio")):
        for y in range(330, 650, 42):
            draw.line([(80, y), (340, y - 70)], fill=(240, 240, 245), width=5)
            draw.line([(560, y + 40), (850, y - 20)], fill=(240, 240, 245), width=4)
    if any(k in low for k in ("door", "porta", "buss")):
        draw.rectangle([58, 250, 260, 760], fill=(70, 48, 36), outline=(235, 205, 160), width=6)
        draw.ellipse([220, 500, 240, 520], fill=(240, 215, 120))
        for r in (20, 36, 54):
            draw.arc([170 - r, 450 - r, 170 + r, 450 + r], 290, 70, fill=(255, 230, 120), width=4)


def render_storyboard_panel(
    panel: dict,
    page_number: int = 1,
    slot_number: int = 1,
    issues: list[str] | None = None,
) -> bytes:
    """Render one schematic panel as JPEG bytes."""
    img = Image.new("RGB", (PANEL_W, PANEL_H), (42, 42, 50))
    draw = ImageDraw.Draw(img)
    kind = _draw_scene_background(draw, panel, PANEL_W, PANEL_H)
    issues = issues or []

    header_font = _font(28, bold=True)
    body_font = _font(21)
    small_font = _font(16)
    ink = (22, 22, 26)
    paper = (248, 246, 236)

    draw.rectangle([0, 0, PANEL_W, 92], fill=(paper), outline=(20, 20, 22), width=0)
    title = f"{panel.get('panel_id') or 'panel'}  P{page_number}.{slot_number}  {kind.upper()}  {panel.get('shot_type') or 'MS'}"
    draw.text((28, 24), title[:82], font=header_font, fill=ink)

    chars = [str(c) for c in (panel.get("characters_present") or []) if str(c).strip()]
    fight = _is_fightish(panel)
    running = any(k in _panel_blob(panel).lower() for k in ("run", "corre", "flee", "scappa", "fuga", "rifugio"))
    if chars:
        if fight and len(chars) >= 2:
            positions = [(285, 760, "attack"), (620, 760, "attack")]
        elif running:
            positions = [(360 + i * 120, 760 - i * 30, "run") for i in range(len(chars))]
        elif kind == "shadow" and len(chars) == 1:
            positions = [(680, 760, "standing")]
        elif kind == "window_view":
            positions = [(PANEL_W // 2, 830, "standing")]
        else:
            gap = PANEL_W // (len(chars) + 1)
            positions = [(gap * (i + 1), 770, "standing") for i in range(len(chars))]
        for i, name in enumerate(chars[:5]):
            x, y, pose = positions[min(i, len(positions) - 1)]
            shadow = kind == "shadow" and i == 0
            _draw_character(draw, name, int(x), int(y), 1.0 if len(chars) <= 2 else 0.82, CHAR_COLORS[i % len(CHAR_COLORS)], pose=pose, shadow=shadow)
    else:
        draw.rounded_rectangle([230, 390, 670, 610], radius=18, fill=(245, 245, 240), outline=(25, 25, 30), width=4)
        draw.text((270, 455), "ENVIRONMENT / INSERT", font=header_font, fill=(40, 40, 45))

    _draw_action_marks(draw, panel, chars)

    note_h = 272 if issues else 218
    draw.rectangle([0, PANEL_H - note_h, PANEL_W, PANEL_H], fill=(paper), outline=(30, 30, 34), width=4)
    y = PANEL_H - note_h + 18
    action = str(panel.get("action") or "").strip()
    if not action or action.lower() in ("null", "none"):
        action = str(panel.get("scene_understanding_llm") or panel.get("caption") or "No action supplied.").strip()
    y = _draw_wrapped(draw, (24, y), f"ACTION: {action}", body_font, ink, PANEL_W - 48, max_lines=4)
    setting = str(panel.get("setting") or "").strip()
    if setting:
        y = _draw_wrapped(draw, (24, y + 6), f"WHERE: {setting}", small_font, (60, 60, 65), PANEL_W - 48, max_lines=3)
    if issues:
        y += 8
        draw.rounded_rectangle([20, y, PANEL_W - 20, min(PANEL_H - 16, y + 92)], radius=8, fill=(255, 237, 226), outline=(210, 82, 62), width=3)
        _draw_wrapped(draw, (36, y + 12), "QA: " + " | ".join(issues[:3]), small_font, (130, 38, 28), PANEL_W - 72, max_lines=3)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def compose_storyboard_pages(
    page_groups: list[list[dict]],
    source_text: str = "",
    bible: dict | None = None,
    style: str = "manga",
    page_offset: int = 0,
    precomputed_audit: dict | None = None,
) -> tuple[list[dict], dict]:
    """Render selected page groups and return page entries plus plan audit."""
    flat = [p for group in page_groups for p in group]
    audit = precomputed_audit or audit_panel_plan(flat, source_text=source_text, bible=bible)
    issues_by_panel = audit.get("issues_by_panel") or {}
    pages: list[dict] = []
    for local_idx, specs in enumerate(page_groups):
        page_number = page_offset + local_idx + 1
        artwork = []
        page_issues: list[dict] = []
        for slot_idx, spec in enumerate(specs, start=1):
            pid = str(spec.get("panel_id") or f"panel_{slot_idx:03d}")
            issues = list(issues_by_panel.get(pid) or [])
            if issues:
                page_issues.append({"panel_id": pid, "issues": issues})
            art = render_storyboard_panel(spec, page_number=page_number, slot_number=slot_idx, issues=issues)
            artwork.append({"spec": spec, "artwork_bytes": art})
        page_bytes = compose_manga_page(artwork, style)
        pages.append(
            {
                "page_number": page_number,
                "bytes": page_bytes,
                "panel_ids": [str(p.get("panel_id") or "") for p in specs],
                "issues": page_issues,
                "issue_count": sum(len(item["issues"]) for item in page_issues),
            }
        )
    return pages, audit
