"""
music_engine/theory_extensions.py
==================================
ADVANCED MUSIC THEORY — patches into theory.py at runtime.

Adds what the base theory.py is missing:
  - Odd-meter drum patterns (5/4, 7/4, 7/8, 9/8)
  - Advanced chord types (alt, 13, #11, slash chords)
  - Jazz harmonic graph nodes (ii-V chains, tritone subs, Coltrane changes)
  - Genre-specific scales beyond major/minor
  - Metric modulation helpers
  - Section-aware intensity curves

USAGE:
  from music_engine.theory_extensions import apply_extensions
  apply_extensions()  # patches theory.py dicts in-place

  Or import individual components:
  from music_engine.theory_extensions import ODD_METER_PATTERNS, JAZZ_HARMONIC_GRAPH
"""

from typing import Dict, List, Tuple
import random

# ═════════════════════════════════════════════════════════════════════════════
#  ADVANCED CHORD INTERVALS
# ═════════════════════════════════════════════════════════════════════════════
# Extends theory.py CHORD_INTERVALS with jazz/film voicings.

EXTENDED_CHORD_INTERVALS = {
    # ── Extended jazz voicings ──
    "min9":    [0, 3, 7, 10, 14],        # Cmin9 = C Eb G Bb D
    "maj9":    [0, 4, 7, 11, 14],        # Cmaj9 = C E G B D
    "dom9":    [0, 4, 7, 10, 14],        # C9 = C E G Bb D
    "min11":   [0, 3, 7, 10, 14, 17],    # Cmin11 = C Eb G Bb D F
    "dom13":   [0, 4, 7, 10, 14, 21],    # C13 = C E G Bb D A
    "min13":   [0, 3, 7, 10, 14, 21],    # Cmin13

    # ── Altered dominants ──
    "alt":     [0, 4, 8, 10, 13],        # C7alt = C E G# Bb Db (b9#5)
    "dom7b9":  [0, 4, 7, 10, 13],        # C7b9 = C E G Bb Db
    "dom7s9":  [0, 4, 7, 10, 15],        # C7#9 = C E G Bb D# (Hendrix)
    "dom7s11": [0, 4, 7, 10, 18],        # C7#11 = C E G Bb F#

    # ── Quartal / modern voicings ──
    "quartal":     [0, 5, 10],           # stacked 4ths: C F Bb
    "quartal_ext": [0, 5, 10, 15],       # C F Bb Eb
    "quintal":     [0, 7, 14],           # stacked 5ths: C G D

    # ── Slash / hybrid voicings ──
    "maj_over_2":  [0, 2, 4, 7],         # C/D = D C E G (C with D in bass)
    "min_over_b7": [0, 3, 7, 10],        # same as min7 but conceptually different
    "add9":        [0, 4, 7, 14],        # Cadd9 = C E G D

    # ── Cluster / atonal ──
    "cluster":     [0, 1, 2],            # chromatic cluster
    "whole_tone":  [0, 2, 4, 6, 8, 10], # whole-tone scale chord
}


# ═════════════════════════════════════════════════════════════════════════════
#  ODD-METER DRUM PATTERNS
# ═════════════════════════════════════════════════════════════════════════════
# Format matches theory.py: (beat_position, GM_note, velocity)
# But beat_position is relative to the METER, not 4/4.
#
# References:
#   Take Five (Brubeck) — 5/4 = 3+2 grouping
#   Death Note L's Theme — 7/4 with polyrhythmic percussion
#   Whiplash "Caravan" — explosive dynamics, brush→stick transitions
#   Meshuggah — polymetric 4/4 drums vs odd-meter riff
#   King Crimson "Frame by Frame" — interlocking 7/8 patterns

