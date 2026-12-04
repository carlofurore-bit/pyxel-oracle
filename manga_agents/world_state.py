"""
Pyxel Oracle — WorldState
=========================
Single source of truth for ALL mutable state across a chapter generation.

Nothing outside this module should directly mutate character or environment
state.  The planner calls `ws.apply_beat(beat)`, the prompt builder calls
`ws.get_panel_context(panel_idx, chars)`, and the continuity checker writes
corrections back via `ws.record_correction(char, correction)`.

Key guarantees
--------------
- A character's macro_env is *always* consistent with their micro_env.
- Corrections buffer deduplicated: no two semantically equivalent corrections
  ever coexist (keeps the most recent).
- Full snapshot / restore for flashback handling.
- Character form state (normal / powered_up / injured / transformed) tracks
  accumulation: injuries stack, forms override on upgrade.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# ── Constants ─────────────────────────────────────────────────────────────────

OUTSIDE_MICROS: frozenset[str] = frozenset({
    "city_exterior", "street", "park", "field", "outdoor", "parking",
    "garden", "rooftop", "alley", "courtyard", "forest", "jungle",
    "beach", "mountain", "road", "bridge",
})
INSIDE_MICROS: frozenset[str] = frozenset({
    "bedroom", "house_room", "house_interior", "school_interior",
    "room", "corridor", "kitchen", "living_room", "bathroom",
    "staircase", "gym", "lab", "office", "classroom", "hospital",
    "cave_interior", "basement",
})

MAX_CORRECTIONS_PER_CHAR = 15      # kept per character in buffer
MAX_HISTORY_SNAPSHOTS    = 30      # chapter-level WorldState history
MAX_ENV_HISTORY          = 15


# ── Enums ──────────────────────────────────────────────────────────────────────

class CharacterForm(str, Enum):
    NORMAL      = "normal"
    POWERED_UP  = "powered_up"
    TRANSFORMED = "transformed"
    INJURED     = "injured"
    EXHAUSTED   = "exhausted"
    DEAD        = "dead"
    FLASHBACK   = "flashback_version"


class Emotion(str, Enum):
    NEUTRAL      = "neutral"
    DETERMINED   = "determined"
    ANGRY        = "angry"
    FURIOUS      = "furious"          # above angry
    FEARFUL      = "fearful"
    SURPRISED    = "surprised"
    SHOCKED      = "shocked"          # above surprised
    SAD          = "sad"
    GRIEVING     = "grieving"
    HAPPY        = "happy"
    JOYFUL       = "joyful"
    SMUG         = "smug"
    CONTEMPTUOUS = "contemptuous"
    CONFUSED     = "confused"
    FOCUSED      = "focused"          # combat concentration
    DESPERATE    = "desperate"
    SINISTER     = "sinister"
    MANIC        = "manic"


class Lighting(str, Enum):
    DAYLIGHT       = "daylight"
    GOLDEN_HOUR    = "golden_hour"
    OVERCAST       = "overcast"
    NIGHT          = "night"
    NIGHT_CITY     = "night_city_glow"
    DIM_INDOOR     = "dim_indoor"
    BRIGHT_INDOOR  = "bright_indoor"
    MAGICAL        = "magical_glow"
    FIRE_LIT       = "fire_lit"
    OMINOUS        = "ominous_shadow"
    COMBAT_FLASH   = "combat_energy_flash"


# ── Data containers ────────────────────────────────────────────────────────────

@dataclass
class CharacterPhysicalState:
    """
    Everything about a character that can change during a chapter.
    The canonical_* fields come from the bible and NEVER change.
    """
    name: str

    # ── Canonical (immutable, from bible) ──────────────────────────────────
    canonical_hair:    str = ""
    canonical_eyes:    str = ""
    canonical_skin:    str = ""
    canonical_face:    str = ""
    canonical_gender:  str = ""
    canonical_age:     str = ""
    canonical_outfit:  str = ""
    canonical_build:   str = ""
    distinctive_features: str = ""

    # ── Mutable visual state ────────────────────────────────────────────────
    current_outfit:    str = ""           # overrides canonical when set
    current_form:      CharacterForm = CharacterForm.NORMAL
    injuries:          list[str] = field(default_factory=list)
    props_held:        list[str] = field(default_factory=list)
    aura_active:       str = ""           # "" | "blue" | "violet" | "red+green" …
    hair_current:      str = ""           # override for transformations (e.g. goes white)
    power_level:       float = 1.0        # 0.0–10.0, informational for prompt

    # ── Spatial state ───────────────────────────────────────────────────────
    macro_env:         str = "inside"
    micro_env:         str = "house_room"
    last_seen_panel:   int = -1

    # ── Emotional state ─────────────────────────────────────────────────────
    emotion:           Emotion = Emotion.NEUTRAL
    emotion_intensity: float = 0.3        # 0.0–1.0

    # ── Internal ────────────────────────────────────────────────────────────
    _state_source_clause: int = field(default=-1, repr=False)
    _corrections: list[str] = field(default_factory=list, repr=False)

    # ── Helpers ─────────────────────────────────────────────────────────────

    def snapshot(self) -> dict:
        d = copy.deepcopy(self.__dict__)
        d["current_form"] = self.current_form.value
        d["emotion"]      = self.emotion.value
        return d

    @classmethod
    def restore(cls, snap: dict) -> "CharacterPhysicalState":
        s = cls(name=snap["name"])
        for k, v in snap.items():
            if k == "current_form":
                object.__setattr__(s, k, CharacterForm(v))
            elif k == "emotion":
                object.__setattr__(s, k, Emotion(v))
            else:
                try:
                    object.__setattr__(s, k, v)
                except AttributeError:
                    pass
        return s

    @property
    def effective_outfit(self) -> str:
        return self.current_outfit or self.canonical_outfit

    @property
    def effective_hair(self) -> str:
        return self.hair_current or self.canonical_hair

    def add_correction(self, correction: str) -> None:
        """Add a continuity correction, deduplicating semantically similar ones."""
        norm = _normalise_correction(correction)
        existing_norms = [_normalise_correction(c) for c in self._corrections]
        # Replace if same key topic, else append
        for i, en in enumerate(existing_norms):
            if _corrections_same_topic(norm, en):
                self._corrections[i] = correction
                return
        self._corrections.append(correction)
        if len(self._corrections) > MAX_CORRECTIONS_PER_CHAR:
            self._corrections = self._corrections[-MAX_CORRECTIONS_PER_CHAR:]

    def get_corrections(self, n: int = 6) -> list[str]:
        return self._corrections[-n:]

    def to_prompt_block(self) -> str:
        """Compact single-line identity block for prompt assembly."""
        parts = []
        if self.canonical_gender:  parts.append(f"gender={self.canonical_gender}")
        if self.canonical_age:     parts.append(f"age={self.canonical_age}")
        if self.canonical_skin:    parts.append(f"skin={self.canonical_skin}")
        if self.effective_hair:    parts.append(f"hair={self.effective_hair}")
        if self.canonical_eyes:    parts.append(f"eyes={self.canonical_eyes}")
        if self.effective_outfit:  parts.append(f"outfit={self.effective_outfit[:60]}")
        if self.distinctive_features: parts.append(f"features={self.distinctive_features[:50]}")
        if self.current_form != CharacterForm.NORMAL:
            parts.append(f"FORM={self.current_form.value}")
        if self.aura_active:       parts.append(f"aura={self.aura_active}")
        if self.injuries:          parts.append(f"injuries={','.join(self.injuries[:3])}")
        if self.props_held:        parts.append(f"holding={','.join(self.props_held[:2])}")
        return f"{self.name}: " + " | ".join(parts)


@dataclass
class EnvironmentState:
    """Full environment descriptor — transitions must be explicit."""
    macro:           str = "inside"     # "inside" | "outside"
    micro:           str = "house_room"
    lighting:        Lighting = Lighting.DIM_INDOOR
    time_of_day:     str = "night"      # morning / afternoon / evening / night
    weather:         str = "clear"      # clear / rain / blood_rain / snow / storm …
    special_fx:      list[str] = field(default_factory=list)   # fire / smoke / aura / bees …
    atmosphere:      str = "calm"       # calm / tense / chaotic / mystical / ominous …
    history:         list[dict] = field(default_factory=list)

    def snapshot(self) -> dict:
        d = copy.deepcopy(self.__dict__)
        d["lighting"] = self.lighting.value
        return d

    @classmethod
    def restore(cls, snap: dict) -> "EnvironmentState":
        e = cls()
        for k, v in snap.items():
            if k == "lighting":
                object.__setattr__(e, k, Lighting(v))
            elif k == "history":
                pass  # don't restore history
            else:
                try:
                    object.__setattr__(e, k, v)
                except AttributeError:
                    pass
        return e

    def transition_to(self, macro: str, micro: str, reason: str = "") -> None:
        """
        Validated transition.  Clamps micro to be consistent with macro,
        records history, updates lighting heuristics.
        """
        self.history.append(self.snapshot())
        self.history = self.history[-MAX_ENV_HISTORY:]

        self.macro = macro
        self.micro = _clamp_micro(macro, micro)
        self._update_lighting()

    def soft_update(self, *, weather: str | None = None,
                    special_fx: list[str] | None = None,
                    atmosphere: str | None = None) -> None:
        if weather is not None:    self.weather = weather
        if special_fx is not None: self.special_fx = special_fx
        if atmosphere is not None: self.atmosphere = atmosphere

    def _update_lighting(self) -> None:
        """Infer lighting from macro/time/weather heuristics."""
        if self.macro == "outside":
            if self.time_of_day == "night":
                self.lighting = Lighting.NIGHT_CITY if "city" in self.micro else Lighting.NIGHT
            elif self.time_of_day in ("morning", "afternoon"):
                self.lighting = Lighting.DAYLIGHT
            else:
                self.lighting = Lighting.GOLDEN_HOUR
        else:  # inside
            self.lighting = Lighting.DIM_INDOOR

    def to_prompt_block(self) -> str:
        parts = [
            f"location={self.macro}/{self.micro}",
            f"lighting={self.lighting.value}",
            f"time={self.time_of_day}",
        ]
        if self.weather != "clear":
            parts.append(f"weather={self.weather}")
        if self.special_fx:
            parts.append(f"special_fx={'+'.join(self.special_fx)}")
        if self.atmosphere != "calm":
            parts.append(f"atmosphere={self.atmosphere}")
        return "  ".join(parts)


# ── PanelContext: what the PromptBuilder receives ──────────────────────────────

@dataclass
class PanelContext:
    """
    Immutable snapshot of WorldState for a single panel.
    Passed to PromptBuilder — it never mutates WorldState.
    """
    panel_idx:           int
    panel_id:            str
    characters:          dict[str, CharacterPhysicalState]   # name → state snapshot
    environment:         EnvironmentState
    emotion_dominant:    Emotion
    emotion_intensity:   float
    emotion_transition:  str    # e.g. "anger→grief"
    beat_type:           str    # from BeatType enum value
    action:              str
    shot_type:           str
    layout_importance:   str
    dialog:              list[dict]
    caption:             str
    sfx:                 list[str]
    camera_notes:        str
    corrections:         dict[str, list[str]]   # char_name → last N corrections
    is_flashback:        bool
    flashback_label:     str    # e.g. "2 years ago"
    available_sheets:    set[str]
    chapter_palette:     str = ""   # locked color grounding for the chapter


# ── WorldState ─────────────────────────────────────────────────────────────────

class WorldState:
    """
    The single mutable object that tracks ALL chapter state.

    Lifecycle
    ---------
    1. `WorldState.from_bible(bible)` — initialise at chapter start
    2. For every beat: `ws.apply_beat_mutations(mutations)` — state advances
    3. For every panel: `ws.get_panel_context(...)` — returns immutable snapshot
    4. After generation: `ws.record_correction(char, correction)`
    5. Flashbacks: `ws.push_flashback_snapshot()` / `ws.pop_flashback_snapshot()`
    """

    def __init__(self) -> None:
        self.characters: dict[str, CharacterPhysicalState] = {}
        self.environment: EnvironmentState = EnvironmentState()
        self.panel_counter: int = 0
        self.chapter_number: int = 1
        self._history: list[dict] = []
        self._flashback_stack: list[dict] = []
        self.available_sheets: set[str] = set()
        # Chapter-level color palette — set once at chapter start, never changes.
        # Injected into every panel prompt for visual cohesion (prevents "photo collage").
        self.chapter_palette: str = ""

    # ── Factory ──────────────────────────────────────────────────────────────

    def derive_chapter_palette(self, chapter_text: str = "") -> None:
        """
        Derive a locked chapter color palette from the opening scene's
        environment (lighting, weather, time) and lock it for all panels.
        Called once after the first few mutations are applied.
        """
        env = self.environment
        txt_low = chapter_text.lower()

        # Detect dominant conditions from text + current env state
        has_blood_rain  = "blood_rain" in env.special_fx or "sangue" in txt_low
        has_fire        = "fire" in env.special_fx or "incendio" in txt_low or "fiamm" in txt_low
        has_purple_sky  = "purple_sky" in env.special_fx or "viola" in txt_low
        has_bee_swarm   = "bee_swarm" in env.special_fx or "apette" in txt_low or "sciame" in txt_low
        is_night        = env.time_of_day in ("night", "late_night") or "notte" in txt_low
        is_indoor       = env.macro == "inside"

        if has_blood_rain and has_purple_sky:
            self.chapter_palette = (
                "CHAPTER PALETTE LOCK — apply to ALL panels: "
                "deep violet-black sky (#0a0014), "
                "crimson blood-rain highlights (#8b0000 to #cc1111), "
                "warm orange fire-glow rim lighting, "
                "heavy shadows with single harsh light source. "
                "This palette is MANDATORY and must remain consistent across every panel."
            )
        elif has_fire and is_night:
            self.chapter_palette = (
                "CHAPTER PALETTE LOCK — apply to ALL panels: "
                "dark night blues and blacks (#050510), "
                "warm orange-amber fire lighting from below/side, "
                "deep red ember glow on surfaces, "
                "cool blue moonlight contrast fills. "
                "This palette is MANDATORY and must remain consistent across every panel."
            )
        elif is_night and is_indoor:
            self.chapter_palette = (
                "CHAPTER PALETTE LOCK — apply to ALL panels: "
                "dim warm interior lamp light (#f0c060 tones), "
                "deep shadow pools in corners, "
                "cool night blue from window, "
                "intimate low-key chiaroscuro lighting. "
                "This palette is MANDATORY and must remain consistent across every panel."
            )
        elif is_night:
            self.chapter_palette = (
                "CHAPTER PALETTE LOCK — apply to ALL panels: "
                "cool night blues (#0a0a1e to #1a1a3a), "
                "silver moonlight highlights, deep shadows, "
                "occasional warm artificial light pockets. "
                "This palette is MANDATORY and must remain consistent across every panel."
            )
        else:
            # Daytime default — derive from atmosphere
            atm = env.atmosphere
            if atm in ("ominous", "tense"):
                self.chapter_palette = (
                    "CHAPTER PALETTE LOCK — apply to ALL panels: "
                    "overcast desaturated daylight, heavy grey-green shadows, "
                    "oppressive flat lighting, no bright highlights. "
                    "This palette is MANDATORY and must remain consistent across every panel."
                )
            else:
                self.chapter_palette = (
                    "CHAPTER PALETTE LOCK — apply to ALL panels: "
                    "bright naturalistic daylight, warm sunlit highlights, "
                    "clean crisp shadows, vivid saturated colors. "
                    "This palette is MANDATORY and must remain consistent across every panel."
                )

    @classmethod
    def from_bible(cls, bible: dict) -> "WorldState":
        ws = cls()
        for name, meta in (bible.get("characters") or {}).items():
            cps = CharacterPhysicalState(name=name)
            cps.canonical_hair   = meta.get("hair", "")
            cps.canonical_eyes   = meta.get("eyes", "")
            cps.canonical_skin   = meta.get("skin", "")
            cps.canonical_gender = meta.get("gender_presentation", "")
            cps.canonical_age    = meta.get("age_appearance", "")
            cps.canonical_outfit = meta.get("signature_outfit", "")
            cps.canonical_build  = meta.get("build", "")
            cps.canonical_face   = meta.get("face_description", "")
            cps.distinctive_features = meta.get("distinctive_features", "")
            cps.current_outfit   = ""  # blank → use canonical
            cps.macro_env        = "inside"
            cps.micro_env        = "house_room"
            ws.characters[name] = cps
        # seed aliases
        for primary, meta in (bible.get("characters") or {}).items():
            for alias in (meta or {}).get("aliases") or []:
                if alias and alias not in ws.characters:
                    ws.characters[alias] = ws.characters[primary]
        return ws

    # ── State mutations ───────────────────────────────────────────────────────

    def relocate_character(self, name: str, macro: str, micro: str,
                           clause_id: int = -1) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        cps.macro_env = macro
        cps.micro_env = _clamp_micro(macro, micro)
        cps._state_source_clause = clause_id

    def set_character_form(self, name: str, form: CharacterForm | str,
                           aura: str = "", power_level: float | None = None) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        if isinstance(form, str):
            try:
                form = CharacterForm(form)
            except ValueError:
                form = CharacterForm.NORMAL
        cps.current_form = form
        if aura:
            cps.aura_active = aura
        if power_level is not None:
            cps.power_level = power_level

    def add_injury(self, name: str, injury: str) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        if injury not in cps.injuries:
            cps.injuries.append(injury)
        if cps.current_form == CharacterForm.NORMAL:
            cps.current_form = CharacterForm.INJURED

    def set_outfit(self, name: str, outfit: str) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        cps.current_outfit = outfit

    def give_prop(self, name: str, prop: str) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        if prop not in cps.props_held:
            cps.props_held.append(prop)

    def remove_prop(self, name: str, prop: str) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        cps.props_held = [p for p in cps.props_held if p != prop]

    def set_emotion(self, name: str, emotion: Emotion | str,
                    intensity: float = 0.5) -> None:
        cps = self._get_char(name)
        if cps is None:
            return
        if isinstance(emotion, str):
            try:
                emotion = Emotion(emotion)
            except ValueError:
                emotion = Emotion.NEUTRAL
        cps.emotion = emotion
        cps.emotion_intensity = max(0.0, min(1.0, intensity))

    def update_environment(self, macro: str, micro: str, reason: str = "") -> None:
        self.environment.transition_to(macro, micro, reason)

    def update_env_fx(self, *, weather: str | None = None,
                      special_fx: list[str] | None = None,
                      atmosphere: str | None = None) -> None:
        self.environment.soft_update(
            weather=weather, special_fx=special_fx, atmosphere=atmosphere
        )

    def record_correction(self, char_name: str, correction: str) -> None:
        cps = self._get_char(char_name)
        if cps is None:
            return
        cps.add_correction(correction)

    # ── Snapshot / Restore (flashback support) ────────────────────────────────

    def snapshot(self) -> dict:
        return {
            "characters":   {n: c.snapshot() for n, c in self.characters.items()},
            "environment":  self.environment.snapshot(),
            "panel_counter": self.panel_counter,
        }

    def restore(self, snap: dict) -> None:
        for name, csnap in (snap.get("characters") or {}).items():
            if name in self.characters:
                self.characters[name] = CharacterPhysicalState.restore(csnap)
        self.environment = EnvironmentState.restore(snap.get("environment") or {})
        self.panel_counter = snap.get("panel_counter", self.panel_counter)

    def push_flashback_snapshot(self) -> None:
        self._flashback_stack.append(self.snapshot())

    def pop_flashback_snapshot(self) -> None:
        if self._flashback_stack:
            self.restore(self._flashback_stack.pop())

    # ── History ───────────────────────────────────────────────────────────────

    def checkpoint(self) -> None:
        """Store a full checkpoint (called before each panel generation)."""
        self._history.append(self.snapshot())
        self._history = self._history[-MAX_HISTORY_SNAPSHOTS:]

    # ── Panel context production ───────────────────────────────────────────────

    def get_panel_context(
        self,
        panel_spec: dict,
        chars_present: list[str],
        beat_type: str,
        emotion_dominant: Emotion,
        emotion_intensity: float,
        emotion_transition: str = "",
        available_sheets: set[str] | None = None,
    ) -> PanelContext:
        """
        Build an immutable PanelContext from current WorldState + panel spec.
        Advances panel_counter.
        """
        self.panel_counter += 1

        char_snapshots: dict[str, CharacterPhysicalState] = {}
        corrections: dict[str, list[str]] = {}
        for name in chars_present:
            cps = self._get_char(name)
            if cps is None:
                continue
            snap_dict = cps.snapshot()
            char_snapshots[name] = CharacterPhysicalState.restore(snap_dict)
            cps.last_seen_panel = self.panel_counter
            corrections[name] = cps.get_corrections(6)

        env_snap = EnvironmentState.restore(self.environment.snapshot())

        return PanelContext(
            panel_idx          = self.panel_counter,
            panel_id           = panel_spec.get("panel_id", f"p{self.panel_counter:03d}"),
            characters         = char_snapshots,
            environment        = env_snap,
            emotion_dominant   = emotion_dominant,
            emotion_intensity  = emotion_intensity,
            emotion_transition = emotion_transition,
            beat_type          = beat_type,
            action             = panel_spec.get("action", ""),
            shot_type          = panel_spec.get("shot_type", "MS"),
            layout_importance  = panel_spec.get("layout_importance", "normal"),
            dialog             = panel_spec.get("dialog", []),
            caption            = panel_spec.get("caption", ""),
            sfx                = panel_spec.get("sfx", []),
            camera_notes       = panel_spec.get("camera_notes", ""),
            corrections        = corrections,
            is_flashback       = bool(panel_spec.get("is_flashback")),
            flashback_label    = panel_spec.get("flashback_label", ""),
            available_sheets   = available_sheets or self.available_sheets,
            chapter_palette    = self.chapter_palette,
        )

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _get_char(self, name: str) -> CharacterPhysicalState | None:
        if name in self.characters:
            return self.characters[name]
        # try normalised key
        nk = _name_key(name)
        for k, v in self.characters.items():
            if _name_key(k) == nk:
                return v
        return None


# ── StateMutation — what a beat tells WorldState to do ───────────────────────

@dataclass
class StateMutation:
    """
    Represents a single change to WorldState derived from a narrative beat.
    The SceneDecomposer produces these; WorldState.apply_mutations() consumes.
    """
    kind: str   # "relocate" | "form" | "injury" | "outfit" | "prop_add" |
                # "prop_remove" | "emotion" | "env_transition" | "env_fx"

    # For character mutations
    character: str = ""

    # For relocate / env_transition
    macro: str = ""
    micro: str = ""

    # For form
    form:  str = ""
    aura:  str = ""
    power_level: float | None = None

    # For injury
    injury: str = ""

    # For outfit
    outfit: str = ""

    # For prop
    prop: str = ""

    # For emotion
    emotion: str = ""
    intensity: float = 0.5

    # For env_fx
    weather:     str | None = None
    special_fx:  list[str] | None = None
    atmosphere:  str | None = None

    def apply(self, ws: WorldState) -> None:
        k = self.kind
        if k == "relocate":
            ws.relocate_character(self.character, self.macro, self.micro)
        elif k == "form":
            ws.set_character_form(self.character, self.form, self.aura, self.power_level)
        elif k == "injury":
            ws.add_injury(self.character, self.injury)
        elif k == "outfit":
            ws.set_outfit(self.character, self.outfit)
        elif k == "prop_add":
            ws.give_prop(self.character, self.prop)
        elif k == "prop_remove":
            ws.remove_prop(self.character, self.prop)
        elif k == "emotion":
            ws.set_emotion(self.character, self.emotion, self.intensity)
        elif k == "env_transition":
            ws.update_environment(self.macro, self.micro)
        elif k == "env_fx":
            ws.update_env_fx(weather=self.weather,
                             special_fx=self.special_fx,
                             atmosphere=self.atmosphere)


def apply_mutations(ws: WorldState, mutations: list[StateMutation]) -> None:
    for m in mutations:
        m.apply(ws)


# ── Pure helpers ──────────────────────────────────────────────────────────────

def _clamp_micro(macro: str, micro: str) -> str:
    m  = macro.strip().lower()
    mi = micro.strip().lower()
    if m == "inside"  and mi in OUTSIDE_MICROS: return "house_room"
    if m == "outside" and mi in INSIDE_MICROS:  return "city_exterior"
    return micro or ("house_room" if m == "inside" else "city_exterior")


def _name_key(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


_TOPIC_KEYWORDS: dict[str, list[str]] = {
    "hair":    ["hair", "capell"],
    "eyes":    ["eye", "occh"],
    "outfit":  ["outfit", "wear", "indoss", "cloth", "hoodie", "shirt", "jacket"],
    "gender":  ["gender", "male", "female", "uomo", "donna"],
    "skin":    ["skin", "pelle", "complexion"],
    "face":    ["face", "jaw", "nose", "viso", "faccia"],
    "aura":    ["aura", "glow", "energy", "power"],
    "injury":  ["injur", "wound", "blood", "scar"],
}


def _normalise_correction(c: str) -> str:
    return re.sub(r"\s+", " ", c.lower().strip())[:120]


def _corrections_same_topic(a: str, b: str) -> bool:
    for keywords in _TOPIC_KEYWORDS.values():
        if any(k in a for k in keywords) and any(k in b for k in keywords):
            return True
    return False
