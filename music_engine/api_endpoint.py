"""
music_engine/api_endpoint.py
============================
FastAPI endpoint for music generation.
Add to api.py with: exec(open('music_engine/api_endpoint.py').read())
Or paste the router at the bottom of api.py.

POST /api/music/generate
Returns a ZIP file with:
  - one .mid per instrument
  - metadata.json
  - README.txt (instructions for GarageBand/Ableton)
"""

import zipfile
import io
import json
from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional, List
import base64

music_router = APIRouter()


class MusicRequest(BaseModel):
    mood: Optional[str] = "melancholic"   # melancholic|triumphant|tense|euphoric|mysterious|romantic|aggressive|peaceful — None = prompt-only
    genre: Optional[str] = "rock"         # rock|country|anime|eurobeat|classical|jazz|funk|rap — None = prompt-only
    bpm: Optional[int] = None             # None = auto from mood+genre
    structure: str = "standard"           # standard|short|extended|loop
    instruments: Optional[List[str]] = None   # None = auto from genre
    custom_chords: Optional[List[str]] = None # musician mode: ["C min","F min","Ab maj","Bb maj"]
    seed: Optional[int] = None            # for reproducibility
    suno_prompt: Optional[str] = None     # custom Suno prompt (overrides auto-generated)
    use_suno: bool = True                 # set False to use MIDI/FluidSynth only
    song_title: Optional[str] = None      # optional title for the song
    lyrics: Optional[str] = None          # optional lyrics (if None = instrumental)
    instrumental: bool = True             # True = no vocals
    prompt_only: bool = False             # True = ignore genre/mood, use suno_prompt directly
    vocal_style: Optional[str] = None     # "samples" (mostly instrumental + brief vocals) or "full" (singing throughout)
    vocal_text: Optional[str] = None      # exact text for vocal samples mode (e.g. "mmm... dubito")
    vocal_mode: str = "chorus"            # "jpop_hook", "jpop_rap" (anime only) or "chorus" (separate overlay)
    voice_gender: str = "male"            # "male" or "female" — hint for Suno vocal generation
    sfx: Optional[List[str]] = None       # custom sound effects (e.g. ["monkey screams", "ferrari roar"])


