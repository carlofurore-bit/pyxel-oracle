"""Persistent non-character object locks for multi-panel manga events.

Some dramatic objects are not characters but must stay visually identical
across panels: a falling meteor, a cursed sword, a letter, a vehicle, a giant
machine.  This guard creates canonical object locks from source evidence and
carries them through adjacent panels until the source moves away from the
event.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


_MASS_OBJECT_RE = re.compile(
    r"\b(?:meteor|meteora|asteroid|asteroide|comet|cometa|masso|blocco|mass|massa|"
    r"boulder|block|steel|acciaio|ledeburite)\b",
    re.IGNORECASE,
)
_MASS_EVENT_RE = re.compile(
    r"\b(?:cad|fall|falling|scend|discend|descend|piomb|precipit|abbatt|passaggio|"
    r"scia|trail|luce|light|squarci|fend|vibra|schiacci|crush|resist)\w*",
    re.IGNORECASE,
)
_LETTER_OBJECT_RE = re.compile(r"\b(?:letter|lettera|note|biglietto|message|messaggio)\b", re.IGNORECASE)


def _source_span(panel: dict[str, Any], source_text: str) -> str:
    try:
        start = int(panel.get("source_start") if panel.get("source_start") is not None else panel.get("_source_start"))
        end = int(panel.get("source_end") if panel.get("source_end") is not None else panel.get("_source_end"))
    except Exception:
        start = end = -1
    if source_text and start >= 0 and end >= start:
        return source_text[start:min(end, len(source_text))]
    return " ".join(
        str(panel.get(k) or "")
        for k in ("_source_excerpt", "context_slice", "caption", "action")
        if panel.get(k)
    )


def _panel_blob(panel: dict[str, Any], source_text: str) -> str:
    return " ".join(
        str(x or "")
        for x in (
            _source_span(panel, source_text),
            panel.get("caption"),
            panel.get("action"),
            panel.get("setting"),
        )
        if str(x or "").strip()
    )


def _canonical_mass_description(text: str) -> str:
    low = text.lower()
    material = "steel-ledeburite" if ("ledeburite" in low or "acciaio" in low or "steel" in low) else "massive stone/metal"
    scale = "moon-sized" if re.search(r"\b(?:luna|moon)\b", text, re.IGNORECASE) else "gigantic"
    return (
        f"same {scale} {material} descending mass introduced in this event; "
        "one continuous object across panels, not a different asteroid/cube/slab; "
        "keep the same silhouette, material, scale, cracks, light trail, and direction of descent"
    )


def _has_mass_intro(text: str) -> bool:
    return bool(_MASS_OBJECT_RE.search(text or "") and _MASS_EVENT_RE.search(text or ""))


def _continues_mass_event(text: str) -> bool:
    return bool(
        _MASS_OBJECT_RE.search(text or "")
        or re.search(
            r"\b(?:suo\s+passaggio|sua\s+scia|quel\s+masso|quel\s+blocco|the\s+mass|the\s+block|"
            r"its\s+trail|its\s+passage|bagliore\s+della\s+caduta|glow\s+of\s+the\s+fall|"
            r"tempesta\s+luminosa|luminous\s+storm|scia\s+di\s+luce|trail\s+of\s+light|"
            r"luce\s+del\s+blocco|light\s+of\s+the\s+block|sopra\s+il\s+cielo\s+luminoso)\b",
            text or "",
            re.IGNORECASE,
        )
    )


def _append_lock(panel: dict[str, Any], lock: dict[str, Any]) -> None:
    lock = deepcopy(lock)
    locks = list(panel.get("persistent_object_locks") or [])
    if not any(item.get("object_id") == lock.get("object_id") for item in locks if isinstance(item, dict)):
        locks.append(lock)
    panel["persistent_object_locks"] = locks
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    payload["persistent_object_locks"] = locks
    panel["lettering_payload"] = payload
    prompt = (
        f"Persistent object lock: {lock.get('canonical_name')} is {lock.get('canonical_visual')}; "
        "do not redesign this object between panels."
    )
    for key in ("narrative_contract", "panel_contract"):
        contract = panel.get(key) if isinstance(panel.get(key), dict) else {}
        if not isinstance(contract, dict):
            contract = {}
        hard = [str(x) for x in (contract.get("hard_prompt_locks") or []) if str(x).strip()]
        if prompt not in hard:
            hard.append(prompt)
        contract["hard_prompt_locks"] = hard
        panel[key] = contract


def apply_scene_object_ledger(
    panels: list[dict[str, Any]],
    source_text: str = "",
    bible: dict | None = None,
    *,
    mutate: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    out = panels if mutate else [deepcopy(p) for p in panels or []]
    active_mass: dict[str, Any] | None = None
    locks_started = 0
    locks_carried = 0
    idle = 0
    for panel in out:
        text = _panel_blob(panel, source_text)
        if _has_mass_intro(text):
            target = ((panel.get("catastrophic_event_lock") or {}).get("target") if isinstance(panel.get("catastrophic_event_lock"), dict) else None)
            if active_mass is None:
                active_mass = {
                    "object_id": "catastrophic_descending_mass",
                    "canonical_name": "catastrophic descending mass",
                    "canonical_visual": _canonical_mass_description(text),
                    "kind": "catastrophic_object",
                    "target": target,
                }
                locks_started += 1
            elif "ledeburite" in text.lower() or "acciaio" in text.lower() or "steel" in text.lower():
                active_mass["canonical_visual"] = _canonical_mass_description(text)
            if target:
                active_mass["target"] = target
            _append_lock(panel, active_mass)
            locks_carried += 1
            idle = 0
            continue
        if active_mass and _continues_mass_event(text):
            _append_lock(panel, active_mass)
            locks_carried += 1
            idle = 0
            continue
        if active_mass:
            idle += 1
            if idle >= 3:
                active_mass = None
                idle = 0
    return out, {
        "enabled": True,
        "object_locks_started": locks_started,
        "object_locks_carried": locks_carried,
    }
