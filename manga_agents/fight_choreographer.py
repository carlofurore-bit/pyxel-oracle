"""
Pyxel Oracle — FightChoreographer
===================================
Expands a fight scene (sequence of fight-type NarrativeBeats) into a
full visual choreography: shot order, camera angles, motion directives,
and per-panel prompt additions that make the fight look like it was
drawn by a professional action manga artist.

Reference aesthetic: Dragon Ball Z + Naruto + Hajime no Ippo —
  - Impact frames use ECU on fist/foot/face at moment of contact
  - Speed lines radiate FROM the point of impact
  - Shockwaves / dust / debris fly perpendicular to strike vector
  - Character expressions shift visibly: pre-strike focused, post-impact shocked/pained
  - Camera keeps cutting angle between panels to maintain spatial clarity
  - Every exchange has: SETUP → STRIKE → IMPACT → REACTION (1-4 panels)

Usage
-----
fc = FightChoreographer()
beat_sequence = fc.choreograph(fight_beats, attacker, defender)
# returns list of ChoreoBeat with camera_notes, action_directives, shot_type
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple

from manga_agents.scene_decomposer import BeatType, NarrativeBeat


# ── Camera angle vocabulary ───────────────────────────────────────────────────

class CameraAngle(str, Enum):
    FRONT        = "front"
    SIDE         = "side"
    BEHIND       = "behind_attacker"
    LOW_ANGLE    = "low_angle_looking_up"
    HIGH_ANGLE   = "high_angle_looking_down"
    DUTCH_LEFT   = "dutch_left_tilt"
    DUTCH_RIGHT  = "dutch_right_tilt"
    OVER_SHOULDER = "over_shoulder"
    IMPACT_POV   = "impact_pov"     # camera IS the impact point


# Alternating camera angles to prevent visual monotony in fights
_ANGLE_CYCLE: list[CameraAngle] = [
    CameraAngle.SIDE,
    CameraAngle.LOW_ANGLE,
    CameraAngle.DUTCH_LEFT,
    CameraAngle.OVER_SHOULDER,
    CameraAngle.FRONT,
    CameraAngle.DUTCH_RIGHT,
    CameraAngle.HIGH_ANGLE,
    CameraAngle.BEHIND,
]


# ── Aura / energy color conventions ──────────────────────────────────────────

def _aura_for(name: str) -> str:
    return "golden-white ki"


# ── Fight exchange templates ──────────────────────────────────────────────────

@dataclass
class ExchangeTemplate:
    """One punch/kick/dodge exchange mapped to N panels."""
    panel_shots:   list[str]           # shot types per panel
    camera_angles: list[CameraAngle]   # camera angle per panel
    directives:    list[str]           # action directive per panel
    sfx_hints:     list[str]           # SFX sound hint per panel ("", "CRACK!", "WHOOSH")


_EXCHANGE_TEMPLATES: list[ExchangeTemplate] = [
    # Template A: Strike → Impact (2 panels)
    ExchangeTemplate(
        panel_shots   = ["MLS", "CU"],
        camera_angles = [CameraAngle.SIDE, CameraAngle.IMPACT_POV],
        directives    = [
            "attacker winds up powerful strike; speed lines on arm; defender braces or is mid-dodge",
            "fist/foot makes contact; EXTREME CLOSE-UP on point of impact; shockwave rings radiate outward; "
            "deformation at contact point; flying droplets of sweat; motion blur on limb",
        ],
        sfx_hints=["WHOOSH!", "CRACK!!"],
    ),
    # Template B: Dodge → Counter (2 panels)
    ExchangeTemplate(
        panel_shots   = ["MS", "MS"],
        camera_angles = [CameraAngle.DUTCH_LEFT, CameraAngle.BEHIND],
        directives    = [
            "defender swerves at last instant; attacker's strike misses by centimeters; afterimage visible; "
            "defender's face: intense focus, sweat drop",
            "defender's counter-strike: shown from behind attacker; fist driving forward into frame; "
            "attacker's spine curved from impact; speed lines on counter",
        ],
        sfx_hints=["SWISH!", "SLAM!"],
    ),
    # Template C: Full 4-panel exchange (fight_open + exchange + impact + reaction)
    ExchangeTemplate(
        panel_shots   = ["LS", "MLS", "CU", "MCU"],
        camera_angles = [CameraAngle.FRONT, CameraAngle.SIDE,
                         CameraAngle.IMPACT_POV, CameraAngle.OVER_SHOULDER],
        directives    = [
            "wide establishing shot: both fighters visible at distance; tension lines between them; "
            "dust / debris particles hanging in air",
            "both fighters in mid-exchange; multiple speed-line layers; limbs blurred; "
            "trajectory arcs visible as faint motion ghost",
            "IMPACT FRAME: single limb in extreme close-up at moment of contact; radial speed lines fill frame; "
            "shockwave ripples; impact dust burst",
            "defeated/staggered fighter's face: shocked, pain, sweat; small secondary expression inset in corner",
        ],
        sfx_hints=["", "CRASH!", "BOOM!!", ""],
    ),
    # Template D: Power-up pause (2 panels)
    ExchangeTemplate(
        panel_shots   = ["LS", "ECU"],
        camera_angles = [CameraAngle.LOW_ANGLE, CameraAngle.FRONT],
        directives    = [
            "character standing amid swirling energy aura; camera from below showing figure looming large; "
            "ground cracking under feet; debris suspended; electricity crackling",
            "extreme close-up on eyes: focused, burning, resolute; aura light reflected in pupils; "
            "heavy shadow under brow",
        ],
        sfx_hints=["", ""],
    ),
]


# ── ChoreoBeat (output) ───────────────────────────────────────────────────────

@dataclass
class ChoreoBeat:
    """One panel in a choreographed fight sequence."""
    beat_id:        str
    source_beat:    NarrativeBeat
    shot_type:      str
    camera_angle:   CameraAngle
    layout_importance: str
    action_directive: str        # full action text for prompt
    camera_notes:    str
    sfx:             str         # suggested SFX text (empty = none)
    attacker:        str
    defender:        str
    emotion_attacker: str
    emotion_defender: str
    is_impact_frame: bool
    is_power_up:     bool


# ── FightChoreographer ────────────────────────────────────────────────────────

class FightChoreographer:
    """
    Receives a sequence of fight-type NarrativeBeats and returns a flat list
    of ChoreoBeat objects — each maps to one generated panel image.

    The choreographer:
    1. Identifies attacker / defender from characters_present
    2. Selects ExchangeTemplate based on fight beat type
    3. Varies camera angles deterministically across the sequence
    4. Injects aura colors, SFX, and motion directives
    """

    def __init__(self) -> None:
        self._angle_cycle = itertools.cycle(_ANGLE_CYCLE)
        self._template_cycle = itertools.cycle(range(len(_EXCHANGE_TEMPLATES)))

    def choreograph(
        self,
        beats:    list[NarrativeBeat],
        attacker: str = "",
        defender: str = "",
    ) -> list[ChoreoBeat]:
        """
        Main entry point.  Returns a list of ChoreoBeat, one per panel image.
        """
        if not beats:
            return []

        # Infer attacker / defender from first beat if not provided
        if not attacker and beats[0].characters_present:
            attacker = beats[0].characters_present[0]
        if not defender and len(beats[0].characters_present) > 1:
            defender = beats[0].characters_present[1]

        result: list[ChoreoBeat] = []
        for beat in beats:
            result.extend(self._expand_beat(beat, attacker, defender))
        return result

    def _expand_beat(
        self, beat: NarrativeBeat, attacker: str, defender: str
    ) -> list[ChoreoBeat]:
        bt = beat.beat_type

        if bt == BeatType.FIGHT_OPEN:
            return [self._open_shot(beat, attacker, defender)]

        if bt == BeatType.FIGHT_POWER_UP:
            tpl = _EXCHANGE_TEMPLATES[3]  # power-up template
            return self._apply_template(tpl, beat, attacker, defender)

        if bt == BeatType.FIGHT_IMPACT:
            # Always gets a 2-panel template: approach + impact frame
            tpl = _EXCHANGE_TEMPLATES[0]
            return self._apply_template(tpl, beat, attacker, defender, force_impact=True)

        if bt == BeatType.FIGHT_EXCHANGE:
            tpl_idx = next(self._template_cycle) % 2  # alternate A / B
            tpl = _EXCHANGE_TEMPLATES[tpl_idx]
            return self._apply_template(tpl, beat, attacker, defender)

        if bt == BeatType.FIGHT_REACTION:
            return [self._reaction_shot(beat, attacker, defender)]

        if bt == BeatType.FIGHT_PAUSE:
            return [self._pause_shot(beat, attacker, defender)]

        # Fallback: single panel MS
        return [self._fallback_panel(beat, attacker, defender)]

    # ── Individual panel constructors ──────────────────────────────────────────

    def _open_shot(self, beat: NarrativeBeat, attacker: str, defender: str
                   ) -> ChoreoBeat:
        aura_a = _aura_for(attacker)
        aura_d = _aura_for(defender)
        directive = (
            f"Wide establishing shot: {attacker} and {defender} face each other at battle distance. "
            f"{attacker}'s aura: {aura_a}. {defender}'s aura: {aura_d}. "
            "Tension lines between them. Ground cracked or debris around feet. "
            "Camera at eye level, slight low angle. Fighters' bodies angled slightly toward each other. "
            "Both faces: fierce, locked eyes, teeth bared or jaw set. "
            "Speed-line burst emanates from midpoint between fighters."
        )
        return ChoreoBeat(
            beat_id           = beat.beat_id + "_open",
            source_beat       = beat,
            shot_type         = "LS",
            camera_angle      = CameraAngle.FRONT,
            layout_importance = "wide",
            action_directive  = directive,
            camera_notes      = "low angle wide, fighters equidistant from center",
            sfx               = "",
            attacker          = attacker,
            defender          = defender,
            emotion_attacker  = "focused",
            emotion_defender  = "determined",
            is_impact_frame   = False,
            is_power_up       = False,
        )

    def _reaction_shot(self, beat: NarrativeBeat, attacker: str, defender: str
                       ) -> ChoreoBeat:
        angle = next(self._angle_cycle)
        victim = defender  # reaction is usually the one taking the hit
        directive = (
            f"MCU reaction shot: {victim} mid-recoil from impact. "
            "Head snapping back or torso twisting away from force direction. "
            "Shocked/pained expression: eyes wide, brow raised or furrowed tight, "
            "gritted teeth, sweat beads scattering. "
            "Impact aftermath: dust cloud behind them, hair blown by shockwave. "
            "If severe: small blood droplet at corner of mouth. "
            "Motion blur on body motion. Speed lines indicate direction of sent-flying movement."
        )
        return ChoreoBeat(
            beat_id           = beat.beat_id + "_rxn",
            source_beat       = beat,
            shot_type         = "MCU",
            camera_angle      = angle,
            layout_importance = "normal",
            action_directive  = directive,
            camera_notes      = "track the recoil; slight motion blur on subject",
            sfx               = "",
            attacker          = attacker,
            defender          = defender,
            emotion_attacker  = "furious",
            emotion_defender  = "shocked",
            is_impact_frame   = False,
            is_power_up       = False,
        )

    def _pause_shot(self, beat: NarrativeBeat, attacker: str, defender: str
                    ) -> ChoreoBeat:
        directive = (
            f"Both {attacker} and {defender} catching breath between exchanges. "
            "Mid-distance, both visible in frame. Torn clothing, bruises or dust. "
            "Forearms up in guard positions. Intense eye contact. Heavy breathing implied "
            "by slight open mouths, heaving chests. Aura still faintly visible. "
            "Quiet tension — the brief moment before the next explosion of violence."
        )
        return ChoreoBeat(
            beat_id           = beat.beat_id + "_pause",
            source_beat       = beat,
            shot_type         = "MS",
            camera_angle      = CameraAngle.SIDE,
            layout_importance = "small",
            action_directive  = directive,
            camera_notes      = "side profile, both fighters in frame",
            sfx               = "",
            attacker          = attacker,
            defender          = defender,
            emotion_attacker  = "focused",
            emotion_defender  = "focused",
            is_impact_frame   = False,
            is_power_up       = False,
        )

    def _fallback_panel(self, beat: NarrativeBeat, attacker: str, defender: str
                        ) -> ChoreoBeat:
        return ChoreoBeat(
            beat_id           = beat.beat_id + "_fb",
            source_beat       = beat,
            shot_type         = "MS",
            camera_angle      = next(self._angle_cycle),
            layout_importance = "normal",
            action_directive  = beat.action_desc,
            camera_notes      = beat.camera_notes,
            sfx               = "",
            attacker          = attacker,
            defender          = defender,
            emotion_attacker  = beat.emotion.value,
            emotion_defender  = beat.emotion.value,
            is_impact_frame   = False,
            is_power_up       = False,
        )

    def _apply_template(
        self,
        tpl:          ExchangeTemplate,
        beat:         NarrativeBeat,
        attacker:     str,
        defender:     str,
        force_impact: bool = False,
    ) -> list[ChoreoBeat]:
        panels: list[ChoreoBeat] = []
        aura_a = _aura_for(attacker)
        aura_d = _aura_for(defender)
        is_pu  = (beat.beat_type == BeatType.FIGHT_POWER_UP)

        for i, (shot, angle, directive, sfx) in enumerate(
            zip(tpl.panel_shots, tpl.camera_angles, tpl.directives, tpl.sfx_hints)
        ):
            # Inject character names and aura into directive
            d = (directive
                 .replace("attacker", attacker)
                 .replace("defender", defender)
                 .replace("character", attacker if i == 0 else defender))
            d = d + f" {attacker} aura: {aura_a}." if is_pu else d

            is_impact = ("impact" in directive.lower() or "IMPACT" in directive
                         or force_impact and i == len(tpl.panel_shots) - 1)

            importance = "wide" if (is_impact or (is_pu and i == 0)) else "normal"
            if beat.is_chapter_climax and i == 0:
                importance = "splash"

            panels.append(ChoreoBeat(
                beat_id           = f"{beat.beat_id}_t{i}",
                source_beat       = beat,
                shot_type         = shot,
                camera_angle      = angle,
                layout_importance = importance,
                action_directive  = d,
                camera_notes      = (
                    f"camera angle: {angle.value}; "
                    "no static poses — capture mid-motion"
                ),
                sfx               = sfx,
                attacker          = attacker,
                defender          = defender,
                emotion_attacker  = beat.emotion.value,
                emotion_defender  = "shocked" if is_impact else "determined",
                is_impact_frame   = is_impact,
                is_power_up       = is_pu,
            ))
            # Advance cycle so next exchange uses different angle
            next(self._angle_cycle)

        return panels


# ── Utility: extract fighters from a fight beat sequence ─────────────────────

def infer_fighters(beats: list[NarrativeBeat]) -> tuple[str, str]:
    """
    Returns (attacker, defender) inferred from the first fight beat with 2+ chars.
    Attacker = character who speaks most or is primary in first non-open beat.
    """
    for beat in beats:
        if len(beat.characters_present) >= 2:
            return beat.characters_present[0], beat.characters_present[1]
    if beats and beats[0].characters_present:
        return beats[0].characters_present[0], ""
    return "", ""