@music_router.post("/api/music/generate")
async def generate_music(req: MusicRequest):
    """
    Generate a complete multi-track MIDI song.
    Returns base64-encoded ZIP containing one .mid per instrument.
    """
    try:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).parent.parent))

        from music_engine.midi_builder import build_song, MIDI_AVAILABLE
        from music_engine.theory import MOODS, GENRES

        # Apply advanced theory (odd meters, jazz harmony, 22 scales)
        try:
            from music_engine.theory_extensions import apply_extensions
            apply_extensions()
        except Exception:
            pass

        if not MIDI_AVAILABLE:
            return {"success": False, "error": "midiutil not installed on server. Run: pip install midiutil"}

        # ── Prompt-only mode: skip genre/mood validation, use Suno directly ──
        is_prompt_only = req.prompt_only or (req.suno_prompt and not req.genre and not req.mood)

        # Use defaults for MIDI generation if genre/mood not set
        effective_genre = req.genre or "rock"
        effective_mood = req.mood or "melancholic"

        # Validate inputs (skip if prompt-only)
        # For genres known to Suno but not in theory.py (e.g. "cinema"),
        # fall back to a similar genre for the MIDI skeleton
        SUNO_GENRE_FALLBACK = {"cinema": "classical"}  # cinema uses orchestral skeleton

        if not is_prompt_only:
            if effective_mood not in MOODS:
                return {"success": False, "error": f"Unknown mood '{effective_mood}'. Valid: {list(MOODS.keys())}"}
            if effective_genre not in GENRES:
                if effective_genre in SUNO_GENRE_FALLBACK:
                    midi_genre = SUNO_GENRE_FALLBACK[effective_genre]
                    print(f"[MIDI] Genre '{effective_genre}' → using '{midi_genre}' for MIDI skeleton")
                else:
                    return {"success": False, "error": f"Unknown genre '{effective_genre}'. Valid: {list(GENRES.keys()) + list(SUNO_GENRE_FALLBACK.keys())}"}
            else:
                midi_genre = effective_genre
        else:
            midi_genre = effective_genre if effective_genre in GENRES else SUNO_GENRE_FALLBACK.get(effective_genre, "rock")

        # Auto-select structure based on genre
        structure = req.structure
        if effective_genre == "rap" and structure not in ("loop",):
            structure = "loop"

        # Generate MIDI skeleton (always — needed for ZIP even in prompt-only mode)
        midi_files = build_song(
            mood=effective_mood,
            genre=midi_genre,
            bpm=req.bpm,
            structure_name=structure,
            custom_progression=req.custom_chords,
            instruments=req.instruments,
            seed=req.seed,
        )

        # AI enhancement — replaces lead with GPT-4o-mini generated melody
        try:
            import os
            openai_key = os.environ.get("OPENAI_API_KEY")
            if openai_key:
                from music_engine.ai_enhance import enhance
                midi_files = enhance(midi_files, api_key=openai_key)
                print("[API] AI enhancement applied")
            else:
                print("[API] No OPENAI_API_KEY — skipping AI enhancement")
        except Exception as _ae:
            print(f"[API] AI enhance failed (non-fatal): {_ae}")

        meta = midi_files.pop("_meta", {})

        # Render audio FIRST — needed for ZIP inclusion
        audio_b64 = None
        audio_format = "mp3"
        audio_bytes = None
        try:
            import os as _os

            # Try kie.ai Suno V5 first
            kie_key = _os.environ.get("KIE_API_KEY") or _os.environ.get("SUNO_API_KEY")
            if kie_key and getattr(req, "use_suno", True):
                try:
                    from music_engine.suno_render import render_with_suno
                    suno_input = dict(midi_files)

                    # ── Collect ALL user intent ──
                    custom_p = getattr(req, "suno_prompt", None) or ""
                    vocal_style = getattr(req, "vocal_style", None)
                    vocal_text = getattr(req, "vocal_text", None) or ""
                    is_instrumental = getattr(req, "instrumental", True)
                    sfx_list = list(getattr(req, "sfx", None) or [])

                    # ── VALIDATIONS ──
                    warnings = []

                    # SFX limit: max 3
                    if len(sfx_list) > 3:
                        warnings.append(f"Too many effects ({len(sfx_list)}). Max 3 — trimmed to first 3.")
                        print(f"[SFX] Warning: {len(sfx_list)} effects, trimming to 3")
                        sfx_list = sfx_list[:3]

                    # Reference count in prompt: max 2 (or 1 with lyrics)
                    if custom_p:
                        from music_engine.suno_render import count_references_in_prompt
                        ref_count = count_references_in_prompt(custom_p)
                        has_lyrics = bool(getattr(req, "lyrics", None))
                        max_refs = 1 if has_lyrics else 2
                        if ref_count > max_refs:
                            warnings.append(
                                f"Too specific: {ref_count} style references in prompt "
                                f"(max {max_refs}{' with lyrics' if has_lyrics else ''}). "
                                f"Fewer references = higher quality output."
                            )
                            print(f"[PROMPT] Warning: {ref_count} references (max {max_refs})")

                    # ── Auto-detect vocal intent from prompt text ──
                    # Only if user didn't explicitly set vocal mode in UI
                    if is_instrumental and not vocal_style and custom_p:
                        vocal_words = [
                            "voice","vocal","sing","lyrics","spoken","whisper",
                            "shout","scream","chant","rapping","say ","says ",
                            "voce","cantare","canto","testo","parole","grida",
                            "urla","parlare","dire","detto","sussurrare","mmm",
                        ]
                        if any(w in custom_p.lower() for w in vocal_words):
                            vocal_style = "samples"
                            print(f"[auto-detect] Vocal intent in prompt → samples mode")

                    # ── Determine Suno instrumental flag ──
                    has_sfx = len(sfx_list) > 0
                    has_vocal_samples = vocal_style == "samples"
                    has_full_vocals = vocal_style == "full" and not is_instrumental
                    vocal_mode = getattr(req, "vocal_mode", "chorus")

                    # J-pop hook/rap mode: vocals are lyrics IN the main song
                    is_jpop_hook = (vocal_mode in ("jpop_hook", "jpop_rap") and vocal_text
                                    and meta.get("genre") == "anime")

                    if has_full_vocals or is_jpop_hook:
                        suno_instrumental = False
                    else:
                        suno_instrumental = True

                    if sfx_list:
                        print(f"[SFX] Effects: {sfx_list}")

                    suno_meta = dict(meta,
                        genre=effective_genre,  # use actual genre (e.g. "cinema"), not MIDI fallback
                        song_title=getattr(req,"song_title",None),
                        lyrics=getattr(req,"lyrics",None) if has_full_vocals else None,
                        instrumental=suno_instrumental,
                        _sfx_list=sfx_list,
                        _vocal_style=vocal_style,
                        _vocal_text=vocal_text,
                        _vocal_mode=getattr(req, "vocal_mode", "chorus"),
                        _voice_gender=getattr(req, "voice_gender", "male"),
                        _has_sfx=has_sfx,
                        _has_vocal_samples=has_vocal_samples)

                    # ── Store custom prompt ──
                    if custom_p:
                        suno_meta["_custom_prompt"] = custom_p
                    elif is_prompt_only and req.suno_prompt:
                        suno_meta["_custom_prompt"] = req.suno_prompt

                    suno_input["_meta"] = suno_meta
                    audio_bytes = render_with_suno(suno_input, api_key=kie_key)
                    if audio_bytes:
                        print(f"[kie.ai] Preview ready: {len(audio_bytes)//1024}KB")

                        # ── Mix in real SFX from Freesound ──
                        if sfx_list:
                            try:
                                from music_engine.sfx_mixer import mix_sfx_into_track, is_available as sfx_available
                                import os as _sfx_os
                                _fs_key = _sfx_os.environ.get("FREESOUND_API_KEY", "")
                                print(f"[SFX] FREESOUND_API_KEY set: {bool(_fs_key)} (len={len(_fs_key)})")
                                try:
                                    from pydub import AudioSegment
                                    print(f"[SFX] pydub: installed")
                                except ImportError:
                                    print(f"[SFX] pydub: NOT INSTALLED — run: pip install pydub")
                                if sfx_available():
                                    mixed_bytes, sfx_report = mix_sfx_into_track(
                                        track_bytes=audio_bytes,
                                        sfx_tags=sfx_list,
                                        vocal_text=vocal_text,
                                        sections=meta.get("sections", []),
                                        bpm=meta.get("bpm", 120),
                                    )
                                    if mixed_bytes and mixed_bytes != audio_bytes:
                                        audio_bytes = mixed_bytes
                                        print(f"[SFX] Mixed {len(sfx_report)} effects into track")
                                        for r in sfx_report:
                                            if r.get("count"):
                                                print(f"  → {r['tag']}: {r['count']}x at {r.get('timestamps_ms', [])}")
                                            elif r.get("error"):
                                                print(f"  → {r['tag']}: {r['error']}")
                                else:
                                    print("[SFX] Not available — check FREESOUND_API_KEY and pydub install above")
                            except Exception as _sfx_e:
                                print(f"[SFX] Mix failed (non-fatal): {_sfx_e}")

                        # ── Mix in vocal samples (ONLY for chorus mode) ──
                        # J-pop hook mode: vocals are already in the main Suno track
                        # Chorus mode: generates a separate acapella track and overlays
                        vocal_mode_used = getattr(req, "vocal_mode", "chorus")
                        if vocal_text and vocal_mode_used not in ("jpop_hook", "jpop_rap"):
                            try:
                                from music_engine.sfx_mixer import mix_vocal_samples_into_track
                                print(f"[VOCAL] Chorus mode: generating overlay for '{vocal_text[:60]}...'")
                                vocal_result = mix_vocal_samples_into_track(
                                    track_bytes=audio_bytes,
                                    vocal_text=vocal_text,
                                    genre=meta.get("genre", "rock"),
                                    mood=meta.get("mood", "aggressive"),
                                    key=meta.get("key", "C"),
                                    sections=meta.get("sections", []),
                                    bpm=meta.get("bpm", 120),
                                    voice_gender=getattr(req, "voice_gender", "male"),
                                )
                                if vocal_result and vocal_result != audio_bytes:
                                    audio_bytes = vocal_result
                                    print(f"[VOCAL] Sung vocals mixed into track")
                                else:
                                    print(f"[VOCAL] No change — vocal generation may have failed")
                            except Exception as _vocal_e:
                                import traceback as _vtb
                                print(f"[VOCAL] Mix failed (non-fatal): {_vocal_e}")
                                print(_vtb.format_exc()[:300])
                        elif vocal_text and vocal_mode_used in ("jpop_hook", "jpop_rap"):
                            print(f"[VOCAL] {vocal_mode_used} mode — vocals in main Suno track, no overlay needed")

                    else:
                        print("[kie.ai] Suno returned no audio")
                except Exception as _se:
                    print(f"[kie.ai] Error: {_se}")

            # Fallback: FluidSynth (graceful — only if available)
            if not audio_bytes and not getattr(req, "use_suno", True):
                try:
                    from music_engine.audio_render import render_song
                    audio_bytes = render_song(dict(midi_files), bpm=meta.get("bpm", 120))
                    if audio_bytes:
                        print(f"[FluidSynth] Preview ready: {len(audio_bytes)//1024}KB")
                except FileNotFoundError:
                    print("[FluidSynth] SoundFont not found — skipping (install FluidSynth for MIDI preview)")
                except Exception as _fe:
                    print(f"[FluidSynth] Not available: {_fe}")

            if audio_bytes:
                audio_b64 = base64.b64encode(audio_bytes).decode()
                if audio_bytes[:4] == b"RIFF":
                    audio_format = "wav"

        except Exception as _ae:
            import traceback as _tb
            print(f"[Audio render] failed: {_ae}")
            print(_tb.format_exc()[:500])

        # ── Transcribe Suno audio → MIDI (replaces algorithmic skeleton with actual audio) ──
        if audio_bytes:
            try:
                from music_engine.audio_to_midi import transcribe_audio_to_midi, is_available as _atm_available
                if _atm_available():
                    transcribed = transcribe_audio_to_midi(
                        audio_bytes, bpm=meta.get("bpm", 120)
                    )
                    if transcribed:
                        midi_files = transcribed  # replace skeleton with real transcription
                        print(f"[audio_to_midi] MIDI now matches Suno audio")
                    else:
                        print(f"[audio_to_midi] Transcription returned empty — keeping original MIDI")
                else:
                    print("[audio_to_midi] Not available — pip install basic-pitch — keeping original MIDI")
            except Exception as _atm_e:
                print(f"[audio_to_midi] Failed (non-fatal): {_atm_e}")

        # Build ZIP with GarageBand setup (AFTER audio so we can include it)
        try:
            from music_engine.garageband_map import build_zip_with_readme
            suno_prompt_used = getattr(req, "suno_prompt", "") or ""
            zip_bytes = build_zip_with_readme(
                midi_files, meta,
                suno_audio=audio_bytes if audio_bytes else None,
                suno_prompt=suno_prompt_used
            )
        except Exception as _ze:
            print(f"[ZIP] garageband_map failed: {_ze}, using basic ZIP")
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for instrument, midi_bytes_item in midi_files.items():
                    zf.writestr(f"{instrument}.mid", midi_bytes_item)
                zf.writestr("metadata.json", json.dumps(meta, indent=2))
            zip_bytes = zip_buf.getvalue()
        zip_b64 = base64.b64encode(zip_bytes).decode()

        # Build instrument panel for frontend
        try:
            from music_engine.garageband_map import get_instrument_panel
            instrument_panel = get_instrument_panel(
                meta.get("instruments", []), req.genre
            )
        except Exception:
            instrument_panel = []

        return {
            "success": True,
            "zip_b64": zip_b64,
            "metadata": meta,
            "filename": f"pyxeloracle_{req.genre}_{req.mood}.zip",
            "audio_b64": audio_b64,
            "audio_format": audio_format,
            "instrument_panel": instrument_panel,
            "suno_used": bool(audio_bytes and kie_key),
            "warnings": warnings if 'warnings' in dir() else [],
        }

    except Exception as e:
        import traceback
        return {"success": False, "error": str(e), "traceback": traceback.format_exc()}


