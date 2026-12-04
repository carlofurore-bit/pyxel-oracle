"""
music_engine/ai_enhance.py
===========================
Uses GPT-4o-mini to generate harmonically and rhythmically rich
lead melodies and drum variations, conditioned on the skeleton
produced by midi_builder.py.

Cost: ~$0.001 per song (GPT-4o-mini, ~800 in + ~1500 out tokens)

HOW IT WORKS:
1. midi_builder.build_song() generates the skeleton as usual
   (drums, bass, chord schedule, key, BPM, genre)
2. ai_enhance.enhance(skeleton_meta) calls GPT-4o-mini with:
   - genre, mood, key, BPM
   - full chord schedule (bar by bar)
   - register constraints (lead: MIDI 67-84, bg: 50-65, bass: 28-50)
   - rhythm strategy examples
3. GPT returns JSON: list of notes per instrument per bar
4. Notes are validated through HarmonyPolice before adding to MIDI
5. Returns enhanced MIDI files dict (same format as build_song)

SETUP:
  Set OPENAI_API_KEY in environment or .env file.
  pip install openai

INTEGRATION in api_endpoint.py:
  from music_engine.ai_enhance import enhance
  midi_files = build_song(...)
  midi_files = enhance(midi_files)   # drop-in enrichment
"""

import os
import json
import io
import random
from typing import Dict, List, Optional, Tuple

try:
    from midiutil import MIDIFile
    MIDI_AVAILABLE = True
except ImportError:
    MIDI_AVAILABLE = False

try:
    from openai import OpenAI
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

# ─────────────────────────────────────────────────────────────────────────────
# REGISTER CONSTANTS (must match midi_builder.py)
# ─────────────────────────────────────────────────────────────────────────────

BASS_LO,  BASS_HI  = 28, 50
BG_LO,    BG_HI    = 50, 65
LEAD_LO,  LEAD_HI  = 67, 84

# ─────────────────────────────────────────────────────────────────────────────
# SYSTEM PROMPT — music theory rules baked in
# ─────────────────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are a professional MIDI composer and music theorist.
You generate note sequences for MIDI music in JSON format only.
No prose, no explanations, no markdown. Only valid JSON.

ABSOLUTE RULES:
1. Lead melody MIDI range: 67-84 only (G4 to C6). Never outside this range.
2. Background instrument MIDI range: 50-65 only (D3 to F4).
3. No two simultaneous notes may be 1 semitone apart (no minor 2nd clashes).
4. Max interval between consecutive lead notes: 5 semitones.
5. No acoustic instruments. Only synths.
6. Rhythm must vary bar to bar — never repeat the exact same rhythmic pattern twice consecutively.
7. Use rests strategically — silence creates tension and groove.
8. Off-beat notes (landing on 8th positions 2,4,6,8) create groove. Use them.
9. Lead notes must be chord tones OR scale tones of the given key/mode.
10. For passing notes between chord tones, use max 1 consecutive passing note.

NOTE FORMAT:
Each note: [time_in_quarter_notes, midi_pitch, duration_quarter_notes, velocity_0_to_127]
time=0.0 means bar start. time=0.5 means first upbeat (8th 2).
duration=0.5 means one eighth note. duration=1.0 means one quarter note.

GENRE-SPECIFIC RULES:

EUROBEAT (150-160 BPM):
- Lead: stabby short notes (dur 0.3-0.5), aggressive velocity 90-115
- Rhythm: lots of off-beat 8th notes, syncopated, never 4 equal quarter notes in a row
- Harmony: dramatic minor progressions, frequent secondary dominants
- Feel: urgent, relentless forward drive

FUNK (90-108 BPM):
- Lead: very short staccato stabs (dur 0.1-0.2) ONLY on upbeats (0.5, 1.5, 2.5, 3.5)
- NEVER place lead note on beat 1.0 or 3.0 in funk
- Rhythm: ghost notes implied by short durations, syncopated 16th patterns
- Harmony: dominant 7th chords throughout, blue notes (b7) welcome

RAP (70-90 BPM):
- Lead: sparse, dark. Max 4 notes per bar. Long rests (1.0-2.0 quarter notes).
- Velocity: 65-85, never loud
- Rhythm: simple but deliberate, often on beats 1 and 3 with upbeat anticipations
- Harmony: minor 7th chords, occasional chromatic approach notes

