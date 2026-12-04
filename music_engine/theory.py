"""
music_engine/theory.py
======================
Harmonic graph, mood mappings, genre rules.
All music theory lives here — no generation logic.
"""

from typing import Dict, List, Tuple
import random

# ─────────────────────────────────────────────────────────────────────────────
# CHORD DEFINITIONS
# Each chord: (root_midi, quality, intervals_from_root)
# MIDI root = C4 (60) based
# ─────────────────────────────────────────────────────────────────────────────

CHORD_INTERVALS = {
    "maj":   [0, 4, 7],
    "min":   [0, 3, 7],
    "dim":   [0, 3, 6],
    "aug":   [0, 4, 8],
    "maj7":  [0, 4, 7, 11],
    "min7":  [0, 3, 7, 10],
    "dom7":  [0, 4, 7, 10],
    "dim7":  [0, 3, 6, 9],
    "sus2":  [0, 2, 7],
    "sus4":  [0, 5, 7],
    "pow":   [0, 7],        # power chord (rock)
}

NOTE_TO_MIDI = {
    "C": 60, "C#": 61, "Db": 61, "D": 62, "D#": 63, "Eb": 63,
    "E": 64, "F": 65, "F#": 66, "Gb": 66, "G": 67, "G#": 68,
    "Ab": 68, "A": 69, "A#": 70, "Bb": 70, "B": 71,
}

MIDI_TO_NAME = {v: k for k, v in NOTE_TO_MIDI.items() if not any(c in k for c in ["#", "b"]) or k in ["Bb", "Eb", "Ab", "Db", "Gb", "F#"]}


def chord_to_midi(root: str, quality: str, octave: int = 4) -> List[int]:
    """Return list of MIDI note numbers for a chord."""
    base = NOTE_TO_MIDI[root] + (octave - 4) * 12
    return [base + i for i in CHORD_INTERVALS.get(quality, [0, 4, 7])]


# ─────────────────────────────────────────────────────────────────────────────
# HARMONIC GRAPH
# Format: { "Root Quality": [(target, weight, tag), ...] }
# weight: 3=preferred, 2=normal, 1=twist/tension
# tag: "pref"|"normal"|"twist"|"tension"
# ─────────────────────────────────────────────────────────────────────────────

