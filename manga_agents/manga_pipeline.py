"""
Pyxel Oracle — MangaPipeline
==============================
High-level orchestrator that wires all new components together.

Pipeline flow
-------------
source text
    │
    ▼
manga_planner.parse_text_to_clauses()   ← unchanged NLP extraction
    │
    ▼
SceneDecomposer.decompose()             ← typed NarrativeBeats with emotion
    │
    ▼
FightChoreographer.choreograph()        ← expands fight beats into panel sequences
    │
    ▼ (per beat)
WorldState.apply_mutations()            ← state advances (relocate, outfit, form …)
WorldState.get_panel_context()          ← immutable PanelContext snapshot
    │
    ▼
PanelGeometry.group_panels_into_pages() ← diverse layout selection
    │
    ▼ (per panel)
PromptBuilder.build_from_context()      ← full WorldState-aware prompt
PanelDirector.generate_panel_artwork()  ← image generation
ContinuityChecker.check_panel_and_update_world() ← corrections → WorldState
    │
    ▼
PageCompositor.compose_manga_page()     ← final page assembly + bubbles

Usage
-----
# From manga_router or test scripts:
pipeline = MangaPipeline(bible, openai_key, style="manga", tier="standard")
pages = await pipeline.generate_chapter(clauses, chapter_number=1)
"""

from __future__ import annotations

import asyncio
import io
import os
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image

from manga_agents.world_state import (
    WorldState, PanelContext, StateMutation,
    Emotion, CharacterForm, apply_mutations,
)
from manga_agents.scene_decomposer import (
    SceneDecomposer, NarrativeBeat, BeatType,
)
from manga_agents.fight_choreographer import (
    FightChoreographer, ChoreoBeat, infer_fighters,
)
from manga_agents.panel_geometry import (
    group_panels_into_pages, PageSpec, PageEnergy,
    get_image_size,
)
from manga_agents.prompt_builder import build_from_context
from manga_agents.panel_director import generate_panel_artwork, manga_panel_rendering_enabled
from manga_agents.continuity_checker import (
    check_panel_and_update_world, should_check, ContinuityResult,
)
from manga_agents.page_compositor import compose_manga_page
from manga_agents.bubble_engine import add_bubbles_to_panel
from manga_agents.chapter_reader import (
    ChapterReader, ChapterReadResult,
)


# ── GeneratedPanel ────────────────────────────────────────────────────────────

@dataclass
class GeneratedPanel:
    panel_id:       str
    panel_spec:     dict         # the panel dict fed to the generator
    ctx:            PanelContext
    artwork_bytes:  bytes | None  # None = placeholder
    continuity:     ContinuityResult | None
    prompt_used:    str
    attempt_count:  int
    is_placeholder: bool = False


# ── MangaPipeline ─────────────────────────────────────────────────────────────

