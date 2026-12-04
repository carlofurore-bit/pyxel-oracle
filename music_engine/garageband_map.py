"""
music_engine/garageband_map.py
================================
Maps Pyxel Oracle instrument names to GarageBand patches.
Used to generate the README and the frontend instrument panel.

Also provides:
  - ZIP builder with named MIDI files + README
  - Instrument panel data for the frontend
"""

import io
import zipfile
import json
from typing import Dict, List

# ─────────────────────────────────────────────────────────────────────────────
# GARAGEBAND PATCH MAP
# Format: instrument_name -> {
#   "garageband": "Category > Patch Name",
#   "description": "what it sounds like",
#   "track_type": "Software Instrument" | "Drummer"
# }
# ─────────────────────────────────────────────────────────────────────────────

GB_MAP = {
    # BASS
    "bass_synth":     {"gb": "Bass > Moog Bass",             "desc": "Deep synth bass",        "type": "Software Instrument"},
    "bass_synth2":    {"gb": "Bass > Analog Bass",           "desc": "Punchy synth bass",      "type": "Software Instrument"},
    "bass_808":       {"gb": "Bass > 808 Bass",              "desc": "Sub 808 bass",           "type": "Software Instrument"},
    "bass_pick":      {"gb": "Bass > Picked Bass",           "desc": "Picked electric bass",   "type": "Software Instrument"},
    "bass_finger":    {"gb": "Bass > Fingered Bass",         "desc": "Fingered electric bass", "type": "Software Instrument"},
    "bass_fretless":  {"gb": "Bass > Fretless Bass",         "desc": "Fretless bass",          "type": "Software Instrument"},
    "bass_slap":      {"gb": "Bass > Slap Bass",             "desc": "Funk slap bass",         "type": "Software Instrument"},
    "contrabass":     {"gb": "Bass > Upright Bass",          "desc": "Acoustic upright bass",  "type": "Software Instrument"},

    # DRUMS
    "drums":          {"gb": "Drummer > Electronic Drummer", "desc": "Drum kit",               "type": "Drummer"},

    # SYNTH LEADS
    "synth_saw":      {"gb": "Synthesizer > Retro Synth (Sawtooth)", "desc": "Sawtooth lead synth",   "type": "Software Instrument"},
    "synth_lead":     {"gb": "Synthesizer > Retro Synth (Square)",   "desc": "Square wave lead",      "type": "Software Instrument"},
    "synth_square":   {"gb": "Synthesizer > Retro Synth (Square)",   "desc": "Square wave lead",      "type": "Software Instrument"},
    "synth_charang":  {"gb": "Synthesizer > Alchemy (Init)",         "desc": "Charang synth lead",    "type": "Software Instrument"},
    "synth_calliope": {"gb": "Synthesizer > Retro Synth (Sine)",     "desc": "Soft sine lead",        "type": "Software Instrument"},
    "synth_brass":    {"gb": "Synthesizer > Retro Synth (Sawtooth)", "desc": "Brass synth stab",      "type": "Software Instrument"},
    "synth_brass2":   {"gb": "Synthesizer > Retro Synth (Sawtooth)", "desc": "Bright brass synth",    "type": "Software Instrument"},

    # SYNTH PADS / BG
    "synth_pad":      {"gb": "Synthesizer > Alchemy (Atmosphere Pad)",  "desc": "Atmospheric pad",    "type": "Software Instrument"},
    "synth_warm":     {"gb": "Synthesizer > Alchemy (Warm Pad)",        "desc": "Warm sustain pad",   "type": "Software Instrument"},
    "synth_choir":    {"gb": "Synthesizer > Alchemy (Choir Pad)",       "desc": "Choir synth pad",    "type": "Software Instrument"},
    "synth_strings":  {"gb": "Strings > Studio Strings (Sustain)",      "desc": "Synth strings",      "type": "Software Instrument"},
    "synth_strings2": {"gb": "Strings > Studio Strings (Sustain)",      "desc": "Synth strings alt",  "type": "Software Instrument"},
    "synth_voice":    {"gb": "Synthesizer > Alchemy (Vocal Pad)",       "desc": "Vocal synth pad",    "type": "Software Instrument"},

    # KEYS / ELECTRIC
    "electric_piano": {"gb": "Piano > Electric Piano (Vintage)",        "desc": "Classic electric piano", "type": "Software Instrument"},
    "electric_piano2":{"gb": "Piano > Electric Piano (Vintage)",        "desc": "Electric piano alt",     "type": "Software Instrument"},
    "clavinet":       {"gb": "Piano > Clavinet",                        "desc": "Funky clavinet",         "type": "Software Instrument"},
    "piano":          {"gb": "Piano > Steinway Grand Piano",            "desc": "Grand piano",            "type": "Software Instrument"},
    "organ":          {"gb": "Organ > Classic Rock Organ",              "desc": "Rock organ",             "type": "Software Instrument"},
    "rock_organ":     {"gb": "Organ > Classic Rock Organ",              "desc": "Distorted rock organ",   "type": "Software Instrument"},

    # BRASS / WOODWIND
    "brass_section":  {"gb": "Brass > Section",                         "desc": "Brass section stab",    "type": "Software Instrument"},
    "trumpet":        {"gb": "Brass > Trumpet",                         "desc": "Solo trumpet",          "type": "Software Instrument"},
    "trombone":       {"gb": "Brass > Trombone",                        "desc": "Solo trombone",         "type": "Software Instrument"},
    "alto_sax":       {"gb": "Woodwind > Alto Saxophone",               "desc": "Alto saxophone",        "type": "Software Instrument"},
    "tenor_sax":      {"gb": "Woodwind > Tenor Saxophone",              "desc": "Tenor saxophone",       "type": "Software Instrument"},
    "flute":          {"gb": "Woodwind > Flute",                        "desc": "Concert flute",         "type": "Software Instrument"},

    # STRINGS
    "strings":        {"gb": "Strings > Studio Strings (Ensemble)",     "desc": "String ensemble",       "type": "Software Instrument"},
    "violin":         {"gb": "Strings > Solo Violin",                   "desc": "Solo violin",           "type": "Software Instrument"},

    # AI INSTRUMENTS
    "ai_lead":        {"gb": "Synthesizer > Retro Synth (Sawtooth)",    "desc": "AI-generated lead melody",    "type": "Software Instrument"},
    "ai_synth_pad":   {"gb": "Synthesizer > Alchemy (Atmosphere Pad)",  "desc": "AI-generated synth pad",      "type": "Software Instrument"},
}