JAZZ (80-120 BPM):
- Lead: flowing, bebop-influenced runs, chromatic approach notes welcome
- Use major 7ths and 9ths as color tones on long notes
- Swing implied: 8th notes are slightly uneven

ROCK (95-125 BPM):
- Lead: power and aggression, medium-short notes (dur 0.4-0.7)
- Blue notes and pentatonic scale
- Strong downbeats but with syncopated fills

ANIME (120-145 BPM):
- Lead: emotional, flowing, mix of long sustains and quick runs
- Dramatic rises and falls within the 67-84 range
- Rich harmonic movement"""

# ─────────────────────────────────────────────────────────────────────────────
# HARMONY POLICE (local copy, no import dependency)
# ─────────────────────────────────────────────────────────────────────────────

class Police:
    def __init__(self):
        self._s = {}

    def ok(self, t, p):
        sl = int(round(float(t)/0.5))
        pc = int(p) % 12
        for ep in self._s.get(sl, set()):
            d = abs(ep-pc) % 12
            if d == 1 or d == 11:
                return False
        return True

    def reg(self, t, p):
        sl = int(round(float(t)/0.5))
        self._s.setdefault(sl, set()).add(int(p) % 12)

# ─────────────────────────────────────────────────────────────────────────────
# SCALE / KEY TOOLS
# ─────────────────────────────────────────────────────────────────────────────

ENHARMONIC = {"Db":"C#","Eb":"D#","Gb":"F#","Ab":"G#","Bb":"A#"}
NOTE_TO_MIDI_LOCAL = {
    "C":60,"C#":61,"D":62,"D#":63,"E":64,"F":65,"F#":66,
    "G":67,"G#":68,"A":69,"A#":70,"B":71,
}

SCALE_INTERVALS = {
    "minor":     [0,2,3,5,7,8,10],
    "major":     [0,2,4,5,7,9,11],
    "dorian":    [0,2,3,5,7,9,10],
    "phrygian":  [0,1,3,5,7,8,10],
}

MODE_FOR_GENRE = {
    "eurobeat":"minor","rock":"minor","anime":"minor","classical":"major",
    "jazz":"minor","country":"major","rap":"minor","funk":"major",
}

def _root_midi(key_name):
    return NOTE_TO_MIDI_LOCAL.get(ENHARMONIC.get(key_name, key_name), 60)

def scale_pcs(key, genre):
    mode = MODE_FOR_GENRE.get(genre, "minor")
    r = _root_midi(key) % 12
    return set((r + iv) % 12 for iv in SCALE_INTERVALS.get(mode, [0,2,3,5,7,8,10]))

def lead_pool(key, genre):
    """All valid lead MIDI pitches for this key/genre in LEAD range."""
    pcs = scale_pcs(key, genre)
    return [p for p in range(LEAD_LO, LEAD_HI+1) if p % 12 in pcs]

def clamp_lead(p):
    while p > LEAD_HI: p -= 12
    while p < LEAD_LO: p += 12
    return p

def nearest_valid(pitch, pool, police, t):
    """Find nearest pool pitch that passes harmony police."""
    if not pool: return None
    candidates = sorted(pool, key=lambda p: abs(p-pitch))
    for c in candidates:
        if police.ok(t, c):
            return c
    return None

# ─────────────────────────────────────────────────────────────────────────────
# BUILD PROMPT
# ─────────────────────────────────────────────────────────────────────────────

def build_prompt(meta: dict) -> str:
    genre   = meta.get("genre", "rock")
    key     = meta.get("key", "C")
    bpm     = meta.get("bpm", 120)
    mood    = meta.get("mood", "melancholic")
    mode    = MODE_FOR_GENRE.get(genre, "minor")
    sections = meta.get("sections", [])

    # Build chord schedule summary
    chord_lines = []
    bar = 0
    for sec in sections:
        prog = sec.get("progression", [])
        for i, chord in enumerate(prog):
            chord_lines.append(f"  bar {bar}: {chord}")
            bar += 1
        if bar > 32:  # cap to keep prompt small
            chord_lines.append(f"  ... ({sum(s['bars'] for s in sections)-bar} more bars repeat)")
            break

    chord_schedule = "\n".join(chord_lines[:32])

    # Valid lead pitches
    pool = lead_pool(key, genre)
    pool_str = ", ".join(str(p) for p in pool)

    # How many bars to generate
    total_bars = min(meta.get("total_bars", 16), 32)

    prompt = f"""Generate a lead melody and one background synth pad for a {genre} song.