class MangaPipeline:
    """
    Stateful pipeline for one chapter generation.
    A new instance should be created per chapter.
    """

    def __init__(
        self,
        bible:                 dict,
        openai_api_key:        str,
        style:                 str = "manga",
        tier:                  str = "standard",
        color_mode:            str = "color",
        character_sheets:      dict[str, bytes] | None = None,
        location_sheets:       dict[str, bytes] | None = None,
        on_panel_done:         Callable[[GeneratedPanel], None] | None = None,
        on_page_done:          Callable[[PageSpec, int], None] | None = None,
        on_phase:              Callable[[str], None] | None = None,
        enable_chapter_reader: bool = True,
        reader_model:          str | None = None,
    ) -> None:
        self.bible           = bible
        self.api_key         = openai_api_key
        self.style           = style
        self.tier            = tier
        self.color_mode      = color_mode
        self.on_panel_done   = on_panel_done
        self.on_page_done    = on_page_done
        self.on_phase        = on_phase   # called with human-readable phase string

        # Core state
        self.ws              = WorldState.from_bible(bible)
        self.ws.available_sheets = set((character_sheets or {}).keys())
        self._char_sheets    = character_sheets or {}
        self._loc_sheets     = location_sheets or {}

        # Components
        self._decomposer     = SceneDecomposer(bible)
        self._choreographer  = FightChoreographer()

        # AI chapter reader — multi-pass LLM tracker
        # Default: gpt-5 — more capable than gpt-4o at half the cost.
        # gpt-4o-mini is explicitly NOT suitable: it drops subtle scene
        # details (location transitions, outfit states) that corrupt every
        # downstream panel prompt.  Override via env CHAPTER_READER_TEXT_MODEL.
        resolved_reader_model = (reader_model or os.getenv("CHAPTER_READER_TEXT_MODEL") or "gpt-5").strip()
        self._reader: ChapterReader | None = (
            ChapterReader(openai_api_key, text_model=resolved_reader_model)
            if enable_chapter_reader else None
        )
        self._reader_result: ChapterReadResult | None = None

    # ── Main entry point ───────────────────────────────────────────────────────

    async def generate_chapter(
        self,
        clauses:        list[dict],
        chapter_number: int = 1,
    ) -> list[PageSpec]:
        """
        Full chapter generation.  Returns list of PageSpec (each with
        panel specs enriched with artwork_bytes).
        """
        self.ws.chapter_number = chapter_number

        # 0. Derive chapter-level color palette lock from source text
        #    (done once before any generation so ALL panels share the same palette)
        chapter_text = " ".join(c.get("clause_text") or "" for c in clauses[:30])
        # Apply env mutations from first few clauses so lighting/weather is seeded
        from manga_agents.scene_decomposer import extract_mutations
        for c in clauses[:8]:
            muts = extract_mutations(c, set(self.ws.characters.keys()))
            apply_mutations(self.ws, muts)
        self.ws.derive_chapter_palette(chapter_text)

        # 1. Decompose clauses into typed beats
        beats = self._decomposer.decompose(clauses)

        # 2. Expand fight sequences
        panel_specs = self._beats_to_panel_specs(beats)

        # 2.5. AI Chapter Reader — multi-pass LLM read that builds an
        #      authoritative per-panel character state timeline.
        #      Runs BEFORE page layout so every panel has verified states.
        #      Hard cap: 8 minutes total (gpt-5 × 5 passes should complete in ~5min).
        #      On timeout or any failure, falls back to rule-based tracking silently.
        if self._reader:
            _n_panels = len(panel_specs)
            _n_clauses = len(clauses)
            self._notify_phase(
                f"AI story reader: analysing {_n_clauses} clauses / "
                f"{_n_panels} panels (5-pass, this takes ~2–5 min)…"
            )
            try:
                self._reader_result = await asyncio.wait_for(
                    self._reader.read_chapter(
                        chapter_text = " ".join(
                            c.get("clause_text") or "" for c in clauses
                        ),
                        clauses      = clauses,
                        panel_specs  = panel_specs,
                        bible        = self.bible,
                        chapter_number = chapter_number,
                        on_pass_done   = self._notify_phase,
                    ),
                    timeout = 480,  # 8 min hard cap
                )
                _n = len(self._reader_result.inconsistencies)
                self._notify_phase(
                    f"AI story reader done — {_n} inconsistencies corrected. "
                    "Starting panel generation…"
                )
                print(f"[manga_pipeline] ChapterReader complete — "
                      f"{_n} inconsistencies found and corrected")
            except asyncio.TimeoutError:
                print("[manga_pipeline] ChapterReader timed out (>8 min) "
                      "— continuing with rule-based tracking")
                self._notify_phase("Story reader timed out — using rule-based tracking…")
                self._reader_result = None
            except Exception as _e:
                print(f"[manga_pipeline] ChapterReader failed: {_e!s:.120} "
                      "— continuing with rule-based tracking only")
                self._notify_phase("Story reader failed — using rule-based tracking…")
                self._reader_result = None

        # 3. Group into pages with diverse layouts
        pages = group_panels_into_pages(
            panel_specs, style=self.style
        )

        # 4. Generate per page (skipped when MANGA_GENERATE_PANELS is not enabled)
        if not manga_panel_rendering_enabled():
            return pages
        for page_idx, page in enumerate(pages):
            await self._generate_page(page, page_idx)

        return pages

    # ── Phase notification helper ─────────────────────────────────────────────

    def _notify_phase(self, msg: str) -> None:
        """Fire on_phase callback if registered (used by router for progress display)."""
        if self.on_phase:
            try:
                self.on_phase(msg)
            except Exception:
                pass

    # ── Beat → panel spec conversion ─────────────────────────────────────────

    def _beats_to_panel_specs(self, beats: list[NarrativeBeat]) -> list[dict]:
        """
        Convert NarrativeBeats (with potential fight expansion) to panel dicts
        that carry WorldState-derived metadata.  Also applies all StateMutations.
        """
        panel_specs: list[dict] = []
        panel_idx = 0

        # Group consecutive fight beats for choreographer
        i = 0
        while i < len(beats):
            beat = beats[i]

            # ── Fight sequence group ─────────────────────────────────────────
            if beat.beat_type.value.startswith("fight_"):
                fight_group = [beat]
                j = i + 1
                while j < len(beats) and beats[j].beat_type.value.startswith("fight_"):
                    fight_group.append(beats[j])
                    j += 1

                attacker, defender = infer_fighters(fight_group)
                choreo = self._choreographer.choreograph(fight_group, attacker, defender)

                for cb in choreo:
                    # Apply mutations from source beat
                    apply_mutations(self.ws, cb.source_beat.mutations)
                    spec = self._choreo_beat_to_spec(cb, panel_idx, chapter=self.ws.chapter_number)
                    panel_specs.append(spec)
                    panel_idx += 1

                i = j
                continue

            # ── Non-fight beat ────────────────────────────────────────────────
            # Apply mutations
            apply_mutations(self.ws, beat.mutations)

            # Handle flashback state
            if beat.beat_type == BeatType.FLASHBACK_START:
                self.ws.push_flashback_snapshot()
            elif beat.beat_type == BeatType.FLASHBACK_END:
                self.ws.pop_flashback_snapshot()

            spec = self._beat_to_spec(beat, panel_idx, chapter=self.ws.chapter_number)
            panel_specs.append(spec)
            panel_idx += 1
            i += 1

        return panel_specs

    def _beat_to_spec(self, beat: NarrativeBeat, idx: int, chapter: int) -> dict:
        return {
            "panel_id":         f"ch{chapter:02d}_p{idx:03d}",
            "beat_type":        beat.beat_type.value,
            "characters_present": beat.characters_present,
            "shot_type":        beat.shot_type,
            "layout_importance": beat.layout_importance,
            "action":           beat.action_desc,
            "dialog":           _beat_to_dialog(beat),
            "caption":          _beat_to_caption(beat),
            "sfx":              [],
            "camera_notes":     beat.camera_notes,
            "emotion_dominant": beat.emotion.value,
            "emotion_intensity": beat.emotion_intensity,
            "emotion_transition": beat.emotion_transition,
            "is_flashback":     beat.is_flashback,
            "flashback_label":  beat.flashback_label,
            "is_chapter_climax": beat.is_chapter_climax,
            "source_scene_id":  beat.scene_id,
            "source_clause_ids": beat.clause_ids,
            # WorldState snapshot at this moment
            "_ws_snapshot":     self.ws.snapshot(),
        }

    def _choreo_beat_to_spec(self, cb: ChoreoBeat, idx: int, chapter: int) -> dict:
        src = cb.source_beat
        return {
            "panel_id":          f"ch{chapter:02d}_p{idx:03d}",
            "beat_type":         src.beat_type.value,
            "characters_present": src.characters_present,
            "shot_type":         cb.shot_type,
            "layout_importance": cb.layout_importance,
            "action":            cb.action_directive,
            "dialog":            _beat_to_dialog(src),
            "caption":           None,
            "sfx":               [cb.sfx] if cb.sfx else [],
            "camera_notes":      cb.camera_notes,
            "emotion_dominant":  cb.emotion_attacker,
            "emotion_intensity": src.emotion_intensity,
            "emotion_transition": "",
            "is_flashback":      src.is_flashback,
            "flashback_label":   src.flashback_label,
            "is_chapter_climax": src.is_chapter_climax,
            "source_scene_id":   src.scene_id,
            "source_clause_ids": src.clause_ids,
            "_is_impact_frame":  cb.is_impact_frame,
            "_is_power_up":      cb.is_power_up,
            "_attacker":         cb.attacker,
            "_defender":         cb.defender,
            "_ws_snapshot":      self.ws.snapshot(),
        }

    # ── Page generation ───────────────────────────────────────────────────────

    async def _generate_page(self, page: PageSpec, page_idx: int = 0) -> None:
        for spec in page.panel_specs:
            panel_idx = self.ws.panel_counter + 1  # will be incremented in get_panel_context
            gp = await self._generate_single_panel(spec, panel_idx)
            if gp and gp.artwork_bytes and not gp.is_placeholder:
                spec["_artwork_bytes"] = gp.artwork_bytes
            else:
                spec["_artwork_bytes"] = _make_placeholder(spec)
        if self.on_page_done:
            self.on_page_done(page, page_idx)

    def _apply_reader_states(self, spec: dict) -> None:
        """
        Overwrite WorldState character data with the LLM-verified states
        from ChapterReader for the specific panel `spec`.
        Called AFTER ws.restore(ws_snap) but BEFORE ws.get_panel_context().

        Only fields with sufficient confidence are applied:
        - Location (macro + micro): confidence ≥ 0.50
        - Explicit outfit change:   confidence ≥ 0.60
        - Physical form:            any confidence (injured/transformed are rare)
        """
        if not self._reader_result:
            return
        pid    = spec.get("panel_id", "")
        states = self._reader_result.panel_states.get(pid) or {}
        if not states:
            return

        alias_map: dict[str, str] = {}
        for canon, meta in (self.bible.get("characters") or {}).items():
            for al in (meta or {}).get("aliases") or []:
                alias_map[al.lower()] = canon

        for raw_name, st in states.items():
            # Resolve alias → canonical name
            canon = alias_map.get(raw_name.lower(), raw_name)
            if canon not in self.ws.characters:
                continue
            cps = self.ws.characters[canon]

            # ── Location override ────────────────────────────────────────
            if st.macro_env in ("inside", "outside") and st.confidence >= 0.50:
                cps.macro_env = st.macro_env
                if st.micro_env:
                    cps.micro_env = st.micro_env

            # ── Outfit override (only when story explicitly changed it) ──
            if (
                st.outfit_explicitly_changed
                and st.outfit
                and st.outfit.lower() not in ("canonical", "unchanged", "")
                and st.confidence >= 0.60
            ):
                cps.current_outfit = st.outfit

            # ── Physical form override ───────────────────────────────────
            _form_map = {
                "injured":     CharacterForm.INJURED,
                "transformed": CharacterForm.TRANSFORMED,
                "power_up":    CharacterForm.POWERED_UP,
                "exhausted":   CharacterForm.EXHAUSTED,
            }
            if st.physical_state in _form_map:
                cps.current_form = _form_map[st.physical_state]

    async def _generate_single_panel(
        self, spec: dict, panel_idx: int
    ) -> GeneratedPanel | None:
        # Restore WorldState to snapshot stored at beat-compilation time
        ws_snap = spec.get("_ws_snapshot")
        if ws_snap:
            self.ws.restore(ws_snap)

        # Apply AI-reader-verified character states (overrides rule-based tracking)
        self._apply_reader_states(spec)

        # Build PanelContext
        emotion_str = spec.get("emotion_dominant", "neutral")
        try:
            emotion = Emotion(emotion_str)
        except ValueError:
            emotion = Emotion.NEUTRAL

        ctx = self.ws.get_panel_context(
            panel_spec        = spec,
            chars_present     = spec.get("characters_present") or [],
            beat_type         = spec.get("beat_type") or "action",
            emotion_dominant  = emotion,
            emotion_intensity = float(spec.get("emotion_intensity") or 0.5),
            emotion_transition= spec.get("emotion_transition") or "",
            available_sheets  = self.ws.available_sheets,
        )

        # Collect reader-verified states for this panel (passed to prompt builder)
        _reader_states: dict | None = None
        if self._reader_result:
            pid = spec.get("panel_id", "")
            _reader_states = (self._reader_result.panel_states or {}).get(pid)

        # Build prompt — reader_states enriches environment + character blocks
        positive, negative = build_from_context(
            ctx, self.style, self.color_mode, reader_states=_reader_states
        )
        size_str, _, _ = get_image_size(
            ctx.shot_type, ctx.layout_importance, self.style
        )
        corrections_buffer: list[str] = []
        for corr_list in (ctx.corrections or {}).values():
            if not corr_list:
                continue
            for c in corr_list:
                if c and c not in corrections_buffer:
                    corrections_buffer.append(c)

        # Generate — pass the WorldState-aware prompt directly so chapter palette,
        # mutations, corrections, and canonical appearance stabilizers actually
        # reach the image model (the legacy shim inside generate_panel_artwork
        # would otherwise rebuild from the raw bible and lose all of this).
        artwork_bytes = None
        attempt_count = 0
        try:
            artwork_bytes = await generate_panel_artwork(
                panel              = spec,
                bible              = self.bible,
                style              = self.style,
                tier               = self.tier,
                openai_api_key     = self.api_key,
                character_sheets   = self._char_sheets,
                location_sheets    = self._loc_sheets,
                color_mode         = self.color_mode,
                corrections_buffer = corrections_buffer,
                prompt_override    = positive,
            )
            attempt_count = 1
        except Exception as e:
            print(f"[manga_pipeline] Panel {spec.get('panel_id')} failed: "
                  f"{type(e).__name__}: {str(e)[:120]}")

        if artwork_bytes is None:
            gp = GeneratedPanel(
                panel_id      = spec.get("panel_id", "?"),
                panel_spec    = spec,
                ctx           = ctx,
                artwork_bytes = None,
                continuity    = None,
                prompt_used   = positive,
                attempt_count = 0,
                is_placeholder= True,
            )
            if self.on_panel_done:
                self.on_panel_done(gp)
            return gp

        # Continuity check
        continuity = None
        is_important = spec.get("layout_importance") in ("splash", "wide")
        if should_check(panel_idx, self.tier, is_important):
            try:
                continuity = await check_panel_and_update_world(
                    artwork_bytes, ctx, self.ws, self.api_key, self.tier
                )
                # If major/critical issue, regenerate and RE-CHECK up to 3 total attempts.
                while continuity and continuity.needs_regeneration and attempt_count < 3:
                    print(
                        f"[manga_pipeline] Continuity {continuity.severity} on "
                        f"{spec.get('panel_id')} — regenerating with corrections"
                    )
                    for c in continuity.all_corrections():
                        if c and c not in corrections_buffer:
                            corrections_buffer.append(c)
                    # Re-build prompt with accumulated corrections baked in
                    positive2, _ = build_from_context(
                        ctx, self.style, self.color_mode,
                        reader_states=_reader_states
                    )
                    try:
                        artwork_bytes = await generate_panel_artwork(
                            panel              = spec,
                            bible              = self.bible,
                            style              = self.style,
                            tier               = self.tier,
                            openai_api_key     = self.api_key,
                            character_sheets   = self._char_sheets,
                            color_mode         = self.color_mode,
                            corrections_buffer = corrections_buffer,
                            prompt_override    = positive2,
                        )
                        attempt_count += 1
                    except Exception:
                        break
                    continuity = await check_panel_and_update_world(
                        artwork_bytes, ctx, self.ws, self.api_key, self.tier
                    )
            except Exception as e:
                print(f"[manga_pipeline] Continuity check failed: {str(e)[:80]}")

        gp = GeneratedPanel(
            panel_id      = spec.get("panel_id", "?"),
            panel_spec    = spec,
            ctx           = ctx,
            artwork_bytes = artwork_bytes,
            continuity    = continuity,
            prompt_used   = positive,
            attempt_count = attempt_count,
        )
        if self.on_panel_done:
            self.on_panel_done(gp)
        return gp


# ── Helpers ───────────────────────────────────────────────────────────────────

def _beat_to_dialog(beat: NarrativeBeat) -> list[dict]:
    if not beat.spoken_text or not beat.speaker:
        return []
    return [{
        "character": beat.speaker,
        "type":      beat.dialog_type,
        "text":      beat.spoken_text,
    }]


def _beat_to_caption(beat: NarrativeBeat) -> str | None:
    if beat.beat_type == BeatType.NARRATION:
        return beat.source_text[:200]
    if beat.is_flashback and beat.flashback_label:
        return beat.flashback_label
    return None


def _make_placeholder(spec: dict) -> bytes:
    """Dark-tinted placeholder with panel_id text burned in."""
    w, h = 800, 1000
    img = Image.new("RGB", (w, h), (30, 30, 50))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()
