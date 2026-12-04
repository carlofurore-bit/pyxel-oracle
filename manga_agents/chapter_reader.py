"""
Pyxel Oracle — ChapterReader
==============================
Multi-pass LLM reader that builds a comprehensive, consistent
character-state timeline for a manga chapter.

The rule-based manga_planner gives us a skeletal location track.
This module RE-READS the source text with an LLM five times, each
time looking at a different dimension of the story, then cross-checks
and resolves all conflicts to produce panel-level character states
with near-perfect accuracy.

Passes
------
1. NarrativeExtraction  — full chapter read; extract every character moment
2. LocationTimeline     — deep focus: WHERE + WHEN each character moves
3. AppearanceTimeline   — deep focus: outfit/form/injuries at each point
4. ConsistencyReview    — cross-check passes 2 & 3; emit corrections
5. PanelAnnotation      — map corrected states onto actual panel specs

Architecture
------------
- Passes 2 and 3 run in parallel (both depend on Pass 1 only).
- Pass 4 synthesises 2+3 and emits authoritative corrected timelines.
- Pass 5 maps the corrected timelines to panel_id → char → state.

Integration
-----------
  pipeline = MangaPipeline(...)
  reader   = ChapterReader(openai_api_key)
  result   = await reader.read_chapter(chapter_text, clauses,
                                        panel_specs, bible)
  # result.panel_states is dict[panel_id, dict[char, PanelCharacterState]]
  # stored on pipeline; prompt_builder uses it via ctx.reader_states

Public API
----------
  ChapterReader.read_chapter(chapter_text, clauses, panel_specs, bible)
      → ChapterReadResult

  get_state(result, panel_id, character)  → PanelCharacterState | None
  inject_into_panel_spec(result, spec)    → dict   (enriched copy)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import textwrap
from dataclasses import dataclass, field
from typing import Any, Callable

from manga_agents.openai_client import chat_json


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class CharacterMoment:
    """A single tracked moment for a character in the story."""
    clause_id: int
    clause_text: str
    location_macro: str   # "inside" | "outside" | "unknown"
    location_micro: str   # "house_room" | "city_exterior" | …
    outfit: str           # full description or "unchanged"
    emotional_state: str
    physical_state: str   # "normal" | "injured" | "transformed" | …
    action: str
    reasoning: str        # LLM chain-of-thought for this moment


@dataclass
class CharacterTimeline:
    """Complete ordered timeline for one character across a chapter."""
    character: str
    canonical_outfit: str       # from bible — ground truth
    canonical_appearance: str   # hair / eyes / skin from bible
    moments: list[CharacterMoment] = field(default_factory=list)


@dataclass
class LocationSpan:
    """A contiguous span where a character is in one location."""
    from_clause: int
    to_clause: int | str      # int or "end"
    location_macro: str
    location_micro: str
    transition_trigger: str   # exact text that caused the move
    transition_type: str      # "initial" | "entered" | "exited" | "moved_within" | "implied"
    characters_together: list[str]
    confidence: float


@dataclass
class AppearanceSpan:
    """A contiguous span where a character has one appearance."""
    from_clause: int
    to_clause: int | str
    outfit: str
    hair: str
    eyes: str
    injuries: list[str]
    form: str                 # "normal" | "transformed" | "power_up"
    change_trigger: str       # exact text or "canonical_start"
    explicitly_stated: bool
    confidence: float


@dataclass
class Inconsistency:
    """A detected continuity error."""
    severity: str             # "minor" | "major" | "critical"
    itype: str                # "teleport" | "outfit_change" | "colocation"
                              #   | "plot_hole" | "bible_deviation"
    characters: list[str]
    description: str
    clause_ids: list[int]
    correction: str


@dataclass
class PanelCharacterState:
    """Authoritative per-panel character state from LLM reading."""
    macro_env: str                    # "inside" | "outside"
    micro_env: str                    # specific location string
    outfit: str                       # full outfit description
    outfit_explicitly_changed: bool   # was outfit explicitly changed in text?
    emotional_state: str
    physical_state: str               # "normal" | "injured" | "transformed"
    action: str
    confidence: float                 # 0.0–1.0
    source_pass: int                  # which pass determined this (1–5)


@dataclass
class ChapterReadResult:
    """Complete result of the five-pass chapter reading."""
    # char → CharacterTimeline
    timelines: dict[str, CharacterTimeline]
    # flat list of detected issues
    inconsistencies: list[Inconsistency]
    # panel_id → { char → PanelCharacterState }
    panel_states: dict[str, dict[str, PanelCharacterState]]
    # pass_number → short human summary for logging
    pass_summaries: dict[int, str]
    characters_tracked: list[str]


# ── Prompt templates ──────────────────────────────────────────────────────────
# Each SYSTEM prompt defines the role and rules for that pass.
# Each USER prompt provides the actual content.

_PASS1_SYSTEM = """\
You are a meticulous manga story analyst.  Your job is to read a chapter
of a manga story and extract, for each named character, every single
moment they PHYSICALLY APPEAR — in strict chronological order.