@music_router.get("/api/music/options")
async def get_music_options():
    """Return available moods, genres, instruments."""
    from music_engine.theory import MOODS, GENRES, GM_INSTRUMENTS
    from music_engine.midi_builder import GENRE_POOLS as GENRE_INSTRUMENTS
    return {
        "moods": {k: {"tempo_range": v["tempo_range"], "feel": v["feel"]} for k, v in MOODS.items()},
        "genres": {k: {"description": v["description"]} for k, v in GENRES.items()},
        "instruments": list(GM_INSTRUMENTS.keys()),
        "default_instruments": GENRE_INSTRUMENTS,
        "structures": ["standard", "short", "extended"],
    }


def _build_readme(meta: dict, instruments: List[str]) -> str:
    return f"""PYXEL ORACLE — MUSIC GENERATION
================================
Generated: {meta.get('genre', '?').upper()} / {meta.get('mood', '?').upper()}
BPM: {meta.get('bpm', '?')}
Structure: {' → '.join(meta.get('structure', []))}
Total length: ~{meta.get('total_seconds', '?')} seconds

FILES IN THIS ZIP
-----------------
{chr(10).join(f'  {i}.mid — {i} track' for i in instruments)}
  metadata.json — full song structure and chord progressions

HOW TO USE IN GARAGEBAND (Mac/iPad)
------------------------------------
1. Open GarageBand → New Project
2. For each .mid file:
   a. Drag the .mid file into the GarageBand timeline
   b. GarageBand will create a Software Instrument track automatically
   c. Click the track's instrument icon to change the sound
      — bass tracks: use "Bass" → "Electric Bass Picked"
      — guitar tracks: use "Guitar" → "British Invasion" or "Hard Rock"
      — drums track: use "Drums" → any kit
      — synth tracks: use "Synthesizer" → explore patches
3. Set the project BPM to {meta.get('bpm', 120)} (top toolbar)
4. Press Play to hear everything together

HOW TO USE IN ABLETON LIVE
---------------------------
1. New Set → drag each .mid into an empty MIDI track
2. Add an instrument plugin to each track (Simpler, Operator, etc.)
3. Set master tempo to {meta.get('bpm', 120)} BPM
4. Drum track: use a Drum Rack with standard GM mapping

HOW TO USE IN LOGIC PRO
-----------------------
1. New Project → drag .mid files in
2. Each becomes a Software Instrument track
3. Match BPM in the transport bar: {meta.get('bpm', 120)}

CHORD PROGRESSIONS BY SECTION
-------------------------------
{chr(10).join(f'  {s["name"].upper()}: {" | ".join(s["progression"])}' for s in meta.get('sections', []))}

NOTE ON CUSTOMISATION
---------------------
The chord progressions follow a weighted harmonic graph tuned for the
'{meta.get('genre', '?')}' genre and '{meta.get('mood', '?')}' mood.
Each generation is slightly randomised — regenerate with the same settings
for variations, or use Musician Mode in the app to set your own chords.
"""