SONG INFO:
- Genre: {genre}
- Mood: {mood}
- Key: {key} {mode}
- BPM: {bpm}
- Total bars to generate: {total_bars}

CHORD SCHEDULE (4/4 time, each bar = 4 quarter notes):
{chord_schedule}

VALID LEAD MIDI PITCHES (stay within these only):
{pool_str}

VALID BACKGROUND PAD MIDI PITCHES (50-65 only):
(use root and 5th of current chord, pick from 50-65 range)

Generate exactly {total_bars} bars.

Return ONLY this JSON structure, nothing else:
{{
  "lead": [
    {{
      "bar": 0,
      "notes": [[time, midi_pitch, duration, velocity], ...]
    }},
    ...
  ],
  "pad": [
    {{
      "bar": 0,
      "notes": [[time, midi_pitch, duration, velocity], ...]
    }},
    ...
  ]
}}

CRITICAL: 
- Lead pitches MUST be from the valid list above
- Pad pitches MUST be 50-65
- time is relative to bar start (0.0 = beat 1, 0.5 = upbeat 1, 1.0 = beat 2, etc.)
- No two simultaneous notes 1 semitone apart
- Vary the rhythm every bar
- For {genre}: follow the genre rules strictly"""

    return prompt

# ─────────────────────────────────────────────────────────────────────────────
# CALL GPT-4o-mini
# ─────────────────────────────────────────────────────────────────────────────

def call_gpt(prompt: str, api_key: str) -> Optional[dict]:
    """Call GPT-4o-mini and return parsed JSON."""
    client = OpenAI(api_key=api_key)
    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": prompt},
            ],
            temperature=0.85,
            max_tokens=4000,
            response_format={"type": "json_object"},
        )
        raw = response.choices[0].message.content
        return json.loads(raw)
    except Exception as e:
        print(f"[ai_enhance] GPT call failed: {e}")
        return None

# ─────────────────────────────────────────────────────────────────────────────
# VALIDATE AND BUILD MIDI FROM AI OUTPUT
# ─────────────────────────────────────────────────────────────────────────────

def build_midi_from_ai(ai_data: dict, instrument_name: str,
                        bpm: int, genre: str, key: str,
                        is_lead: bool) -> Optional[bytes]:
    """
    Convert AI note data to a MIDI file.
    Validates every note: range, harmony police, scale membership.
    """
    if not MIDI_AVAILABLE:
        return None

    bars_data = ai_data.get("lead" if is_lead else "pad", [])
    if not bars_data:
        return None

    midi = MIDIFile(1)
    midi.addTempo(0, 0, bpm)

    # GM program: lead = synth saw (81), pad = synth pad (88)
    if is_lead:
        prog_map = {
            "eurobeat": 81, "rock": 81, "anime": 82,
            "jazz": 81, "funk": 81, "rap": 81,
            "country": 81, "classical": 80,
        }
        midi.addProgramChange(0, 0, 0, prog_map.get(genre, 81))
    else:
        midi.addProgramChange(0, 0, 0, 88)  # synth pad

    police = Police()
    pcs = scale_pcs(key, genre)
    pool = lead_pool(key, genre)
    lo = LEAD_LO if is_lead else BG_LO
    hi = LEAD_HI if is_lead else BG_HI

    notes_added = 0
    for bar_data in bars_data:
        bar_num = bar_data.get("bar", 0)
        bar_start = bar_num * 4.0
        notes = bar_data.get("notes", [])

        for note_ev in notes:
            if len(note_ev) < 4:
                continue
            t_rel, pitch, dur, vel = note_ev[0], note_ev[1], note_ev[2], note_ev[3]

            # Type safety
            try:
                t_rel = float(t_rel)
                pitch = int(pitch)
                dur   = float(dur)
                vel   = int(vel)
            except (TypeError, ValueError):
                continue

            abs_t = bar_start + t_rel

            # Range enforcement
            if pitch < lo or pitch > hi:
                # Try to shift into range
                while pitch > hi: pitch -= 12
                while pitch < lo: pitch += 12
                if pitch < lo or pitch > hi:
                    continue

            # Duration sanity
            if dur <= 0.01 or dur > 4.0:
                continue

            # Velocity sanity
            vel = max(40, min(120, vel))

            # Scale membership — for lead only
            if is_lead and pitch % 12 not in pcs:
                # Find nearest valid pitch
                fixed = nearest_valid(pitch, pool, police, abs_t)
                if fixed is None:
                    continue
                pitch = fixed

            # Harmony police
            if not police.ok(abs_t, pitch):
                # Try octave shift
                alt = pitch + 12 if pitch + 12 <= hi else pitch - 12
                if LEAD_LO <= alt <= hi and police.ok(abs_t, alt):
                    pitch = alt
                else:
                    continue

            police.reg(abs_t, pitch)

            try:
                midi.addNote(0, 0, pitch, abs_t, max(0.05, dur), vel)
                notes_added += 1
            except Exception:
                continue

    if notes_added == 0:
        return None

    buf = io.BytesIO()
    midi.writeFile(buf)
    print(f"[ai_enhance] {instrument_name}: {notes_added} notes generated")
    return buf.getvalue()

# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def enhance(midi_files: dict, api_key: Optional[str] = None) -> dict:
    """
    Drop-in enrichment for midi_builder.build_song() output.

    Usage:
        midi_files = build_song(mood=..., genre=..., ...)
        midi_files = enhance(midi_files)   # replaces lead + adds AI pad

    The _meta key is preserved unchanged.
    The existing lead instrument MIDI is replaced with AI-generated version.
    An AI synth pad is added as a new instrument.

    Returns the same dict format as build_song().
    """
    if not OPENAI_AVAILABLE:
        print("[ai_enhance] openai package not installed. pip install openai")
        return midi_files

    # Get API key
    if api_key is None:
        api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("[ai_enhance] No OPENAI_API_KEY found. Skipping AI enhancement.")
        return midi_files

    meta = midi_files.get("_meta", {})
    genre = meta.get("genre", "rock")
    key   = meta.get("key", "C")
    bpm   = meta.get("bpm", 120)

    print(f"[ai_enhance] Enhancing {genre} in {key} at {bpm} BPM...")

    # Build prompt and call GPT
    prompt   = build_prompt(meta)
    ai_data  = call_gpt(prompt, api_key)

    if ai_data is None:
        print("[ai_enhance] AI generation failed. Returning original.")
        return midi_files

    # Build AI lead MIDI
    lead_midi = build_midi_from_ai(ai_data, "ai_lead", bpm, genre, key, is_lead=True)
    if lead_midi:
        # Find and replace the existing lead instrument (index 2)
        instruments = meta.get("instruments", [])
        if len(instruments) > 2:
            old_lead_name = instruments[2]
            # Remove old lead
            if old_lead_name in midi_files:
                del midi_files[old_lead_name]
            # Add AI lead under same name so audio_render finds it
            midi_files[old_lead_name] = lead_midi
            print(f"[ai_enhance] Replaced '{old_lead_name}' with AI lead")
        else:
            midi_files["ai_lead"] = lead_midi

    # Build AI pad MIDI (background enrichment)
    pad_midi = build_midi_from_ai(ai_data, "ai_pad", bpm, genre, key, is_lead=False)
    if pad_midi:
        midi_files["ai_synth_pad"] = pad_midi
        # Add to instruments list in meta
        if "ai_synth_pad" not in meta.get("instruments", []):
            meta.setdefault("instruments", []).append("ai_synth_pad")

    print(f"[ai_enhance] Enhancement complete.")
    return midi_files


def enhance_from_request(midi_files: dict, api_key: Optional[str] = None) -> dict:
    """Alias for enhance() — for use in api_endpoint.py."""
    return enhance(midi_files, api_key)


# ─────────────────────────────────────────────────────────────────────────────
# STANDALONE TEST
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    from music_engine.midi_builder import build_song
    from music_engine.audio_render import render_song

    genre = sys.argv[1] if len(sys.argv) > 1 else "eurobeat"
    mood  = sys.argv[2] if len(sys.argv) > 2 else "euphoric"

    print(f"Building skeleton: {genre} / {mood}")
    midi_files = build_song(mood=mood, genre=genre)
    meta = midi_files["_meta"]
    print(f"Key: {meta['key']}  BPM: {meta['bpm']}  Bars: {meta['total_bars']}")

    print("Enhancing with AI...")
    midi_files = enhance(midi_files)

    print("Rendering audio...")
    audio = render_song({k:v for k,v in midi_files.items() if k!="_meta"},
                        bpm=meta["bpm"])
    if audio:
        fname = f"ai_enhanced_{genre}_{mood}.mp3"
        open(fname, "wb").write(audio)
        print(f"Saved: {fname}  ({len(audio)//1024} KB)")
    else:
        print("Render failed")
