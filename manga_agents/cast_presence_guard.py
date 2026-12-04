"""Generic source-backed guards for who is physically visible in a panel.

The planner can know that a character exists in the wider scene while a panel
beat only references them through a letter, memory, or passive offscreen
presence.  This pass makes that distinction explicit before image prompts are
built, so renderers do not spawn letter authors, remembered people, or inactive
companions as current-scene bodies.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


OFFSCREEN_SPEAKERS = {
    "narrator",
    "unknown",
    "offscreen",
    "offscreen voice",
    "voice",
    "voices",
    "chorus",
    "crowd",
}

_TEXT_REFERENCE_RE = re.compile(
    r"\b(?:letter|note|message|page|text|words?|written|wrote|author|from|by|"
    r"lettera|biglietto|messaggio|pagina|testo|parol[ae]|scritt[oaie]|scrisse|"
    r"autore|autrice|firma|firmat[oa]|da|di)\b",
    re.IGNORECASE,
)

_TEXT_OBJECT_REFERENCE_RE = re.compile(
    r"\b(?:letter|note|message|page|text|words?|written|wrote|author|"
    r"lettera|biglietto|messaggio|pagina|testo|parol[ae]|scritt[oaie]|scrisse|"
    r"autore|autrice|firma|firmat[oa])\b",
    re.IGNORECASE,
)

_MEMORY_REFERENCE_RE = re.compile(
    r"\b(?:remember|remembered|memory|recalled|thought of|flashback|past|"
    r"ricord|memoria|pensiero|ripens|flashback|passato)\b",
    re.IGNORECASE,
)

_PHYSICAL_PRESENCE_RE = re.compile(
    r"\b(?:stand(?:s|ing)?|stood|enter(?:s|ed|ing)?|arriv(?:e|es|ed|ing)|"
    r"appear(?:s|ed|ing)?|emerg(?:e|es|ed|ing)|walk(?:s|ed|ing)?|run(?:s|ning)?|"
    r"attack(?:s|ed|ing)?|hit(?:s|ting)?|speak(?:s|ing)?|said|says|"
    r"smile(?:s|d)?|grin(?:s|ned)?|hear(?:s|d)?|listen(?:s|ed)?|gather(?:s|ed)?|"
    r"gesture(?:s|d)?|point(?:s|ed)?|observe(?:s|d)?|watch(?:es|ed)?|rais(?:e|es|ed|ing)?|"
    r"stava|stette|entr|arriv|appar|emerg|cammin|corse|corre|attacc|colp|"
    r"parl|disse|dice|sorris|ghign|sent[ìi]|ud[ìi]|ascolt|raccolse|lanci[oò]|"
    r"indic[oò]|osserv[oò]|guard[oò]|alz[oò])\b",
    re.IGNORECASE,
)

_REVEAL_OR_ARRIVAL_RE = re.compile(
    r"\b(?:appear(?:s|ed|ing)?|emerg(?:e|es|ed|ing)?|reveal(?:s|ed|ing)?|"
    r"materiali[sz](?:e|es|ed|ing)?|descend(?:s|ed|ing)?|arriv(?:e|es|ed|ing)|"
    r"enter(?:s|ed|ing)?|step(?:s|ped|ping)?\s+(?:in|into|through|from)|"
    r"appar(?:e|ve|iva|vero|endo|so)|compar(?:e|ve|iva|vero|endo)|"
    r"emerse|emerg(?:e|eva|endo)|si\s+rivel[òo]|rivelandosi|"
    r"si\s+materializz[òo]|materializzandosi|disc(?:ese|ende|endendo)|"
    r"scese|arriv[òo]|entr[òo]|avanz[òo])\b",
    re.IGNORECASE,
)

_ANONYMOUS_REVEAL_RE = re.compile(
    r"\b(?:figure|person|man|woman|stranger|silhouette|shape|presence|"
    r"figura|persona|uomo|donna|sconosciut[oa]|sagoma|ombra|presenza)\b"
    r".{0,120}"
    r"\b(?:appear(?:s|ed|ing)?|emerg(?:e|es|ed|ing)?|reveal(?:s|ed|ing)?|"
    r"descend(?:s|ed|ing)?|arriv(?:e|es|ed|ing)|"
    r"appar(?:e|ve|iva|vero|endo|so)|compar(?:e|ve|iva|vero|endo)|"
    r"emerse|disc(?:ese|ende|endendo)|scese|arriv[òo])\b"
    r"|"
    r"\b(?:appear(?:s|ed|ing)?|emerg(?:e|es|ed|ing)?|descend(?:s|ed|ing)?|"
    r"appar(?:e|ve|iva|vero|endo|so)|compar(?:e|ve|iva|vero|endo)|"
    r"emerse|disc(?:ese|ende|endendo)|scese)\b"
    r".{0,120}"
    r"\b(?:figure|person|man|woman|stranger|silhouette|shape|presence|"
    r"figura|persona|uomo|donna|sconosciut[oa]|sagoma|ombra|presenza)\b",
    re.IGNORECASE | re.DOTALL,
)

_DIRECT_VISUAL_TARGET_RE = re.compile(
    r"\b(?:look(?:s|ed|ing)?\s+at|stare(?:s|d|ing)?\s+at|face(?:s|d|ing)?|"
    r"confront(?:s|ed|ing)?|address(?:es|ed|ing)?|speak(?:s|ing)?\s+to|"
    r"turn(?:s|ed|ing)?\s+to|see(?:s|ing)?|saw|before|in\s+front\s+of|"
    r"guard(?:a|ò|o|ava|ando)|fiss(?:a|ò|o|ava|ando)|fronteggi(?:a|ò|o|ava|ando)|"
    r"si\s+rivol(?:ge|se|seva)|parl(?:a|ò|o|ava)\s+a|vede|vide|davanti\s+a|"
    r"di\s+fronte\s+a)\b",
    re.IGNORECASE,
)

_GROUP_CUE_RE = re.compile(
    r"\b(?:together|both|everyone|all of them|the group|companions|allies|friends|"
    r"insieme|entrambi|tutti|tutte|gruppo|compagni|alleati|amici)\b",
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
        values = [primary, primary.replace("-", " ")]
        values.extend(str(a or "") for a in (meta or {}).get("aliases") or [])
        for surface in values:
            surface = re.sub(r"\s+", " ", surface).strip()
            if not surface:
                continue
            key = (surface.lower(), primary)
            if key not in seen:
                seen.add(key)
                out.append((surface, primary))
    return sorted(out, key=lambda item: len(item[0]), reverse=True)


def _canon_map(bible: dict | None) -> dict[str, str]:
    return {primary.lower(): primary for _, primary in _aliases(bible)}


def _panel_source(panel: dict, source_text: str, *, pad_before: int = 80, pad_after: int = 80) -> str:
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
    return " ".join(
        str(panel.get(k) or "")
        for k in ("_source_excerpt", "context_slice", "caption", "action")
        if panel.get(k)
    )


def _core_source(panel: dict, source_text: str) -> str:
    try:
        start = int(panel.get("source_start") if panel.get("source_start") is not None else panel.get("_source_start"))
        end = int(panel.get("source_end") if panel.get("source_end") is not None else panel.get("_source_end"))
    except Exception:
        start = end = -1
    if source_text and start >= 0 and end >= start:
        return source_text[start:end]
    return _panel_source(panel, source_text, pad_before=0, pad_after=0)


def _mentioned_cast(text: str, bible: dict | None) -> set[str]:
    mentioned: set[str] = set()
    for surface, primary in _aliases(bible):
        if re.search(_surface_pattern(surface), text or "", re.IGNORECASE):
            mentioned.add(primary)
    return mentioned


def _physically_mentioned_cast(text: str, bible: dict | None, *, flashback_scene: bool = False) -> set[str]:
    mentioned: set[str] = set()
    alias_pairs = _aliases(bible)
    for surface, primary in _aliases(bible):
        for match in re.finditer(_surface_pattern(surface), text or "", re.IGNORECASE):
            before = text[max(0, match.start() - 120):match.start()]
            after = text[match.end():min(len(text), match.end() + 120)]
            clause_before = re.split(r"[.!?;:\n]", before)[-1]
            clause_after = re.split(r"[.!?;:\n]", after)[0]
            clause = f"{clause_before}{surface}{clause_after}"
            if _reference_only_context(clause, flashback_scene=flashback_scene):
                continue
            hypothetical = bool(re.search(r"\b(?:if|se|qualora|whether)\b[^.?!;:\n]{0,60}$", clause_before, re.IGNORECASE))
            if hypothetical:
                continue
            alias_as_subject = bool(_PHYSICAL_PRESENCE_RE.search(clause_after[:90]))
            direct_target = _is_direct_visual_target_context(clause, surface)
            if direct_target:
                direct_matches = list(_DIRECT_VISUAL_TARGET_RE.finditer(clause_before))
                if direct_matches:
                    between = clause_before[direct_matches[-1].end():]
                    for other_surface, other_primary in alias_pairs:
                        if other_primary == primary:
                            continue
                        if re.search(_surface_pattern(other_surface), between, re.IGNORECASE):
                            direct_target = False
                            break
            if (
                alias_as_subject
                or direct_target
                or _is_reveal_subject_context(clause, surface)
                or _is_reveal_listener_context(clause, surface)
            ):
                mentioned.add(primary)
    return mentioned


def _dialogue_speakers(panel: dict, bible: dict | None) -> set[str]:
    canon = _canon_map(bible)
    speakers: set[str] = set()
    for item in panel.get("dialog") or []:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("character") or "").strip()
        if not raw or raw.lower() in OFFSCREEN_SPEAKERS:
            continue
        speakers.add(canon.get(raw.lower(), raw))
    return speakers


def _dialogue_visible_participants(panel: dict, bible: dict | None) -> set[str]:
    canon = _canon_map(bible)
    participants = set(_dialogue_speakers(panel, bible))
    for item in panel.get("dialog") or []:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("listener") or "").strip()
        if not raw or raw.lower() in OFFSCREEN_SPEAKERS or raw.lower() in {"self", "scene"}:
            continue
        participants.add(canon.get(raw.lower(), raw))
    return participants


def _contract_target_names(panel: dict, bible: dict | None) -> set[str]:
    canon = _canon_map(bible)
    out: set[str] = set()
    for key in ("panel_contract", "narrative_contract", "lettering_payload"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            continue
        for field in ("listener_or_target", "target", "primary_actor"):
            raw = str(contract.get(field) or "").strip()
            if raw.lower() in canon:
                out.add(canon[raw.lower()])
    return out


def _context_around_alias(text: str, surface: str) -> list[str]:
    contexts: list[str] = []
    for match in re.finditer(_surface_pattern(surface), text or "", re.IGNORECASE):
        start = max(0, match.start() - 90)
        end = min(len(text), match.end() + 90)
        contexts.append(text[start:end])
    return contexts


def _reference_mode_for(name: str, text: str, bible: dict | None) -> str:
    for surface, primary in _aliases(bible):
        if primary != name:
            continue
        surface_pat = _surface_pattern(surface)
        for ctx in _context_around_alias(text, surface):
            if _PHYSICAL_PRESENCE_RE.search(ctx) and not _TEXT_REFERENCE_RE.search(ctx):
                continue
            text_source_link = (
                re.search(rf"\b(?:written|scritt[oaie]|firmat[oa]|signed)\b.{{0,80}}{surface_pat}", ctx, re.IGNORECASE)
                or re.search(rf"\b(?:words?|parol[ae]|letter|lettera|message|messaggio)\b.{{0,90}}\b(?:by|from|da|di)\b.{{0,30}}{surface_pat}", ctx, re.IGNORECASE)
                or re.search(rf"{surface_pat}.{{0,60}}\b(?:wrote|scrisse|author|autore|autrice|firm[oòa])\b", ctx, re.IGNORECASE)
            )
            if text_source_link:
                return "written_reference"
            if _MEMORY_REFERENCE_RE.search(ctx):
                return "memory_reference"
    return ""


def _reference_only_context(ctx: str, *, flashback_scene: bool = False) -> bool:
    if flashback_scene:
        return False
    if _TEXT_OBJECT_REFERENCE_RE.search(ctx or ""):
        return True
    if _MEMORY_REFERENCE_RE.search(ctx or "") and not _REVEAL_OR_ARRIVAL_RE.search(ctx or ""):
        return True
    return False


def _is_reveal_listener_context(ctx: str, surface: str) -> bool:
    surface_pat = _surface_pattern(surface)
    listener_pat = (
        rf"\b(?:to|toward|towards|onto|above|over|against|at|a|verso|su|sopra|contro|addosso)\s+"
        rf"(?:il|lo|la|l'|un|una|the)?\s*{surface_pat}"
    )
    if re.search(rf"{_REVEAL_OR_ARRIVAL_RE.pattern}.{{0,90}}{listener_pat}", ctx or "", re.IGNORECASE | re.DOTALL):
        return True
    return False


def _is_reveal_subject_context(ctx: str, surface: str) -> bool:
    surface_pat = _surface_pattern(surface)
    subject_before = rf"{surface_pat}.{{0,90}}{_REVEAL_OR_ARRIVAL_RE.pattern}"
    subject_after = (
        rf"{_REVEAL_OR_ARRIVAL_RE.pattern}.{{0,60}}"
        rf"(?:as\s+|come\s+|named\s+|chiamat[oa]\s+|l['’]?\s*)?"
        rf"{surface_pat}"
    )
    return bool(
        re.search(subject_before, ctx or "", re.IGNORECASE | re.DOTALL)
        or re.search(subject_after, ctx or "", re.IGNORECASE | re.DOTALL)
    )


def _is_direct_visual_target_context(ctx: str, surface: str) -> bool:
    surface_pat = _surface_pattern(surface)
    direct = (
        r"(?:look(?:s|ed|ing)?\s+at|stare(?:s|d|ing)?\s+at|face(?:s|d|ing)?|"
        r"confront(?:s|ed|ing)?|address(?:es|ed|ing)?|speak(?:s|ing)?\s+to|"
        r"turn(?:s|ed|ing)?\s+to|see(?:s|ing)?|saw|before|in\s+front\s+of|"
        r"guard(?:a|ò|o|ava|ando)|fiss(?:a|ò|o|ava|ando)|fronteggi(?:a|ò|o|ava|ando)|"
        r"si\s+rivol(?:ge|se|seva)|parl(?:a|ò|o|ava)\s+a|vede|vide|davanti\s+a|"
        r"di\s+fronte\s+a)"
    )
    return bool(re.search(rf"\b{direct}\b.{{0,90}}{surface_pat}", ctx or "", re.IGNORECASE | re.DOTALL))


def _physical_reveal_or_target_cast(
    text: str,
    bible: dict | None,
    *,
    flashback_scene: bool = False,
) -> dict[str, str]:
    required: dict[str, str] = {}
    for surface, primary in _aliases(bible):
        for ctx in _context_around_alias(text or "", surface):
            if _reference_only_context(ctx, flashback_scene=flashback_scene):
                continue
            if (
                _REVEAL_OR_ARRIVAL_RE.search(ctx)
                and _is_reveal_subject_context(ctx, surface)
                and not _is_reveal_listener_context(ctx, surface)
            ):
                required.setdefault(primary, "physical_reveal_or_arrival")
            elif (
                _DIRECT_VISUAL_TARGET_RE.search(ctx)
                and _is_direct_visual_target_context(ctx, surface)
                and not _TEXT_OBJECT_REFERENCE_RE.search(ctx)
            ):
                required.setdefault(primary, "direct_visual_target")
    return required


def _has_anonymous_reveal(text: str) -> bool:
    return bool(_ANONYMOUS_REVEAL_RE.search(text or ""))


def reveal_visibility_requirements(
    panel: dict,
    source_text: str = "",
    bible: dict | None = None,
    *,
    lookahead_panels: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> dict[str, str]:
    """Return cast that must be visible because the source stages a reveal.

    This is deliberately story-agnostic: any named character who appears,
    arrives, reveals themself, descends, or is directly looked at/faced in the
    current scene becomes required visible cast. Anonymous reveal beats may
    resolve from the immediately following named reveal panel.
    """
    flashback_scene = _explicit_flashback_scene(panel, source_text)
    core = _core_source(panel, source_text)
    evidence = _panel_source(panel, source_text, pad_before=120, pad_after=140)
    blob = " ".join(
        str(x or "")
        for x in (
            core,
            evidence,
            panel.get("caption"),
            panel.get("action"),
            panel.get("setting"),
            panel.get("scene_understanding_llm"),
        )
    )
    required = _physical_reveal_or_target_cast(blob, bible, flashback_scene=flashback_scene)
    if required or not _has_anonymous_reveal(blob):
        return required

    for later in list(lookahead_panels or [])[:2]:
        later_flashback = _explicit_flashback_scene(later, source_text)
        later_blob = " ".join(
            str(x or "")
            for x in (
                _core_source(later, source_text),
                _panel_source(later, source_text, pad_before=80, pad_after=140),
                later.get("caption"),
                later.get("action"),
                later.get("setting"),
                later.get("scene_understanding_llm"),
            )
        )
        later_required = _physical_reveal_or_target_cast(
            later_blob,
            bible,
            flashback_scene=later_flashback,
        )
        for name in later_required:
            required.setdefault(name, "anonymous_reveal_resolved_from_following_panel")
        if required:
            break
    return required


def _explicit_flashback_scene(panel: dict, source_text: str) -> bool:
    blob = " ".join(
        str(panel.get(k) or "")
        for k in ("setting", "action", "caption", "beat_type", "scene_understanding_llm")
    )
    blob = f"{blob} {_panel_source(panel, source_text, pad_before=80, pad_after=80)}"
    return bool(_MEMORY_REFERENCE_RE.search(blob) and re.search(r"\b(?:scene|sequenza|flashback|past|passato)\b", blob, re.IGNORECASE))


def _clean_names(values: list[Any] | tuple[Any, ...] | set[Any] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        name = str(value or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def _sync_cast_fields(
    panel: dict,
    *,
    visible: list[str],
    forbidden_add: list[str],
    offscreen: list[str],
    nonphysical: list[dict[str, str]],
) -> None:
    visible = _clean_names(visible)
    forbidden_add = [name for name in _clean_names(forbidden_add) if name not in visible]
    panel["characters_present"] = visible
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    payload["visible_cast"] = visible
    payload_forbidden = _clean_names(payload.get("forbidden_cast"))
    for name in forbidden_add:
        if name not in payload_forbidden:
            payload_forbidden.append(name)
    payload["forbidden_cast"] = [name for name in payload_forbidden if name not in visible]
    payload_offscreen = _clean_names(list(payload.get("offscreen_only_cast") or []) + offscreen)
    payload_offscreen = [name for name in payload_offscreen if name not in visible]
    if payload_offscreen:
        payload["offscreen_only_cast"] = payload_offscreen
    else:
        payload.pop("offscreen_only_cast", None)
    if nonphysical:
        payload["nonphysical_reference_cast"] = list(payload.get("nonphysical_reference_cast") or []) + nonphysical
    panel["lettering_payload"] = payload

    panel_offscreen = _clean_names(list(panel.get("offscreen_only_cast") or []) + offscreen)
    panel_offscreen = [name for name in panel_offscreen if name not in visible]
    if panel_offscreen:
        panel["offscreen_only_cast"] = panel_offscreen
    else:
        panel.pop("offscreen_only_cast", None)
    if nonphysical:
        panel["nonphysical_reference_cast"] = list(panel.get("nonphysical_reference_cast") or []) + nonphysical

    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            contract = {}
        contract["visible_cast"] = visible
        contract_forbidden = _clean_names(contract.get("forbidden_cast"))
        for name in forbidden_add:
            if name not in contract_forbidden:
                contract_forbidden.append(name)
        contract["forbidden_cast"] = [name for name in contract_forbidden if name not in visible]
        contract_offscreen = _clean_names(list(contract.get("offscreen_only_cast") or []) + offscreen)
        contract_offscreen = [name for name in contract_offscreen if name not in visible]
        if contract_offscreen:
            contract["offscreen_only_cast"] = contract_offscreen
        else:
            contract.pop("offscreen_only_cast", None)
        body = contract.get("body_location_by_character")
        if isinstance(body, dict):
            contract["body_location_by_character"] = {k: v for k, v in body.items() if k in visible}
        locks = _clean_names(contract.get("hard_prompt_locks"))
        stale_visible_prefixes = tuple(
            prefix
            for name in visible
            for prefix in (
                f"{name} is offscreen",
                f"{name} is a written_reference",
                f"{name} is passive",
            )
        )
        locks = [lock for lock in locks if not lock.startswith(stale_visible_prefixes)]
        for item in nonphysical:
            name = item.get("name") or ""
            mode = item.get("mode") or "reference"
            if name:
                locks.append(f"{name} is a {mode} only; do not draw this person as physically present in the current scene.")
        for name in offscreen:
            locks.append(f"{name} is offscreen/passive for this beat; do not show this character as an active fighter or listener.")
        contract["hard_prompt_locks"] = _clean_names(locks)
        panel[key] = contract

    env_map = panel.get("character_environment_map")
    if isinstance(env_map, dict):
        panel["character_environment_map"] = {k: v for k, v in env_map.items() if k in visible}
    for key in ("active_form_locks", "visual_state_locks"):
        states = panel.get(key)
        if isinstance(states, dict):
            panel[key] = {k: v for k, v in states.items() if k in visible}


def _has_stale_negative_visibility(panel: dict, visible: list[str]) -> bool:
    visible_set = set(_clean_names(visible))
    if not visible_set:
        return False
    for key in ("forbidden_characters", "forbidden_cast", "offscreen_only_cast"):
        if visible_set.intersection(_clean_names(panel.get(key))):
            return True
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    if isinstance(payload, dict):
        for key in ("forbidden_cast", "offscreen_only_cast"):
            if visible_set.intersection(_clean_names(payload.get(key))):
                return True
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            continue
        for list_key in ("forbidden_cast", "offscreen_only_cast"):
            if visible_set.intersection(_clean_names(contract.get(list_key))):
                return True
        for lock in _clean_names(contract.get("hard_prompt_locks")):
            if any(
                lock.startswith((f"{name} is offscreen", f"{name} is a written_reference", f"{name} is passive"))
                for name in visible_set
            ):
                return True
    return False


def apply_cast_presence_guard(
    panels: list[dict[str, Any]],
    source_text: str = "",
    bible: dict | None = None,
    *,
    mutate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    out = panels if mutate else [deepcopy(p) for p in panels or []]
    nonphysical_removed = 0
    offscreen_pruned = 0
    revealed_added = 0
    visual_targets_added = 0
    for idx, panel in enumerate(out):
        visible = _clean_names(panel.get("characters_present"))
        core = _core_source(panel, source_text)
        evidence = _panel_source(panel, source_text, pad_before=120, pad_after=120)
        reveal_requirements = reveal_visibility_requirements(
            panel,
            source_text,
            bible,
            lookahead_panels=out[idx + 1:idx + 3],
        )
        added_required: list[str] = []
        for name, reason in reveal_requirements.items():
            if name not in visible:
                visible.append(name)
                added_required.append(name)
                if reason == "direct_visual_target":
                    visual_targets_added += 1
                else:
                    revealed_added += 1
        if added_required:
            _sync_cast_fields(
                panel,
                visible=visible,
                forbidden_add=[],
                offscreen=[],
                nonphysical=[],
            )
        if not visible:
            continue
        flashback_scene = _explicit_flashback_scene(panel, source_text)
        action_blob = " ".join(str(panel.get(k) or "") for k in ("action", "caption", "scene_understanding_llm"))
        source_mentions = _physically_mentioned_cast(
            f"{core} {action_blob}",
            bible,
            flashback_scene=flashback_scene,
        )
        dialogue_participants = _dialogue_visible_participants(panel, bible)
        contract_targets = _contract_target_names(panel, bible)
        thought_self_only = bool(panel.get("dialog")) and all(
            str(d.get("type") or "").lower() == "thought"
            and str(d.get("listener") or "self").lower() in {"", "self"}
            for d in (panel.get("dialog") or [])
            if isinstance(d, dict)
        )
        if thought_self_only:
            contract_targets = {name for name in contract_targets if name in dialogue_participants}
        active = set(source_mentions) | dialogue_participants | contract_targets

        forbidden_add: list[str] = []
        offscreen: list[str] = []
        nonphysical: list[dict[str, str]] = []
        next_visible = list(visible)

        for name in list(visible):
            mode = _reference_mode_for(name, evidence, bible)
            if mode and not flashback_scene and name not in _dialogue_speakers(panel, bible):
                if name in next_visible:
                    next_visible.remove(name)
                forbidden_add.append(name)
                nonphysical.append({"name": name, "mode": mode})
                nonphysical_removed += 1

        visible_after_reference = list(next_visible)
        group_cue = bool(_GROUP_CUE_RE.search(core or evidence))
        if active and not group_cue and len(visible_after_reference) > 1:
            for name in visible_after_reference:
                if name in active:
                    continue
                next_visible = [n for n in next_visible if n != name]
                forbidden_add.append(name)
                offscreen.append(name)
                offscreen_pruned += 1

        if (
            next_visible != visible
            or forbidden_add
            or offscreen
            or nonphysical
            or _has_stale_negative_visibility(panel, next_visible)
        ):
            _sync_cast_fields(
                panel,
                visible=next_visible,
                forbidden_add=forbidden_add,
                offscreen=offscreen,
                nonphysical=nonphysical,
            )

    return out, {
        "enabled": True,
        "nonphysical_references_removed": nonphysical_removed,
        "offscreen_companions_pruned": offscreen_pruned,
        "revealed_cast_added": revealed_added,
        "visual_targets_added": visual_targets_added,
    }