ODD_METER_PATTERNS = {
    # ── 5/4 TIME (bar = 5 quarter notes) ──
    "five_four_jazz": [     # Take Five style: 3+2 grouping
        (0.0, 36, 100),     # kick beat 1
        (0.67, 51, 75),     # ride (swung)
        (1.0, 42, 70),      # hat
        (1.67, 51, 75),     # ride
        (2.0, 38, 95),      # snare on 3 (end of "3" group)
        (2.67, 51, 75),     # ride
        (3.0, 36, 90),      # kick beat 4 (start of "2" group)
        (3.67, 51, 75),     # ride
        (4.0, 38, 90),      # snare beat 5 (end of "2" group)
        (4.5, 42, 65),      # hat lead-in
    ],
    "five_four_driving": [  # More aggressive 5/4
        (0.0, 36, 115),     # kick
        (0.25, 42, 70), (0.5, 42, 80), (0.75, 42, 70),
        (1.0, 42, 80),
        (1.25, 42, 70), (1.5, 36, 90), (1.75, 42, 70),
        (2.0, 38, 110),     # snare on 3
        (2.25, 42, 70), (2.5, 42, 80), (2.75, 42, 70),
        (3.0, 36, 110),     # kick on 4
        (3.25, 42, 70), (3.5, 42, 80), (3.75, 42, 70),
        (4.0, 38, 105),     # snare on 5
        (4.25, 42, 70), (4.5, 42, 80), (4.75, 42, 70),
    ],

    # ── 7/4 TIME (bar = 7 quarter notes) ──
    "seven_four_lurching": [  # Death Note style: 4+3 grouping
        (0.0, 36, 105),     # kick beat 1
        (0.67, 51, 70),     # ride
        (1.0, 42, 65),      # hat
        (1.67, 51, 70),
        (2.0, 38, 100),     # snare beat 3
        (2.67, 51, 70),
        (3.0, 36, 95),      # kick beat 4 (end of "4" group)
        (3.5, 42, 65),
        # ── "3" group starts ──
        (4.0, 36, 100),     # kick beat 5
        (4.67, 51, 75),
        (5.0, 38, 95),      # snare beat 6
        (5.67, 51, 75),
        (6.0, 42, 70),      # hat beat 7 (tension before resolve)
        (6.5, 36, 80),      # ghost kick pickup
    ],
    "seven_four_tense": [   # More aggressive, polyrhythmic
        (0.0, 36, 115),
        (0.5, 42, 80),
        (1.0, 38, 100),     # snare on 2
        (1.5, 42, 80),
        (2.0, 36, 110),
        (2.5, 42, 80),
        (3.0, 36, 90),
        (3.5, 38, 85),      # ghost snare
        (4.0, 38, 110),     # big snare on 5
        (4.5, 42, 80),
        (5.0, 36, 105),     # kick on 6
        (5.5, 42, 80),
        (6.0, 36, 95),      # kick on 7
        (6.25, 38, 75),     # ghost
        (6.5, 42, 75),
        (6.75, 36, 80),     # pickup to next bar
    ],

    # ── 7/8 TIME (bar = 7 eighth notes = 3.5 quarter notes) ──
    "seven_eight_urgent": [  # 2+2+3 grouping — rapid, urgent
        (0.0, 36, 110),     # kick
        (0.25, 42, 75),
        (0.5, 38, 100),     # snare (end of first "2")
        (0.75, 42, 75),
        (1.0, 36, 105),     # kick (start of second "2")
        (1.25, 42, 75),
        (1.5, 42, 80),
        (1.75, 36, 100),    # kick (start of "3")
        (2.0, 42, 75),
        (2.25, 38, 105),    # snare
        (2.5, 42, 75),
        (2.75, 42, 80),
        (3.0, 36, 90),      # pickup
        (3.25, 42, 70),
    ],

    # ── 9/8 TIME (bar = 9 eighth notes = 4.5 quarter notes) ──
    "nine_eight_aksak": [    # 2+2+2+3 (Blue Rondo style)
        (0.0, 36, 110),
        (0.25, 42, 75),
        (0.5, 38, 95),      # end of first "2"
        (0.75, 42, 75),
        (1.0, 36, 105),     # second "2"
        (1.25, 42, 75),
        (1.5, 38, 95),
        (1.75, 42, 75),
        (2.0, 36, 100),     # third "2"
        (2.25, 42, 75),
        (2.5, 36, 95),      # start of "3"
        (2.75, 42, 75),
        (3.0, 38, 110),     # big accent
        (3.25, 42, 75),
        (3.5, 42, 80),
        (3.75, 36, 85),     # pickup
        (4.0, 42, 70),
        (4.25, 42, 70),
    ],

    # ── POLYMETRIC (4/4 drums, but with cross-accents implying other meters) ──
    "poly_3_over_4": [      # 3-over-4 cross-rhythm in accents
        # Drums are in 4/4, but accents every dotted-quarter create 3-feel
        (0.0, 36, 115),     # accent 1 (both meters agree)
        (0.25, 42, 60), (0.5, 42, 70), (0.75, 42, 60),
        (1.0, 38, 100),     # normal backbeat
        (1.25, 42, 60),
        (1.5, 36, 110),     # accent 2 (3-meter: dotted quarter from 0)
        (1.75, 42, 60),
        (2.0, 42, 70),      # NO kick on beat 3 — the 3-meter pulls it away
        (2.25, 42, 60), (2.5, 42, 70), (2.75, 42, 60),
        (3.0, 36, 110),     # accent 3 (3-meter: 2nd dotted quarter)
        (3.0, 38, 105),     # snare on 4
        (3.25, 42, 60), (3.5, 42, 70), (3.75, 42, 60),
    ],

    # ── WHIPLASH DYNAMICS (4/4 but with extreme velocity changes) ──
    "whiplash_explosive": [
        (0.0, 36, 127),     # MAXIMUM kick
        (0.0, 49, 127),     # crash
        (0.25, 42, 40),     # suddenly quiet
        (0.5, 42, 45),
        (0.75, 42, 50),     # creeping up
        (1.0, 38, 55),      # ghost snare
        (1.25, 42, 55),
        (1.5, 42, 60),
        (1.75, 42, 65),     # building...
        (2.0, 36, 70),
        (2.25, 42, 75),
        (2.5, 42, 80),
        (2.75, 42, 90),     # accelerating crescendo
        (3.0, 38, 100),
        (3.25, 42, 110),
        (3.5, 36, 120),
        (3.75, 38, 127),    # MAXIMUM snare into next bar
    ],
}


