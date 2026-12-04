"""Chronology guard for manga panel plans.

This is a deterministic post-plan repair layer.  LLM planners may produce
correct panel facts but return a few panels out of source order; if page
grouping trusts that order, flashbacks, reveals, and injuries can appear one or
two pages too early.  The guard keeps the cached master plan useful while
making source offsets authoritative before layout and rendering.
"""

from __future__ import annotations

import os
import re
from copy import deepcopy
from typing import Any


def _env_on(name: str, default: str = "1") -> bool:
    return (os.getenv(name) or default).strip().lower() not in {"0", "false", "off", "no"}


def _source_start(panel: dict[str, Any]) -> int | None:
    for key in ("source_start", "_source_start"):
        try:
            value = int(panel.get(key))
        except (TypeError, ValueError):
            continue
        if value >= 0:
            return value
    span = panel.get("source_span")
    if isinstance(span, dict):
        try:
            value = int(span.get("start"))
            if value >= 0:
                return value
        except (TypeError, ValueError):
            pass
    return None


def _raw_source_start(panel: dict[str, Any]) -> int | None:
    return _source_start(panel)


_STOPWORDS = {
    "the", "and", "with", "that", "this", "from", "into", "while", "after",
    "before", "only", "exact", "scene", "moment", "render", "source",
    "action", "caption", "dialogue", "character", "visible", "cast",
    "che", "con", "per", "della", "dello", "delle", "degli", "alla", "allo",
    "alle", "agli", "nella", "nello", "nelle", "negli", "questo", "quella",
    "quello", "mentre", "dopo", "prima", "solo", "scena", "momento",
}


def _words(text: str) -> set[str]:
    return {
        w.lower()
        for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']{5,}", text or "")
        if w.lower() not in _STOPWORDS
    }


def _capitalized_tokens(text: str) -> set[str]:
    blocked = {
        "Render", "Keep", "Cast", "No", "Do", "MUST", "SHOW", "COMPOSITION",
        "REFERENCE", "USE", "Exact", "Separate",
        "Exterior", "Interior", "Narrative", "Flashback", "Transition",
        "Scene", "Location", "Continuity",
        "Nel", "In", "Il", "La", "Le", "Lo", "Un", "Una", "Era", "Quando",
        "Mentre", "Con", "Dopo", "Prima", "Episodio",
    }
    out: set[str] = set()
    for token in re.findall(r"\b[A-ZÀ-Ú][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{2,}\b", text or ""):
        if token in blocked:
            continue
        key = token.replace("’", "'").lower()
        out.add(key)
    return out