class PromptOptimizeRequest(BaseModel):
    user_description: str
    genre: str = "eurobeat"
    mood: str = "euphoric"
    key: Optional[str] = None
    bpm: Optional[int] = None


# Words that indicate user wants vocals (multi-language)
VOCAL_INDICATORS = [
    "voice", "vocal", "vocals", "sing", "singing", "lyrics", "lyric",
    "chorus", "verse", "rap", "rapping", "spoken", "whisper", "shout",
    "scream", "talk", "say", "chant",
    # Italian
    "voce", "cantare", "canto", "testo", "parole", "grida", "urla",
    "parlare", "dire", "detto", "sussurrare",
    # Common patterns
    "mmm", "ohh", "aah", "la la", "na na",
]

def detect_vocal_intent(text: str) -> bool:
    """Detect if user's prompt implies they want vocals/voice."""
    lower = text.lower()
    return any(word in lower for word in VOCAL_INDICATORS)


@music_router.post("/api/music/optimize-prompt")
async def optimize_music_prompt(req: PromptOptimizeRequest):
    """
    Takes user's free-text description and returns an optimized Suno prompt.
    PRESERVES creative and unusual elements — only reformats for Suno's constraints.
    """
    try:
        import os

        has_vocals = detect_vocal_intent(req.user_description)

        # Use Gemini Flash (88% cheaper) via provider router, falls back to OpenAI
        try:
            from voice_mirror.providers import llm_call
            system_prompt = (
                "You format music prompts for Suno AI. Your #1 rule: PRESERVE every creative "
                "and unusual element the user described. Sound effects (car engines, animal sounds, "
                "ambient noise), specific vocal instructions, spoken word, emotional delivery notes — "
                "ALL of these must appear in your output.\n\n"
                "Rules:\n"
                "- Output must be under 500 characters\n"
                "- Keep the user's language if it's not English — Suno handles many languages\n"
                "- Add genre/mood/production descriptors to help Suno, but NEVER remove the user's specific requests\n"
                "- If user mentions voice, singing, spoken word, or specific vocal lines → include them\n"
                "- If user mentions sound effects → include them as-is (Suno can generate these)\n"
                "- Format: [genre tags] description with all user elements preserved\n"
                "- Output ONLY the prompt, no explanation"
            )
            user_content = (
                f"Genre context: {req.genre} / {req.mood}\n"
                f"User's description:\n{req.user_description}\n\n"
                f"Format this for Suno (under 500 chars). Preserve ALL creative elements."
            )
            prompt = await llm_call(
                system_prompt=system_prompt,
                user_content=user_content,
                provider="gemini_flash",
                temperature=0.3,
                max_tokens=300,
            )
            prompt = prompt.strip('"').strip("'").strip("`")
        except Exception:
            # Fallback: no LLM available — just trim and add genre tags
            genre_tag = f"[{req.genre}]" if req.genre else ""
            mood_tag = f"[{req.mood}]" if req.mood else ""
            prompt = f"{genre_tag} {mood_tag} {req.user_description}".strip()

        # Ensure under 500 chars
        if len(prompt) > 500:
            prompt = prompt[:497] + "..."

        return {
            "success": True,
            "optimized_prompt": prompt,
            "length": len(prompt),
            "valid": len(prompt) <= 500,
            "warnings": ["Over 500 chars — trimmed" if len(prompt) >= 497 else ""],
            "detected_vocals": has_vocals,
        }
    except Exception as e:
        import traceback
        return {"success": False, "error": str(e)}