HARMONIC_GRAPH = {
    # ── C minor center (your rules) ───────────────────────────────────────────
    "C min":  [("F min", 3, "pref"), ("Ab maj", 3, "pref"), ("Bb min", 3, "pref"),
               ("Eb maj", 2, "normal"), ("Bb maj", 2, "normal"), ("G min", 2, "normal")],
    "Bb maj": [("Eb maj", 3, "pref"), ("Ab maj", 3, "pref"), ("C min", 2, "normal"),
               ("F maj", 1, "twist")],
    "Eb maj": [("C min", 3, "pref"), ("Bb maj", 3, "pref"), ("F min", 1, "twist"),
               ("Ab maj", 2, "normal")],
    "F min":  [("C min", 3, "pref"), ("Ab maj", 3, "pref"), ("Bb min", 2, "normal"),
               ("Eb maj", 2, "normal"), ("Db maj", 1, "twist")],
    "Ab maj": [("Eb maj", 3, "pref"), ("Bb maj", 2, "normal"), ("C min", 3, "pref"),
               ("F min", 2, "normal"), ("Db maj", 1, "tension")],
    "Bb min": [("Eb maj", 3, "pref"), ("Db maj", 2, "normal"), ("F min", 2, "normal"),
               ("Ab maj", 2, "normal")],
    "G min":  [("Ab maj", 2, "tension"), ("Ab maj", 1, "deceptive"), ("C min", 3, "pref"), ("C maj", 2, "normal"),
               ("Bb maj", 2, "normal"), ("Eb maj", 2, "normal")],
    "G maj":  [("C min", 3, "pref"), ("C maj", 2, "normal"), ("Ab maj", 2, "tension"),
               ("F min", 1, "twist")],
    "Db maj": [("G maj", 2, "normal"), ("Ab maj", 3, "pref"), ("F min", 2, "normal"),
               ("C min", 2, "normal")],
    "F# dim": [("G maj", 3, "pref"), ("G min", 2, "normal")],
    "F maj":  [("C min", 2, "normal"), ("Bb maj", 3, "pref"), ("C maj", 2, "normal"),
               ("G min", 2, "normal")],
    "C maj":  [("F maj", 3, "pref"), ("G maj", 3, "pref"), ("A min", 2, "normal"),
               ("Am", 2, "normal")],

    # ── A minor center ────────────────────────────────────────────────────────
    "A min":  [("D min", 3, "pref"), ("F maj", 3, "pref"), ("E maj", 2, "normal"),
               ("G maj", 2, "normal"), ("C maj", 2, "normal")],
    "D min":  [("A min", 3, "pref"), ("G maj", 2, "normal"), ("F maj", 2, "normal"),
               ("E maj", 1, "tension"), ("Bb maj", 1, "twist")],
    "E maj":  [("A min", 3, "pref"), ("A maj", 2, "normal"), ("D min", 2, "normal")],

    # ── E minor center (rock/metal) ───────────────────────────────────────────
    "E min":  [("G maj", 3, "pref"), ("D maj", 3, "pref"), ("A min", 2, "normal"),
               ("C maj", 2, "normal"), ("B maj", 2, "normal"), ("F# min", 1, "twist")],
    "D maj":  [("G maj", 3, "pref"), ("A maj", 2, "normal"), ("E min", 2, "normal"),
               ("Bm", 2, "normal"), ("F# min", 2, "normal")],
    "B maj":  [("E min", 3, "pref"), ("E maj", 2, "normal"), ("A maj", 2, "normal"),
               ("F# min", 2, "normal")],
    "F# min": [("A maj", 3, "pref"), ("B maj", 2, "normal"), ("D maj", 2, "normal"),
               ("E min", 2, "normal"), ("C# maj", 1, "twist")],
}


# ─────────────────────────────────────────────────────────────────────────────
# MOOD → HARMONIC + TEMPO MAPPING
# ─────────────────────────────────────────────────────────────────────────────