def _panel_grounding_text(panel: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("caption", "action", "setting"):
        value = str(panel.get(key) or "").strip()
        if value:
            parts.append(value)
    for item in panel.get("dialog") or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if text:
                parts.append(text)
    for name in panel.get("characters_present") or []:
        if str(name).strip():
            parts.append(str(name))
    return " ".join(parts)


def _source_candidates(source_text: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for match in re.finditer(r"[^.!?\n]{20,420}(?:[.!?]+|$)", source_text or ""):
        chunk = re.sub(r"\s+", " ", match.group(0)).strip()
        if chunk:
            out.append((match.start(), match.end(), chunk))
    return out


def _source_match_score(panel: dict[str, Any], text: str) -> int:
    grounding = _panel_grounding_text(panel)
    pwords = _words(grounding)
    twords = _words(text)
    pnames = _capitalized_tokens(grounding)
    tnames = _capitalized_tokens(text)
    return len(pwords & twords) * 2 + len(pnames & tnames) * 3


def _norm_contains_text(text: str) -> str:
    return re.sub(r"[^a-z0-9à-ú]+", " ", (text or "").lower()).strip()


def _contract_span_contains_panel_text(panel: dict[str, Any], contract_text: str) -> bool:
    haystack = _norm_contains_text(contract_text)
    if not haystack:
        return False
    candidates: list[str] = []
    for item in panel.get("dialog") or []:
        if isinstance(item, dict):
            candidates.append(str(item.get("text") or ""))
    for key in ("panel_contract", "prompt_contract"):
        contract = panel.get(key)
        if not isinstance(contract, dict):
            continue
        candidates.append(str(contract.get("evidence_quote") or ""))
        for line in contract.get("speaker_lines") or []:
            if isinstance(line, dict):
                candidates.append(str(line.get("text") or ""))
                candidates.append(str(line.get("evidence_quote") or ""))
    for candidate in candidates:
        norm = _norm_contains_text(candidate)
        if len(norm) >= 8 and norm in haystack:
            return True
    return False


def _contract_source_span(panel: dict[str, Any], source_text: str) -> tuple[int, int] | None:
    for key in ("panel_contract", "prompt_contract"):
        contract = panel.get(key)
        if not isinstance(contract, dict):
            continue
        span = contract.get("source_span")
        if not isinstance(span, dict):
            continue
        try:
            start = int(span.get("start"))
            end = int(span.get("end"))
        except (TypeError, ValueError):
            continue
        if 0 <= start < end <= len(source_text or ""):
            return start, end
    return None


def _realign_source_offsets(panels: list[dict[str, Any]], source_text: str) -> int:
    if not source_text:
        return 0
    candidates = _source_candidates(source_text)
    if not candidates:
        return 0
    realigned = 0
    for panel in panels:
        grounding_words = _words(_panel_grounding_text(panel))
        if len(grounding_words) < 3:
            continue
        start = _source_start(panel)
        end = _source_end(panel)
        current = ""
        if start is not None and 0 <= start < len(source_text):
            current = source_text[start:min(max(end, start + 1), len(source_text))]
        else:
            current = str(panel.get("_source_excerpt") or panel.get("context_slice") or "")
        current_score = _source_match_score(panel, current)
        contract_span = _contract_source_span(panel, source_text)
        if contract_span:
            contract_start, contract_end = contract_span
            contract_text = source_text[contract_start:contract_end]
            contract_score = _source_match_score(panel, contract_text)
            if (
                _contract_span_contains_panel_text(panel, contract_text)
                or (contract_score >= 4 and contract_score >= current_score)
            ):
                if start != contract_start or end != contract_end:
                    panel["source_start"] = contract_start
                    panel["source_end"] = contract_end
                    panel["_source_start"] = contract_start
                    panel["_source_end"] = contract_end
                    panel["_source_excerpt"] = contract_text
                    panel["source_realigned"] = True
                    panel["source_realign_previous_start"] = start
                    panel["source_realign_score"] = {
                        "previous": current_score,
                        "contract": contract_score,
                    }
                    realigned += 1
                continue
        best_start, best_end, _best_text = max(
            candidates,
            key=lambda item: _source_match_score(panel, item[2]),
        )
        best_score = _source_match_score(panel, source_text[best_start:best_end])
        if best_score >= 6 and best_score >= current_score + 3:
            panel["source_start"] = best_start
            panel["source_end"] = best_end
            panel["_source_start"] = best_start
            panel["_source_end"] = best_end
            panel["_source_excerpt"] = source_text[best_start:best_end]
            panel["source_realigned"] = True
            panel["source_realign_previous_start"] = start
            panel["source_realign_score"] = {
                "previous": current_score,
                "realigned": best_score,
            }
            realigned += 1
    return realigned


def _offset_is_trusted(panel: dict[str, Any]) -> bool:
    if _source_start(panel) is None:
        return False
    excerpt = str(panel.get("_source_excerpt") or panel.get("context_slice") or "")
    if not excerpt:
        return True
    pwords = _words(_panel_grounding_text(panel))
    if not pwords:
        return True
    ewords = _words(excerpt)
    if not ewords:
        return False
    panel_names = _capitalized_tokens(_panel_grounding_text(panel))
    excerpt_names = _capitalized_tokens(excerpt)
    if panel_names and excerpt_names and not (panel_names & excerpt_names):
        return False
    overlap = len(pwords & ewords)
    if overlap >= 1 or (overlap / max(1, len(pwords))) >= 0.18:
        return True
    if not excerpt_names:
        return True
    return False


def _source_end(panel: dict[str, Any]) -> int:
    for key in ("source_end", "_source_end"):
        try:
            value = int(panel.get(key))
        except (TypeError, ValueError):
            continue
        if value >= 0:
            return value
    span = panel.get("source_span")
    if isinstance(span, dict):
        try:
            value = int(span.get("end"))
            if value >= 0:
                return value
        except (TypeError, ValueError):
            pass
    return 0


def chronology_report(panels: list[dict[str, Any]]) -> dict[str, Any]:
    starts = [_source_start(p) if _offset_is_trusted(p) else None for p in panels or []]
    inversions = 0
    max_backward_chars = 0
    previous: int | None = None
    for start in starts:
        if start is None:
            continue
        if previous is not None and start < previous:
            inversions += 1
            max_backward_chars = max(max_backward_chars, previous - start)
        previous = max(previous, start) if previous is not None else start
    return {
        "panels": len(panels or []),
        "known_source_offsets": sum(1 for s in starts if s is not None),
        "inversions": inversions,
        "max_backward_chars": max_backward_chars,
    }


def enforce_panel_chronology(
    panels: list[dict[str, Any]],
    *,
    mutate: bool = False,
    freeze_count: int = 0,
    source_text: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return panels ordered by source offsets, with repair metadata.

    Panels without source offsets keep their relative position after known
    panels.  Equal source offsets keep original order, which preserves deliberate
    multi-panel breakdowns of the same source beat.
    """
    if not panels or not _env_on("MANGA_CHRONOLOGY_GUARD", "1"):
        return panels, {"enabled": False, **chronology_report(panels)}

    original = panels if mutate else [deepcopy(p) for p in panels]
    freeze_count = max(0, min(int(freeze_count or 0), len(original)))
    frozen_prefix = original[:freeze_count]
    working = original[freeze_count:]
    realigned_count = _realign_source_offsets(working, source_text)
    if not working:
        return original, {
            "enabled": True,
            "reason": "all_panels_frozen",
            "frozen_prefix_count": freeze_count,
            **chronology_report(original),
        }

    indexed: list[tuple[int, dict[str, Any], int | None, int, bool]] = []
    for idx, panel in enumerate(working, start=freeze_count):
        trusted = _offset_is_trusted(panel)
        start = _source_start(panel)
        if not trusted and not _env_on("MANGA_CHRONOLOGY_USE_UNTRUSTED_OFFSETS", "1"):
            start = None
        indexed.append((idx, panel, start, _source_end(panel), trusted))

    before = chronology_report(working)
    offset_items = [item for item in indexed if item[2] is not None]
    trusted_items = [item for item in indexed if item[2] is not None and item[4]]
    if not offset_items:
        return original, {
            "enabled": True,
            "reason": "no_source_offsets",
            "frozen_prefix_count": freeze_count,
            "source_realigned_count": realigned_count,
            **before,
        }

    trusted_by_index = {item[0]: int(item[2] or 0) for item in offset_items}

    def effective_start(item: tuple[int, dict[str, Any], int | None, int, bool]) -> float:
        idx, _panel, start, _end, _trusted = item
        if start is not None:
            return float(start)
        prev_items = [(i, s) for i, s in trusted_by_index.items() if i < idx]
        next_items = [(i, s) for i, s in trusted_by_index.items() if i > idx]
        if prev_items and next_items:
            pi, ps = max(prev_items, key=lambda x: x[0])
            ni, ns = min(next_items, key=lambda x: x[0])
            frac = (idx - pi) / max(1, ni - pi)
            return ps + (ns - ps) * frac
        if prev_items:
            pi, ps = max(prev_items, key=lambda x: x[0])
            return ps + (idx - pi) * 0.01
        if next_items:
            ni, ns = min(next_items, key=lambda x: x[0])
            return ns - (ni - idx) * 0.01
        return float(idx)

    sorted_items = sorted(indexed, key=lambda item: (effective_start(item), item[3], item[0]))

    order_by_panel_id: dict[str, int] = {}
    moved = 0
    max_index_shift = 0
    untrusted = 0
    for local_new_idx, (old_idx, panel, _start, _end, trusted) in enumerate(sorted_items):
        new_idx = freeze_count + local_new_idx
        pid = str(panel.get("panel_id") or "")
        if pid:
            order_by_panel_id[pid] = new_idx
        if not trusted:
            untrusted += 1
        if new_idx != old_idx:
            moved += 1
            max_index_shift = max(max_index_shift, abs(new_idx - old_idx))
        panel["chronology_index"] = new_idx
        panel["chronology_original_index"] = old_idx
        if new_idx != old_idx:
            panel["chronology_repaired"] = True

    repaired = frozen_prefix + [item[1] for item in sorted_items]
    after = chronology_report(repaired[freeze_count:])
    meta = {
        "enabled": True,
        "panels": len(repaired),
        "frozen_prefix_count": freeze_count,
        "reordered_suffix_panels": len(repaired) - freeze_count,
        "source_realigned_count": realigned_count,
        "inversions_before": before["inversions"],
        "inversions_after": after["inversions"],
        "max_backward_chars_before": before["max_backward_chars"],
        "max_backward_chars_after": after["max_backward_chars"],
        "moved_panels": moved,
        "max_index_shift": max_index_shift,
        "unknown_source_offsets": untrusted,
        "trusted_source_offsets": len(trusted_items),
        "source_offsets_used_for_ordering": len(offset_items),
        "order_by_panel_id": order_by_panel_id,
    }
    return repaired, meta