# ═════════════════════════════════════════════════════════════════════════════
#  JAZZ HARMONIC GRAPH EXTENSIONS
# ═════════════════════════════════════════════════════════════════════════════
# These extend the base HARMONIC_GRAPH with jazz-level voice leading.
# Format matches theory.py: { "Chord": [(target, weight, tag), ...] }

JAZZ_HARMONIC_GRAPH = {
    # ── ii-V-I chains (the backbone of jazz harmony) ──
    "D min7":  [("G dom7", 3, "pref"), ("Ab dom7", 2, "tritone_sub"),
                ("Db maj7", 1, "distant"), ("Bb maj7", 2, "normal")],
    "G dom7":  [("C maj7", 3, "pref"), ("C min7", 2, "minor_resolution"),
                ("Db maj7", 2, "tritone_sub"), ("Ab dom7", 1, "chain")],
    "C maj7":  [("F maj7", 3, "pref"), ("D min7", 3, "pref"),
                ("A min7", 2, "normal"), ("Eb maj7", 1, "distant"),
                ("Ab maj7", 1, "chromatic_mediant")],

    # ── Tritone substitutions ──
    "Db dom7": [("C maj7", 3, "tritone_sub"), ("C min7", 2, "normal"),
                ("Gb maj7", 2, "normal"), ("Ab dom7", 1, "chain")],
    "Ab dom7": [("Db maj7", 3, "pref"), ("G dom7", 2, "chain"),
                ("D min7", 1, "tritone_sub")],

    # ── Coltrane changes (major-third cycles) ──
    # Giant Steps: B → D → G → Bb → Eb → Gb → ...
    "B maj7":  [("D dom7", 3, "coltrane"), ("G maj7", 2, "normal"),
                ("E min7", 2, "normal"), ("F# dom7", 2, "pref")],
    "D dom7":  [("G maj7", 3, "coltrane"), ("D min7", 2, "normal"),
                ("Ab dom7", 1, "tritone_sub")],
    "G maj7":  [("Bb dom7", 3, "coltrane"), ("D min7", 3, "pref"),
                ("E min7", 2, "normal"), ("C maj7", 2, "normal")],
    "Bb dom7": [("Eb maj7", 3, "coltrane"), ("Eb min7", 2, "normal"),
                ("E dom7", 1, "tritone_sub")],
    "Eb maj7": [("Gb dom7", 3, "coltrane"), ("Ab dom7", 2, "normal"),
                ("C min7", 2, "normal"), ("Bb min7", 1, "normal")],
    "Gb dom7": [("B maj7", 3, "coltrane"), ("Gb maj7", 2, "normal"),
                ("C dom7", 1, "tritone_sub")],

    # ── Modal interchange / borrowed chords ──
    "Bb min7": [("Eb dom7", 3, "pref"), ("Ab maj7", 2, "normal"),
                ("Db maj7", 2, "normal"), ("F dom7", 1, "tension")],
    "F min7":  [("Bb dom7", 3, "pref"), ("Ab maj7", 2, "normal"),
                ("C dom7", 2, "normal"), ("Db maj7", 1, "normal")],
    "Eb min7": [("Ab dom7", 3, "pref"), ("Gb maj7", 2, "normal"),
                ("Db maj7", 2, "normal")],

    # ── Altered dominants as passing chords ──
    "E dom7":  [("A min7", 3, "pref"), ("Eb dom7", 2, "normal"),
                ("A maj7", 1, "picardy"), ("D min7", 2, "normal")],
    "F# dom7": [("B min7", 3, "pref"), ("B maj7", 2, "normal"),
                ("C dom7", 1, "tritone_sub")],
    "C# dom7": [("F# min7", 3, "pref"), ("F# maj7", 2, "normal"),
                ("G dom7", 1, "tritone_sub")],
}