MOODS = {
    "melancholic": {
        "start_chord": "C min",
        "preferred_tags": ["pref", "normal"],
        "avoid_tags": [],
        "tempo_range": (60, 80),
        "feel": "slow, legato, sparse",
        "scale": "natural minor",
        "dynamics": "pp to mp",
    },
    "triumphant": {
        "start_chord": "C maj",
        "preferred_tags": ["pref", "normal"],
        "avoid_tags": ["twist"],
        "tempo_range": (100, 130),
        "feel": "march-like, strong downbeats",
        "scale": "major",
        "dynamics": "mf to ff",
    },
    "tense": {
        "start_chord": "C min",
        "preferred_tags": ["tension", "twist"],
        "avoid_tags": [],
        "tempo_range": (90, 140),
        "feel": "staccato, syncopated, unstable",
        "scale": "harmonic minor",
        "dynamics": "mp to ff with sudden drops",
    },
    "euphoric": {
        "start_chord": "C maj",
        "preferred_tags": ["pref", "normal", "twist"],
        "avoid_tags": [],
        "tempo_range": (128, 160),
        "feel": "driving 4-on-the-floor, bright, energetic",
        "scale": "major",
        "dynamics": "f to ff",
    },
    "mysterious": {
        "start_chord": "A min",
        "preferred_tags": ["tension", "twist", "normal"],
        "avoid_tags": [],
        "tempo_range": (55, 85),
        "feel": "rubato, sparse, unexpected pauses",
        "scale": "phrygian or harmonic minor",
        "dynamics": "pp to mf",
    },
    "romantic": {
        "start_chord": "F maj",
        "preferred_tags": ["pref", "normal"],
        "avoid_tags": ["tension"],
        "tempo_range": (65, 95),
        "feel": "flowing, legato, expressive",
        "scale": "major with borrowed chords",
        "dynamics": "p to mf",
    },
    "aggressive": {
        "start_chord": "E min",
        "preferred_tags": ["tension", "normal", "twist"],
        "avoid_tags": [],
        "tempo_range": (140, 200),
        "feel": "fast, heavy, syncopated",
        "scale": "phrygian dominant or blues",
        "dynamics": "ff throughout",
    },
    "peaceful": {
        "start_chord": "G maj",
        "preferred_tags": ["pref", "normal"],
        "avoid_tags": ["tension", "twist"],
        "tempo_range": (55, 75),
        "feel": "slow, flowing, consonant",
        "scale": "major or lydian",
        "dynamics": "p to mp",
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# GENRE RULES
# ─────────────────────────────────────────────────────────────────────────────

GENRES = {
    "rock": {
        "chord_quality": "pow",   # power chords
        "tonal_center": "E min",
        "bass_style": "root_eighth_notes",  # drives on 8th notes
        "riff_style": "pentatonic_blues",
        "drum_feel": "backbeat",  # snare on 2 and 4
        "tempo_modifier": +10,   # push tempo up vs mood default
        "extensions": False,      # no 7ths/9ths, raw power
        "description": "Distorted power chords, blues pentatonic riffs, driving backbeat",
    },
    "country": {
        "chord_quality": "maj",
        "tonal_center": "G maj",
        "bass_style": "boom_chick",  # alternating bass note + chord strum
        "riff_style": "pedal_steel_slide",
        "drum_feel": "shuffle",
        "tempo_modifier": 0,
        "extensions": True,       # maj7, sus2 common
        "description": "Open major chords, boom-chick bass, pedal steel slides, shuffle feel",
    },
    "anime": {
        "chord_quality": "min",
        "tonal_center": "A min",
        "bass_style": "melodic_counterpoint",
        "riff_style": "pentatonic_melodic",
        "drum_feel": "syncopated_fill_heavy",
        "tempo_modifier": +5,
        "extensions": True,       # maj7, min7, sus4 for colour
        "description": "Emotional minor progressions, melodic bass, dramatic fills, chorus lifts to major",
        "modulation": "parallel_major_chorus",  # lift to parallel major for chorus
    },
    "eurobeat": {
        "chord_quality": "maj",
        "tonal_center": "C maj",
        "bass_style": "synth_eighth_driving",
        "riff_style": "synth_lead_arpeggio",
        "drum_feel": "four_on_floor",
        "tempo_modifier": +30,    # 150-160 BPM range
        "extensions": True,
        "description": "Fast 4-on-the-floor, driving synth bass on 8ths, arpeggio leads, I-V-vi-IV",
        "signature_progression": ["C maj", "G maj", "A min", "F maj"],
    },
    "classical": {
        "chord_quality": "maj",
        "tonal_center": "C maj",
        "bass_style": "alberti_bass",  # broken chord pattern in left hand
        "riff_style": "melodic_sequence",
        "drum_feel": "none",       # no drums
        "tempo_modifier": 0,
        "extensions": True,
        "description": "Alberti bass, melodic sequences, voice leading, classical phrase structure",
        "form": "sonata",          # intro, exposition, development, recapitulation
    },

    "funk": {
        "chord_quality": "dom7",
        "tonal_center": "C maj",
        "bass_style": "slap_funk",
        "riff_style": "funk_16th",
        "drum_feel": "funk_groove",
        "tempo_modifier": +5,
        "extensions": True,
        "description": "3-chord groove, 16th note syncopation, ghost snare, slap bass, off-beat accents",
    },
    "jazz": {
        "chord_quality": "maj7",
        "tonal_center": "F maj",
        "bass_style": "walking_bass",
        "riff_style": "bebop_scale",
        "drum_feel": "swing",
        "tempo_modifier": 0,
        "extensions": True,
        "description": "Extended chords (7ths, 9ths, 13ths), walking bass, swing feel, ii-V-I progressions",
    },
    "rap": {
        "chord_quality": "min",
        "tonal_center": "C min",
        "bass_style": "808",
        "riff_style": "minimal",
        "drum_feel": "straight",
        "tempo_modifier": -20,
        "extensions": False,
        "description": "Dark atmosphere, minimal lead, boom-bap drums, 808 bass",
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# DRUM PATTERNS
# Format: list of (beat_position, note_name, velocity)
# beat_position = 0.0 to 3.75 in 0.25 steps (16th note resolution, 4/4 bar)
# GM drum notes: Kick=36, Snare=38, HiHat=42, OpenHat=46, Crash=49, Ride=51, Tom=45
# ─────────────────────────────────────────────────────────────────────────────

DRUM_PATTERNS = {
    "backbeat_slow": [          # rock, slow
        (0.0, 36, 100),   # kick beat 1
        (0.5, 42, 70),    # hihat
        (1.0, 38, 100),   # snare beat 2
        (1.5, 42, 70),
        (2.0, 36, 100),   # kick beat 3
        (2.5, 42, 70),
        (3.0, 38, 100),   # snare beat 4
        (3.5, 42, 70),
    ],
    "backbeat_mid": [           # rock, medium
        (0.0, 36, 110),
        (0.25, 42, 60),
        (0.5, 42, 70),
        (0.75, 42, 60),
        (1.0, 38, 105),
        (1.25, 42, 60),
        (1.5, 42, 70),
        (1.75, 42, 60),
        (2.0, 36, 110),
        (2.25, 36, 80),   # ghost kick
        (2.5, 42, 70),
        (2.75, 42, 60),
        (3.0, 38, 105),
        (3.25, 42, 60),
        (3.5, 42, 70),
        (3.75, 42, 60),
    ],
    "backbeat_fast": [          # rock, fast
        (0.0, 36, 115),
        (0.25, 42, 65),
        (0.5, 36, 90),
        (0.75, 42, 65),
        (1.0, 38, 110),
        (1.25, 42, 65),
        (1.5, 36, 85),
        (1.75, 42, 65),
        (2.0, 36, 115),
        (2.25, 42, 65),
        (2.5, 36, 90),
        (2.75, 42, 65),
        (3.0, 38, 110),
        (3.25, 42, 65),
        (3.5, 36, 85),
        (3.75, 42, 65),
    ],
    "four_on_floor_slow": [     # eurobeat/dance, slower
        (0.0, 36, 110),
        (0.5, 42, 80),
        (1.0, 36, 100), (1.0, 38, 100),
        (1.5, 42, 80),
        (2.0, 36, 110),
        (2.5, 42, 80),
        (3.0, 36, 100), (3.0, 38, 100),
        (3.5, 42, 80),
    ],
    "four_on_floor_mid": [
        (0.0, 36, 115),
        (0.25, 42, 70), (0.5, 42, 85), (0.75, 42, 70),
        (1.0, 36, 110), (1.0, 38, 105),
        (1.25, 42, 70), (1.5, 42, 85), (1.75, 42, 70),
        (2.0, 36, 115),
        (2.25, 42, 70), (2.5, 42, 85), (2.75, 42, 70),
        (3.0, 36, 110), (3.0, 38, 105),
        (3.25, 42, 70), (3.5, 42, 85), (3.75, 42, 70),
    ],
    "four_on_floor_fast": [     # eurobeat 155-160 BPM
        (0.0, 36, 120),
        (0.25, 42, 75), (0.5, 42, 90), (0.75, 42, 75),
        (1.0, 36, 115), (1.0, 38, 110),
        (1.25, 42, 75), (1.5, 46, 95), (1.75, 42, 75),  # open hat on offbeat
        (2.0, 36, 120),
        (2.25, 42, 75), (2.5, 42, 90), (2.75, 42, 75),
        (3.0, 36, 115), (3.0, 38, 110),
        (3.25, 42, 75), (3.5, 46, 95), (3.75, 42, 75),
    ],
    "shuffle_slow": [           # country/blues shuffle
        (0.0, 36, 100),
        (0.33, 42, 65),
        (0.67, 42, 55),
        (1.0, 38, 95),
        (1.33, 42, 65),
        (1.67, 42, 55),
        (2.0, 36, 100),
        (2.33, 42, 65),
        (2.67, 42, 55),
        (3.0, 38, 95),
        (3.33, 42, 65),
        (3.67, 42, 55),
    ],
    "shuffle_mid": [
        (0.0, 36, 105),
        (0.33, 42, 70), (0.67, 42, 60),
        (1.0, 38, 100),
        (1.33, 42, 70), (1.67, 42, 60),
        (2.0, 36, 105), (2.25, 36, 80),
        (2.33, 42, 70), (2.67, 42, 60),
        (3.0, 38, 100),
        (3.33, 42, 70), (3.67, 42, 60),
    ],
    "shuffle_fast": [
        (0.0, 36, 110),
        (0.33, 42, 75), (0.67, 42, 65),
        (1.0, 38, 105), (1.0, 36, 85),
        (1.33, 42, 75), (1.67, 42, 65),
        (2.0, 36, 110),
        (2.33, 42, 75), (2.67, 42, 65),
        (3.0, 38, 105),
        (3.33, 42, 75), (3.5, 36, 80), (3.67, 42, 65),
    ],
    "swing_slow": [             # jazz swing
        (0.0, 36, 95),
        (0.67, 51, 75),   # ride on offbeat (swung)
        (1.0, 38, 85),
        (1.67, 51, 75),
        (2.0, 36, 90),
        (2.67, 51, 75),
        (3.0, 38, 85),
        (3.67, 51, 75),
    ],
    "swing_mid": [
        (0.0, 36, 100),
        (0.5, 51, 70), (0.67, 51, 80),
        (1.0, 38, 90),
        (1.5, 51, 70), (1.67, 51, 80),
        (2.0, 36, 100), (2.33, 36, 75),
        (2.5, 51, 70), (2.67, 51, 80),
        (3.0, 38, 90),
        (3.5, 51, 70), (3.67, 51, 80),
    ],
    "swing_fast": [
        (0.0, 36, 105),
        (0.33, 51, 65), (0.67, 51, 85),
        (1.0, 38, 95), (1.0, 36, 80),
        (1.33, 51, 65), (1.67, 51, 85),
        (2.0, 36, 105),
        (2.33, 51, 65), (2.67, 51, 85),
        (3.0, 38, 95),
        (3.33, 51, 65), (3.5, 36, 75), (3.67, 51, 85),
    ],
    "anime_slow": [
        (0.0, 36, 100),
        (0.5, 42, 70),
        (1.0, 38, 95),
        (1.5, 42, 70),
        (2.0, 36, 95),
        (2.25, 36, 75),   # double kick
        (2.5, 42, 70),
        (3.0, 38, 95),
        (3.5, 42, 70),
        (3.75, 38, 60),   # ghost snare
    ],
    "anime_mid": [
        (0.0, 36, 110),
        (0.25, 42, 65), (0.5, 42, 80), (0.75, 42, 65),
        (1.0, 38, 105),
        (1.25, 42, 65), (1.5, 42, 80), (1.75, 42, 65),
        (2.0, 36, 110), (2.25, 36, 85),
        (2.5, 42, 80), (2.75, 42, 65),
        (3.0, 38, 105),
        (3.25, 42, 65), (3.5, 46, 90),  # open hat build
        (3.75, 38, 70),
    ],
    "anime_fast": [
        (0.0, 36, 115),
        (0.25, 42, 70), (0.5, 42, 85), (0.75, 42, 70),
        (1.0, 36, 110), (1.0, 38, 110),
        (1.25, 42, 70), (1.5, 36, 90), (1.75, 42, 70),
        (2.0, 36, 115),
        (2.25, 42, 70), (2.5, 42, 85), (2.75, 42, 70),
        (3.0, 36, 110), (3.0, 38, 110),
        (3.25, 42, 70), (3.5, 36, 90), (3.75, 46, 95),
    ],
}


def get_drum_pattern(genre: str, bpm: int) -> Tuple[str, List]:
    """Select appropriate drum pattern for genre and tempo."""
    slow_threshold = 85
    fast_threshold = 130

    feel_map = {
        "rock": "backbeat",
        "country": "shuffle",
        "anime": "anime",
        "eurobeat": "four_on_floor",
        "jazz": "swing",
        "classical": None,
    }

    feel = feel_map.get(genre, "backbeat")
    if feel is None:
        return "none", []

    if bpm < slow_threshold:
        speed = "slow"
    elif bpm > fast_threshold:
        speed = "fast"
    else:
        speed = "mid"

    key = f"{feel}_{speed}"
    return key, DRUM_PATTERNS.get(key, DRUM_PATTERNS["backbeat_mid"])


# ─────────────────────────────────────────────────────────────────────────────
# CHORD PROGRESSION GENERATOR
# ─────────────────────────────────────────────────────────────────────────────

def generate_progression(
    start_chord: str,
    length: int = 4,
    mood: str = "melancholic",
    genre: str = "rock",
    prefer_twist: bool = False,
) -> List[str]:
    """
    Walk the harmonic graph from start_chord for `length` steps.
    Returns list of chord names e.g. ["C min", "F min", "Ab maj", "Bb maj"]
    """
    mood_data = MOODS.get(mood, MOODS["melancholic"])
    preferred_tags = mood_data["preferred_tags"]
    avoid_tags = mood_data.get("avoid_tags", [])

    # Eurobeat has a signature progression — use it
    genre_data = GENRES.get(genre, {})
    if "signature_progression" in genre_data and not prefer_twist:
        sig = genre_data["signature_progression"]
        # Repeat/truncate to length
        return [sig[i % len(sig)] for i in range(length)]

    progression = [start_chord]
    current = start_chord

    for _ in range(length - 1):
        candidates = HARMONIC_GRAPH.get(current, [])
        if not candidates:
            # Fallback: return to start
            progression.append(start_chord)
            current = start_chord
            continue

        # Filter out avoided tags
        filtered = [(t, w, tag) for t, w, tag in candidates if tag not in avoid_tags]
        if not filtered:
            filtered = candidates

        # Weight by preference
        weighted = []
        for target, weight, tag in filtered:
            if tag in preferred_tags:
                weighted.extend([target] * weight * 2)
            else:
                weighted.extend([target] * weight)

        next_chord = random.choice(weighted)
        progression.append(next_chord)
        current = next_chord

    return progression


# ─────────────────────────────────────────────────────────────────────────────
# SONG STRUCTURE
# ─────────────────────────────────────────────────────────────────────────────

SONG_STRUCTURES = {
    "standard": ["intro", "verse", "chorus", "verse", "chorus", "bridge", "chorus", "outro"],
    "short":    ["intro", "verse", "chorus", "outro"],
    "extended": ["intro", "verse", "pre_chorus", "chorus", "verse", "pre_chorus", "chorus", "bridge", "chorus", "outro"],
    "classical_sonata": ["exposition", "development", "recapitulation", "coda"],
}

SECTION_BARS = {
    "intro": 4, "verse": 8, "pre_chorus": 4, "chorus": 8,
    "bridge": 4, "outro": 4, "exposition": 8, "development": 8,
    "recapitulation": 8, "coda": 4,
}

SECTION_INTENSITY = {
    "intro": 0.5, "verse": 0.6, "pre_chorus": 0.75, "chorus": 1.0,
    "bridge": 0.7, "outro": 0.4, "exposition": 0.7, "development": 0.9,
    "recapitulation": 0.85, "coda": 0.5,
}

# Descending bass line helpers (used by locked_prog)
DESCENDING_BASS_LINES = {
    "do_sib_lab": ["C min", "Bb maj", "Ab maj"],       # do - sib - lab
    "do_sib_fa":  ["C min", "Bb maj", "F maj"],        # do - sib - fa
    "do_sib_sol": ["C min", "Bb maj", "G min"],        # do - sib - sol
}