GENRE_DRUMMER = {
    "eurobeat": "Drummer > Electronic Drummer (Kyoto)",
    "rock":     "Drummer > Rock Drummer (Kyle)",
    "funk":     "Drummer > R&B Drummer (Maurice)",
    "jazz":     "Drummer > Jazz Drummer (Aiden)",
    "rap":      "Drummer > Hip Hop Drummer (Anton)",
    "anime":    "Drummer > Electronic Drummer (Kyoto)",
    "classical":"Drummer > Percussion (Orchestral)",
    "country":  "Drummer > Country Drummer (Zak)",
}


def get_instrument_panel(instruments: List[str], genre: str) -> List[dict]:
    """
    Returns instrument panel data for the frontend.
    Each entry: {name, file, garageband_patch, description, track_type, freq}
    """
    from music_engine.midi_builder import FREQ
    panel = []
    for inst in instruments:
        if inst == "_meta": continue
        info = GB_MAP.get(inst, {})
        gb_patch = info.get("gb", "Synthesizer > Alchemy (Init)")
        # Override drums with genre-specific drummer
        if inst == "drums":
            gb_patch = GENRE_DRUMMER.get(genre, "Drummer > Electronic Drummer")
        panel.append({
            "name": inst,
            "file": f"{inst}.mid",
            "garageband_patch": gb_patch,
            "description": info.get("desc", inst.replace("_", " ").title()),
            "track_type": info.get("type", "Software Instrument"),
            "freq": FREQ.get(inst, "mid"),
        })
    return panel


def build_zip_with_readme(
    midi_files: dict,
    meta: dict,
    suno_audio: bytes = None,
    suno_prompt: str = ""
) -> bytes:
    """
    Build a ZIP containing:
    - Individual .mid files with descriptive names
    - garageband_setup.json (machine-readable patch map)
    - README.txt with exact GarageBand instructions
    - suno_audio.mp3 if provided
    """
    genre       = meta.get("genre", "rock")
    key         = meta.get("key", "C")
    bpm         = meta.get("bpm", 120)
    instruments = meta.get("instruments", [])
    sections    = meta.get("sections", [])

    panel = get_instrument_panel(instruments, genre)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:

        # MIDI files with descriptive names
        for inst, midi_bytes in midi_files.items():
            if inst == "_meta" or not isinstance(midi_bytes, bytes): continue
            info = GB_MAP.get(inst, {})
            desc = info.get("desc", inst).lower().replace(" ", "_")
            filename = f"midi/{inst}__{desc}.mid"
            zf.writestr(filename, midi_bytes)

        # Suno audio if available
        if suno_audio:
            zf.writestr("suno_audio.mp3", suno_audio)

        # GarageBand JSON map
        gb_json = {
            "project_bpm": bpm,
            "project_key": key,
            "genre": genre,
            "tracks": panel,
            "instructions": "Import each .mid file as a Software Instrument track. Set BPM to project_bpm."
        }
        zf.writestr("garageband_setup.json", json.dumps(gb_json, indent=2))

        # Human-readable README
        readme = _build_readme(meta, panel, suno_prompt)
        zf.writestr("README.txt", readme)

    return buf.getvalue()


def _build_readme(meta: dict, panel: List[dict], suno_prompt: str) -> str:
    genre = meta.get("genre", "rock")
    key   = meta.get("key", "C")
    bpm   = meta.get("bpm", 120)
    total = meta.get("total_seconds", 0)

    track_lines = []
    for p in panel:
        track_lines.append(
            f"  {p['file']:<35} → {p['garageband_patch']}"
        )

    readme = f"""PYXEL ORACLE — MUSIC GENERATION
================================
Genre:  {genre.upper()}
Key:    {key}
BPM:    {bpm}
Length: ~{total}s

HOW TO LOAD IN GARAGEBAND (Mac/iPad)
-------------------------------------
1. Open GarageBand → New Empty Project
2. Set BPM to {bpm} (top toolbar)
3. For EACH file in the /midi/ folder:
   a. Go to Tracks → New Software Instrument Track
   b. Drag the .mid file onto the new track
   c. Double-click the track header → Load the patch below

TRACK → GARAGEBAND PATCH
--------------------------
{chr(10).join(track_lines)}

TIP: The garageband_setup.json file contains the same info in
machine-readable format. Future versions of Pyxel Oracle will
auto-load this directly into GarageBand via AppleScript.

{"SUNO AI AUDIO" + chr(10) + "-" * 14 + chr(10) + "suno_audio.mp3 — AI-generated audio version" + chr(10) + "Prompt used: " + suno_prompt[:200] if suno_prompt else ""}

CHORD PROGRESSIONS
------------------
"""
    sections = meta.get("sections", [])
    for sec in sections:
        prog = sec.get("progression", [])
        if prog:
            readme += f"  {sec['name'].upper()}: {' | '.join(prog[:8])}\n"

    return readme