# ═════════════════════════════════════════════════════════════════════════════
#  ADVANCED SCALES
# ═════════════════════════════════════════════════════════════════════════════
# Pitch class sets (mod 12) for scales beyond major/natural minor.

SCALES = {
    # ── Standard ──
    "major":            [0, 2, 4, 5, 7, 9, 11],
    "natural_minor":    [0, 2, 3, 5, 7, 8, 10],
    "harmonic_minor":   [0, 2, 3, 5, 7, 8, 11],
    "melodic_minor":    [0, 2, 3, 5, 7, 9, 11],  # ascending form

    # ── Modes ──
    "dorian":           [0, 2, 3, 5, 7, 9, 10],
    "phrygian":         [0, 1, 3, 5, 7, 8, 10],
    "lydian":           [0, 2, 4, 6, 7, 9, 11],  # raised 4th
    "mixolydian":       [0, 2, 4, 5, 7, 9, 10],
    "locrian":          [0, 1, 3, 5, 6, 8, 10],
    "phrygian_dominant":[0, 1, 4, 5, 7, 8, 10],  # flamenco / metal

    # ── Jazz / modern ──
    "bebop_major":      [0, 2, 4, 5, 7, 8, 9, 11],  # added b6
    "bebop_dominant":   [0, 2, 4, 5, 7, 9, 10, 11],  # added maj7
    "altered":          [0, 1, 3, 4, 6, 8, 10],       # superlocrian
    "whole_tone":       [0, 2, 4, 6, 8, 10],
    "diminished_HW":    [0, 1, 3, 4, 6, 7, 9, 10],   # half-whole
    "diminished_WH":    [0, 2, 3, 5, 6, 8, 9, 11],   # whole-half

    # ── Pentatonic / blues ──
    "pentatonic_major": [0, 2, 4, 7, 9],
    "pentatonic_minor": [0, 3, 5, 7, 10],
    "blues":            [0, 3, 5, 6, 7, 10],

    # ── Ethnic / modal ──
    "hungarian_minor":  [0, 2, 3, 6, 7, 8, 11],      # double harmonic minor
    "japanese":         [0, 1, 5, 7, 8],               # in scale
    "arabic":           [0, 1, 4, 5, 7, 8, 11],        # double harmonic major
}

