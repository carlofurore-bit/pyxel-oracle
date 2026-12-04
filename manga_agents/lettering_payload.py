"""Source-grounded lettering payloads for manga panels.

The image model should understand who is speaking or narrating, but literal
text is rendered later by the compositor.  This module builds a compact,
source-backed payload that protects dialogue/caption coverage before any paid
render call.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from typing import Any


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name) or default))
    except Exception:
        return default


CAPTION_TARGET_CHARS = _env_int("MANGA_CAPTION_TARGET_CHARS", 78)
CAPTION_MAX_CHARS = _env_int("MANGA_CAPTION_MAX_CHARS", 110)
_OFFSCREEN_SPEAKERS = {
    "offscreen",
    "offscreen parent",
    "offscreen voice",
    "narrator",
    "unknown",
    "chorus",
    "crowd",
    "voices",
    "voice",
}

_TRAILING_CONNECTORS = {
    "a", "ad", "al", "allo", "alla", "ai", "agli", "alle", "da", "dal",
    "dallo", "dalla", "dai", "dagli", "dalle", "di", "del", "dello",
    "della", "dei", "degli", "delle", "e", "ed", "o", "od", "ma",
    "che", "cui", "con", "per", "su", "tra", "fra", "in", "nel",
    "nello", "nella", "nei", "negli", "nelle", "il", "lo", "la",
    "i", "gli", "le", "un", "uno", "una", "to", "of", "and", "or",
    "but", "with", "for", "from", "at", "by", "as", "that", "who",
    "whose", "which", "when", "while", "then", "into", "onto", "on",
}

_LEADING_CONTINUATIONS = {
    "e", "ed", "ma", "però", "pero", "quindi", "allora", "mentre",
    "che", "cui", "and", "but", "whose", "which", "that", "while", "then",
}

_SPEECH_VERBS = (
    r"disse", r"rispose", r"url[oò]", r"grid[oò]", r"esclam[oò]",
    r"sussurr[oò]", r"pens[oò]", r"chiese", r"domand[oò]",
    r"mormor[oò]", r"mormorava", r"ribatt[eé]", r"replic[oò]",
    r"comment[oò]", r"dichiar[oò]", r"spieg[oò]", r"continu[oò]",
    r"aggiunse", r"sbuff[oò]", r"borbott[oò]",
    r"esclamando", r"sussurrando", r"gridando", r"urlando",
    r"mormorando", r"dicendo", r"rispondendo", r"pensando",
    r"said", r"asked", r"replied", r"shouted", r"thought",
    r"muttered", r"whispered", r"exclaimed",
)
_SPEECH_VERBS_RE = r"(?:%s)" % "|".join(_SPEECH_VERBS)
_SPEECH_LEADIN_ACTIONS_RE = (
    r"(?:sorrise|rise|scoppi[oò]\s+a\s+ridere|scosse\s+la\s+testa|scroll[oò]\s+la\s+testa|guard[oò]|fiss[oò]|"
    r"rivolse\s+[^.?!\n]{0,70}\b(?:sguardo|occhi)|"
    r"si\s+volt[oò]|strinse\s+i\s+pugni|alz[oò]\s+lo\s+sguardo|ghign[oò]|"
    r"porse|tese|indic[oò]|annu[iì]|fece\s+un\s+cenno|"
    r"smiled|laughed|looked|stared|turned|grinned|shook\s+(?:his|her|their)\s+head)"
)
_READ_ALOUD_RE = (
    r"\b(?:lesse|legge|leggeva|lett[ao]|read|reads|reading|read\s+aloud|"
    r"voce\s+bassa|ad\s+alta\s+voce|aloud)\b"
)
_DIALOGUE_ROLE_SUBJECT_RE = (
    r"(?:professore|professor|insegnante|maestro|mentore|padre|madre|genitore|"
    r"ragazzo|ragazza|uomo|donna|figura|creatura|voce|teacher|mentor|father|mother|"
    r"parent|boy|girl|man|woman|figure|creature|voice)"
)
_NAME_BOUNDARY = r"\wÀ-ÖØ-öø-ÿ-"
_AMBIGUOUS_NAME_WORDS = {
    "lavatrice", "washing", "machine", "felpa", "hoodie", "sweater",
    "rosso", "rossa", "red", "nero", "nera", "black", "bianco", "white",
    "clio", "ferrari", "alfa", "romeo",
}


def normalize_dialog_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\"“”«»]", "", text or "")).strip().lower()


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9à-ú]+", "", (name or "").strip().lower())


def _alias_map(bible: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        pkey = _name_key(primary)
        if pkey and pkey not in out:
            out[pkey] = primary
        for alias in meta.get("aliases") or []:
            akey = _name_key(str(alias or ""))
            if akey and akey not in out:
                out[akey] = primary
    return out


def _alias_surfaces(bible: dict | None) -> list[tuple[str, str]]:
    surfaces: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        for surface in [primary, primary.replace("-", " ")] + [str(a or "") for a in meta.get("aliases") or []]:
            s = re.sub(r"\s+", " ", surface).strip()
            if not s:
                continue
            key = (_name_key(s), primary)
            if key not in seen:
                seen.add(key)
                surfaces.append((s, primary))
    surfaces.sort(key=lambda item: len(item[0]), reverse=True)
    return surfaces


def _speaker_requires_case_sensitive_source(speaker: str, bible: dict | None) -> bool:
    meta = ((bible or {}).get("characters") or {}).get(speaker) or {}
    surfaces = [speaker] + [str(a or "") for a in meta.get("aliases") or []]
    for surface in surfaces:
        words = [w.lower() for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", surface or "")]
        if not words:
            continue
        if words[0] in {"il", "lo", "la", "l", "the"}:
            return True
        if any(w in _AMBIGUOUS_NAME_WORDS for w in words):
            return True
    return False


def _has_case_sensitive_speaker_surface(speaker: str, source_span: str, bible: dict | None) -> bool:
    meta = ((bible or {}).get("characters") or {}).get(speaker) or {}
    for surface in [speaker] + [str(a or "") for a in meta.get("aliases") or []]:
        surface = re.sub(r"\s+", " ", surface).strip()
        if surface and re.search(_surface_pattern(surface), source_span or ""):
            return True
    return False


def _speaker_looks_like_lowercase_object(speaker: str, source_span: str, bible: dict | None) -> bool:
    if not speaker or not _speaker_requires_case_sensitive_source(speaker, bible):
        return False
    return not _has_case_sensitive_speaker_surface(speaker, source_span, bible)


def _source_mentions_character(name: str, source_span: str, bible: dict | None) -> bool:
    meta = ((bible or {}).get("characters") or {}).get(name) or {}
    for surface in [name] + [str(a or "") for a in meta.get("aliases") or []]:
        surface = re.sub(r"\s+", " ", surface).strip()
        if surface and re.search(_surface_pattern(surface), source_span or "", re.IGNORECASE):
            return True
    return False


def _active_form_lock_for_panel(panel: dict, source_text: str, bible: dict | None) -> dict[str, str]:
    start, end = _panel_span(panel, source_text)
    if start < 0:
        return {}
    win_start = max(0, start - 1000)
    window = source_text[win_start:min(len(source_text or ""), max(end, start) + 260)]
    matches = list(
        re.finditer(
            r"\b(?:creatura|creature|chimera|ibrid[ao]|hybrid|figura|figure|mostro|monster|forma|form|trasform[a-zà-ú]*)"
            r"[^.?!\n]{0,260}(?:met[aà]|half|ali|wings|coda|tail|corna|horns|zampe|claws|artigli|animal|animale)"
            r"[^.?!\n]{0,160}",
            window,
            re.IGNORECASE,
        )
    )
    if not matches:
        return {}
    match = matches[-1]
    form_text = re.sub(r"\s+", " ", match.group(0)).strip(" ,;:-")
    if not form_text:
        return {}

    payload = panel.get("lettering_payload") or {}
    contract = panel.get("narrative_contract") or {}
    visible = [
        str(x).strip()
        for x in (
            payload.get("visible_cast")
            or (contract.get("visible_cast") if isinstance(contract, dict) else None)
            or panel.get("characters_present")
            or []
        )
        if str(x).strip() and str(x).strip().lower() not in _OFFSCREEN_SPEAKERS
    ]
    if not visible:
        return {}

    future_target = _future_identified_generic_form(
        source_text,
        win_start + match.start(),
        win_start + match.end(),
        bible,
    )
    source_span = str(panel.get("_source_excerpt") or source_text[start:end] or "")
    form_in_current_span = bool(
        re.search(
            r"\b(?:creatura|creature|chimera|ibrid[ao]|hybrid|figura|figure|mostro|monster|forma|form|trasform[a-zà-ú]*)"
            r"[^.?!\n]{0,220}(?:met[aà]|half|ali|wings|coda|tail|corna|horns|zampe|claws|artigli|animal|animale)",
            source_span,
            re.IGNORECASE,
        )
    )
    target = future_target
    panel_contract = panel.get("panel_contract") or {}
    if not target and isinstance(panel_contract, dict):
        target = str(panel_contract.get("listener_or_target") or "").strip()
        target = _canonical_surface_name(target, bible) or target
    if target not in visible and not future_target:
        speaker_candidates = [
            str(d.get("character") or "").strip()
            for d in panel.get("dialog") or []
            if str(d.get("character") or "").strip() in visible
        ]
        target = speaker_candidates[0] if speaker_candidates else ""
    if target not in visible and not future_target:
        gender_hint = ""
        if re.search(r"\b(?:donna|female|woman|ragazza|girl)\b", form_text, re.IGNORECASE):
            gender_hint = "female"
        elif re.search(r"\b(?:uomo|male|man|ragazzo|boy)\b", form_text, re.IGNORECASE):
            gender_hint = "male"
        if gender_hint:
            for name in visible:
                meta = ((bible or {}).get("characters") or {}).get(name) or {}
                if gender_hint in str(meta.get("gender_presentation") or "").lower():
                    target = name
                    break
    if target not in visible and not future_target and len(visible) == 1:
        target = visible[0]
    if target not in visible and not future_target:
        return {}
    if target not in visible and future_target and not form_in_current_span:
        explicitly_mentioned_visible = [
            name for name in visible if _source_mentions_character(name, source_span, bible)
        ]
        target_gender = str(
            (((bible or {}).get("characters") or {}).get(future_target) or {}).get("gender_presentation") or ""
        ).lower()
        if target_gender:
            for name in explicitly_mentioned_visible:
                gender = str(
                    (((bible or {}).get("characters") or {}).get(name) or {}).get("gender_presentation") or ""
                ).lower()
                if name != future_target and target_gender in gender:
                    return {}
        if explicitly_mentioned_visible:
            return {}

    if re.search(r"\b(?:met[aà]|half|chimera|ibrid[ao]|hybrid)\b", form_text, re.IGNORECASE):
        form_text += "; show one fused hybrid body, not two separate beings"
    form_text += "; this story-current form overrides the normal outfit/body where they conflict until the source explicitly changes or clears it"
    return {target: form_text[:360]}


def _surface_pattern(surface: str) -> str:
    escaped = re.escape(surface or "")
    escaped = (
        escaped
        .replace("\\'", "__APOS__")
        .replace("'", "__APOS__")
        .replace("’", "__APOS__")
    )
    escaped = escaped.replace("__APOS__", r"['’]")
    escaped = re.sub(r"\\\s+", r"\\s+", escaped)
    return rf"(?<![{_NAME_BOUNDARY}]){escaped}(?![{_NAME_BOUNDARY}])"


def _find_last_alias(
    window: str,
    surfaces: list[tuple[str, str]],
    *,
    avoid_prepositional_object: bool = False,
) -> tuple[str, int]:
    best = ("", -1)
    for surface, primary in surfaces:
        pattern = _surface_pattern(surface)
        for match in re.finditer(pattern, window or "", re.IGNORECASE):
            if avoid_prepositional_object:
                lead = (window[max(0, match.start() - 24):match.start()] or "").lower()
                if re.search(
                    r"\b(?:di|del|dello|della|dei|degli|delle|da|dal|dalla|a|al|alla|verso|"
                    r"ignorando|guardando|fissando|chiamando|seguendo|superando|accanto\s+a)\s+$",
                    lead,
                ):
                    continue
            if match.start() > best[1]:
                best = (primary, match.start())
    return best


def _is_prepositional_or_action_object(window: str, match_start: int) -> bool:
    lead = (window[max(0, match_start - 42):match_start] or "").lower()
    return bool(
        re.search(
            r"\b(?:di|del|dello|della|dei|degli|delle|da|dal|dalla|a|al|allo|alla|"
            r"verso|ignorando|guardando|fissando|chiamando|seguendo|superando|"
            r"dietro|davanti\s+a|accanto\s+a(?:l|llo|lla|i|gli|lle)?|"
            r"passando\s+accanto\s+a(?:l|llo|lla|i|gli|lle)?)\s+$",
            lead,
        )
    )


def _contains_alias(window: str, surfaces: list[tuple[str, str]]) -> bool:
    return _find_last_alias(window, surfaces)[1] >= 0


def _contains_unnamed_subject(window: str) -> bool:
    return bool(
        re.search(
            r"\b(?:la|il|lo|una|un|del|della|dell'|di\s+un|di\s+una|the)\s+"
            r"(?:chimera|creatura|creature|figura|figure|ombra|shadow|ragazzo|boy|uomo|man|donna|woman)\b",
            window or "",
            re.IGNORECASE,
        )
    )


def _infer_unnamed_voice(before: str, after: str) -> str:
    blob = f"{before[-220:]} {after[:220]}".lower()
    if re.search(r"\b(?:la\s+)?voce\s+di\s+suo\s+padre\b|\bsuo\s+padre\b|\bgenitori\b", blob):
        return "Offscreen parent"
    if re.search(r"\b(?:la\s+)?voce\s+di\s+sua\s+madre\b|\bsua\s+madre\b", blob):
        return "Offscreen parent"
    return ""


def _canonical_surface_name(name: str, bible: dict | None) -> str:
    key = _name_key(name)
    if not key:
        return ""
    return _alias_map(bible).get(key, "")


def _future_identified_generic_speaker(
    source_text: str,
    quote_start: int,
    quote_end: int,
    bible: dict | None,
) -> str:
    """
    Resolve a nameless nearby speaker from later source evidence.

    This is intentionally generic: many books introduce "the creature/figure/
    boy" first, then identify them by name in the next exchange. We only use
    this when the quote's local subject is unnamed and the future context has a
    strong vocative or "you are X" identification.
    """
    before = source_text[max(0, quote_start - 520):quote_start]
    after = source_text[quote_end:min(len(source_text), quote_end + 4200)]
    local = f"{before[-240:]} {after[:120]}"
    if not re.search(
        r"\b(?:la|il|lo|una|un|del|della|dell'|di\s+un|di\s+una|the)\s+(?:chimera|creatura|creature|figura|figure|ombra|shadow|ragazzo|boy|uomo|man|donna|woman)\b",
        local,
        re.IGNORECASE,
    ):
        return ""
    creature_subject = bool(
        re.search(
            r"\b(?:chimera|creatura|creature|mostro|monster)\b",
            local,
            re.IGNORECASE,
        )
    )
    if creature_subject:
        for m in re.finditer(
            r"[\"«“][^\"»”]{0,80}\b(?:vai|go|vieni|come|andiamo|basta|stop)\s*,?\s+([A-ZÀ-Ú][A-Za-zÀ-ÖØ-öø-ÿ'_-]{1,40})\b",
            after,
            re.IGNORECASE,
        ):
            resolved = _canonical_surface_name(m.group(1), bible)
            if resolved:
                return resolved
    # Identification by another speaker: "you are Name", "tu sei Nome".
    for m in re.finditer(
        r"[\"«“][^\"»”]{0,140}\b(?:tu\s+sei|you\s+are|sei\s+tu)\s+([A-ZÀ-Ú][A-Za-zÀ-ÖØ-öø-ÿ'_-]{1,40})\b",
        after,
        re.IGNORECASE,
    ):
        resolved = _canonical_surface_name(m.group(1), bible)
        if resolved:
            return resolved
    # A later named reaction can identify the same unnamed figure. Vocative
    # commands are intentionally not used here because the named person is often
    # the listener/target, not the speaker.
    for m in re.finditer(
        r"\b(?:espressione|sguardo|viso|volto|occhi|pugni|mani|corpo)\s+di\s+"
        r"([A-ZÀ-Ú][A-Za-zÀ-ÖØ-öø-ÿ'_-]{1,40})\b[^.?!\n]{0,90}"
        r"\b(?:si|fece|divenne|strinse|accese|scur[iì]|illumin[oò])\b",
        after[:320],
        re.IGNORECASE,
    ):
        resolved = _canonical_surface_name(m.group(1), bible)
        if resolved:
            return resolved
    return ""


def _future_identified_generic_form(
    source_text: str,
    form_start: int,
    form_end: int,
    bible: dict | None,
) -> str:
    """Resolve an unnamed transformed/form character from nearby later naming."""
    local = source_text[max(0, form_start - 240):min(len(source_text), form_end + 120)]
    if not re.search(
        r"\b(?:la|il|lo|una|un|the)\s+"
        r"(?:chimera|creatura|creature|figura|figure|forma|form|mostro|monster|donna|woman|uomo|man)\b",
        local,
        re.IGNORECASE,
    ):
        return ""
    after = source_text[form_end:min(len(source_text), form_end + 1200)]
    for m in re.finditer(
        r"[\"«“][^\"»”]{0,120}\b(?:vai|go|vieni|come|andiamo|basta|stop)\s*,?\s+"
        r"([A-ZÀ-Ú][A-Za-zÀ-ÖØ-öø-ÿ'_-]{1,40})\b",
        after,
        re.IGNORECASE,
    ):
        resolved = _canonical_surface_name(m.group(1), bible)
        if resolved:
            return resolved
    for m in re.finditer(
        r"\b(?:la|il|lo|una|un|the)\s+(?:chimera|creatura|creature|figura|figure|forma|form)\b"
        r"[^.?!\n]{0,160}\b(?:di nome|called|named)\s+"
        r"([A-ZÀ-Ú][A-Za-zÀ-ÖØ-öø-ÿ'_-]{1,40})\b",
        after,
        re.IGNORECASE,
    ):
        resolved = _canonical_surface_name(m.group(1), bible)
        if resolved:
            return resolved
    return ""


def _panel_span(panel: dict, source_text: str) -> tuple[int, int]:
    try:
        start = int(panel.get("source_start") or panel.get("_source_start") or -1)
        end = int(panel.get("source_end") or panel.get("_source_end") or -1)
        if start >= 0 and end >= start:
            return start, end
    except Exception:
        pass
    excerpt = str(panel.get("_source_excerpt") or panel.get("context_slice") or "").strip()
    if excerpt and source_text:
        idx = source_text.find(excerpt[: min(120, len(excerpt))])
        if idx >= 0:
            return idx, idx + len(excerpt)
    return -1, -1


def _panel_source_slice(panel: dict, source_text: str) -> str:
    start, end = _panel_span(panel, source_text)
    if start >= 0 and end >= start and source_text:
        return source_text[start:min(end, len(source_text))]
    return str(panel.get("_source_excerpt") or panel.get("context_slice") or "")


def _words(text: str) -> list[str]:
    return [w.lower().strip("'") for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text or "")]


def caption_is_complete(text: str) -> bool:
    t = re.sub(r"\s+", " ", text or "").strip()
    if not t or re.search(r"(?:\.{3,}|…)\s*$", t):
        return False
    words = _words(t)
    if len(words) < 4:
        return False
    if words[0] in _LEADING_CONTINUATIONS or words[-1] in _TRAILING_CONNECTORS:
        return False
    core = re.sub(r"[»\"'”’)\]\s]+$", "", t).strip()
    return bool(re.search(r"[.!?:;]$", core))


def _contains_probable_verb(text: str) -> bool:
    low = (text or "").lower()
    aux = {
        "è", "era", "erano", "sono", "sei", "siamo", "siete", "stava",
        "stavano", "ha", "hanno", "aveva", "avevano", "fu", "fui",
        "is", "are", "was", "were", "has", "have", "had",
    }
    toks = re.findall(r"[a-zà-ú']{2,}", low)
    if any(tok in aux for tok in toks):
        return True
    return any(
        re.search(r"(are|ere|ire|ato|uta|uto|iti|ite|ando|endo|ava|avano|eva|evano|iva|ivano|isce|iscono|se|ed|ing|ò)$", tok)
        for tok in re.findall(r"[a-zà-ú']{3,}", low)
    )


def _clean_caption_text(text: str) -> str:
    t = re.sub(r"[\"“”«»][^\"“”«»]{1,360}[\"“”«»]", "", text or "")
    t = re.sub(r"\bRender exact sentence moment:?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bCast timing lock:?\s*draw only the listed visible cast\.?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bActive fight choreography:[^.]*\.?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bCOMBAT ORIENTATION LOCK:[^.]*\.?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:MUST SHOW|COMPOSITION|ENVIRONMENT MINIMUM|REFERENCE USE)\s*:?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(?:visible cast|forbidden cast|body location|camera location|speaker/listener|source span)\b[^.!?:;]{0,160}[.!?:;]?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bCONTRACT LOCK:[^.]*\.?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bNARRATIVE CONTRACT LOCK:[^.]*\.?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bDo not stage this as[^.]*\.?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"(?:Original outside context:\s*){1,}", "", t, flags=re.IGNORECASE)
    t = re.sub(
        r"(?:Interior bedroom/window vantage:\s*)?(?:indoor foreground with a visible window frame/glass,\s*)?"
        r"(?:outside landscape visible beyond the window\.?\s*){1,}",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(
        r"\b(?:disse|rispose|url[oò]|sussurr[oò]|pens[oò]|chiese|mormor[oò]|said|asked|replied|shouted|thought)\s+[A-ZÀ-Ú][^.!?:;]{0,80}[.!?:;]?",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"(?i)\b(?:episodio|episode|capitolo|chapter)\s+[\wIVXLCDM\d]+\s*[:.-]?", "", t)
    t = re.sub(r"\s+", " ", t.replace("�", "'")).strip()
    t = re.sub(r"(?:\.{3,}|…)+\s*$", "", t).strip(" ,;:-—")
    return t


def _looks_like_planner_caption(text: str) -> bool:
    low = re.sub(r"\s+", " ", text or "").strip().lower()
    if not low:
        return False
    return bool(
        re.search(
            r"\b(?:render exact sentence moment|cast timing lock|active fight choreography|"
            r"combat orientation lock|contract lock|narrative contract|visible cast|"
            r"forbidden cast|body location|camera location|prompt prose|must show|"
            r"reference use|draw only the listed visible cast)\b",
            low,
        )
    )


_CAPTION_STOPWORDS = {
    "the", "and", "that", "with", "from", "this", "only", "into", "onto",
    "una", "uno", "del", "della", "dello", "degli", "delle", "che",
    "con", "per", "suo", "sua", "sul", "nel", "nella", "alla", "allo",
    "gli", "lei", "lui", "loro", "era", "come", "quel", "quella",
}


def _caption_is_source_grounded(caption: str, source_span: str) -> bool:
    """Reject planner/debug prose while allowing source-language captions.

    Captions may be shortened, but their meaningful words should still come
    from the book span. This keeps English workflow instructions out of Italian
    pages without breaking English source books.
    """
    if not caption:
        return True
    if _looks_like_planner_caption(caption):
        return False
    if not source_span:
        return True
    clean_caption = _clean_caption_text(caption)
    clean_source = _clean_caption_text(source_span)
    norm_caption = normalize_dialog_text(clean_caption)
    norm_source = normalize_dialog_text(clean_source)
    if norm_caption and (norm_caption in norm_source or norm_source in norm_caption):
        return True
    caption_words = [
        w for w in _words(clean_caption)
        if len(w) >= 4 and w not in _CAPTION_STOPWORDS
    ]
    if not caption_words:
        return False
    source_words = {
        w for w in _words(clean_source)
        if len(w) >= 4 and w not in _CAPTION_STOPWORDS
    }
    overlap = sum(1 for w in caption_words if w in source_words)
    return (overlap / max(1, len(caption_words))) >= 0.55


def _quote_context(source_text: str, quote_start: int, quote_end: int) -> tuple[str, str]:
    before = source_text[max(0, quote_start - 260):quote_start]
    after = source_text[quote_end:min(len(source_text), quote_end + 180)]
    before_attr = re.split(r"[\"«“»”]", before)[-1]
    after_attr = re.split(r"[\"«“»”]", after, maxsplit=1)[0]
    return before_attr, after_attr


def _quote_line_type(before_attr: str, after_attr: str) -> str:
    blob = f"{before_attr[-160:]} {after_attr[:140]}".lower()
    if re.search(
        r"\b(?:pens[oò]|pensando|pensiero|mente|domanda|torment[oò]|si\s+chiese|"
        r"rivelazione|intu[iì]|thought|wondered|realized|realised)\b",
        blob,
    ):
        return "thought"
    return "speech"


def classify_source_quote(
    source_text: str,
    quote_start: int,
    quote_end: int,
    quote_text: str,
    bible: dict | None = None,
) -> dict:
    """Classify a quoted span before it is allowed into manga lettering."""
    text = re.sub(r"\s+", " ", quote_text or "").strip()
    before_attr, after_attr = _quote_context(source_text, quote_start, quote_end)
    context = f"{before_attr[-180:]} {after_attr[:140]}"
    has_speech_verb = bool(re.search(rf"\b{_SPEECH_VERBS_RE}\b", context, re.IGNORECASE))
    has_voice_cue = bool(
        re.search(
            r"\b(?:voce|voice|padre|madre|genitori|parenti|parent)\b",
            context,
            re.IGNORECASE,
        )
    )
    has_gesture_dialogue_cue = bool(
        re.search(
            r"\b(?:fece\s+cenno|fa\s+cenno|gesticol[oò]|ordin[oò]|intim[oò]|beckoned|gestured|ordered|motioned)\b",
            before_attr[-180:],
            re.IGNORECASE,
        )
    )
    has_character_action_cue = bool(
        re.search(rf"\b{_SPEECH_LEADIN_ACTIONS_RE}\b", before_attr[-180:], re.IGNORECASE)
        and _contains_alias(before_attr[-220:], _alias_surfaces(bible))
    )
    has_role_action_cue = bool(
        re.search(rf"\b{_DIALOGUE_ROLE_SUBJECT_RE}\b", before_attr[-220:], re.IGNORECASE)
        and re.search(
            rf"\b(?:{_SPEECH_LEADIN_ACTIONS_RE}|tono|voce|sguardo|occhi|lettera|porse|tese)\b",
            before_attr[-220:],
            re.IGNORECASE,
        )
    )
    has_thought_context_cue = bool(
        re.search(
            r"\b(?:pensiero|mente|domanda|torment[oò]|si\s+chiese|rivelazione|intu[iì]|"
            r"thought|wondered|realized|realised)\b",
            context,
            re.IGNORECASE,
        )
    )
    has_dialogue_punctuation = bool(re.search(r"[!?…]|[.!?:;]\s*$", text))
    word_count = len(_words(text))
    starts_like_sentence = bool(text[:1].isupper())
    lower_short_phrase = (
        word_count <= 6
        and not has_dialogue_punctuation
        and not starts_like_sentence
    )
    quoted_object_context = bool(
        re.search(
            r"(?:\b(?:suo|sua|suo\s+)?(?:del|della|dello|dei|degli|delle|sul|nel|nella|"
            r"il|lo|la|un|una)\s*$|:\s*$)",
            before_attr[-80:].lower(),
        )
    )
    if text.upper() == text and word_count <= 3 and not has_speech_verb:
        quote_type = "sound"
    elif lower_short_phrase and (quoted_object_context or not has_speech_verb):
        quote_type = "quoted_phrase"
    elif has_speech_verb or (has_voice_cue and has_dialogue_punctuation) or (
        has_gesture_dialogue_cue and has_dialogue_punctuation and word_count >= 5
    ) or (
        has_character_action_cue and has_dialogue_punctuation and word_count >= 4
    ) or (
        has_role_action_cue and has_dialogue_punctuation and word_count >= 3
    ) or (
        has_thought_context_cue and has_dialogue_punctuation
    ):
        quote_type = "spoken_dialogue"
    elif word_count <= 4 and not has_dialogue_punctuation:
        quote_type = "quoted_phrase"
    else:
        quote_type = "unresolved"
    if quote_type == "spoken_dialogue":
        line_type = _quote_line_type(before_attr, after_attr)
    elif quote_type == "sound":
        line_type = "sound"
    else:
        line_type = quote_type
    return {
        "quote_type": quote_type,
        "line_type": line_type,
        "context_before": before_attr[-120:],
        "context_after": after_attr[:120],
    }


def build_complete_caption(text: str, *, target_chars: int | None = None, max_chars: int | None = None) -> str:
    """Return a complete narrator caption, preferring fuller sentences."""
    target = target_chars or CAPTION_TARGET_CHARS
    cap = max_chars or CAPTION_MAX_CHARS
    t = _clean_caption_text(text)
    if not t:
        return ""

    sentence_matches = list(re.finditer(r"[^.!?:;]+[.!?:;]+", t))
    candidates: list[str] = []
    acc = ""
    for m in sentence_matches:
        sent = _clean_caption_text(m.group(0))
        if not sent:
            continue
        acc = sent if not acc else f"{acc} {sent}"
        if len(acc) <= cap:
            candidates.append(acc)
        if len(acc) >= target:
            break

    if not candidates:
        first = re.split(r"[.!?:;]", t, maxsplit=1)[0].strip()
        parts = [p.strip() for p in first.split(",") if p.strip()]
        acc = ""
        for part in parts:
            test = part if not acc else f"{acc}, {part}"
            if len(test) > cap:
                break
            acc = test
            if len(acc) >= min(target, 90) and _contains_probable_verb(acc):
                break
        if acc and not re.search(r"[.!?:;]$", acc):
            acc = acc.rstrip(" ,;:-—") + "."
        candidates.append(acc)

    candidates = [c for c in candidates if c and len(c) <= cap]
    candidates.sort(key=lambda c: (caption_is_complete(c), min(len(c), target)), reverse=True)
    for cand in candidates:
        cand = cand.strip()
        if caption_is_complete(cand) and _contains_probable_verb(cand):
            return cand[0].upper() + cand[1:] if cand and cand[0].islower() else cand
    return ""


def _caption_similarity(a: str, b: str) -> float:
    aw = [w for w in _words(_clean_caption_text(a)) if len(w) >= 4]
    bw = [w for w in _words(_clean_caption_text(b)) if len(w) >= 4]
    if not aw or not bw:
        return 0.0
    aset, bset = set(aw), set(bw)
    return len(aset & bset) / max(1, min(len(aset), len(bset)))


def _source_spans_overlap(a: dict, b: dict, source_text: str) -> bool:
    a_start, a_end = _panel_span(a, source_text)
    b_start, b_end = _panel_span(b, source_text)
    if min(a_start, a_end, b_start, b_end) < 0:
        return True
    return max(a_start, b_start) <= min(a_end, b_end) + 80


def _remove_repeated_neighbor_captions(panels: list[dict], source_text: str, *, window: int = 4) -> int:
    removed = 0
    recent: list[tuple[int, str, dict]] = []
    for idx, panel in enumerate(panels):
        caption = str(panel.get("caption") or "").strip()
        if caption:
            duplicate = False
            for prev_idx, prev_caption, prev_panel in reversed(recent[-window:]):
                if not prev_caption:
                    continue
                if _caption_similarity(caption, prev_caption) >= 0.82 and _source_spans_overlap(panel, prev_panel, source_text):
                    duplicate = True
                    break
            if duplicate:
                panel["caption"] = ""
                payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
                payload["narrator_caption"] = ""
                panel["lettering_payload"] = payload
                cq = panel.get("caption_quality") if isinstance(panel.get("caption_quality"), dict) else {}
                cq.update({"status": "dropped_duplicate", "chars": 0, "complete": True})
                panel["caption_quality"] = cq
                removed += 1
            else:
                recent.append((idx, caption, panel))
        else:
            recent.append((idx, "", panel))
        if len(recent) > window * 2:
            recent = recent[-window:]
    return removed


def _infer_speaker(source_text: str, quote_start: int, quote_end: int, bible: dict | None) -> str:
    aliases = _alias_map(bible)
    surfaces = _alias_surfaces(bible)
    before = source_text[max(0, quote_start - 520):quote_start]
    after = source_text[quote_end:min(len(source_text), quote_end + 220)]
    before_attr = re.split(r"[\"«“»”]", before)[-1]
    after_attr = re.split(r"[\"«“»”]", after, maxsplit=1)[0]

    if not aliases:
        unnamed = _infer_unnamed_voice(before_attr, after_attr)
        if unnamed:
            return unnamed
        return "Unknown"

    for window in (before_attr, after_attr):
        for surface, primary in surfaces:
            surf = _surface_pattern(surface)
            m_after_verb = re.search(rf"\b{_SPEECH_VERBS_RE}\b[^.?!\n]{{0,90}}{surf}", window, re.IGNORECASE)
            if m_after_verb and not _is_prepositional_or_action_object(window, m_after_verb.start()):
                return primary
            m_before_verb = re.search(rf"{surf}[^.?!\n]{{0,90}}\b{_SPEECH_VERBS_RE}\b", window, re.IGNORECASE)
            if m_before_verb and not _is_prepositional_or_action_object(window, m_before_verb.start()):
                return primary

    after_opens_with_voice = re.search(rf"^\W*\b{_SPEECH_VERBS_RE}\b", after_attr, re.IGNORECASE)
    before_tail = before_attr[-260:]
    leadin_action = re.search(rf"\b{_SPEECH_LEADIN_ACTIONS_RE}\b", before_tail, re.IGNORECASE)
    if leadin_action:
        nearest, _ = _find_last_alias(before_tail, surfaces, avoid_prepositional_object=True)
        if nearest:
            return nearest
    if after_opens_with_voice or re.search(rf"\b{_SPEECH_VERBS_RE}\b[^.?!\n]{{0,40}}$", before_tail, re.IGNORECASE):
        nearest, nearest_pos = _find_last_alias(before_tail, surfaces, avoid_prepositional_object=True)
        if not nearest and re.search(
            r"\b(?:espressione|sguardo|viso|volto|occhi|pugni|mani|corpo)\s+di\s+[A-ZÀ-Ú][^.?!\n]{0,90}"
            r"\b(?:si|fece|divenne|strinse|accese|scur[iì]|illumin[oò])\b",
            before_tail,
            re.IGNORECASE,
        ):
            nearest, nearest_pos = _find_last_alias(before_tail, surfaces, avoid_prepositional_object=False)
        if not nearest and re.search(r"\bsi\s+alz[oò]\b[^.?!\n]{0,180}\besclamando\b", before_tail, re.IGNORECASE):
            nearest, nearest_pos = _find_last_alias(before, surfaces, avoid_prepositional_object=True)
        if nearest:
            newer_subject = before_tail[nearest_pos:]
            if re.search(
                r"\b(?:la|il|lo|una|un)\s+(?:chimera|creatura|figura|ombra|voce)\b",
                newer_subject,
                re.IGNORECASE,
            ):
                future_named = _future_identified_generic_speaker(source_text, quote_start, quote_end, bible)
                if future_named:
                    return future_named
                return "Unknown"
            return nearest

    reaction_cue = re.search(
        r"\b(?:sbuff[oò]|sorrise|rise|scoppi[oò]\s+a\s+ridere|scosse\s+la\s+testa|"
        r"scroll[oò]\s+la\s+testa|rivolse\s+[^.?!\n]{0,70}\b(?:sguardo|occhi)|"
        r"strinse\s+i\s+pugni|si\s+fece\s+oscura|si\s+ferm[oò]|si\s+volt[oò])\b",
        before_tail,
        re.IGNORECASE,
    )
    if reaction_cue:
        nearest, _ = _find_last_alias(before_tail, surfaces, avoid_prepositional_object=True)
        if nearest:
            return nearest
    unnamed = _infer_unnamed_voice(before_attr, after_attr)
    if unnamed:
        return unnamed
    future_named = _future_identified_generic_speaker(source_text, quote_start, quote_end, bible)
    if future_named:
        return future_named
    return "Unknown"


def extract_source_dialogue(source_text: str, bible: dict | None = None) -> list[dict]:
    out: list[dict] = []
    surfaces = _alias_surfaces(bible)
    last_speaker = ""
    last_end = -1
    for idx, match in enumerate(re.finditer(r"[\"«“]([^\"»”]{1,360})[\"»”]", source_text or ""), start=1):
        text = re.sub(r"\s+", " ", match.group(1)).strip()
        if not text:
            continue
        quote_meta = classify_source_quote(source_text, match.start(), match.end(), text, bible)
        if quote_meta.get("quote_type") != "spoken_dialogue":
            continue
        speaker = _infer_speaker(source_text, match.start(), match.end(), bible)
        between = source_text[last_end:match.start()] if last_end >= 0 else ""
        if (
            speaker == "Unknown"
            and last_speaker
            and 0 <= len(between) <= 180
            and "\n\n" not in between
            and not _contains_alias(between, surfaces)
            and not _contains_unnamed_subject(between)
        ):
            speaker = last_speaker
        out.append({
            "id": f"dlg{idx:04d}",
            "text": text,
            "norm": normalize_dialog_text(text),
            "speaker": speaker,
            "quote_type": quote_meta.get("quote_type"),
            "line_type": quote_meta.get("line_type") or "speech",
            "start": match.start(),
            "end": match.end(),
        })
        if speaker != "Unknown":
            last_speaker = speaker
            last_end = match.end()
    return out


def _dialogue_for_span(dialogues: list[dict], start: int, end: int) -> list[dict]:
    if start < 0 or end < start:
        return []
    return [d for d in dialogues if int(d["start"]) >= start - 8 and int(d["end"]) <= end + 8]


def _panel_source_text(panel: dict, source_text: str) -> str:
    start, end = _panel_span(panel, source_text)
    if start >= 0 and end >= start:
        return source_text[start:end]
    return " ".join(
        str(panel.get(k) or "")
        for k in ("_source_excerpt", "context_slice", "caption", "action")
        if str(panel.get(k) or "").strip()
    )


def _character_gender(name: str, bible: dict | None) -> str:
    meta = ((bible or {}).get("characters") or {}).get(name) or {}
    return str(meta.get("gender_presentation") or "").strip().lower()


def _panel_visible_cast(panel: dict) -> list[str]:
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    return [
        str(x).strip()
        for x in (payload.get("visible_cast") or contract.get("visible_cast") or panel.get("characters_present") or [])
        if str(x).strip() and str(x).strip().lower() not in _OFFSCREEN_SPEAKERS
    ]


def _infer_reader_speaker_from_panel(panel: dict, bible: dict | None, source_text: str = "") -> str:
    contract = panel.get("panel_contract") if isinstance(panel.get("panel_contract"), dict) else {}
    source_span = _panel_source_text(panel, source_text)
    blob = " ".join(
        str(x or "")
        for x in (
            panel.get("action"),
            panel.get("caption"),
            contract.get("primary_action") if isinstance(contract, dict) else "",
            contract.get("evidence_quote") if isinstance(contract, dict) else "",
            source_span,
        )
    )
    if not re.search(_READ_ALOUD_RE, blob, re.IGNORECASE):
        return ""
    visible = _panel_visible_cast(panel)
    if len(visible) == 1:
        return visible[0]
    visible_set = set(visible)
    for surface, primary in _alias_surfaces(bible):
        if primary not in visible_set:
            continue
        if re.search(_surface_pattern(surface), blob, re.IGNORECASE):
            return primary
    return ""


def _contract_body(panel: dict) -> dict:
    contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    body = contract.get("body_location_by_character") if isinstance(contract, dict) else {}
    return dict(body or {}) if isinstance(body, dict) else {}


def _previous_form_target(previous_panel: dict | None) -> str:
    if not previous_panel:
        return ""
    locks = previous_panel.get("active_form_locks") or {}
    if not isinstance(locks, dict):
        payload = previous_panel.get("lettering_payload") if isinstance(previous_panel.get("lettering_payload"), dict) else {}
        locks = payload.get("active_form_locks") or {}
    visible = _panel_visible_cast(previous_panel)
    for name in locks.keys() if isinstance(locks, dict) else []:
        if name in visible:
            return name
    source = str(previous_panel.get("_source_excerpt") or previous_panel.get("caption") or "")
    if len(visible) == 1 and re.search(
        r"\b(?:apparve|appariva|emerse|si\s+mostr[oò]|revealed|appeared|emerged)\b"
        r"[^.?!\n]{0,220}\b(?:figura|creatura|chimera|forma|mostro|figure|creature|form|monster)\b",
        source,
        re.IGNORECASE,
    ):
        return visible[0]
    return ""


def _has_object_pronoun_reaction(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:la|lo|li|le)\s+(?:fiss[oò]|guard[oò]|osserv[oò]|scrut[oò]|vide|squadr[oò])\b",
            text or "",
            re.IGNORECASE,
        )
        or re.search(
            r"\b(?:looked|stared|gazed|watched|glanced)\s+(?:at\s+)?(?:her|him|them)\b",
            text or "",
            re.IGNORECASE,
        )
    )


def _mentions_for_source(text: str, bible: dict | None) -> list[str]:
    found: list[tuple[int, str]] = []
    for surface, primary in _alias_surfaces(bible):
        for match in re.finditer(_surface_pattern(surface), text or "", re.IGNORECASE):
            found.append((match.start(), primary))
    found.sort(key=lambda item: item[0])
    out: list[str] = []
    for _, name in found:
        if name not in out:
            out.append(name)
    return out


def _focused_cast_from_source(text: str, bible: dict | None) -> list[str]:
    if not re.search(
        r"\b(?:scontro|duello|confronto|battaglia|clash|duel|fight|battle)\s+(?:tra|between)\b",
        text or "",
        re.IGNORECASE,
    ):
        return []
    return _mentions_for_source(text, bible)[:4]


def _fallback_location(body: dict, camera: Any) -> dict:
    for loc in (body or {}).values():
        if isinstance(loc, dict) and str(loc.get("macro_env") or "").lower() in {"inside", "outside"}:
            return {
                "macro_env": str(loc.get("macro_env") or "outside"),
                "micro_env": str(loc.get("micro_env") or "scene"),
                "source": "cast_contract_repair",
            }
    if isinstance(camera, dict) and str(camera.get("macro_env") or "").lower() in {"inside", "outside"}:
        return {
            "macro_env": str(camera.get("macro_env") or "outside"),
            "micro_env": str(camera.get("micro_env") or "scene"),
            "source": "cast_contract_repair",
        }
    return {"macro_env": "outside", "micro_env": "scene", "source": "cast_contract_repair"}


def _sync_cast_contract(
    panel: dict,
    visible_cast: list[str],
    forbidden_cast: list[str],
    body: dict,
    camera: Any,
) -> tuple[list[str], list[str], dict]:
    visible_cast = list(dict.fromkeys(str(x).strip() for x in visible_cast if str(x).strip()))
    forbidden_cast = [
        str(x).strip()
        for x in dict.fromkeys(str(x).strip() for x in forbidden_cast if str(x).strip())
        if str(x).strip() not in visible_cast
    ]
    body = dict(body or {})
    body = {name: loc for name, loc in body.items() if name in visible_cast}
    for name in visible_cast:
        body.setdefault(name, _fallback_location(body, camera))
    for name in forbidden_cast:
        body.pop(name, None)
    panel["characters_present"] = visible_cast
    if body:
        panel["character_environment_map"] = body
    contract = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    contract["visible_cast"] = visible_cast
    contract["forbidden_cast"] = forbidden_cast
    if body:
        contract["body_location_by_character"] = body
    panel["narrative_contract"] = contract
    return visible_cast, forbidden_cast, body


def _repair_pronoun_target_from_previous(
    panel: dict,
    *,
    source_span: str,
    visible_cast: list[str],
    forbidden_cast: list[str],
    body: dict,
    camera: Any,
    previous_panel: dict | None,
    bible: dict | None,
) -> tuple[list[str], list[str], dict]:
    if not _has_object_pronoun_reaction(source_span):
        return visible_cast, forbidden_cast, body
    target = _previous_form_target(previous_panel)
    if not target or target in visible_cast:
        return visible_cast, forbidden_cast, body
    explicit = set(_mentions_for_source(source_span, bible))
    target_gender = _character_gender(target, bible)
    speakers = {
        str(d.get("character") or "").strip()
        for d in panel.get("dialog") or []
        if str(d.get("character") or "").strip()
    }
    replace: list[str] = []
    for name in visible_cast:
        if name in explicit or name in speakers:
            continue
        same_gender = bool(target_gender and target_gender in _character_gender(name, bible))
        if same_gender or not target_gender:
            replace.append(name)
    if not replace:
        return visible_cast, forbidden_cast, body
    removed_locs = [body.pop(name, None) for name in replace]
    visible_cast = [name for name in visible_cast if name not in replace]
    visible_cast.append(target)
    previous_body = _contract_body(previous_panel or {})
    loc = previous_body.get(target) if isinstance(previous_body, dict) else None
    if not isinstance(loc, dict):
        loc = next((x for x in removed_locs if isinstance(x, dict)), None)
    body[target] = dict(loc) if isinstance(loc, dict) else _fallback_location(body, camera)
    forbidden_cast = [name for name in forbidden_cast if name != target]
    panel["pronoun_target_repair"] = {
        "target": target,
        "replaced": replace,
        "reason": "object_pronoun_followed_previous_reveal_or_form",
    }
    return _sync_cast_contract(panel, visible_cast, forbidden_cast, body, camera)


def _dialogue_owner_summary(dialog: list[dict]) -> str:
    items: list[str] = []
    for d in dialog or []:
        speaker = str(d.get("character") or "Unknown").strip() or "Unknown"
        dtype = str(d.get("type") or "speech").strip().lower()
        if speaker.lower() == "narrator" or dtype in {"narration", "narrator"}:
            items.append("narrator caption only")
        elif dtype == "thought":
            items.append(f"{speaker} thinks")
        else:
            items.append(f"{speaker} speaks")
    return "; ".join(dict.fromkeys(items)) or "no spoken dialogue"


def _contract_speaker_for_dialog(panel: dict, text: str) -> str:
    norm = normalize_dialog_text(text)
    if not norm:
        return ""
    for contract_key in ("panel_contract", "narrative_contract"):
        contract = panel.get(contract_key) or {}
        if not isinstance(contract, dict):
            continue
        for line in contract.get("speaker_lines") or []:
            if not isinstance(line, dict):
                continue
            if normalize_dialog_text(line.get("text") or "") != norm:
                continue
            speaker = str(line.get("character") or line.get("speaker") or line.get("source_speaker") or "").strip()
            speaker_l = speaker.lower()
            if speaker_l in _OFFSCREEN_SPEAKERS or speaker_l in {"offscreen", "scene"}:
                return "offscreen voice"
            if speaker:
                return speaker
    return ""


def _dialogue_key(dialog: dict) -> tuple[str, str]:
    return (
        normalize_dialog_text(str(dialog.get("text") or "")),
        _name_key(str(dialog.get("character") or dialog.get("speaker") or "")),
    )


def _dialogue_is_prefix_duplicate(shorter: dict, longer: dict) -> bool:
    s_text, s_speaker = _dialogue_key(shorter)
    l_text, l_speaker = _dialogue_key(longer)
    if not s_text or not l_text or s_speaker != l_speaker:
        return False
    if s_text == l_text:
        return True
    return len(s_text) >= 20 and (l_text.startswith(s_text) or s_text.startswith(l_text))


def _dedupe_panel_dialogue(dialog: list[dict]) -> tuple[list[dict], int]:
    kept: list[dict] = []
    removed = 0
    for line in dialog or []:
        duplicate_idx = -1
        for idx, existing in enumerate(kept):
            if _dialogue_is_prefix_duplicate(line, existing):
                duplicate_idx = idx
                break
        if duplicate_idx < 0:
            kept.append(line)
            continue
        current = kept[duplicate_idx]
        current_len = len(normalize_dialog_text(str(current.get("text") or "")))
        line_len = len(normalize_dialog_text(str(line.get("text") or "")))
        current_has_id = bool(str(current.get("source_dialogue_id") or ""))
        line_has_id = bool(str(line.get("source_dialogue_id") or ""))
        if line_has_id and (not current_has_id or line_len >= current_len):
            kept[duplicate_idx] = line
        elif line_len > current_len and not current_has_id:
            kept[duplicate_idx] = line
        removed += 1
    return kept, removed


def apply_lettering_payload_to_panels(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> tuple[list[dict], dict]:
    dialogues = extract_source_dialogue(source_text, bible)
    quote_types: dict[str, str] = {}
    for match in re.finditer(r"[\"«“]([^\"»”]{1,360})[\"»”]", source_text or ""):
        qtext = re.sub(r"\s+", " ", match.group(1)).strip()
        if qtext:
            qmeta = classify_source_quote(source_text, match.start(), match.end(), qtext, bible)
            quote_types[normalize_dialog_text(qtext)] = str(qmeta.get("quote_type") or "unresolved")
    by_norm = {d["norm"]: d for d in dialogues}
    repaired_captions = 0
    caption_split_count = 0
    missing_after_repair = 0
    wrong_speaker_repaired = 0
    duplicate_dialogue_removed = 0
    out: list[dict] = []

    for panel in panels or []:
        p = dict(panel)
        span_start, span_end = _panel_span(p, source_text)
        span_dialogues = _dialogue_for_span(dialogues, span_start, span_end)
        dialog = [dict(d) for d in (p.get("dialog") or []) if str(d.get("text") or "").strip()]
        existing_norms = {normalize_dialog_text(d.get("text", "")): d for d in dialog}
        missing_ids: list[str] = []
        reader_speaker = _infer_reader_speaker_from_panel(p, bible, source_text)

        for existing_norm, existing in list(existing_norms.items()):
            src_match = by_norm.get(existing_norm)
            if not src_match:
                if quote_types.get(existing_norm) in {"quoted_phrase", "sound", "title/label", "narrator_quote"}:
                    dialog = [d for d in dialog if normalize_dialog_text(d.get("text", "")) != existing_norm]
                    existing_norms.pop(existing_norm, None)
                    duplicate_dialogue_removed += 1
                continue
            expected = str(src_match.get("speaker") or "Unknown")
            if expected.lower() == "unknown":
                if reader_speaker:
                    expected = reader_speaker
                contract_speaker = str(existing.get("source_speaker") or "").strip()
                if expected.lower() == "unknown" and contract_speaker and contract_speaker.lower() != "unknown":
                    expected = contract_speaker
                elif expected.lower() == "unknown":
                    current_speaker = str(existing.get("character") or "").strip()
                    if current_speaker and current_speaker.lower() not in _OFFSCREEN_SPEAKERS:
                        expected = current_speaker
            existing["source_dialogue_id"] = src_match["id"]
            prior_expected = expected
            if _speaker_looks_like_lowercase_object(expected, _panel_source_text(p, source_text), bible):
                expected = "Unknown"
                if str(existing.get("character") or "").strip().lower() == str(prior_expected).strip().lower():
                    existing["character"] = "Unknown"
            existing["source_speaker"] = expected
            existing["source_speaker_unknown"] = expected.lower() == "unknown"
            existing["quote_type"] = src_match.get("quote_type") or "spoken_dialogue"
            if src_match.get("line_type"):
                existing["type"] = src_match.get("line_type")
            if expected.lower() != "unknown":
                current = str(existing.get("character") or "").strip()
                if current.lower() != expected.lower():
                    existing["character"] = expected
                    wrong_speaker_repaired += 1

        for src_d in span_dialogues:
            existing = existing_norms.get(src_d["norm"])
            if existing:
                expected = str(src_d.get("speaker") or "Unknown")
                if expected.lower() == "unknown":
                    contract_speaker = str(existing.get("source_speaker") or "").strip()
                    if reader_speaker:
                        expected = reader_speaker
                    elif contract_speaker and contract_speaker.lower() != "unknown":
                        expected = contract_speaker
                    else:
                        current_speaker = str(existing.get("character") or "").strip()
                        if current_speaker and current_speaker.lower() not in _OFFSCREEN_SPEAKERS:
                            expected = current_speaker
                if expected.lower() != "unknown":
                    current = str(existing.get("character") or "").strip()
                    if current.lower() != expected.lower():
                        existing["character"] = expected
                        wrong_speaker_repaired += 1
                existing["source_dialogue_id"] = src_d["id"]
                prior_expected = expected
                if _speaker_looks_like_lowercase_object(expected, _panel_source_text(p, source_text), bible):
                    expected = "Unknown"
                    if str(existing.get("character") or "").strip().lower() == str(prior_expected).strip().lower():
                        existing["character"] = "Unknown"
                existing["source_speaker"] = expected
                existing["source_speaker_unknown"] = expected.lower() == "unknown"
                existing["quote_type"] = src_d.get("quote_type") or "spoken_dialogue"
                if src_d.get("line_type"):
                    existing["type"] = src_d.get("line_type")
                continue
            if str(src_d.get("speaker") or "").strip().lower() == "unknown":
                if reader_speaker:
                    src_d = dict(src_d)
                    src_d["speaker"] = reader_speaker
                    src_d["line_type"] = "speech"
                else:
                    # Unknown-speaker quotes are often contextual evidence windows rather than
                    # the panel's actual lettering beat. Do not auto-inject them into a panel;
                    # an existing planner-owned line can still be validated above.
                    continue
            new_line = {
                "character": src_d["speaker"],
                "type": src_d.get("line_type") or "speech",
                "text": src_d["text"],
                "source_dialogue_id": src_d["id"],
                "source_speaker": src_d["speaker"],
                "source_speaker_unknown": str(src_d["speaker"]).lower() == "unknown",
                "quote_type": src_d.get("quote_type") or "spoken_dialogue",
                "lettering_recovered": True,
            }
            dialog.append(new_line)
            existing_norms[src_d["norm"]] = new_line

        p["dialog"] = dialog
        for line in dialog:
            contract_speaker = _contract_speaker_for_dialog(p, str(line.get("text") or ""))
            if contract_speaker:
                current = str(line.get("character") or "").strip()
                if current.lower() != contract_speaker.lower():
                    line["character"] = contract_speaker
                    line["source_speaker"] = contract_speaker
                    line["source_speaker_unknown"] = False
                    wrong_speaker_repaired += 1
                    if contract_speaker == "offscreen voice" and not line.get("type"):
                        line["type"] = "shout"
            speaker = str(line.get("character") or "").strip()
            if speaker.lower() in {"", "unknown"}:
                contract_speaker = _contract_speaker_for_dialog(p, str(line.get("text") or ""))
                if contract_speaker:
                    line["character"] = contract_speaker
                    line["source_speaker"] = contract_speaker
                    line["source_speaker_unknown"] = False
                    if contract_speaker == "offscreen voice" and not line.get("type"):
                        line["type"] = "shout"
        dialog, removed_same_panel = _dedupe_panel_dialogue(dialog)
        if removed_same_panel:
            duplicate_dialogue_removed += removed_same_panel
            p["dialog"] = dialog
        present_ids = {
            str(d.get("source_dialogue_id") or "")
            for d in dialog
            if str(d.get("source_dialogue_id") or "")
        }
        for src_d in span_dialogues:
            if str(src_d.get("speaker") or "").strip().lower() == "unknown" and not reader_speaker:
                continue
            if src_d["id"] not in present_ids:
                missing_ids.append(src_d["id"])

        source_span = _panel_source_text(p, source_text)
        current_caption = str(p.get("caption") or "").strip()
        action_text = str(p.get("action") or "").strip()
        if action_text and not source_span and not _looks_like_planner_caption(action_text):
            source_span = action_text
        context_slice = str(p.get("context_slice") or "").strip()
        context_caption_ok = (
            caption_is_complete(context_slice)
            and _caption_is_source_grounded(context_slice, source_span)
        )
        current_caption_ok = (
            caption_is_complete(current_caption)
            and _caption_is_source_grounded(current_caption, source_span)
        )
        caption_seed = (
            (context_slice if context_caption_ok else "")
            or (current_caption if current_caption_ok else "")
            or source_span
        )
        better_caption = build_complete_caption(caption_seed)
        caption_status = "empty"
        if current_caption and current_caption_ok and len(current_caption) <= CAPTION_MAX_CHARS:
            caption_status = "ok"
        elif better_caption:
            p["caption"] = better_caption
            repaired_captions += 1
            caption_status = "repaired"
        elif current_caption:
            p["caption"] = ""
            caption_status = "dropped_incomplete"

        full_caption = build_complete_caption(source_span, max_chars=CAPTION_MAX_CHARS)
        if full_caption and len(_clean_caption_text(source_span)) > CAPTION_MAX_CHARS and not span_dialogues:
            caption_split_count += 1
            p["caption_split_required"] = True

        if missing_ids:
            missing_after_repair += len(missing_ids)

        contract = p.get("narrative_contract") or {}
        visible_cast = []
        if isinstance(contract, dict):
            visible_cast = list(contract.get("visible_cast") or [])
        if not visible_cast:
            visible_cast = list(p.get("characters_present") or p.get("visible_cast") or [])
        for line in dialog:
            speaker = str(line.get("character") or "").strip()
            if speaker and speaker.lower() not in _OFFSCREEN_SPEAKERS and speaker not in visible_cast:
                visible_cast.append(speaker)
                p.setdefault("characters_present", [])
                if speaker not in p["characters_present"]:
                    p["characters_present"].append(speaker)
            listener = str(line.get("listener") or "").strip()
            listener_key = _name_key(listener)
            canonical_listener = _alias_map(bible).get(listener_key, listener)
            if (
                canonical_listener
                and canonical_listener.lower() not in _OFFSCREEN_SPEAKERS
                and canonical_listener.lower() not in {"self", "scene", "unknown"}
                and canonical_listener not in visible_cast
            ):
                visible_cast.append(canonical_listener)
                p.setdefault("characters_present", [])
                if canonical_listener not in p["characters_present"]:
                    p["characters_present"].append(canonical_listener)
        forbidden_cast = (
            list(contract.get("forbidden_cast") or [])
            if isinstance(contract, dict)
            else []
        )
        forbidden_cast = [name for name in forbidden_cast if name not in visible_cast]
        body = contract.get("body_location_by_character") if isinstance(contract, dict) else {}
        camera = contract.get("camera_location") if isinstance(contract, dict) else {}
        body = dict(body or {}) if isinstance(body, dict) else {}
        action_context = f"{source_span} {p.get('action') or ''} {p.get('caption') or ''}"
        focused_cast = _focused_cast_from_source(action_context, bible)
        if len(focused_cast) >= 2:
            speakers = [
                str(d.get("character") or "").strip()
                for d in dialog
                if str(d.get("character") or "").strip().lower() not in _OFFSCREEN_SPEAKERS
            ]
            keep = [*focused_cast, *speakers]
            visible_cast = [name for name in keep if name in visible_cast or name in focused_cast]
            forbidden_cast = [name for name in forbidden_cast if name not in visible_cast]
            p["focused_cast_repair"] = {
                "visible_cast": visible_cast,
                "reason": "source_named_focused_conflict_or_fight",
            }
        dialogue_speakers = {
            str(d.get("character") or "").strip()
            for d in dialog
            if str(d.get("character") or "").strip().lower() not in _OFFSCREEN_SPEAKERS
        }
        mentioned_cast = set(_mentions_for_source(action_context, bible))
        group_cue = bool(re.search(r"\b(?:tutti|entrambi|insieme|gruppo|crowd|group|together|both)\b", source_span, re.IGNORECASE))
        action_cue = bool(
            re.search(
                r"\b(?:colpit[oaie]|fendente|lama|trapass[ao]|trafitt[oaie]|stabbed|struck|blade|attack|attacco|"
                r"scagli[oò]|lanci[oò]|threw|hurled)\b",
                action_context,
                re.IGNORECASE,
            )
        )
        if action_cue:
            previous_visible = _panel_visible_cast(out[-1]) if out else []
            previous_context = ""
            if out:
                previous_context = " ".join(
                    str(out[-1].get(k) or "")
                    for k in ("_source_excerpt", "context_slice", "action", "caption")
                )
            previous_mentions = set(_mentions_for_source(previous_context, bible))
            victims = [name for name in visible_cast if name in mentioned_cast]
            attackers = [
                name for name in previous_visible
                if name not in victims and (name in previous_mentions or name in visible_cast)
            ]
            repaired_action_cast = list(dict.fromkeys([*attackers, *victims]))
            if repaired_action_cast:
                removed = [name for name in visible_cast if name not in repaired_action_cast]
                visible_cast = repaired_action_cast
                forbidden_cast = [name for name in forbidden_cast if name not in visible_cast]
                p["action_cast_repair"] = {
                    "visible_cast": visible_cast,
                    "removed_cast": removed,
                    "reason": "weapon_or_injury_panel_keeps_attacker_and_victim",
                }
            elif mentioned_cast:
                keep = [name for name in visible_cast if name in mentioned_cast]
                if keep and len(keep) < len(visible_cast):
                    removed = [name for name in visible_cast if name not in keep]
                    visible_cast = keep
                    forbidden_cast = [name for name in forbidden_cast if name not in visible_cast]
                    p["action_cast_repair"] = {
                        "visible_cast": visible_cast,
                        "removed_cast": removed,
                        "reason": "weapon_or_injury_panel_pruned_unmentioned_bystanders",
                    }
        if dialog and mentioned_cast and not group_cue:
            keep = [name for name in visible_cast if name in dialogue_speakers or name in mentioned_cast]
            if keep and len(keep) < len(visible_cast):
                visible_cast = keep
                p["dialogue_focus_cast_repair"] = {
                    "visible_cast": visible_cast,
                    "reason": "dialogue_panel_keeps_speaker_and_source_mentioned_targets",
                }
        visible_cast, forbidden_cast, body = _repair_pronoun_target_from_previous(
            p,
            source_span=source_span,
            visible_cast=visible_cast,
            forbidden_cast=forbidden_cast,
            body=body,
            camera=camera,
            previous_panel=out[-1] if out else None,
            bible=bible,
        )
        visible_cast, forbidden_cast, body = _sync_cast_contract(
            p,
            visible_cast,
            forbidden_cast,
            body,
            camera,
        )
        if isinstance(body, dict) and body:
            macros = {
                str((loc or {}).get("macro_env") or "").lower()
                for loc in body.values()
                if isinstance(loc, dict)
            }
            remote_cue = bool(
                re.search(
                    r"\b(?:telefono|phone|finestra|window|vetro|glass|porta|door|offscreen|fuoricampo)\b",
                    source_span,
                    re.IGNORECASE,
                )
            )
            if {"inside", "outside"}.issubset(macros) and not remote_cue:
                speakers = [
                    str(d.get("character") or "").strip()
                    for d in dialog
                    if str(d.get("character") or "").strip().lower() not in _OFFSCREEN_SPEAKERS
                ]
                mentioned = [
                    name
                    for name in visible_cast
                    if _source_mentions_character(name, source_span, bible)
                    or _source_mentions_character(name, f"{p.get('action') or ''} {p.get('caption') or ''}", bible)
                ]
                outside_names = [
                    str(name)
                    for name, loc in body.items()
                    if isinstance(loc, dict) and str(loc.get("macro_env") or "").lower() == "outside"
                ]
                keep: list[str] = []
                for name in [*speakers, *mentioned, *outside_names]:
                    if name and name in visible_cast and name not in keep:
                        keep.append(name)
                if keep:
                    outside_micro = "scene"
                    for loc in body.values():
                        if isinstance(loc, dict) and str(loc.get("macro_env") or "").lower() == "outside":
                            outside_micro = str(loc.get("micro_env") or outside_micro)
                            break
                    body = {
                        name: {
                            "macro_env": "outside",
                            "micro_env": outside_micro,
                            "source": "lettering_split_location_repair",
                        }
                        for name in keep
                    }
                    visible_cast = keep
                    if isinstance(contract, dict):
                        contract["body_location_by_character"] = body
                        contract["visible_cast"] = visible_cast
                        if isinstance(camera, dict):
                            camera["macro_env"] = "outside"
                            camera.setdefault("micro_env", outside_micro)
                            contract["camera_location"] = camera
                        contract["contradictions"] = [
                            c for c in (contract.get("contradictions") or [])
                            if "exit_state" not in str(c) and "window_after_exit" not in str(c)
                        ]
                        repairs = list(contract.get("repairs") or [])
                        if "lettering_split_location_repair" not in repairs:
                            repairs.append("lettering_split_location_repair")
                        contract["repairs"] = repairs
                        p["narrative_contract"] = contract
                    p["characters_present"] = visible_cast
                    p["character_environment_map"] = body
                    visible_cast, forbidden_cast, body = _sync_cast_contract(
                        p,
                        visible_cast,
                        forbidden_cast,
                        body,
                        camera,
                    )
        source_text_ids = [d["id"] for d in span_dialogues]
        p["lettering_payload"] = {
            "source_text_ids": source_text_ids,
            "dialogue_owner_summary": _dialogue_owner_summary(dialog),
            "narrator_caption": p.get("caption") or "",
            "visible_cast": visible_cast,
            "forbidden_cast": forbidden_cast,
            "body_location_summary": ", ".join(
                f"{name}={loc.get('macro_env')}/{loc.get('micro_env')}"
                for name, loc in (body or {}).items()
                if isinstance(loc, dict)
            ),
            "camera_location": (
                f"{camera.get('macro_env')}/{camera.get('micro_env')}"
                if isinstance(camera, dict) and camera.get("macro_env")
                else ""
            ),
            "missing_dialogue_ids": missing_ids,
        }
        active_form_locks = _active_form_lock_for_panel(p, source_text, bible)
        if active_form_locks:
            visible_cast = list(p["lettering_payload"].get("visible_cast") or visible_cast)
            body = dict(body or {})
            camera_loc = camera if isinstance(camera, dict) else {}
            for form_target in active_form_locks:
                if form_target not in visible_cast:
                    target_gender = str(
                        (((bible or {}).get("characters") or {}).get(form_target) or {}).get("gender_presentation") or ""
                    ).lower()
                    source_span = str(p.get("_source_excerpt") or "")
                    removed_locations: list[dict] = []
                    kept: list[str] = []
                    for name in visible_cast:
                        meta = (((bible or {}).get("characters") or {}).get(name) or {})
                        same_gender = (
                            bool(target_gender)
                            and target_gender in str(meta.get("gender_presentation") or "").lower()
                        )
                        if same_gender and not _source_mentions_character(name, source_span, bible):
                            loc = body.pop(name, None)
                            if isinstance(loc, dict):
                                removed_locations.append(loc)
                            continue
                        kept.append(name)
                    visible_cast = list(dict.fromkeys(kept + [form_target]))
                    loc = removed_locations[0] if removed_locations else None
                    if not isinstance(loc, dict):
                        loc = {
                            "macro_env": camera_loc.get("macro_env") or "outside",
                            "micro_env": camera_loc.get("micro_env") or "scene",
                        }
                    body.setdefault(form_target, loc)
            p["characters_present"] = visible_cast
            p["character_environment_map"] = body
            p["lettering_payload"]["visible_cast"] = visible_cast
            p["lettering_payload"]["body_location_summary"] = ", ".join(
                f"{name}={loc.get('macro_env')}/{loc.get('micro_env')}"
                for name, loc in (body or {}).items()
                if isinstance(loc, dict)
            )
            contract = p.get("narrative_contract") or {}
            if isinstance(contract, dict):
                contract["visible_cast"] = visible_cast
                contract["body_location_by_character"] = body
                p["narrative_contract"] = contract
            visible_cast, forbidden_cast, body = _sync_cast_contract(
                p,
                visible_cast,
                forbidden_cast,
                body,
                camera,
            )
            p["lettering_payload"]["visible_cast"] = visible_cast
            p["lettering_payload"]["forbidden_cast"] = forbidden_cast
            p["active_form_locks"] = active_form_locks
            p["lettering_payload"]["active_form_locks"] = active_form_locks
        else:
            p.pop("active_form_locks", None)
            payload = p.get("lettering_payload") or {}
            if isinstance(payload, dict):
                payload.pop("active_form_locks", None)
                p["lettering_payload"] = payload
        p["dialogue_coverage"] = {
            "expected": len(span_dialogues),
            "present": len(span_dialogues) - len(missing_ids),
            "missing_dialogue_ids": missing_ids,
        }
        p["caption_quality"] = {
            "status": caption_status,
            "chars": len(str(p.get("caption") or "")),
            "complete": caption_is_complete(str(p.get("caption") or "")) if p.get("caption") else True,
            "split_required": bool(p.get("caption_split_required")),
        }
        out.append(p)

    stale_dialogue_removed = 0
    for p in out:
        dialog_list = list(p.get("dialog") or [])
        if not dialog_list:
            continue
        source_slice_norm = normalize_dialog_text(_panel_source_slice(p, source_text))
        if not source_slice_norm:
            continue
        kept_dialogue: list[dict] = []
        changed = False
        for d in dialog_list:
            text_norm = normalize_dialog_text(str(d.get("text") or ""))
            evidence_norm = normalize_dialog_text(str(d.get("evidence_quote") or ""))
            has_local_text = bool(text_norm and text_norm in source_slice_norm)
            evidence_is_elsewhere = bool(evidence_norm and evidence_norm not in source_slice_norm)
            if text_norm and not has_local_text and evidence_is_elsewhere:
                stale_dialogue_removed += 1
                changed = True
                continue
            kept_dialogue.append(d)
        if changed:
            p["dialog"] = kept_dialogue
            payload = p.get("lettering_payload") or {}
            payload["dialogue_owner_summary"] = _dialogue_owner_summary(kept_dialogue)
            p["lettering_payload"] = payload

    locations_by_id: dict[str, list[tuple[int, int]]] = {}
    for panel_idx, p in enumerate(out):
        for dialog_idx, d in enumerate(p.get("dialog") or []):
            did = str(d.get("source_dialogue_id") or "")
            if did:
                locations_by_id.setdefault(did, []).append((panel_idx, dialog_idx))
    for did, locations in locations_by_id.items():
        if len(locations) <= 1:
            continue
        keep_panel_idx, keep_dialog_idx = locations[0]
        for panel_idx, dialog_idx in locations:
            source_ids = set((out[panel_idx].get("lettering_payload") or {}).get("source_text_ids") or [])
            if did in source_ids:
                keep_panel_idx, keep_dialog_idx = panel_idx, dialog_idx
                break
        for panel_idx, dialog_idx in sorted(locations, key=lambda item: item[1], reverse=True):
            if panel_idx == keep_panel_idx and dialog_idx == keep_dialog_idx:
                continue
            dialog_list = out[panel_idx].get("dialog") or []
            if 0 <= dialog_idx < len(dialog_list):
                del dialog_list[dialog_idx]
                duplicate_dialogue_removed += 1
                payload = out[panel_idx].get("lettering_payload") or {}
                payload["dialogue_owner_summary"] = _dialogue_owner_summary(dialog_list)
                out[panel_idx]["lettering_payload"] = payload

    # Remove duplicated dialogue by text/speaker when the source id was lost
    # by a planner draft.  This is restricted to identical evidence/source
    # spans so legitimate repeated catchphrases in different scenes survive.
    locations_by_text: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    for panel_idx, p in enumerate(out):
        span_key = f"{p.get('source_start') or p.get('_source_start') or ''}:{p.get('source_end') or p.get('_source_end') or ''}"
        for dialog_idx, d in enumerate(p.get("dialog") or []):
            text_norm, speaker_norm = _dialogue_key(d)
            if not text_norm or str(d.get("source_dialogue_id") or ""):
                continue
            evidence_norm = normalize_dialog_text(str(d.get("evidence_quote") or "")) or span_key
            locations_by_text.setdefault((text_norm, speaker_norm, evidence_norm), []).append((panel_idx, dialog_idx))
    for _key, locations in locations_by_text.items():
        if len(locations) <= 1:
            continue
        keep_panel_idx, keep_dialog_idx = locations[0]
        for panel_idx, dialog_idx in sorted(locations[1:], key=lambda item: item[1], reverse=True):
            dialog_list = out[panel_idx].get("dialog") or []
            if 0 <= dialog_idx < len(dialog_list):
                del dialog_list[dialog_idx]
                duplicate_dialogue_removed += 1
                payload = out[panel_idx].get("lettering_payload") or {}
                payload["dialogue_owner_summary"] = _dialogue_owner_summary(dialog_list)
                out[panel_idx]["lettering_payload"] = payload

    # If a no-dialogue insert duplicated a line that another panel already
    # letters, convert it into a silent speaker/detail beat instead of letting
    # stale cast/location prose render a wrong character or room.
    speaker_panel_by_id: dict[str, tuple[int, dict]] = {}
    for panel_idx, p in enumerate(out):
        for d in p.get("dialog") or []:
            did = str(d.get("source_dialogue_id") or "")
            if did and did not in speaker_panel_by_id:
                speaker_panel_by_id[did] = (panel_idx, d)
    for panel_idx, p in enumerate(out):
        if p.get("dialog"):
            continue
        payload = p.get("lettering_payload") if isinstance(p.get("lettering_payload"), dict) else {}
        source_ids = [str(x) for x in (payload.get("source_text_ids") or []) if str(x)]
        matched = next(((did, speaker_panel_by_id[did]) for did in source_ids if did in speaker_panel_by_id), None)
        if not matched:
            continue
        did, (_speaker_panel_idx, line) = matched
        line_text = normalize_dialog_text(str(line.get("text") or ""))
        caption_norm = normalize_dialog_text(str(p.get("caption") or ""))
        action_norm = normalize_dialog_text(str(p.get("action") or ""))
        if not (
            caption_norm
            and (line_text.startswith(caption_norm) or caption_norm in line_text or "delivers only this line" in action_norm)
        ):
            continue
        speaker = str(line.get("character") or line.get("source_speaker") or "").strip()
        if not speaker or speaker.lower() in _OFFSCREEN_SPEAKERS:
            continue
        ref_panel = out[_speaker_panel_idx]
        ref_payload = ref_panel.get("lettering_payload") if isinstance(ref_panel.get("lettering_payload"), dict) else {}
        ref_contract = ref_panel.get("narrative_contract") if isinstance(ref_panel.get("narrative_contract"), dict) else {}
        ref_body = ref_contract.get("body_location_by_character") if isinstance(ref_contract, dict) else {}
        speaker_body = {}
        if isinstance(ref_body, dict) and isinstance(ref_body.get(speaker), dict):
            speaker_body = {speaker: dict(ref_body[speaker])}
        elif isinstance(ref_payload, dict) and ref_payload.get("body_location_summary"):
            speaker_body = {speaker: {"macro_env": "outside", "micro_env": "scene", "source": "dialogue_echo_repair"}}
        p["dialog"] = []
        p["caption"] = ""
        p["characters_present"] = [speaker]
        p["action"] = f"Silent close-up/reaction insert of {speaker} during the same dialogue beat; no speech bubble in this panel."
        if ref_panel.get("setting"):
            p["setting"] = ref_panel.get("setting")
        payload["source_text_ids"] = []
        payload["dialogue_owner_summary"] = "no spoken dialogue"
        payload["narrator_caption"] = ""
        payload["visible_cast"] = [speaker]
        payload["forbidden_cast"] = [name for name in (payload.get("forbidden_cast") or []) if name != speaker]
        payload["missing_dialogue_ids"] = []
        if speaker_body:
            loc = speaker_body[speaker]
            payload["body_location_summary"] = f"{speaker}={loc.get('macro_env')}/{loc.get('micro_env')}"
            payload["camera_location"] = f"{loc.get('macro_env')}/{loc.get('micro_env')}"
        p["lettering_payload"] = payload
        contract = p.get("narrative_contract") if isinstance(p.get("narrative_contract"), dict) else {}
        contract["visible_cast"] = [speaker]
        contract["forbidden_cast"] = [name for name in (contract.get("forbidden_cast") or []) if name != speaker]
        if speaker_body:
            contract["body_location_by_character"] = speaker_body
            contract["camera_location"] = dict(speaker_body[speaker])
        contract["speaker_lines"] = []
        contract["narrator_caption"] = ""
        contract["primary_action"] = p["action"]
        contract["allowed_view_mode"] = "direct"
        contract["hard_prompt_locks"] = [
            lock for lock in (contract.get("hard_prompt_locks") or [])
            if "through-window" not in str(lock).lower() and "window" not in str(lock).lower()
        ]
        p["narrative_contract"] = contract
        panel_contract = p.get("panel_contract") if isinstance(p.get("panel_contract"), dict) else {}
        panel_contract["visible_cast"] = [speaker]
        panel_contract["forbidden_cast"] = [name for name in (panel_contract.get("forbidden_cast") or []) if name != speaker]
        panel_contract["speaker_lines"] = []
        panel_contract["narrator_caption"] = ""
        panel_contract["primary_action"] = p["action"]
        if speaker_body:
            panel_contract["body_location_by_character"] = speaker_body
            panel_contract["camera_location"] = dict(speaker_body[speaker])
        panel_contract["hard_prompt_locks"] = [
            lock for lock in (panel_contract.get("hard_prompt_locks") or [])
            if "through-window" not in str(lock).lower() and "window" not in str(lock).lower()
        ]
        p["panel_contract"] = panel_contract
        p["dialogue_echo_repair"] = {"source_dialogue_id": did, "speaker": speaker}

    duplicate_caption_removed = _remove_repeated_neighbor_captions(out, source_text)

    id_counts = Counter(
        str(d.get("source_dialogue_id") or "")
        for p in out
        for d in (p.get("dialog") or [])
        if str(d.get("source_dialogue_id") or "")
    )
    duplicate_ids = sum(c - 1 for c in id_counts.values() if c > 1)
    meta = {
        "source_dialogue_count": len(dialogues),
        "missing_dialogue_count": missing_after_repair,
        "duplicate_dialogue_count": duplicate_ids,
        "duplicate_dialogue_removed_count": duplicate_dialogue_removed,
        "stale_dialogue_removed_count": stale_dialogue_removed,
        "caption_repaired_count": repaired_captions,
        "caption_split_count": caption_split_count,
        "duplicate_caption_removed_count": duplicate_caption_removed,
        "wrong_speaker_repaired_count": wrong_speaker_repaired,
    }
    return out, meta


def validate_lettering_payload_or_raise(panels: list[dict]) -> dict:
    missing = []
    incomplete = []
    unknown_speakers = []
    unknown_source_speakers = []
    speaker_cast_mismatch = []
    ids: list[str] = []
    for p in panels or []:
        payload = p.get("lettering_payload") or {}
        visible = {str(x).strip().lower() for x in (payload.get("visible_cast") or []) if str(x).strip()}
        missing.extend(
            (p.get("panel_id"), mid)
            for mid in (payload.get("missing_dialogue_ids") or [])
        )
        cq = p.get("caption_quality") or {}
        if cq.get("complete") is False or (
            cq.get("status") == "dropped_incomplete" and str(p.get("caption") or "").strip()
        ):
            incomplete.append(p.get("panel_id"))
        for d in p.get("dialog") or []:
            did = str(d.get("source_dialogue_id") or "")
            if did:
                ids.append(did)
                speaker = str(d.get("character") or "").strip().lower()
                if speaker in {"", "unknown", "narrator"}:
                    unknown_speakers.append((p.get("panel_id"), did))
                if d.get("source_speaker_unknown") is True:
                    unknown_source_speakers.append((p.get("panel_id"), did))
                elif (
                    visible
                    and speaker not in visible
                    and speaker not in {"offscreen parent", "offscreen voice"}
                ):
                    speaker_cast_mismatch.append((p.get("panel_id"), did, d.get("character")))
    counts = Counter(ids)
    duplicates = [did for did, count in counts.items() if count > 1]
    meta = {
        "missing_dialogue_count": len(missing),
        "duplicate_dialogue_count": len(duplicates),
        "incomplete_caption_count": len(incomplete),
        "unknown_speaker_count": len(unknown_speakers),
        "unknown_source_speaker_count": len(unknown_source_speakers),
        "speaker_cast_mismatch_count": len(speaker_cast_mismatch),
    }
    if missing or duplicates or incomplete or unknown_speakers or unknown_source_speakers or speaker_cast_mismatch:
        raise RuntimeError(
            "Lettering payload QA failed before rendering: "
            f"missing_dialogue={len(missing)}, duplicate_dialogue={len(duplicates)}, "
            f"incomplete_caption={len(incomplete)}, unknown_speaker={len(unknown_speakers)}, "
            f"unknown_source_speaker={len(unknown_source_speakers)}, "
            f"speaker_cast_mismatch={len(speaker_cast_mismatch)}"
        )
    return meta
