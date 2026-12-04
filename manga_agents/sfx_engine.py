"""
Manga SFX planner.

Selects small, structured Japanese-style sound effects from panel intent. The
renderer is still instructed to draw pure art; these SFX are applied later by
BubbleEngine so spelling and placement stay deterministic.
"""

from __future__ import annotations

import os
import re
from typing import Any


SFX_LEXICON: dict[str, dict[str, Any]] = {
    "explosion": {
        "kana": "ドッカーン",
        "romaji": "dokkaaan",
        "meaning": "explosion",
        "placement": "center",
        "intensity": 1.0,
    },
    "impact": {
        "kana": "バキッ",
        "romaji": "baki",
        "meaning": "hard impact",
        "placement": "impact",
        "intensity": 0.82,
    },
    "crash": {
        "kana": "ガシャンッ",
        "romaji": "gashan",
        "meaning": "crash",
        "placement": "center",
        "intensity": 0.9,
    },
    "rumble": {
        "kana": "ゴゴゴ",
        "romaji": "gogogo",
        "meaning": "rumbling pressure",
        "placement": "upper",
        "intensity": 0.72,
    },
    "dash": {
        "kana": "ヒュッ",
        "romaji": "hyu",
        "meaning": "swift movement",
        "placement": "side",
        "intensity": 0.62,
    },
    "electricity": {
        "kana": "ビリビリ",
        "romaji": "biribiri",
        "meaning": "electric crackle",
        "placement": "upper",
        "intensity": 0.74,
    },
    "heavy_strike": {
        "kana": "ドン",
        "romaji": "don",
        "meaning": "heavy strike",
        "placement": "impact",
        "intensity": 0.82,
    },
    "knock": {
        "kana": "ドンドン",
        "romaji": "dondon",
        "meaning": "knocking or pounding",
        "placement": "side",
        "intensity": 0.55,
    },
}

ASCII_TO_EVENT = {
    "boom": "explosion",
    "booom": "explosion",
    "crash": "crash",
    "slam": "heavy_strike",
    "bang": "heavy_strike",
    "thud": "heavy_strike",
    "baki": "impact",
    "crack": "impact",
    "whoosh": "dash",
    "swish": "dash",
    "zap": "electricity",
    "rumble": "rumble",
    "knock": "knock",
    "toc": "knock",
}

EVENT_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("explosion", ("esplosion", "scopp", "deflagra", "detona", "incendio esplode", "explosion", "blast")),
    ("electricity", ("elettric", "fulmine", "scintill", "folgor", "electric", "lightning")),
    ("crash", ("croll", "frantum", "infrang", "vetro si rompe", "vetro infranto", "schiant", "crash", "shatter", "breaks", "sfonda")),
    ("impact", ("pugno", "calcio", "colpis", "impatto", "urta", "strike", "hit", "punch", "kick")),
    ("heavy_strike", ("sbatte", "sbatt", "botta", "tonfo", "slam", "thud", "atterra pesantemente")),
    ("knock", ("buss", "toc toc", "toc-toc", "knock", "batte alla porta", "colpi alla porta", "picchia alla porta")),
    ("dash", ("corre", "scatta", "sfreccia", "balza", "fugge", "si lancia", "dash", "whoosh")),
    ("rumble", ("aura", "trem", "vibra", "pressione", "minaccia", "trasforma", "metamorf", "chimera", "rumble")),
)


def sfx_mode() -> str:
    mode = (os.getenv("MANGA_SFX_MODE") or "katakana").strip().lower()
    if mode in {"off", "none", "0", "false", "no"}:
        return "off"
    if mode in {"romaji", "roman", "latin"}:
        return "romaji"
    return "katakana"


def _coerce_event_from_text(text: str) -> str:
    t = (text or "").lower()
    for event, patterns in EVENT_PATTERNS:
        if any(p in t for p in patterns):
            return event
    return ""


def _structured(event: str, source_event: str = "") -> dict[str, Any]:
    base = dict(SFX_LEXICON.get(event) or SFX_LEXICON["impact"])
    base["event"] = event
    base["source_event"] = source_event or event
    base.setdefault("rotation", -8)
    base.setdefault("scale", 1.0)
    return base


def normalize_sfx_items(raw_sfx: Any) -> list[dict[str, Any]]:
    """Accept old list[str] and new list[dict] SFX data."""
    if not raw_sfx:
        return []
    if not isinstance(raw_sfx, list):
        raw_sfx = [raw_sfx]
    out: list[dict[str, Any]] = []
    for item in raw_sfx:
        if isinstance(item, dict):
            kana = str(item.get("kana") or "").strip()
            romaji = str(item.get("romaji") or "").strip()
            event = str(item.get("event") or "").strip()
            if not kana and event in SFX_LEXICON:
                merged = _structured(event, str(item.get("source_event") or ""))
                merged.update({k: v for k, v in item.items() if v not in (None, "")})
                out.append(merged)
                continue
            if kana or romaji:
                norm = dict(item)
                norm.setdefault("event", event or "custom")
                norm.setdefault("kana", kana or romaji)
                norm.setdefault("romaji", romaji or kana)
                norm.setdefault("meaning", str(item.get("meaning") or "custom sound effect"))
                norm.setdefault("placement", "center")
                norm.setdefault("intensity", 0.65)
                norm.setdefault("rotation", -8)
                norm.setdefault("scale", 1.0)
                out.append(norm)
            continue
        text = str(item or "").strip()
        if not text:
            continue
        key = re.sub(r"[^a-z]+", "", text.lower())
        if key in ASCII_TO_EVENT:
            out.append(_structured(ASCII_TO_EVENT[key], text))
        else:
            out.append({
                "event": "custom",
                "kana": text,
                "romaji": text,
                "meaning": "custom sound effect",
                "placement": "center",
                "intensity": 0.65,
                "rotation": -8,
                "scale": 1.0,
                "source_event": text,
            })
    return out[:3]


def infer_sfx_for_panel(panel: dict) -> list[dict[str, Any]]:
    """Return inferred SFX only for panels with clear sound/action evidence."""
    explicit = normalize_sfx_items(panel.get("sfx"))
    if explicit:
        return explicit
    text = " ".join(
        str(panel.get(k) or "")
        for k in (
            "beat_type",
            "action",
            "camera_notes",
            "scene_understanding_llm",
            "caption",
            "movement_intent",
            "transition_event",
            "source_text",
            "visual_prompt",
            "short_description",
            "scene_summary",
        )
    )
    event = _coerce_event_from_text(text)
    if not event:
        return []
    beat = str(panel.get("beat_type") or "").lower()
    has_dialog = bool(panel.get("dialog"))
    if event in {"dash", "rumble"} and has_dialog and beat not in {"action", "fight", "fight_power_up", "transition"}:
        return []
    return [_structured(event, text[:120])]


def visible_sfx_text(item: dict[str, Any], mode: str | None = None) -> str:
    resolved = mode or sfx_mode()
    if resolved == "off":
        return ""
    key = "romaji" if resolved == "romaji" else "kana"
    return str(item.get(key) or item.get("kana") or item.get("romaji") or "").strip()
