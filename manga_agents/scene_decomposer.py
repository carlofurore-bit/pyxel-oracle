"""
Pyxel Oracle — SceneDecomposer
===============================
Converts raw clause-level data from manga_planner into typed NarrativeBeats,
each annotated with:
  - BeatType (dialog / action / fight / transition / revelation / cutaway …)
  - Emotion extracted from text keywords + context
  - StateMutations WorldState should apply before this beat
  - Layout hints (shot_type, panel_expansion, importance weight)

This module is PURE (no API calls). It works entirely from the clause dicts
produced by manga_planner.parse_text_to_clauses().

Design goals
------------
- Emotion is DERIVED from source text, never hardcoded to "neutral"
- Fight beats are expanded into proper multi-panel sequences
- Flashback beats bookend with FLASHBACK_START / FLASHBACK_END
- Thought / reaction beats get close-up / MCU shot recommendations
- Establishing / environment-only beats get ELS / LS
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterator

from manga_agents.world_state import (
    CharacterForm, Emotion, StateMutation,
    INSIDE_MICROS, OUTSIDE_MICROS,
)


# ── BeatType ──────────────────────────────────────────────────────────────────

class BeatType(str, Enum):
    NARRATION         = "narration"
    DIALOG            = "dialog"
    THOUGHT           = "thought"
    ACTION            = "action"
    FIGHT_OPEN        = "fight_open"        # fighters face off, establishing shot
    FIGHT_EXCHANGE    = "fight_exchange"    # single strike/block moment
    FIGHT_IMPACT      = "fight_impact"      # landing blow / impact frame
    FIGHT_REACTION    = "fight_reaction"    # injured character recoils / falls
    FIGHT_POWER_UP    = "fight_power_up"    # aura flare / transformation
    FIGHT_PAUSE       = "fight_pause"       # moment of stillness between exchanges
    TRANSITION        = "transition"        # character moves between locations
    ENVIRONMENTAL     = "environmental"     # setting-only establishing beat
    CUTAWAY           = "cutaway"           # cut to different location/character
    REVELATION        = "revelation"        # plot reveal / character reveal
    FLASHBACK_START   = "flashback_start"
    FLASHBACK_END     = "flashback_end"
    REACTION          = "reaction"          # emotional reaction close-up
    COMEDY            = "comedy"            # comedic beat, lighter tone


# ── Emotion extraction ────────────────────────────────────────────────────────
# keyword_sets: dict[Emotion → (italian_keywords, english_keywords, intensity_default)]
#
# NOTE: atmospheric / narrator text should also score emotions.
# e.g. "pioggia di sangue" → fearful, "sciame di api" → ominous/sinister,
# "cielo violaceo pulsante" → fearful.  We treat these as SCENE emotion (tone),
# not just character facial expression.

_EMOTION_RULES: list[tuple[Emotion, float, list[str]]] = [
    # (emotion, base_intensity, keywords)
    (Emotion.FURIOUS,      0.95, ["furia", "rabbia cieca", "folle di rabbia", "furia cieca",
                                   "berserk", "berserker", "rage", "furious"]),
    (Emotion.ANGRY,        0.75, ["arrabbiato", "incazzato", "irritato", "aggressivo", "strinse",
                                   "pugni", "grido", "gridò", "urlò", "anger", "angry", "furious",
                                   "rage", "snap", "clench", "barked"]),
    (Emotion.MANIC,        0.90, ["risata demoniaca", "rideva", "maniaca", "riso sinistro",
                                   "risata inquietante", "cackle", "maniac", "manic laughter",
                                   "insane laugh"]),
    (Emotion.SINISTER,     0.80, ["sorriso sinistro", "ghigno", "malizioso", "beffardo",
                                   "oscuro", "malevolo", "malvagio", "sinister", "evil grin",
                                   "smirk", "malice", "dark smile", "wicked"]),
    (Emotion.SHOCKED,      0.85, ["scioccato", "sbalordito", "non credeva", "incredulo",
                                   "rimase di sasso", "shocked", "disbelief", "stunned",
                                   "jaw dropped", "eyes wide"]),
    (Emotion.SURPRISED,    0.65, ["sorpreso", "sorpresa", "stupito", "improvvisamente",
                                   "all'improvviso", "surprised", "sudden", "startled"]),
    (Emotion.FEARFUL,      0.70, ["paura", "terrore", "spavento", "orrore", "brivido",
                                   "indietreggiò", "fear", "terror", "horror", "frightened",
                                   "dread", "shudder", "pale"]),
    (Emotion.DESPERATE,    0.80, ["disperazione", "disperato", "senza speranza", "non c'è via",
                                   "tutto perduto", "desperate", "despair", "hopeless", "no way out"]),
    (Emotion.GRIEVING,     0.80, ["lacrime", "piangeva", "singhiozzo", "lutto", "perdita",
                                   "grief", "tears", "crying", "sob", "mourning", "weeping"]),
    (Emotion.SAD,          0.55, ["triste", "dispiaciuto", "malinconico", "sad", "sorrow",
                                   "melancholy", "downcast", "dejected"]),
    (Emotion.DETERMINED,   0.70, ["determinato", "risoluto", "deciso", "sereno", "concentrato",
                                   "occhi fissi", "determined", "resolved", "focused", "steely",
                                   "resolve", "will", "grit"]),
    (Emotion.FOCUSED,      0.65, ["concentrazione", "attenzione", "occhi fissi", "fissò",
                                   "focus", "concentration", "intent gaze", "stare"]),
    (Emotion.JOYFUL,       0.75, ["felice", "gioioso", "esultava", "festeggiava", "joyful",
                                   "elated", "celebrating", "triumphant", "jubilant"]),
    (Emotion.HAPPY,        0.60, ["sorrideva", "sorriso", "rideva", "contento", "felice",
                                   "smile", "grin", "happy", "pleased", "cheerful"]),
    (Emotion.SMUG,         0.70, ["sarcastico", "ironico", "canzonatorio", "sarcastic",
                                   "smug", "condescending", "sneer", "taunting"]),
    (Emotion.CONTEMPTUOUS, 0.70, ["disprezzo", "scherno", "sdegno", "disdain",
                                   "contempt", "scorn", "sneer"]),
    (Emotion.CONFUSED,     0.45, ["confuso", "perplesso", "non capiva", "confused",
                                   "puzzled", "bewildered", "uncertain"]),
    # ── Atmospheric / scene-tone rules (no character required) ──────────────
    # These fire on narrator / environmental text to give panels their mood.
    (Emotion.FEARFUL,      0.60, ["sangue dal cielo", "pioggia di sangue", "liquido rosso",
                                   "blood from sky", "blood rain", "blood fell",
                                   "gocce rosse", "cielo annerito"]),
    (Emotion.SINISTER,     0.65, ["apette danzavano", "sciame di api", "bee swarm",
                                   "vortice minaccioso", "ronzio assordante",
                                   "presenz", "oscura", "malevola", "malvagio",
                                   "disturbing presence", "evil", "ominous"]),
    (Emotion.SHOCKED,      0.60, ["disturbante", "sconvolgente", "disturbing", "horrifying",
                                   "bagliore rossastro", "cielo pulsava", "sky pulsed"]),
    (Emotion.SINISTER,     0.55, ["sfumature violacee", "cielo viola", "purple sky",
                                   "sky turned black", "sky became", "soprannaturale",
                                   "supernatural", "pulsava come se fosse vivo"]),
    (Emotion.DETERMINED,   0.50, ["senza esitazione", "senza pensarci", "sbalzò in piedi",
                                   "without hesitation", "immediately", "instinct"]),
    # ── Physical action / urgency ────────────────────────────────────────────
    # Common Italian action verbs that carry implicit emotional tone
    (Emotion.DETERMINED,   0.50, ["balzò", "scattò", "si lanciò", "si alzò di scatto",
                                   "si preparò", "prese posizione", "si irrigidì",
                                   "strinse i denti", "si fece forza", "si rialzò",
                                   "non cedette", "resistette", "tenne duro",
                                   "charged", "lunged", "sprinted", "braced"]),
    (Emotion.ANGRY,        0.60, ["strinse i pugni", "aggrottò le sopracciglia",
                                   "clenched his fist", "clenched her fist",
                                   "fists tightened", "jaw tightened", "jaw clenched",
                                   "serrò i denti", "sbatté", "scaraventò", "ruppe"]),
    (Emotion.SHOCKED,      0.65, ["spalancò gli occhi", "si fermò di colpo",
                                   "rimase immobile", "non riusciva a credere",
                                   "froze", "stared in disbelief", "went pale",
                                   "non ci credeva", "sbigottito", "atterrito"]),
    (Emotion.FEARFUL,      0.55, ["ansimava", "respirava a fatica", "il cuore batteva",
                                   "sentì un brivido", "pelle d'oca", "tremare",
                                   "tremò", "si voltò di scatto", "sudore freddo",
                                   "gasped", "heart pounding", "cold sweat", "trembling"]),
    (Emotion.FOCUSED,      0.55, ["puntò", "avvertì", "percepì", "analizzò",
                                   "studiò", "osservò attentamente", "calcolò",
                                   "occhi stretti", "scrutò", "si concentrò",
                                   "narrowed his eyes", "narrowed her eyes",
                                   "scanned", "calculated", "assessed"]),
    (Emotion.DESPERATE,    0.65, ["non riusciva", "era troppo lento", "era troppo tardi",
                                   "non ce la faceva", "stava cedendo",
                                   "too slow", "too late", "couldn't", "no strength"]),
    (Emotion.JOYFUL,       0.60, ["vittoria", "ce la fece", "riuscì", "trionfò",
                                   "esultò", "applaudì", "gridò di gioia",
                                   "victory", "succeeded", "made it", "triumph"]),
    (Emotion.SAD,          0.50, ["sospirò", "abbassò la testa", "si voltò",
                                   "sighed", "looked away", "turned away",
                                   "chinò il capo", "scrollò le spalle"]),
    (Emotion.SMUG,         0.60, ["rise tra sé", "sorrise tra sé", "aveva previsto",
                                   "esattamente come previsto", "lo sapeva",
                                   "smirked to himself", "just as planned", "as expected"]),
    (Emotion.CONTEMPTUOUS, 0.55, ["non lo considerava", "era inferiore",
                                   "non vale", "spazzatura", "beneath me",
                                   "pathetic", "worthless", "insignificant"]),
    (Emotion.MANIC,        0.70, ["continuò a ridere", "rise senza fermarsi",
                                   "kept laughing", "couldn't stop laughing",
                                   "hysteric", "istericamente"]),
]

def classify_emotion(text: str, speaker: str = "") -> tuple[Emotion, float]:
    """
    Rule-based emotion classifier from source text.
    Returns (Emotion, intensity 0.0-1.0).
    Best match wins; ties broken by intensity.
    """
    low = (text or "").lower()
    best_emotion  = Emotion.NEUTRAL
    best_intensity = 0.0
    best_weight   = 0

    for emotion, base_intensity, keywords in _EMOTION_RULES:
        score = 0
        for kw in keywords:
            if kw in low:
                score += 1 + len(kw) // 4   # longer keywords score higher
        if score > best_weight:
            best_weight   = score
            best_emotion  = emotion
            best_intensity = min(1.0, base_intensity + score * 0.05)

    # Dialog-specific boost: exclamation marks / CAPS
    if "!" in text:
        best_intensity = min(1.0, best_intensity + 0.1)
    if text != text.lower() and sum(1 for c in text if c.isupper()) > 4:
        best_intensity = min(1.0, best_intensity + 0.1)

    return best_emotion, best_intensity


# ── Shot heuristics ────────────────────────────────────────────────────────────

def suggest_shot(beat_type: BeatType, emotion: Emotion, emotion_intensity: float,
                 n_chars: int, is_flashback: bool = False) -> str:
    """Return a shot-type string appropriate for this beat."""
    if beat_type == BeatType.ENVIRONMENTAL:
        return "ELS" if not is_flashback else "LS"
    if beat_type == BeatType.FIGHT_OPEN:
        return "LS"
    if beat_type == BeatType.FIGHT_EXCHANGE:
        return "MLS" if n_chars > 1 else "MS"
    if beat_type == BeatType.FIGHT_IMPACT:
        return "CU"
    if beat_type == BeatType.FIGHT_REACTION:
        return "MCU"
    if beat_type == BeatType.FIGHT_POWER_UP:
        return "LS"
    if beat_type == BeatType.FIGHT_PAUSE:
        return "MS"
    if beat_type in (BeatType.REACTION, BeatType.REVELATION):
        if emotion_intensity > 0.7:
            return "ECU"
        return "CU"
    if beat_type == BeatType.THOUGHT:
        return "MCU"
    if beat_type == BeatType.DIALOG:
        if n_chars > 2:
            return "LS"
        if n_chars == 2:
            return "OTS"
        return "MCU"
    if beat_type == BeatType.TRANSITION:
        return "MLS"
    if beat_type == BeatType.CUTAWAY:
        return "LS"
    if beat_type == BeatType.FLASHBACK_START:
        return "ELS"
    # default action
    if emotion_intensity > 0.8:
        return "DUTCH"
    return "MS"


def suggest_importance(beat_type: BeatType, emotion_intensity: float,
                        is_chapter_climax: bool = False) -> str:
    if is_chapter_climax:
        return "splash"
    if beat_type in (BeatType.FIGHT_OPEN, BeatType.FIGHT_POWER_UP,
                     BeatType.REVELATION, BeatType.FLASHBACK_START):
        return "wide" if emotion_intensity > 0.6 else "normal"
    if beat_type == BeatType.FIGHT_IMPACT and emotion_intensity > 0.8:
        return "wide"
    if beat_type in (BeatType.FIGHT_REACTION, BeatType.REACTION):
        return "normal"
    if beat_type == BeatType.ENVIRONMENTAL:
        return "small"
    return "normal"


# ── Mutation extraction ────────────────────────────────────────────────────────

# Italian / English keywords for transition detection
_EXIT_KW = frozenset([
    "uscì", "uscire", "uscì di casa", "aprì la porta di casa",
    "aprì la porta e uscì", "aprì la porta", "lasciò", "andò via",
    "si diresse verso l'uscita", "varcò la soglia", "uscendo",
    "exit", "left", "went outside", "stepped out", "walked out",
    "opened the door and left", "headed outside",
])
_ENTER_KW = frozenset([
    "entrò", "rientrò", "aprì la porta", "entrar", "tornò a casa",
    "rientrò in casa", "varcò la soglia", "entrando",
    "entered", "came inside", "walked in", "stepped in", "came home",
])
# Proximity-following keywords: character B is wherever character A is
_FOLLOW_KW = frozenset([
    "dietro di lui", "dietro di lei", "al suo fianco", "accanto a lui",
    "accanto a lei", "lo seguì", "la seguì", "seguendolo", "seguendola",
    "lo raggiunse fuori", "la raggiunse fuori", "behind him", "behind her",
    "beside him", "beside her", "followed him", "followed her",
])
_OUTFIT_KW = frozenset(["si cambia", "indossa", "mette", "cambia outfit",
                         "puts on", "wears", "changes into", "dressed in"])
_INJURY_KW = frozenset(["colpito", "ferito", "sangue", "dolore", "livido",
                         "bruciore", "sanguina", "frattura",
                         "hit", "hurt", "wounded", "bleeding", "injured", "struck"])
_POWERUP_KW = frozenset(["aura", "trasformazione", "trasform", "si trasform",
                          "potere", "energia", "powered", "transformed", "power up",
                          "ki", "power level", "livello di potere"])
_LETTER_KW  = frozenset(["lettera", "busta", "documento", "letter", "envelope",
                          "document", "note", "scroll"])
_BLOOD_RAIN = frozenset(["sangue dal cielo", "pioggia di sangue",
                          "blood rain", "blood fell from the sky"])
_BEE_KW     = frozenset(["api", "apette", "sciame", "bees", "swarm", "bee"])


def extract_mutations(clause: dict, known_chars: set[str]) -> list[StateMutation]:
    """Extract StateMutations implied by a single clause."""
    mutations: list[StateMutation] = []
    txt = (clause.get("clause_text") or "").lower()
    chars = [c for c in (clause.get("characters") or []) if c in known_chars]

    # ── Relocation ──────────────────────────────────────────────────────────
    transition = (clause.get("transition_event") or "").strip()
    gate       = (clause.get("transition_gate_decision") or "").strip().lower()
    mv         = (clause.get("movement_intent") or "neutral").strip().lower()
    micro_hint = (clause.get("micro_env") or clause.get("location_hint") or "").strip()

    # ── Determine which characters actually perform the movement ────────────
    # "ignoring Name while passing the washing machine" — Name is mentioned
    # but is NOT the one moving. Only apply relocation to the mover(s).
    # Heuristic: if only one char has an explicit exit/enter verb near their
    # name, that char is the mover; others are bystanders.
    is_exit  = any(k in txt for k in _EXIT_KW)
    is_enter = any(k in txt for k in _ENTER_KW)

    if gate == "accepted_relocation" and mv == "relocate" and transition:
        for ch in chars:
            if transition in ("exit_to_outside", "exit"):
                mutations.append(StateMutation(kind="relocate", character=ch,
                                               macro="outside", micro="city_exterior"))
            elif transition in ("enter_inside", "enter"):
                mutations.append(StateMutation(kind="relocate", character=ch,
                                               macro="inside",
                                               micro=micro_hint or "house_room"))
    elif is_exit or is_enter:
        # local keyword fallback — only relocate chars whose name appears
        # in a 60-char window around the exit/enter keyword
        for ch in chars:
            ch_low = ch.lower()
            if is_exit:
                # Check if this char's name is close to an exit keyword
                mover = False
                for kw in _EXIT_KW:
                    if kw in txt:
                        kw_idx = txt.find(kw)
                        window = txt[max(0, kw_idx - 80): kw_idx + 80]
                        if ch_low in window:
                            mover = True
                            break
                # If only one char total, assume they are the mover
                if mover or len(chars) == 1:
                    mutations.append(StateMutation(kind="relocate", character=ch,
                                                   macro="outside", micro="city_exterior"))
            elif is_enter:
                for kw in _ENTER_KW:
                    if kw in txt:
                        kw_idx = txt.find(kw)
                        window = txt[max(0, kw_idx - 80): kw_idx + 80]
                        if ch_low in window or len(chars) == 1:
                            mutations.append(StateMutation(kind="relocate", character=ch,
                                                           macro="inside",
                                                           micro=micro_hint or "house_room"))
                            break

    # ── Proximity-following co-relocation ─────────────────────────────────
    # "Behind him, Name heard..." -> Name is at the same location as the
    # person she is following (inferred from context as outside)
    if any(k in txt for k in _FOLLOW_KW):
        # All chars in this clause are co-located with whoever they follow.
        # We infer outdoor location if the clause has outdoor env tags or
        # "fuori"/"outside" in the wider sentence text.
        sentence_txt = (clause.get("sentence_text") or clause.get("clause_text") or "").lower()
        is_outdoor_context = any(k in sentence_txt for k in (
            "fuori", "outside", "strada", "city", "all'esterno", "cielo",
            "aperto", "intemperie",
        ))
        if is_outdoor_context:
            for ch in chars:
                mutations.append(StateMutation(kind="relocate", character=ch,
                                               macro="outside", micro="city_exterior"))

    # ── Environment FX ──────────────────────────────────────────────────────
    fx: list[str] = []
    if any(k in txt for k in _BLOOD_RAIN):
        fx.append("blood_rain")
        mutations.append(StateMutation(kind="env_fx", weather="blood_rain",
                                       special_fx=fx, atmosphere="ominous"))
    if any(k in txt for k in _BEE_KW):
        fx.append("bee_swarm")
        mutations.append(StateMutation(kind="env_fx", special_fx=fx))
    if "incendio" in txt or "fiamm" in txt or "fire" in txt or "flames" in txt:
        fx.append("fire")
        mutations.append(StateMutation(kind="env_fx", special_fx=fx,
                                       atmosphere="tense"))
    if "cielo viola" in txt or "purple sky" in txt or "sky turned" in txt:
        mutations.append(StateMutation(kind="env_fx", atmosphere="ominous",
                                       special_fx=["purple_sky"]))

    # ── Outfit change ────────────────────────────────────────────────────────
    if any(k in txt for k in _OUTFIT_KW):
        outfit_desc = (clause.get("clause_text") or "")[:120]
        for ch in chars:
            mutations.append(StateMutation(kind="outfit", character=ch,
                                           outfit=outfit_desc))

    # ── Injury ───────────────────────────────────────────────────────────────
    if any(k in txt for k in _INJURY_KW):
        for ch in chars:
            # only the character receiving the blow, not the attacker
            if ch.lower() in txt.split("colpì")[-1][:40] if "colpì" in txt else True:
                mutations.append(StateMutation(kind="injury", character=ch,
                                               injury="hit"))

    # ── Power-up ─────────────────────────────────────────────────────────────
    if any(k in txt for k in _POWERUP_KW):
        for ch in chars:
            mutations.append(StateMutation(kind="form", character=ch,
                                           form=CharacterForm.POWERED_UP.value,
                                           aura=_infer_aura(txt)))

    # ── Props ────────────────────────────────────────────────────────────────
    raw = clause.get("clause_text") or ""
    if any(k in raw.lower() for k in _LETTER_KW):
        for ch in chars:
            if "porse" in raw.lower() or "diede" in raw.lower() or "gave" in raw.lower():
                mutations.append(StateMutation(kind="prop_add", character=ch,
                                               prop="letter"))
            if "apri" in raw.lower() or "opened" in raw.lower():
                mutations.append(StateMutation(kind="prop_add", character=ch,
                                               prop="opened_letter"))

    return mutations


def _infer_aura(txt: str) -> str:
    if "violacea" in txt or "viola" in txt or "purple" in txt:  return "violet"
    if "verde" in txt or "green" in txt:                        return "green"
    if "blue" in txt or "blu" in txt:                           return "blue"
    if "rossa" in txt or "rosso" in txt or "red" in txt:        return "red"
    if "bianca" in txt or "white" in txt:                       return "white"
    return "golden"


# ── Fight detection ────────────────────────────────────────────────────────────

_FIGHT_OPEN_KW  = frozenset(["si fronteggiarono", "si affrontarono", "faceoff",
                              "face-off", "lo sguardo", "si sfidarono",
                              "took a stance", "battle started", "pronto a combattere"])
_FIGHT_EXCH_KW  = frozenset(["pugno", "calcio", "colpo", "schivò", "parò", "bloccò",
                              "punch", "kick", "strike", "dodge", "block", "parry",
                              "attacked", "assalì", "scagliò"])
_FIGHT_IMPACT_KW= frozenset(["impatto", "sfondò", "mandibola", "botta", "atterrò",
                              "impact", "jaw", "smashed", "landed", "connected",
                              "devastante", "shockwave", "onda d'urto"])
_FIGHT_REACT_KW = frozenset(["scagliato", "cadde", "inginocchiato", "barcollò",
                              "sputò sangue", "sent flying", "fell", "staggered",
                              "knocked back", "recoiled", "collapsed"])
_FIGHT_PAUSE_KW = frozenset(["riprendeva fiato", "catching breath", "tregua",
                              "moment of rest", "pausa", "si guardarono",
                              "stared at each other", "pausa nel combattimento"])


def classify_fight_beat(txt: str) -> BeatType | None:
    low = txt.lower()
    if any(k in low for k in _FIGHT_IMPACT_KW):  return BeatType.FIGHT_IMPACT
    if any(k in low for k in _FIGHT_REACT_KW):   return BeatType.FIGHT_REACTION
    if any(k in low for k in _FIGHT_EXCH_KW):    return BeatType.FIGHT_EXCHANGE
    if any(k in low for k in _FIGHT_PAUSE_KW):   return BeatType.FIGHT_PAUSE
    if any(k in low for k in _FIGHT_OPEN_KW):    return BeatType.FIGHT_OPEN
    return None


# ── Flashback detection ────────────────────────────────────────────────────────

_FLASHBACK_START_KW = frozenset(["ricordò", "flashback", "due anni fa", "si ritrovò",
                                  "un ricordo", "era appena uscito", "si catapultò",
                                  "years ago", "remembered", "memory of",
                                  "his mind went back", "the past"])
_FLASHBACK_END_KW   = frozenset(["flashback svanì", "tornò in sé", "il ricordo svanì",
                                  "si ritrovò di fronte", "came back to",
                                  "returned to reality", "flashback ended",
                                  "il passato svanì"])


# ── NarrativeBeat ─────────────────────────────────────────────────────────────

@dataclass
class NarrativeBeat:
    beat_id:           str
    beat_type:         BeatType
    source_text:       str
    source_start:      int
    source_end:        int
    scene_id:          int

    characters_present: list[str]
    primary_character:  str

    # Dialog / thought content
    speaker:           str | None
    spoken_text:       str | None
    dialog_type:       str      # "speech" | "thought" | "narration"

    # Action content
    action_verb:       str
    action_desc:       str      # full action description

    # Emotion
    emotion:           Emotion
    emotion_intensity: float
    emotion_transition: str     # "neutral→furious" if mid-beat change

    # State mutations this beat triggers
    mutations:         list[StateMutation]

    # Layout hints
    shot_type:         str
    layout_importance: str
    panel_count:       int      # 1 = single panel, 2-4 = expansion

    # Special flags
    is_flashback:      bool
    flashback_label:   str      # "2 years ago"
    is_chapter_climax: bool

    # Original clause refs
    clause_ids:        list[int]

    # Camera notes for prompt
    camera_notes:      str = ""


# ── SceneDecomposer ───────────────────────────────────────────────────────────

class SceneDecomposer:
    """
    Converts manga_planner clause dicts into typed NarrativeBeats.

    Usage
    -----
    sd = SceneDecomposer(bible=bible)
    beats = sd.decompose(clauses)
    """

    def __init__(self, bible: dict) -> None:
        self.bible = bible
        self.known_chars: set[str] = set((bible.get("characters") or {}).keys())
        # add aliases
        for primary, meta in (bible.get("characters") or {}).items():
            for alias in (meta or {}).get("aliases") or []:
                self.known_chars.add(alias)
        self._beat_counter = 0
        self._in_flashback = False
        self._flashback_label = ""

    def decompose(self, clauses: list[dict]) -> list[NarrativeBeat]:
        beats: list[NarrativeBeat] = []
        for clause in clauses:
            for beat in self._clause_to_beats(clause):
                beats.append(beat)
        beats = self._propagate_emotion(beats)
        beats = self._mark_chapter_climax(beats)
        return beats

    @staticmethod
    def _propagate_emotion(beats: list[NarrativeBeat]) -> list[NarrativeBeat]:
        """
        Second-pass context propagation.
        NEUTRAL beats that sit inside a high-emotion scene window inherit a
        dampened version of the dominant neighboring emotion (intensity × 0.40).
        Only triggers if the inherited intensity would be ≥ 0.28 (avoids noise).
        """
        n = len(beats)
        for i in range(n):
            beat = beats[i]
            if beat.emotion != Emotion.NEUTRAL:
                continue
            # Collect emotions from up to 3 neighbors on each side
            neighbor_emotions: list[tuple[Emotion, float]] = []
            for j in range(max(0, i - 3), min(n, i + 4)):
                if j == i:
                    continue
                nb = beats[j]
                if nb.emotion != Emotion.NEUTRAL and nb.emotion_intensity >= 0.50:
                    neighbor_emotions.append((nb.emotion, nb.emotion_intensity))
            if not neighbor_emotions:
                continue
            best_emotion, best_intensity = max(neighbor_emotions, key=lambda x: x[1])
            inherited = best_intensity * 0.40
            if inherited >= 0.28:
                beat.emotion           = best_emotion
                beat.emotion_intensity = round(inherited, 3)
        return beats

    def _clause_to_beats(self, clause: dict) -> Iterator[NarrativeBeat]:
        txt = (clause.get("clause_text") or "").strip()
        low = txt.lower()
        chars = [c for c in (clause.get("characters") or []) if c in self.known_chars]
        quoted = (clause.get("quoted_text") or "").strip()
        speaker = (clause.get("quote_speaker") or "").strip()
        voice   = (clause.get("voice") or "narration").lower()
        sid     = int(clause.get("scene_id") or 0)
        cid     = int(clause.get("clause_id") or 0)
        src_s   = int(clause.get("source_start") or 0)
        src_e   = int(clause.get("source_end") or len(txt))
        mutations = extract_mutations(clause, self.known_chars)

        # ── Flashback detection ──────────────────────────────────────────────
        if any(k in low for k in _FLASHBACK_START_KW) and not self._in_flashback:
            self._in_flashback  = True
            self._flashback_label = _extract_flashback_label(txt)
            yield self._make_beat(
                BeatType.FLASHBACK_START, txt, chars, speaker, quoted, voice,
                sid, cid, src_s, src_e, mutations=[],
                panel_count=1, camera_notes="FADE TO PAST: vignette edges, desaturate slightly"
            )
        elif any(k in low for k in _FLASHBACK_END_KW) and self._in_flashback:
            self._in_flashback  = False
            self._flashback_label = ""
            yield self._make_beat(
                BeatType.FLASHBACK_END, txt, chars, speaker, quoted, voice,
                sid, cid, src_s, src_e, mutations=mutations,
                panel_count=1, camera_notes="FADE BACK: vignette dissolves"
            )
            return

        # ── Fight beat detection ─────────────────────────────────────────────
        fight_type = classify_fight_beat(txt)
        if fight_type is not None:
            emotion, intensity = classify_emotion(txt, speaker)
            # Fight beats have their own expansion logic
            yield self._make_beat(
                fight_type, txt, chars, speaker, quoted, voice,
                sid, cid, src_s, src_e, mutations=mutations,
                override_emotion=emotion, override_intensity=intensity,
                panel_count=self._fight_panel_count(fight_type),
            )
            return

        # ── Power-up beat ────────────────────────────────────────────────────
        if any(k in low for k in _POWERUP_KW):
            emotion, intensity = classify_emotion(txt, speaker)
            yield self._make_beat(
                BeatType.FIGHT_POWER_UP, txt, chars, speaker, quoted, voice,
                sid, cid, src_s, src_e, mutations=mutations,
                override_emotion=emotion or Emotion.DETERMINED,
                override_intensity=max(intensity, 0.75),
                panel_count=2, camera_notes="wide establishing aura shot; camera pushes in"
            )
            return

        # ── Environmental / no characters ────────────────────────────────────
        if not chars and not quoted:
            yield self._make_beat(
                BeatType.ENVIRONMENTAL, txt, [], None, None, "narration",
                sid, cid, src_s, src_e, mutations=mutations, panel_count=1,
                camera_notes="establishing shot; atmospheric"
            )
            return

        # ── Transition ───────────────────────────────────────────────────────
        transition = (clause.get("transition_event") or "").strip()
        if transition and (clause.get("transition_gate_decision") or "") == "accepted_relocation":
            yield self._make_beat(
                BeatType.TRANSITION, txt, chars, speaker, quoted, voice,
                sid, cid, src_s, src_e, mutations=mutations, panel_count=1,
                camera_notes="character movement; show doorway or exterior threshold"
            )
            return

        # ── Dialog / Thought ─────────────────────────────────────────────────
        if quoted:
            bt = BeatType.THOUGHT if voice == "thought" else BeatType.DIALOG
            emotion, intensity = classify_emotion(quoted + " " + txt, speaker)
            yield self._make_beat(
                bt, txt, chars, speaker, quoted, voice,
                sid, cid, src_s, src_e, mutations=mutations,
                override_emotion=emotion, override_intensity=intensity,
                panel_count=1
            )
            return

        # ── Action ───────────────────────────────────────────────────────────
        verb = (clause.get("verb") or "").strip()
        emotion, intensity = classify_emotion(txt, speaker)
        bt = BeatType.REACTION if emotion_is_reaction(emotion) and not verb else BeatType.ACTION
        yield self._make_beat(
            bt, txt, chars, speaker, quoted, voice,
            sid, cid, src_s, src_e, mutations=mutations,
            override_emotion=emotion, override_intensity=intensity,
            panel_count=1
        )

    def _make_beat(
        self,
        beat_type:  BeatType,
        txt:        str,
        chars:      list[str],
        speaker:    str | None,
        quoted:     str | None,
        voice:      str,
        sid:        int,
        cid:        int,
        src_s:      int,
        src_e:      int,
        mutations:  list[StateMutation],
        panel_count: int = 1,
        override_emotion: Emotion | None = None,
        override_intensity: float | None = None,
        camera_notes: str = "",
    ) -> NarrativeBeat:
        self._beat_counter += 1
        if override_emotion is not None:
            emotion, intensity = override_emotion, (override_intensity or 0.5)
        else:
            emotion, intensity = classify_emotion(txt, speaker or "")

        shot = suggest_shot(beat_type, emotion, intensity, len(chars),
                            is_flashback=self._in_flashback)
        importance = suggest_importance(beat_type, intensity)
        primary = speaker or (chars[0] if chars else "")

        return NarrativeBeat(
            beat_id            = f"b{self._beat_counter:04d}",
            beat_type          = beat_type,
            source_text        = txt,
            source_start       = src_s,
            source_end         = src_e,
            scene_id           = sid,
            characters_present = chars,
            primary_character  = primary,
            speaker            = speaker or None,
            spoken_text        = quoted or None,
            dialog_type        = voice,
            action_verb        = "",
            action_desc        = txt,
            emotion            = emotion,
            emotion_intensity  = intensity,
            emotion_transition = "",
            mutations          = mutations,
            shot_type          = shot,
            layout_importance  = importance,
            panel_count        = panel_count,
            is_flashback       = self._in_flashback,
            flashback_label    = self._flashback_label,
            is_chapter_climax  = False,
            clause_ids         = [cid],
            camera_notes       = camera_notes,
        )

    @staticmethod
    def _fight_panel_count(bt: BeatType) -> int:
        return {
            BeatType.FIGHT_OPEN:     1,
            BeatType.FIGHT_EXCHANGE: 1,
            BeatType.FIGHT_IMPACT:   2,
            BeatType.FIGHT_REACTION: 1,
            BeatType.FIGHT_POWER_UP: 2,
            BeatType.FIGHT_PAUSE:    1,
        }.get(bt, 1)

    @staticmethod
    def _mark_chapter_climax(beats: list[NarrativeBeat]) -> list[NarrativeBeat]:
        """Mark the highest-intensity beat in the second half as chapter climax."""
        if not beats:
            return beats
        second_half = beats[len(beats) // 2:]
        if not second_half:
            return beats
        climax_idx = max(
            range(len(second_half)),
            key=lambda i: second_half[i].emotion_intensity,
        )
        second_half[climax_idx].is_chapter_climax = True
        second_half[climax_idx].layout_importance = "splash"
        return beats[: len(beats) // 2] + second_half


# ── Helpers ───────────────────────────────────────────────────────────────────

_POWERUP_KW = frozenset(["aura", "trasformazione", "trasform", "powered", "power up",
                          "ki", "potere", "energia esplose", "power level"])

def emotion_is_reaction(e: Emotion) -> bool:
    return e in (Emotion.SHOCKED, Emotion.SURPRISED, Emotion.FEARFUL,
                 Emotion.GRIEVING, Emotion.MANIC)


def _extract_flashback_label(txt: str) -> str:
    m = re.search(r"(\w+)\s+(?:anni|anni fa|years? ago|year ago)", txt, re.IGNORECASE)
    if m:
        return m.group(0)
    return "Past"