Rules:
- Read every sentence. Miss nothing.
- Distinguish PHYSICALLY PRESENT in the scene from MERELY MENTIONED.
- Track location (macro = inside / outside, micro = specific room or area).
- Track exact outfit at each appearance.
- Track emotional and physical state.
- If something is implied but not literally stated, lower the confidence.
- Preserve the original language of the text for quotes.
- Output ONLY valid JSON.  No commentary outside the JSON block.\
"""

_PASS1_USER = """\
Read this chapter and extract every moment each tracked character physically appears.

CHAPTER TEXT (each line is prefixed [clause_id]):
<chapter>
{chapter_text}
</chapter>

CHARACTERS TO TRACK:
{character_list}

CHARACTER BIBLE — canonical appearance (treat as absolute ground truth):
<bible>
{bible_summary}
</bible>

VALID LOCATION MICRO-ENVIRONMENTS:
  indoor:  house_room, bedroom, kitchen, corridor, doorway, washing_machine_area,
           school_interior, hallway, living_room, bathroom, gym, office, basement
  outdoor: city_exterior, street, park, field, doorstep, yard, rooftop, alley

For each character list their moments in clause order.
Produce ONLY valid JSON:
{{
  "characters": {{
    "CharacterName": {{
      "canonical_outfit": "<from bible>",
      "canonical_appearance": "<hair / eyes / skin from bible>",
      "moments": [
        {{
          "clause_id": <int>,
          "clause_text": "<direct quote ≤ 120 chars>",
          "location_macro": "inside|outside|unknown",
          "location_micro": "<specific place or empty string>",
          "outfit": "<current outfit — or 'unchanged' if same as bible>",
          "emotional_state": "<dominant emotion>",
          "physical_state": "normal|injured|transformed|power_up|exhausted",
          "action": "<what they are doing>",
          "reasoning": "<one sentence explaining your conclusion>"
        }}
      ]
    }}
  }}
}}\
"""

# ── Pass 2: Location timeline ─────────────────────────────────────────────────

_PASS2_SYSTEM = """\
You are a location-tracking analyst for a manga story.
Focus ONLY on WHERE each character is and WHEN they move.

Rules:
- Establish each character's STARTING location from the very first scene.
- Track every transition: entering or exiting a building, moving between rooms,
  stepping through a doorway, following another character, etc.
- Note the EXACT TEXT that signals a location change (quote it directly).
- Characters described as together (behind, next to, following) are in the
  SAME location unless the text explicitly says otherwise.
- A character's dialogue commanding "let's go outside!" does NOT move anyone
  unless the text also shows them physically moving.
- Ambiguous transitions get lower confidence.
- Output ONLY valid JSON.\
"""

_PASS2_USER = """\
Build a precise location timeline for each character.

CHAPTER TEXT (clause IDs prefixed):
<chapter>
{chapter_text}
</chapter>

PASS 1 SUMMARY (character moments):
<pass1>
{pass1_json}
</pass1>

For each character output an ordered list of location spans.
Output ONLY valid JSON:
{{
  "location_timelines": {{
    "CharacterName": [
      {{
        "from_clause": <int>,
        "to_clause": <int or "end">,
        "location_macro": "inside|outside",
        "location_micro": "<specific place>",
        "transition_trigger": "<exact quoted text, or 'initial'>",
        "transition_type": "initial|entered|exited|moved_within|implied",
        "characters_together": ["<names of others in same location>"],
        "confidence": <0.0-1.0>
      }}
    ]
  }}
}}\
"""

# ── Pass 3: Appearance timeline ───────────────────────────────────────────────

_PASS3_SYSTEM = """\
You are an appearance-tracking analyst for a manga story.
Focus ONLY on what each character looks like: outfit, hair, injuries,
transformations, power-up states.

Rules:
- The CHARACTER BIBLE is ABSOLUTE ground truth for canonical appearance.
  Never deviate from it unless the text EXPLICITLY changes something.