# ── Genre → preferred scales ──
GENRE_SCALE_PREFERENCES = {
    "jazz":      ["dorian", "mixolydian", "bebop_dominant", "altered", "lydian"],
    "rock":      ["pentatonic_minor", "blues", "natural_minor", "phrygian"],
    "anime":     ["harmonic_minor", "natural_minor", "phrygian_dominant", "major"],
    "eurobeat":  ["major", "natural_minor", "mixolydian"],
    "funk":      ["dorian", "mixolydian", "pentatonic_minor", "blues"],
    "rap":       ["phrygian", "natural_minor", "pentatonic_minor"],
    "classical": ["major", "natural_minor", "harmonic_minor", "melodic_minor"],
    "country":   ["major", "mixolydian", "pentatonic_major", "blues"],
    "cinema":    ["lydian", "harmonic_minor", "whole_tone", "diminished_HW"],
}


# ═════════════════════════════════════════════════════════════════════════════
#  INTENSITY CURVES
# ═════════════════════════════════════════════════════════════════════════════
# Per-section velocity/density multipliers for dynamic arcs.
# Each curve maps section_name → (velocity_mult, note_density_mult)

INTENSITY_CURVES = {
    "cinematic_arc": {
        "intro":        (0.4, 0.3),
        "build_A":      (0.6, 0.5),
        "development":  (0.8, 0.8),
        "climax":       (1.0, 1.0),
        "denouement":   (0.5, 0.4),
    },
    "jazz_suite": {
        "head_in":       (0.7, 0.6),
        "solo_A":        (0.8, 0.9),  # solos = dense melodically
        "solo_B":        (0.6, 0.7),
        "shout_chorus":  (1.0, 1.0),
        "head_out":      (0.7, 0.6),
    },
    "progressive_build": {
        "atmosphere":        (0.2, 0.2),
        "beat_intro":        (0.4, 0.4),
        "first_drop":        (0.8, 0.8),
        "development_layers":(0.85, 0.9),
        "breakdown":         (0.3, 0.3),
        "final_drop":        (1.0, 1.0),
        "outro":             (0.5, 0.4),
    },
    "riff_driven": {
        "riff_intro":     (0.9, 0.7),
        "verse":          (0.6, 0.5),
        "pre_chorus":     (0.75, 0.7),
        "chorus":         (1.0, 1.0),
        "solo":           (0.9, 0.9),
        "final_chorus":   (1.0, 1.0),
    },
    "loop_evolving": {
        "bare_bones":     (0.4, 0.3),
        "melody_enters":  (0.5, 0.4),
        "full_loop":      (0.7, 0.7),
        "beat_switch":    (0.8, 0.8),
        "drop_out_return":(0.9, 0.9),
    },
}


# ═════════════════════════════════════════════════════════════════════════════
#  METRIC MODULATION HELPERS
# ═════════════════════════════════════════════════════════════════════════════

def metric_modulation_bpm(original_bpm: float, ratio: str) -> float:
    """
    Calculate new BPM after metric modulation.

    Common ratios:
      "3:2" — triplet becomes new pulse (speeds up by 1.5x)
      "2:3" — duplet of triplets becomes pulse (slows to 0.67x)
      "4:3" — dotted quarter becomes new quarter
      "3:4" — quarter of triplets becomes dotted quarter

    Examples:
      120 BPM, "3:2" → 180 BPM (triplets become the new pulse)
      120 BPM, "2:3" → 80 BPM (feel suddenly slows)
    """
    parts = ratio.split(":")
    if len(parts) != 2:
        return original_bpm
    try:
        num, den = int(parts[0]), int(parts[1])
        return original_bpm * num / den
    except (ValueError, ZeroDivisionError):
        return original_bpm


