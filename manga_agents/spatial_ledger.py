"""
Chapter-level spatial ledger: one authoritative LLM pass over the full chapter
slice, then deterministic validation + merge into clause-level fields.

Env flag SPATIAL_LEDGER: default on; set to 0/false/off to skip (saves API).
Env SPATIAL_LEDGER_MODEL: default gpt-5.4 for high spatial fidelity.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from manga_agents.llm_router import chat_json_any

# Indoor object micros that must never pair with macro=outside.
_INDOOR_ANCHOR_MICROS: frozenset[str] = frozenset(
    {"washing_machine_area", "window_area", "doorway"}
)
_INSIDE_MICROS: frozenset[str] = frozenset(
    {
        "bedroom",
        "house_room",
        "house_interior",
        "school_interior",
        "room",
        "corridor",
        "kitchen",
        "living_room",
        "bathroom",
        "staircase",
    }
)
_OUTSIDE_MICROS: frozenset[str] = frozenset(
    {
        "city_exterior",
        "street",
        "park",
        "field",
        "outdoor",
        "parking",
        "garden",
        "rooftop",
        "alley",
        "courtyard",
    }
)


def spatial_ledger_enabled() -> bool:
    v = (os.getenv("SPATIAL_LEDGER") or "1").strip().lower()
    return v not in ("0", "false", "off", "no")


def spatial_ledger_model() -> str:
    return (os.getenv("SPATIAL_LEDGER_MODEL") or "gpt-5.4").strip()


def clamp_micro_to_macro(macro: str, micro: str) -> str:
    m = (macro or "").strip().lower()
    mi = (micro or "").strip().lower()
    if not m or not mi:
        return micro or ""
    if m == "inside" and mi in _OUTSIDE_MICROS:
        return "house_room"
    if m == "outside" and (mi in _INSIDE_MICROS or mi in _INDOOR_ANCHOR_MICROS):
        return "city_exterior"
    return micro


@dataclass
class SpatialSegment:
    start: int
    end: int
    macro_env: str
    micro_env: str
    mode: str = "present"  # present | absent | view_only_cutaway | thought_memory | phone_remote
    evidence: str = ""
    transition_at_start: str = ""  # exit_to_outside | enter_inside | exit | enter | ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "macro_env": self.macro_env,
            "micro_env": self.micro_env,
            "mode": self.mode,
            "evidence": self.evidence,
            "transition_at_start": self.transition_at_start,
        }


@dataclass
class CharacterSpatialTimeline:
    character: str
    segments: list[SpatialSegment] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"character": self.character, "segments": [s.to_dict() for s in self.segments]}


@dataclass
class ChapterSpatialLedger:
    chapter_label: str = ""
    timelines: dict[str, CharacterSpatialTimeline] = field(default_factory=dict)
    raw_json: dict[str, Any] = field(default_factory=dict)
    validation_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chapter_label": self.chapter_label,
            "timelines": {k: v.to_dict() for k, v in self.timelines.items()},
            "validation_notes": list(self.validation_notes),
        }


def _char_names_from_bible(bible: dict | None) -> list[str]:
    out: list[str] = []
    for name, meta in ((bible or {}).get("characters") or {}).items():
        meta = meta or {}
        if meta.get("presence", "active") not in ("active", "background"):
            continue
        out.append(name)
    return sorted(set(out))


async def build_spatial_ledger_llm(
    chapter_text: str,
    bible: dict | None,
    openai_api_key: str,
    adjacent_chapter_texts: list[str] | None = None,
    chapter_label: str = "",
) -> ChapterSpatialLedger:
    if not openai_api_key or not (chapter_text or "").strip():
        return ChapterSpatialLedger(chapter_label=chapter_label or "chapter")

    max_chars = 42000
    trunc_note = ""
    if len(chapter_text) > max_chars:
        chapter_text = chapter_text[:max_chars]
        trunc_note = f"chapter_text_truncated_to_{max_chars}_chars"

    names = _char_names_from_bible(bible)
    adj = "\n\n--- ADJACENT CHAPTER CONTEXT (for unnamed→named linking only; do NOT move bodies based on future text) ---\n"
    adj += "\n".join((t or "")[:12000] for t in (adjacent_chapter_texts or []) if (t or "").strip())

    system = (
        "You are a narrative spatial analyst for manga production. "
        "Read the ENTIRE chapter slice and build an ORDERED per-character timeline of where each "
        "character's BODY is (macro inside/outside + micro location). "
        "Your timeline is the authoritative spatial ground truth; downstream code LOCKS panels to it. "
        "Incomplete or inconsistent timelines cause visible panel errors.\n"
        "\n"
        "CRITICAL completeness rules:\n"
        "- For EVERY character who appears in the chapter, emit segments covering EVERY relocation/state-change, "
        "  not just the first one. If a character goes bedroom → outside → car → battlefield → back home, "
        "  emit ALL of those segments.\n"
        "- When two or more characters are co-located in the same scene (e.g. both on the bed, both fleeing, "
        "  both at the same refuge/destination), their segments MUST be synchronized: same macro_env and compatible micro "
        "  over the same character-offset range. Asymmetric placement of co-located characters is a bug.\n"
        "- Cover the FULL chapter span for every character who is present. The last segment for each character "
        "  should end at (or near) the end of CHAPTER_TEXT unless the character explicitly leaves the story.\n"
        "\n"
        "Location rules:\n"
        "- Looking through a window at fire/sky/city is VIEW_ONLY: body stays INSIDE; use mode=view_only_cutaway "
        "  and micro window_area or house_room; macro stays inside.\n"
        "- washing_machine_area, window_area, doorway are ALWAYS inside the building unless the text explicitly "
        "  says the character left the building.\n"
        "- Physical exit to street/outside requires explicit locomotion (e.g. opens door and exits, steps outside, "
        "  runs out, 'si lanciò verso la macchina', 'corse fuori', 'raggiunse la scena/posto/strada'). "
        "  Then macro becomes outside and micro city_exterior or street.\n"
        "- NEVER pair macro=outside with micro in {washing_machine_area, bedroom, house_room, school_interior}.\n"
        "- thought_memory / phone_remote: body location usually unchanged from previous segment unless text moves them.\n"
        "\n"
        "Offset & evidence rules:\n"
        "- Segments must be ordered by start offset; use half-open spans [start, end) in CHARACTER OFFSETS into "
        "  CHAPTER_TEXT. Count characters from 0. The start offset must be the byte/char position where the "
        "  evidence substring begins. Do NOT use word counts, sentence indices, or estimated percentages.\n"
        "- evidence must be an EXACT contiguous substring copied verbatim from CHAPTER_TEXT. Downstream code will "
        "  find the evidence in CHAPTER_TEXT and snap the segment to that position, so evidence accuracy matters "
        "  more than numeric offset accuracy — but both should match.\n"
        "- Provide a concrete micro_env (never 'unknown') when the text supports one; use 'unknown' only as a "
        "  true last resort.\n"
        "\n"
        "Return JSON only: {\"chapter_label\": string, \"timelines\": {CharName: [{start,end,macro_env,micro_env,mode,"
        "evidence,transition_at_start}], ...}}.\n"
        "macro_env: inside|outside. micro_env: house_room|bedroom|house_interior|school_interior|city_exterior|street|"
        "washing_machine_area|window_area|doorway|unknown.\n"
        "mode: present|absent|view_only_cutaway|thought_memory|phone_remote.\n"
        "transition_at_start: on the FIRST clause of a new segment when the character CHANGES macro domain, set "
        "exit_to_outside or enter_inside etc.; otherwise empty string.\n"
        "Include timelines ONLY for characters in KNOWN_CHARACTERS who appear or are clearly present in the slice."
    )
    user = json.dumps(
        {
            "CHAPTER_LABEL": chapter_label,
            "KNOWN_CHARACTERS": names,
            "CHAPTER_TEXT": chapter_text,
            "ADJACENT": adj[:15000],
        },
        ensure_ascii=False,
    )
    model = spatial_ledger_model()
    obj = await chat_json_any(
        openai_api_key=openai_api_key,
        system=system,
        user=user,
        model=model,
        timeout_s=240,
        max_attempts=5,
        temperature=0.05,
        max_output_tokens=24000,
        error_context="spatial-ledger",
    )
    ledger = ChapterSpatialLedger(
        chapter_label=str(obj.get("chapter_label") or chapter_label or ""),
        raw_json=obj,
    )
    if trunc_note:
        ledger.validation_notes.append(trunc_note)
    timelines = obj.get("timelines") or {}
    if isinstance(timelines, dict):
        for ch, segs in timelines.items():
            if ch not in names:
                continue
            tl = CharacterSpatialTimeline(character=str(ch), segments=[])
            if isinstance(segs, list):
                for s in segs:
                    if not isinstance(s, dict):
                        continue
                    try:
                        a = int(s.get("start", 0))
                        b = int(s.get("end", 0))
                    except (TypeError, ValueError):
                        continue
                    macro = str(s.get("macro_env") or "").strip().lower()
                    micro = str(s.get("micro_env") or "").strip().lower()
                    mode = str(s.get("mode") or "present").strip().lower()
                    if mode not in {"present", "absent", "view_only_cutaway", "thought_memory", "phone_remote"}:
                        mode = "present"
                    tr = str(s.get("transition_at_start") or "").strip()
                    ev = str(s.get("evidence") or "").strip()
                    tl.segments.append(
                        SpatialSegment(
                            start=a,
                            end=max(b, a + 1),
                            macro_env=macro if macro in {"inside", "outside"} else "inside",
                            micro_env=micro or "unknown",
                            mode=mode,
                            evidence=ev,
                            transition_at_start=tr,
                        )
                    )
            tl.segments.sort(key=lambda x: (x.start, x.end))
            ledger.timelines[str(ch)] = tl
    return ledger


# Keyword → micro_env inference for when the LLM leaves micro as "unknown".
# Applied post-snap as a fallback: search for any of these tokens inside the
# segment's evidence string (and nearby text) and pick the most specific
# micro label. Only used when ledger micro is literally "unknown" or empty.
_MICRO_KEYWORDS_INSIDE: tuple[tuple[str, tuple[str, ...]], ...] = (
    # (micro_env, tokens)
    ("school_interior", ("politecnico", "aula", "lezione", "cattedra",
                          "università", "universita", "scuola", "classe")),
    ("bedroom",         ("stanza da letto", "letto", "camera da letto",
                          "camera", "coperte")),
    ("house_room",      ("casa", "salotto", "soggiorno", "divano",
                          "cucina", "appartamento")),
    ("house_interior",  ("corridoio", "ingresso", "entrata")),
)
_MICRO_KEYWORDS_OUTSIDE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("street",         ("strada", "via ", "marciapiede")),
    ("city_exterior",  ("città", "citta", "piazza", "edificio", "palazzo",
                         "cielo", "esterno")),
    ("field",          ("campo", "prato")),
    ("rooftop",        ("tetto", "terrazza")),
)


def _infer_micro_from_text(macro: str, evidence: str, window: str = "") -> str:
    """Return a best-guess micro_env based on keywords in evidence+window."""
    blob = ((evidence or "") + " " + (window or "")).lower()
    if not blob.strip():
        return ""
    table = _MICRO_KEYWORDS_INSIDE if macro == "inside" else _MICRO_KEYWORDS_OUTSIDE
    for micro, toks in table:
        for t in toks:
            if t in blob:
                return micro
    return ""


def _locate_evidence(text: str, evidence: str, claimed_start: int) -> int:
    """
    Find where ``evidence`` actually appears in ``text``.

    The upstream LLM routinely hallucinates tiny numeric offsets
    (e.g. start=0 end=400) while the evidence string it copied belongs
    somewhere later in the chapter. We trust the evidence (which the
    prompt requires to be a verbatim substring) and ignore the numeric
    offset for positioning.

    Returns the best match position, or -1 if no usable match is found.

    Strategy:
      1. Try the full evidence string.
      2. Try the first N characters of evidence (LLM often truncates or
         loses trailing mojibake).
      3. Prefer the match closest to claimed_start when several positions
         match, to disambiguate recurring phrases like "Nel frattempo".
    """
    if not text or not evidence:
        return -1
    ev = evidence.strip()
    if not ev:
        return -1

    def _all_positions(needle: str) -> list[int]:
        if not needle:
            return []
        out: list[int] = []
        i = 0
        nl = len(needle)
        while True:
            j = text.find(needle, i)
            if j < 0:
                break
            out.append(j)
            i = j + 1
            if len(out) > 32:  # safety
                break
        return out

    # Try progressively shorter prefixes so mojibake in the tail doesn't
    # kill the match.
    for cut in (len(ev), 80, 60, 40, 30, 20):
        if cut <= 0 or cut > len(ev):
            continue
        needle = ev[:cut]
        hits = _all_positions(needle)
        if not hits:
            continue
        if len(hits) == 1:
            return hits[0]
        # Multiple hits: pick the one closest to claimed_start.
        return min(hits, key=lambda p: abs(p - claimed_start))
    return -1


def validate_and_repair_ledger(
    ledger: ChapterSpatialLedger,
    chapter_text: str,
    bible: dict | None,
) -> ChapterSpatialLedger:
    notes: list[str] = []
    text = chapter_text or ""
    text_len = len(text)
    names = set(_char_names_from_bible(bible))

    for ch, tl in list(ledger.timelines.items()):
        if ch not in names:
            notes.append(f"dropped_timeline_not_in_bible:{ch}")
            del ledger.timelines[ch]
            continue
        fixed: list[SpatialSegment] = []
        for seg in tl.segments:
            a, b = int(seg.start), int(seg.end)
            if b <= a:
                b = a + 1
            a = max(0, min(a, text_len))
            b = max(0, min(b, text_len))
            ev = (seg.evidence or "").strip()

            # --- Evidence-anchored positioning ---------------------------
            # LLM-provided numeric offsets are unreliable (observed: LLM
            # consistently says start=0..400 while evidence actually sits at
            # char 2900+). Snap start to where evidence literally appears.
            #
            # Segments with NO evidence string at all are dropped outright:
            # the LLM cannot ground them, and we've seen runs where the
            # model invents bogus "villain inside school_interior 0-200" with
            # empty evidence — that's pure hallucination and poisons the
            # panels if accepted.
            ev_pos = _locate_evidence(text, ev, claimed_start=a) if ev else -1
            if ev_pos >= 0:
                new_a = ev_pos
                # Use evidence length (bounded) as a reasonable minimum span;
                # final end will be stretched to the next segment's start
                # in the pairing pass below.
                span = max(b - a, len(ev), 80)
                new_b = min(text_len, new_a + span)
                if (new_a, new_b) != (a, b):
                    notes.append(
                        f"seg_snapped_to_evidence:{ch}:claimed={a}-{b}->actual={new_a}-{new_b}"
                    )
                a, b = new_a, new_b
            elif ev:
                # Evidence was non-empty but not findable anywhere in text:
                # drop the segment — we have no way to verify its position.
                notes.append(f"drop_segment_evidence_not_in_text:{ch}:{a}-{b}")
                continue
            else:
                # Empty evidence → LLM hallucination. Drop.
                notes.append(f"drop_segment_empty_evidence:{ch}:{a}-{b}")
                continue
            # -------------------------------------------------------------

            if b <= a:
                notes.append(f"skip_degenerate_segment:{ch}:{a}")
                continue

            macro = seg.macro_env if seg.macro_env in {"inside", "outside"} else "inside"
            micro = (seg.micro_env or "unknown").strip().lower()
            if micro in _INDOOR_ANCHOR_MICROS:
                macro = "inside"
            # When the LLM left micro as "unknown"/blank, infer a concrete
            # label from the evidence text. This prevents downstream code
            # from seeing a generic "unknown" for cutaway/supporting
            # characters in separate locations.
            if not micro or micro == "unknown":
                window = text[max(0, a - 80):min(text_len, b + 80)]
                inferred = _infer_micro_from_text(
                    macro, seg.evidence or "", window
                )
                if inferred:
                    micro = inferred
                    notes.append(
                        f"micro_inferred_from_evidence:{ch}:{inferred}"
                    )
                else:
                    # Sensible default by macro when nothing else works.
                    micro = "house_room" if macro == "inside" else "city_exterior"
            micro = clamp_micro_to_macro(macro, micro)
            if macro == "outside" and micro in _INDOOR_ANCHOR_MICROS | _INSIDE_MICROS:
                micro = "city_exterior"
            if macro == "inside" and micro in _OUTSIDE_MICROS:
                micro = "house_room"
            seg.macro_env = macro
            seg.micro_env = micro
            tr = (seg.transition_at_start or "").strip()
            if tr and tr not in {"exit_to_outside", "enter_inside", "exit", "enter"}:
                seg.transition_at_start = ""
            seg.start = a
            seg.end = b
            fixed.append(seg)

        fixed.sort(key=lambda x: (x.start, x.end))

        # --- Chain segment ends to the NEXT segment's start --------------
        # A character generally persists in a state until the next explicit
        # state change. The LLM gives us short evidence-centred segments;
        # stretch each one so it covers the interval up to the next
        # segment for the same character. The final segment extends to
        # end-of-text.
        for i in range(len(fixed)):
            if i + 1 < len(fixed):
                next_start = int(fixed[i + 1].start)
                if next_start > int(fixed[i].start):
                    fixed[i].end = next_start
            else:
                fixed[i].end = max(int(fixed[i].end), text_len)
        # -----------------------------------------------------------------

        merged: list[SpatialSegment] = []
        for seg in fixed:
            if not merged:
                merged.append(seg)
                continue
            prev = merged[-1]
            if (
                seg.start <= prev.end + 2
                and seg.macro_env == prev.macro_env
                and seg.micro_env == prev.micro_env
                and seg.mode == prev.mode
            ):
                prev.end = max(prev.end, seg.end)
                if len(seg.evidence) > len(prev.evidence or ""):
                    prev.evidence = seg.evidence
            else:
                merged.append(seg)
        tl.segments = merged

    ledger.validation_notes.extend(notes)
    return ledger


def _build_surface_timelines(
    ledger: ChapterSpatialLedger,
    bible: dict | None,
) -> dict[str, CharacterSpatialTimeline]:
    """
    Map every surface name used in clauses/state (primary bible key + aliases)
    to the same CharacterSpatialTimeline instance, so aliases and hero names
    do not create parallel body-location tracks.
    """
    out: dict[str, CharacterSpatialTimeline] = {}
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        meta = meta or {}
        if meta.get("presence", "active") not in ("active", "background"):
            continue
        pkey = (primary or "").strip()
        if not pkey:
            continue
        tl = ledger.timelines.get(pkey)
        if tl is None:
            low = pkey.lower()
            for k, v in ledger.timelines.items():
                if (k or "").strip().lower() == low:
                    tl = v
                    break
        if tl is None:
            continue
        out[pkey] = tl
        for a in meta.get("aliases") or []:
            aa = (a or "").strip()
            if aa:
                out[aa] = tl
    for k, v in ledger.timelines.items():
        kk = (k or "").strip()
        if kk and kk not in out:
            out[kk] = v
    return out


def _segment_at(tl: CharacterSpatialTimeline | None, mid: int) -> SpatialSegment | None:
    """
    Pick the segment that contains character-offset ``mid`` in the chapter.

    Clamping rules:
      - If ``mid`` falls inside any segment's [start, end), return it.
      - If ``mid`` sits BEFORE the first segment starts (character hasn't
        been introduced yet), return None — the downstream heuristic
        handles pre-introduction state without locking it.
      - If ``mid`` sits AFTER the last segment ends, return the last
        segment ONLY if it's within a reasonable extension window.
        Without this bound, a short ledger that ends at char 600 would
        clamp every late-chapter clause (up to char 24000+) to "outside",
        which is the bug this function guarded against in the old impl.
    """
    if not tl or not tl.segments:
        return None
    m = int(mid)
    for seg in tl.segments:
        if int(seg.start) <= m < int(seg.end):
            return seg
    last = tl.segments[-1]
    last_end = int(last.end)
    # Extension window: allow clamping when the LAST segment ends within
    # a modest distance of `mid`. validate_and_repair_ledger stretches
    # the last segment to end-of-text, so this path is normally only hit
    # when the ledger is corrupt or a degenerate segment survived.
    if m >= int(last.start) and (m - last_end) <= 1200:
        return last
    return None


def apply_ledger_to_clauses(
    clauses: list[dict],
    ledger: ChapterSpatialLedger,
    chapter_text: str,
    bible: dict | None = None,
) -> list[str]:
    """
    Merge ledger into clauses. Returns list of warning strings.
    """
    warnings: list[str] = []
    text = chapter_text or ""
    surface_tl = _build_surface_timelines(ledger, bible)
    prev_seg_by_tl_id: dict[int, SpatialSegment | None] = {}

    for c in clauses:
        if not isinstance(c, dict):
            continue
        try:
            lo = int(c.get("source_start") or 0)
            hi = int(c.get("source_end") or 0)
        except (TypeError, ValueError):
            continue
        if hi <= lo:
            continue
        mid = (lo + hi) // 2
        placements: dict[str, dict[str, Any]] = {}
        per_tl: dict[int, dict[str, Any]] = {}
        for _ch, tl in surface_tl.items():
            tl_id = id(tl)
            if tl_id in per_tl:
                continue
            seg = _segment_at(tl, mid)
            if not seg:
                continue
            prev = prev_seg_by_tl_id.get(tl_id)
            tr = (seg.transition_at_start or "").strip()
            if not tr and prev and (prev.macro_env, prev.micro_env) != (seg.macro_env, seg.micro_env):
                if prev.macro_env == "inside" and seg.macro_env == "outside":
                    tr = "exit_to_outside"
                elif prev.macro_env == "outside" and seg.macro_env == "inside":
                    tr = "enter_inside"
            per_tl[tl_id] = {"seg": seg, "tr": tr}
        for ch, tl in surface_tl.items():
            tl_id = id(tl)
            row = per_tl.get(tl_id)
            if not row:
                continue
            seg = row["seg"]
            tr = (row.get("tr") or "").strip()
            placements[ch] = {
                "macro_env": seg.macro_env,
                "micro_env": clamp_micro_to_macro(seg.macro_env, seg.micro_env),
                "mode": seg.mode,
                "ledger_segment": seg.to_dict(),
                "inferred_transition": tr,
            }
        for tl_id, row in per_tl.items():
            prev_seg_by_tl_id[tl_id] = row["seg"]

        if not placements:
            continue

        c["ledger_character_placements"] = placements
        c["ledger_locked"] = True
        c["spatial_ledger_source"] = "chapter_llm"

        # Clause-level fields: drive from first named character in clause with a placement.
        order = list(c.get("characters") or [])
        primary = ""
        for name in order:
            if name in placements:
                primary = name
                break
        if not primary:
            primary = next(iter(placements.keys()))
        p0 = placements[primary]
        c["macro_env"] = p0["macro_env"]
        c["micro_env"] = p0["micro_env"]
        c["movement_intent_confidence"] = 0.95
        c["movement_intent_source"] = "spatial_ledger"
        mode = (p0.get("mode") or "present").strip().lower()
        tr = (p0.get("inferred_transition") or "").strip()
        if mode == "view_only_cutaway":
            c["view_only_event"] = True
            c["movement_intent"] = "observe"
            c["transition_event"] = ""
        elif tr in {"exit_to_outside", "enter_inside", "exit", "enter"}:
            c["view_only_event"] = False
            c["movement_intent"] = "relocate"
            c["transition_event"] = tr
        else:
            c["view_only_event"] = False
            c["movement_intent"] = "neutral"
            c["transition_event"] = ""

        if c["macro_env"] == "outside" and (c.get("micro_env") or "") in _INDOOR_ANCHOR_MICROS | _INSIDE_MICROS:
            c["micro_env"] = "city_exterior"
            warnings.append(f"ledger_clamped_outdoor_micro:clause={c.get('clause_id')}")

        # Keep location_hint loosely aligned for downstream heuristics.
        lh = (c.get("location_hint") or "").strip()
        if not lh:
            m = c.get("micro_env") or ""
            if m in {"house_room", "bedroom", "house_interior", "school_interior", "city_exterior"}:
                c["location_hint"] = m

    return warnings


def apply_ledger_to_panels(
    panels: list[dict],
    clauses_by_id: dict[int, dict],
    ledger: ChapterSpatialLedger,
    bible: dict | None = None,
) -> None:
    """Patch panel character_environment_map from ledger using clause span union."""
    surface_tl = _build_surface_timelines(ledger, bible)
    for p in panels:
        ids = [int(x) for x in (p.get("source_clause_ids") or []) if str(x).isdigit()]
        if not ids:
            continue
        spans: list[tuple[int, int]] = []
        for cid in ids:
            c = clauses_by_id.get(cid)
            if not c:
                continue
            try:
                lo = int(c.get("source_start") or 0)
                hi = int(c.get("source_end") or 0)
            except (TypeError, ValueError):
                continue
            if hi > lo:
                spans.append((lo, hi))
        if not spans:
            continue
        mid = (min(s[0] for s in spans) + max(s[1] for s in spans)) // 2
        env_map = dict(p.get("character_environment_map") or {})
        present = [str(x) for x in (p.get("characters_present") or [])]
        for ch in present:
            tl = surface_tl.get(ch)
            seg = _segment_at(tl, mid) if tl else None
            if not seg:
                continue
            macro = seg.macro_env
            micro = clamp_micro_to_macro(macro, seg.micro_env)
            env_map[ch] = {
                "macro_env": macro,
                "micro_env": micro,
                "state_source_clause_id": int((clauses_by_id.get(ids[0]) or {}).get("clause_id") or 0),
                "last_transition_clause_id": int((clauses_by_id.get(ids[0]) or {}).get("clause_id") or 0),
                "spatial_ledger": True,
            }
        if env_map:
            p["character_environment_map"] = env_map