- Start each character from their canonical bible description.
- Track EVERY outfit mention or change explicitly stated in the text.
- Track injuries, transformations, power-up states.
- If something is unchanged from the bible, say "canonical".
- If the text explicitly changes something, QUOTE the exact text.
- Do NOT invent changes that aren't in the text.
- Output ONLY valid JSON.\
"""

_PASS3_USER = """\
Build a precise appearance timeline for each character.

CHAPTER TEXT (clause IDs prefixed):
<chapter>
{chapter_text}
</chapter>

CHARACTER BIBLE (absolute ground truth for appearance):
<bible>
{bible_summary}
</bible>

PASS 1 MOMENTS (reference):
<pass1>
{pass1_json}
</pass1>

Output ONLY valid JSON:
{{
  "appearance_timelines": {{
    "CharacterName": [
      {{
        "from_clause": <int>,
        "to_clause": <int or "end">,
        "outfit": "<full description or 'canonical'>",
        "hair": "<description or 'canonical'>",
        "eyes": "<description or 'canonical'>",
        "injuries": ["<list of injuries, or empty list>"],
        "form": "normal|transformed|power_up|injured|exhausted",
        "change_trigger": "<exact quoted text, or 'canonical_start'>",
        "explicitly_stated": <true|false>,
        "confidence": <0.0-1.0>
      }}
    ]
  }}
}}\
"""

# ── Pass 4: Consistency review ────────────────────────────────────────────────

_PASS4_SYSTEM = """\
You are a senior continuity editor for manga.  Your job is to find EVERY
inconsistency in the character-tracking data from passes 2 and 3, then
output the authoritative CORRECTED timelines.

Inconsistency types to check:
  TELEPORT      — character appears in two different locations simultaneously
  COLOCATION    — characters described as together but tracked separately
  OUTFIT_CHANGE — outfit changed without any story justification
  PLOT_HOLE     — a story action contradicts the tracked state
  BIBLE_DEVIATION — character shown with wrong canonical appearance
                    (wrong hair/eye color, wrong outfit, wrong gender)

Be STRICT.  Flag even minor discrepancies.
The corrected timelines you produce will be used directly for image generation
— any mistake will propagate to every panel.
Output ONLY valid JSON.\
"""

_PASS4_USER = """\
Review these tracking results and produce authoritative corrected timelines.

CHAPTER TEXT (reference):
<chapter>
{chapter_text}
</chapter>

LOCATION TIMELINES from Pass 2:
<locations>
{pass2_json}
</locations>

APPEARANCE TIMELINES from Pass 3:
<appearances>
{pass3_json}
</appearances>

CHARACTER BIBLE (absolute ground truth):
<bible>
{bible_summary}
</bible>

Find every inconsistency, then produce corrected timelines that resolve them.

Output ONLY valid JSON:
{{
  "inconsistencies": [
    {{
      "severity": "minor|major|critical",
      "type": "teleport|colocation|outfit_change|plot_hole|bible_deviation",
      "characters": ["<affected character names>"],
      "description": "<what is wrong>",
      "clause_ids": [<affected clause ids>],
      "correction": "<what the correct state should be>"
    }}
  ],
  "corrected_locations": {{
    "CharacterName": [
      {{
        "from_clause": <int>,
        "to_clause": <int or "end">,
        "location_macro": "inside|outside",
        "location_micro": "<specific place>",
        "confidence": <0.0-1.0>
      }}
    ]
  }},
  "corrected_appearances": {{
    "CharacterName": [
      {{
        "from_clause": <int>,
        "to_clause": <int or "end">,
        "outfit": "<full corrected description>",
        "hair": "<description or 'canonical'>",
        "eyes": "<description or 'canonical'>",
        "form": "normal|transformed|power_up|injured|exhausted",
        "confidence": <0.0-1.0>
      }}
    ]
  }}
}}\
"""

# ── Pass 5: Panel annotation ──────────────────────────────────────────────────

_PASS5_SYSTEM = """\
You are a manga panel annotator.  Given authoritative character timelines,
output the exact state of each PRESENT character for each panel.

Rules:
- For each panel, determine the state of EVERY character listed as present.
- Use the corrected timelines as primary source.
- For location, output BOTH macro (inside/outside) AND micro (room/area).
- For outfit, output the full current description.
- Set outfit_explicitly_changed=true ONLY if the story text changed the outfit
  at or before this panel.