def bars_for_meter(total_quarter_notes: int, meter_top: int, meter_bottom: int = 4) -> int:
    """Calculate number of bars given a time signature."""
    quarter_notes_per_bar = meter_top * (4 / meter_bottom)
    return max(1, int(total_quarter_notes / quarter_notes_per_bar))


# ═════════════════════════════════════════════════════════════════════════════
#  APPLY EXTENSIONS (runtime patch)
# ═════════════════════════════════════════════════════════════════════════════

def apply_extensions():
    """
    Patch theory.py's dicts in-place with extended chords,
    jazz harmonic graph, and odd-meter patterns.

    Safe to call multiple times — checks for existing keys.
    """
    try:
        from music_engine import theory

        # ── Extend CHORD_INTERVALS ──
        for k, v in EXTENDED_CHORD_INTERVALS.items():
            if k not in theory.CHORD_INTERVALS:
                theory.CHORD_INTERVALS[k] = v

        # ── Extend HARMONIC_GRAPH with jazz nodes ──
        for chord, targets in JAZZ_HARMONIC_GRAPH.items():
            if chord not in theory.HARMONIC_GRAPH:
                theory.HARMONIC_GRAPH[chord] = targets
            else:
                # Merge: add new targets that don't exist
                existing_targets = {t[0] for t in theory.HARMONIC_GRAPH[chord]}
                for target in targets:
                    if target[0] not in existing_targets:
                        theory.HARMONIC_GRAPH[chord].append(target)

        # ── Extend DRUM_PATTERNS with odd meters ──
        for k, v in ODD_METER_PATTERNS.items():
            if k not in theory.DRUM_PATTERNS:
                theory.DRUM_PATTERNS[k] = v

        # ── Add SCALES if theory doesn't have them ──
        if not hasattr(theory, 'SCALES'):
            theory.SCALES = SCALES

        # ── Add GENRE_SCALE_PREFERENCES ──
        if not hasattr(theory, 'GENRE_SCALE_PREFERENCES'):
            theory.GENRE_SCALE_PREFERENCES = GENRE_SCALE_PREFERENCES

        print("[theory_extensions] Applied: "
              f"{len(EXTENDED_CHORD_INTERVALS)} chord types, "
              f"{len(JAZZ_HARMONIC_GRAPH)} harmonic nodes, "
              f"{len(ODD_METER_PATTERNS)} odd-meter patterns, "
              f"{len(SCALES)} scales")

    except ImportError:
        print("[theory_extensions] Cannot import theory.py — extensions not applied")


# ═════════════════════════════════════════════════════════════════════════════
#  STANDALONE TEST
# ═════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("=== Theory Extensions ===")
    print(f"Extended chords: {len(EXTENDED_CHORD_INTERVALS)}")
    print(f"Jazz graph nodes: {len(JAZZ_HARMONIC_GRAPH)}")
    print(f"Odd-meter patterns: {len(ODD_METER_PATTERNS)}")
    print(f"Scales: {len(SCALES)}")
    print(f"Genre scale prefs: {len(GENRE_SCALE_PREFERENCES)}")

    # Test metric modulation
    print(f"\n120 BPM → 3:2 modulation = {metric_modulation_bpm(120, '3:2')} BPM")
    print(f"120 BPM → 2:3 modulation = {metric_modulation_bpm(120, '2:3')} BPM")
    print(f"140 BPM → 4:3 modulation = {metric_modulation_bpm(140, '4:3')} BPM")

    # Test a Coltrane cycle
    print("\nColtrane cycle from B maj7:")
    chord = "B maj7"
    for _ in range(6):
        targets = JAZZ_HARMONIC_GRAPH.get(chord, [])
        coltrane = [t for t in targets if t[2] == "coltrane"]
        if coltrane:
            chord = coltrane[0][0]
            print(f"  → {chord}")
        else:
            print(f"  (no coltrane target from {chord})")
            break