@music_router.post("/api/music/instrument-panel")
async def get_instrument_panel(req: MusicRequest):
    """
    Returns the GarageBand instrument panel for a set of instruments.
    Call after generate to get patch suggestions.
    """
    try:
        from music_engine.garageband_map import get_instrument_panel
        from music_engine.midi_builder import select_instruments
        instruments = req.instruments or select_instruments(req.genre)
        panel = get_instrument_panel(instruments, req.genre)
        return {"success": True, "panel": panel}
    except Exception as e:
        return {"success": False, "error": str(e)}

@music_router.get("/api/music/corpus")
async def corpus_stats():
    """Return stats about the learned MIDI corpus."""
    try:
        from music_engine.apply_learned_transitions import get_corpus_stats
        return get_corpus_stats()
    except Exception as e:
        return {"status": "error", "error": str(e)}


@music_router.post("/api/music/corpus/build")
async def build_corpus(genres: list = None, max_files: int = 200):
    """
    Trigger corpus parsing in the background.
    Downloads Lakh clean MIDI subset and builds learned_transitions.json.
    This can take 10-30 minutes depending on genres and file count.
    """
    import asyncio
    from pathlib import Path as _Path

    if genres is None:
        genres = ["rock", "jazz", "classical"]

    async def run_parser():
        try:
            from music_engine.corpus_parser import main as parse_main
            parse_main(
                genres=genres,
                midi_dir=None,
                data_dir=_Path("data/midi_corpus"),
                max_files_per_genre=max_files,
            )
        except Exception as e:
            print(f"[Corpus] Build failed: {e}")

    asyncio.create_task(run_parser())
    return {
        "status": "started",
        "genres": genres,
        "max_files_per_genre": max_files,
        "message": "Corpus parsing started in background. Check /api/music/corpus for progress.",
    }