- Set confidence based on how certain you are — if panel is ambiguous, lower it.
- Output ONLY valid JSON.\
"""

_PASS5_USER = """\
Map the authoritative character states to each panel.

PANEL LIST (panel_id: clause_range | characters_present | action):
<panels>
{panel_list}
</panels>

CORRECTED LOCATION TIMELINES (Pass 4):
<locations>
{corrected_locations_json}
</locations>

CORRECTED APPEARANCE TIMELINES (Pass 4):
<corrected_appearances_json>
{corrected_appearances_json}
</corrected_appearances_json>

CHARACTER BIBLE (canonical ground truth):
<bible>
{bible_summary}
</bible>

For every panel output the state of each present character.
Output ONLY valid JSON:
{{
  "panel_states": {{
    "ch01_p000": {{
      "CharacterName": {{
        "macro_env": "inside|outside",
        "micro_env": "<specific location>",
        "outfit": "<full description>",
        "outfit_explicitly_changed": <true|false>,
        "emotional_state": "<dominant emotion>",
        "physical_state": "normal|injured|transformed|power_up|exhausted",
        "action": "<what they are doing in this panel>",
        "confidence": <0.0-1.0>
      }}
    }}
  }}
}}\
"""


def _safe_json(raw: Any, fallback: dict) -> dict:
    """Coerce raw to dict, returning fallback on error."""
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return fallback


# ── Formatting helpers ────────────────────────────────────────────────────────

def _format_chapter(clauses: list[dict]) -> str:
    """
    Render the clause list as:
        [001] First sentence text.
        [002] Second sentence.
    so that LLM can reference clause IDs precisely.
    """
    lines: list[str] = []
    for c in clauses:
        cid  = int(c.get("clause_id") or 0)
        text = (c.get("clause_text") or "").strip()
        if text:
            lines.append(f"[{cid:03d}] {text}")
    return "\n".join(lines)


def _format_bible(bible: dict, characters: list[str]) -> str:
    """
    Render a concise bible summary for tracked characters.
    Keeps only the fields relevant to visual identity.
    """
    chars_meta = bible.get("characters") or {}
    alias_map: dict[str, str] = {}
    for canon, meta in chars_meta.items():
        for al in (meta or {}).get("aliases") or []:
            alias_map[al.lower()] = canon

    sections: list[str] = []
    for name in characters:
        canon = alias_map.get(name.lower(), name)
        meta  = chars_meta.get(canon) or {}
        if not meta:
            continue
        bits: list[str] = [f"== {canon} =="]
        for key in ("age_appearance", "gender_presentation", "skin",
                    "hair", "eyes", "signature_outfit", "distinctive_features",
                    "based_on"):
            val = (meta.get(key) or "").strip()
            if val:
                bits.append(f"  {key}: {val}")
        aliases = [a for a in (meta.get("aliases") or []) if a != canon]
        if aliases:
            bits.append(f"  aliases: {', '.join(aliases)}")
        sections.append("\n".join(bits))
    return "\n\n".join(sections) or "(no bible entries found)"


def _format_panel_list(panel_specs: list[dict]) -> str:
    """
    Render panel specs as one line each:
        ch01_p000: clauses=[1,2,3] | chars=Hero, Friend | action=...
    """
    lines: list[str] = []
    for spec in panel_specs:
        pid    = spec.get("panel_id", "?")
        cids   = spec.get("source_clause_ids") or []
        chars  = ", ".join(spec.get("characters_present") or [])
        action = (spec.get("action") or "")[:80]
        lines.append(f"{pid}: clauses={cids} | chars={chars} | action={action}")
    return "\n".join(lines)


# ── Internal parsers ──────────────────────────────────────────────────────────

def _parse_pass1(raw: dict) -> dict[str, CharacterTimeline]:
    timelines: dict[str, CharacterTimeline] = {}
    for name, data in (raw.get("characters") or {}).items():
        moments: list[CharacterMoment] = []
        for m in (data.get("moments") or []):
            moments.append(CharacterMoment(
                clause_id      = int(m.get("clause_id") or 0),
                clause_text    = str(m.get("clause_text") or ""),
                location_macro = str(m.get("location_macro") or "unknown"),
                location_micro = str(m.get("location_micro") or ""),
                outfit         = str(m.get("outfit") or "unchanged"),
                emotional_state= str(m.get("emotional_state") or "neutral"),
                physical_state = str(m.get("physical_state") or "normal"),
                action         = str(m.get("action") or ""),
                reasoning      = str(m.get("reasoning") or ""),
            ))
        moments.sort(key=lambda x: x.clause_id)
        timelines[name] = CharacterTimeline(
            character            = name,
            canonical_outfit     = str(data.get("canonical_outfit") or ""),
            canonical_appearance = str(data.get("canonical_appearance") or ""),
            moments              = moments,
        )
    return timelines


def _parse_pass2(raw: dict) -> dict[str, list[LocationSpan]]:
    result: dict[str, list[LocationSpan]] = {}
    for name, spans in (raw.get("location_timelines") or {}).items():
        result[name] = []
        for s in (spans or []):
            result[name].append(LocationSpan(
                from_clause          = int(s.get("from_clause") or 0),
                to_clause            = s.get("to_clause") or "end",
                location_macro       = str(s.get("location_macro") or "unknown"),
                location_micro       = str(s.get("location_micro") or ""),
                transition_trigger   = str(s.get("transition_trigger") or ""),
                transition_type      = str(s.get("transition_type") or ""),
                characters_together  = list(s.get("characters_together") or []),
                confidence           = float(s.get("confidence") or 0.5),
            ))
    return result


def _parse_pass3(raw: dict) -> dict[str, list[AppearanceSpan]]:
    result: dict[str, list[AppearanceSpan]] = {}
    for name, spans in (raw.get("appearance_timelines") or {}).items():
        result[name] = []
        for s in (spans or []):
            result[name].append(AppearanceSpan(
                from_clause       = int(s.get("from_clause") or 0),
                to_clause         = s.get("to_clause") or "end",
                outfit            = str(s.get("outfit") or "canonical"),
                hair              = str(s.get("hair") or "canonical"),
                eyes              = str(s.get("eyes") or "canonical"),
                injuries          = list(s.get("injuries") or []),
                form              = str(s.get("form") or "normal"),
                change_trigger    = str(s.get("change_trigger") or ""),
                explicitly_stated = bool(s.get("explicitly_stated", True)),
                confidence        = float(s.get("confidence") or 0.5),
            ))
    return result


def _parse_pass4(raw: dict) -> tuple[
    list[Inconsistency],
    dict[str, list[LocationSpan]],
    dict[str, list[AppearanceSpan]],
]:
    inconsistencies: list[Inconsistency] = []
    for issue in (raw.get("inconsistencies") or []):
        inconsistencies.append(Inconsistency(
            severity   = str(issue.get("severity") or "minor"),
            itype      = str(issue.get("type") or ""),
            characters = list(issue.get("characters") or []),
            description= str(issue.get("description") or ""),
            clause_ids = [int(x) for x in (issue.get("clause_ids") or [])],
            correction = str(issue.get("correction") or ""),
        ))
    # Re-use pass-2/3 parsers for the corrected timelines
    corrected_locs  = _parse_pass2({"location_timelines":
                                    raw.get("corrected_locations") or {}})
    corrected_apps  = _parse_pass3({"appearance_timelines":
                                    raw.get("corrected_appearances") or {}})
    return inconsistencies, corrected_locs, corrected_apps


def _parse_pass5(raw: dict) -> dict[str, dict[str, PanelCharacterState]]:
    result: dict[str, dict[str, PanelCharacterState]] = {}
    for panel_id, chars in (raw.get("panel_states") or {}).items():
        result[panel_id] = {}
        for char, st in (chars or {}).items():
            result[panel_id][char] = PanelCharacterState(
                macro_env                 = str(st.get("macro_env") or "unknown"),
                micro_env                 = str(st.get("micro_env") or ""),
                outfit                    = str(st.get("outfit") or ""),
                outfit_explicitly_changed = bool(st.get("outfit_explicitly_changed", False)),
                emotional_state           = str(st.get("emotional_state") or "neutral"),
                physical_state            = str(st.get("physical_state") or "normal"),
                action                    = str(st.get("action") or ""),
                confidence                = float(st.get("confidence") or 0.5),
                source_pass               = 5,
            )
    return result


# ── Fallback builders ─────────────────────────────────────────────────────────

def _fallback_panel_states(
    panel_specs: list[dict],
    corrected_locs: dict[str, list[LocationSpan]],
    corrected_apps: dict[str, list[AppearanceSpan]],
    p1_timelines: dict[str, CharacterTimeline],
) -> dict[str, dict[str, PanelCharacterState]]:
    """
    Build panel states from corrected timelines WITHOUT a Pass 5 LLM call.
    Used when Pass 5 fails or is skipped.
    """
    def _loc_at(char: str, cid: int) -> LocationSpan | None:
        spans = corrected_locs.get(char) or []
        for sp in reversed(spans):
            fc = sp.from_clause
            tc = sp.to_clause
            if isinstance(tc, str):
                tc = 99999
            if fc <= cid <= tc:
                return sp
        # Fallback: last span before cid
        before = [s for s in spans if s.from_clause <= cid]
        return before[-1] if before else None

    def _app_at(char: str, cid: int) -> AppearanceSpan | None:
        spans = corrected_apps.get(char) or []
        for sp in reversed(spans):
            fc = sp.from_clause
            tc = sp.to_clause
            if isinstance(tc, str):
                tc = 99999
            if fc <= cid <= tc:
                return sp
        before = [s for s in spans if s.from_clause <= cid]
        return before[-1] if before else None

    def _p1_at(char: str, cid: int) -> CharacterMoment | None:
        tl = p1_timelines.get(char)
        if not tl:
            return None
        before = [m for m in tl.moments if m.clause_id <= cid]
        return before[-1] if before else None

    result: dict[str, dict[str, PanelCharacterState]] = {}
    for spec in panel_specs:
        pid   = spec.get("panel_id", "?")
        chars = spec.get("characters_present") or []
        cids  = spec.get("source_clause_ids") or [0]
        mid_cid = cids[len(cids) // 2] if cids else 0

        result[pid] = {}
        for ch in chars:
            loc  = _loc_at(ch, mid_cid)
            app  = _app_at(ch, mid_cid)
            p1m  = _p1_at(ch, mid_cid)

            macro  = loc.location_macro if loc else (p1m.location_macro if p1m else "unknown")
            micro  = loc.location_micro if loc else (p1m.location_micro if p1m else "")
            outfit = app.outfit if app else (p1m.outfit if p1m else "")
            form   = app.form if app else (p1m.physical_state if p1m else "normal")
            emo    = p1m.emotional_state if p1m else "neutral"
            action = p1m.action if p1m else ""
            conf   = min(loc.confidence if loc else 0.4,
                         app.confidence if app else 0.4)
            changed = (app.explicitly_stated and
                       app.change_trigger != "canonical_start") if app else False

            result[pid][ch] = PanelCharacterState(
                macro_env                 = macro,
                micro_env                 = micro,
                outfit                    = outfit,
                outfit_explicitly_changed = changed,
                emotional_state           = emo,
                physical_state            = form,
                action                    = action,
                confidence                = conf,
                source_pass               = 4,   # built from pass-4 data
            )
    return result


# ── Main class ────────────────────────────────────────────────────────────────

class ChapterReader:
    """
    Runs five sequential/parallel LLM passes over a chapter and produces
    an authoritative per-panel character-state map.
    """

    def __init__(
        self,
        openai_api_key: str,
        text_model: str = "gpt-5",
        strong_model: str | None = None,  # for passes 4+5; defaults to text_model
    ) -> None:
        self.api_key     = openai_api_key
        # gpt-5: more capable than gpt-4o AND costs ~half per token.
        # gpt-4o-mini is NOT sufficient — it misses subtle scene details
        # (e.g. character location transitions, washing-machine pass-through)
        # which then corrupt every downstream panel prompt.
        self.text_model  = (text_model or os.getenv("CHAPTER_READER_TEXT_MODEL") or "gpt-5").strip()
        self.strong_model= (strong_model or os.getenv("CHAPTER_READER_STRONG_MODEL") or self.text_model).strip()

    # ── Public entry ─────────────────────────────────────────────────────────

    async def read_chapter(
        self,
        chapter_text: str,
        clauses: list[dict],
        panel_specs: list[dict],
        bible: dict,
        chapter_number: int = 1,
        on_pass_done: Callable[[str], None] | None = None,
    ) -> ChapterReadResult:
        """
        Full five-pass chapter reading.  Returns ChapterReadResult with
        authoritative panel_states dict.
        """
        # Resolve character list from panel specs + bible
        characters = self._collect_characters(panel_specs, bible)
        if not characters:
            return self._empty_result()

        bible_summary  = _format_bible(bible, characters)
        chapter_fmt    = _format_chapter(clauses)
        char_list_str  = "\n".join(f"  - {c}" for c in characters)
        panel_list_str = _format_panel_list(panel_specs)

        print(f"[chapter_reader] Chapter {chapter_number}: "
              f"{len(clauses)} clauses, {len(panel_specs)} panels, "
              f"{len(characters)} characters → starting 5-pass read")

        def _notify(msg: str) -> None:
            if on_pass_done:
                try:
                    on_pass_done(msg)
                except Exception:
                    pass

        # ── Pass 1: Narrative extraction ──────────────────────────────────
        print("[chapter_reader] Pass 1 — narrative extraction …")
        _notify("Story reader Pass 1/5: extracting character moments…")
        p1_raw = await chat_json(
            openai_api_key = self.api_key,
            system = _PASS1_SYSTEM,
            user   = _PASS1_USER.format(
                chapter_text  = chapter_fmt,
                character_list= char_list_str,
                bible_summary = bible_summary,
            ),
            model       = self.text_model,
            timeout_s   = 90,
            max_attempts= 3,
        )
        p1_timelines = _parse_pass1(p1_raw)
        p1_json_str  = json.dumps({"characters": {
            k: {"moments": [vars(m) for m in v.moments]}
            for k, v in p1_timelines.items()
        }}, ensure_ascii=False, indent=2)
        print(f"[chapter_reader] Pass 1 done — "
              f"tracked {len(p1_timelines)} characters")

        # ── Pass 2 + 3: Location and Appearance (parallel) ────────────────
        print("[chapter_reader] Pass 2+3 — location & appearance (parallel) …")
        _notify("Story reader Pass 2+3/5: location & appearance timelines (parallel)…")
        p2_raw, p3_raw = await asyncio.gather(
            chat_json(
                openai_api_key = self.api_key,
                system  = _PASS2_SYSTEM,
                user    = _PASS2_USER.format(
                    chapter_text = chapter_fmt,
                    pass1_json   = p1_json_str,
                ),
                model       = self.text_model,
                timeout_s   = 90,
                max_attempts= 3,
            ),
            chat_json(
                openai_api_key = self.api_key,
                system  = _PASS3_SYSTEM,
                user    = _PASS3_USER.format(
                    chapter_text  = chapter_fmt,
                    bible_summary = bible_summary,
                    pass1_json    = p1_json_str,
                ),
                model       = self.text_model,
                timeout_s   = 90,
                max_attempts= 3,
            ),
        )
        p2_locs  = _parse_pass2(p2_raw)
        p3_apps  = _parse_pass3(p3_raw)
        print(f"[chapter_reader] Pass 2 done — "
              f"{sum(len(v) for v in p2_locs.values())} location spans")
        print(f"[chapter_reader] Pass 3 done — "
              f"{sum(len(v) for v in p3_apps.values())} appearance spans")

        # ── Pass 4: Consistency review ────────────────────────────────────
        print("[chapter_reader] Pass 4 — consistency review …")
        _notify("Story reader Pass 4/5: consistency review & corrections…")
        p4_raw = await chat_json(
            openai_api_key = self.api_key,
            system  = _PASS4_SYSTEM,
            user    = _PASS4_USER.format(
                chapter_text  = chapter_fmt,
                pass2_json    = json.dumps(p2_raw, ensure_ascii=False, indent=2),
                pass3_json    = json.dumps(p3_raw, ensure_ascii=False, indent=2),
                bible_summary = bible_summary,
            ),
            model       = self.strong_model,
            timeout_s   = 120,
            max_attempts= 3,
        )
        inconsistencies, corrected_locs, corrected_apps = _parse_pass4(p4_raw)
        # If pass 4 returned empty corrections, fall back to pass 2/3
        if not corrected_locs:
            corrected_locs = p2_locs
        if not corrected_apps:
            corrected_apps = p3_apps
        print(f"[chapter_reader] Pass 4 done — "
              f"{len(inconsistencies)} inconsistencies found")
        for iss in inconsistencies:
            print(f"  [{iss.severity.upper()}] {iss.itype}: {iss.description[:80]}")

        # ── Pass 5: Panel annotation ──────────────────────────────────────
        print("[chapter_reader] Pass 5 — panel annotation …")
        _notify(f"Story reader Pass 5/5: annotating {len(panel_specs)} panels…")
        corrected_locs_json = json.dumps(
            p4_raw.get("corrected_locations") or {}, ensure_ascii=False, indent=2
        )
        corrected_apps_json = json.dumps(
            p4_raw.get("corrected_appearances") or {}, ensure_ascii=False, indent=2
        )
        try:
            p5_raw = await chat_json(
                openai_api_key = self.api_key,
                system  = _PASS5_SYSTEM,
                user    = _PASS5_USER.format(
                    panel_list              = panel_list_str,
                    corrected_locations_json= corrected_locs_json,
                    corrected_appearances_json = corrected_apps_json,
                    bible_summary           = bible_summary,
                ),
                model       = self.strong_model,
                timeout_s   = 120,
                max_attempts= 3,
            )
            panel_states = _parse_pass5(p5_raw)
        except Exception as exc:
            print(f"[chapter_reader] Pass 5 LLM failed ({exc}), "
                  "falling back to timeline interpolation")
            panel_states = _fallback_panel_states(
                panel_specs, corrected_locs, corrected_apps, p1_timelines
            )
        print(f"[chapter_reader] Pass 5 done — "
              f"{len(panel_states)} panels annotated")

        # ── Assemble result ───────────────────────────────────────────────
        return ChapterReadResult(
            timelines          = p1_timelines,
            inconsistencies    = inconsistencies,
            panel_states       = panel_states,
            pass_summaries     = {
                1: f"{len(p1_timelines)} characters extracted",
                2: f"{sum(len(v) for v in p2_locs.values())} location spans",
                3: f"{sum(len(v) for v in p3_apps.values())} appearance spans",
                4: f"{len(inconsistencies)} inconsistencies found & corrected",
                5: f"{len(panel_states)} panels annotated",
            },
            characters_tracked = list(p1_timelines.keys()),
        )

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _collect_characters(
        self,
        panel_specs: list[dict],
        bible: dict,
    ) -> list[str]:
        """
        Build a deduplicated, sorted list of characters that appear in the chapter.
        Excludes object-like entities that can be mistaken for named cast.
        """
        chars_meta = bible.get("characters") or {}
        # Collect from panels
        names: set[str] = set()
        for spec in panel_specs:
            for c in (spec.get("characters_present") or []):
                names.add(c)
        # Filter to those that appear in the bible AND are person-like
        person_like: list[str] = []
        for n in sorted(names):
            meta = chars_meta.get(n) or {}
            gender = (meta.get("gender_presentation") or "").lower()
            # Skip objects / places / abstract entities
            if _is_object_entity(n, meta):
                continue
            person_like.append(n)
        return person_like

    @staticmethod
    def _empty_result() -> ChapterReadResult:
        return ChapterReadResult(
            timelines          = {},
            inconsistencies    = [],
            panel_states       = {},
            pass_summaries     = {},
            characters_tracked = [],
        )


def _is_object_entity(name: str, meta: dict) -> bool:
    """
    Return True for bible entries that are objects, places, or concepts
    rather than characters (e.g. "the washing machine", "a school", "a city").
    """
    nl = name.lower()
    if nl == "la lavatrice" and (meta.get("presence") or "").lower() == "active":
        return False
    object_keywords = (
        "lavatrice", "washing machine", "alfa romeo", "politecnico",
        "bovisa", "heineken", "genkidama", "berserk",
        "ritorno", "sacrificio", "impatto", "psiche", "albero",
    )
    if any(kw in nl for kw in object_keywords):
        return True
    # No gender → likely not a person character
    gender = (meta.get("gender_presentation") or "").strip().lower()
    if not gender:
        return True
    return False


# ── Public helpers ────────────────────────────────────────────────────────────

def get_state(
    result: ChapterReadResult,
    panel_id: str,
    character: str,
) -> PanelCharacterState | None:
    """
    Retrieve the authoritative state for a specific character at a specific panel.
    Returns None if not found.
    """
    if not result:
        return None
    panel = result.panel_states.get(panel_id) or {}
    return panel.get(character)


def inject_into_panel_spec(
    result: ChapterReadResult,
    spec: dict,
) -> dict:
    """
    Return an enriched COPY of spec with _reader_states set.
    The original spec is not mutated.
    """
    if not result:
        return spec
    pid = spec.get("panel_id", "")
    states = (result.panel_states or {}).get(pid)
    if not states:
        return spec
    enriched = dict(spec)
    enriched["_reader_states"] = {
        ch: {
            "macro_env":                 st.macro_env,
            "micro_env":                 st.micro_env,
            "outfit":                    st.outfit,
            "outfit_explicitly_changed": st.outfit_explicitly_changed,
            "emotional_state":           st.emotional_state,
            "physical_state":            st.physical_state,
            "action":                    st.action,
            "confidence":                st.confidence,
        }
        for ch, st in states.items()
    }
    return enriched
