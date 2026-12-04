"""
music_engine/sfx_mixer.py
=========================
Fetches real sound effects from Freesound.org and mixes them
into a Suno-generated MP3 at musically sensible positions.

SETUP:
  1. Register at freesound.org → get API key
  2. Set: $env:FREESOUND_API_KEY = "your_key"
  3. pip install pydub requests
  4. ffmpeg must be installed (pydub needs it for MP3)

FLOW:
  Suno MP3 → pydub AudioSegment
  For each SFX tag → search Freesound → download best match
  → place at strategic timestamps (section breaks, drops, builds)
  → export composited MP3
"""

import os
import io
import json
import random
import requests
import logging
from typing import List, Optional, Tuple
from pathlib import Path

# KIE.ai constants (same as suno_render.py)
KIE_BASE      = "https://api.kie.ai"
POLL_INTERVAL = 5
MAX_WAIT      = 300

logger = logging.getLogger("sfx_mixer")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setLevel(logging.INFO)
    logger.addHandler(_handler)

FREESOUND_BASE = "https://freesound.org/apiv2"
CACHE_DIR = Path(__file__).parent.parent / "data" / "sfx_cache"


def _get_api_key() -> str:
    return os.environ.get("FREESOUND_API_KEY", "")


def _ensure_cache():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def search_freesound(query: str, api_key: str = "",
                     max_duration: float = 8.0,
                     min_rating: float = 3.0) -> Optional[dict]:
    """
    Search Freesound for the best matching sound effect.
    Returns dict with id, name, duration, preview URL, or None.
    """
    api_key = api_key or _get_api_key()
    if not api_key:
        logger.warning("[SFX] No FREESOUND_API_KEY set")
        return None

    try:
        resp = requests.get(
            f"{FREESOUND_BASE}/search/text/",
            params={
                "query": query,
                "filter": f"duration:[0.3 TO {max_duration}]",
                "sort": "rating_desc",
                "fields": "id,name,duration,avg_rating,previews,tags,num_downloads",
                "page_size": 10,
                "token": api_key,
            },
            timeout=10,
        )
        data = resp.json()
        results = data.get("results", [])
        if not results:
            logger.warning(f"[SFX] No results for '{query}'")
            return None

        # Pick best: prefer highly downloaded + well rated
        # Score = downloads * rating to balance popularity and quality
        scored = []
        for r in results:
            rating = r.get("avg_rating", 0) or 0
            downloads = r.get("num_downloads", 0) or 0
            if rating >= min_rating or downloads > 100:
                scored.append({
                    "id": r["id"],
                    "name": r["name"],
                    "duration": r.get("duration", 1.0),
                    "rating": rating,
                    "downloads": downloads,
                    "preview_url": (r.get("previews") or {}).get(
                        "preview-hq-mp3",
                        (r.get("previews") or {}).get("preview-lq-mp3", "")
                    ),
                    "score": downloads * max(rating, 1),
                })

        if not scored:
            # Fallback: just take the first result
            r = results[0]
            return {
                "id": r["id"],
                "name": r["name"],
                "duration": r.get("duration", 1.0),
                "preview_url": (r.get("previews") or {}).get(
                    "preview-hq-mp3",
                    (r.get("previews") or {}).get("preview-lq-mp3", "")
                ),
            }

        # Sort by score, pick best
        scored.sort(key=lambda x: x["score"], reverse=True)
        best = scored[0]
        logger.info(f"[SFX] Found '{best['name']}' for '{query}' "
                     f"(rating={best['rating']}, downloads={best['downloads']})")
        return best

    except Exception as e:
        logger.error(f"[SFX] Freesound search error for '{query}': {e}")
        return None


def download_sfx(sound_info: dict, api_key: str = "") -> Optional[bytes]:
    """
    Download a sound effect preview from Freesound.
    Uses cached version if available.
    """
    api_key = api_key or _get_api_key()
    if not sound_info:
        return None

    _ensure_cache()
    sound_id = sound_info["id"]
    cache_path = CACHE_DIR / f"{sound_id}.mp3"

    # Check cache
    if cache_path.exists():
        logger.info(f"[SFX] Cache hit: {sound_info['name']}")
        return cache_path.read_bytes()

    # Download preview (doesn't require OAuth, just API key in URL)
    url = sound_info.get("preview_url", "")
    if not url:
        logger.warning(f"[SFX] No preview URL for {sound_info['name']}")
        return None

    try:
        resp = requests.get(url, timeout=30)
        if resp.status_code == 200 and len(resp.content) > 1000:
            # Cache it
            cache_path.write_bytes(resp.content)
            logger.info(f"[SFX] Downloaded '{sound_info['name']}' ({len(resp.content)//1024}KB)")
            return resp.content
        else:
            logger.warning(f"[SFX] Download failed: {resp.status_code}")
            return None
    except Exception as e:
        logger.error(f"[SFX] Download error: {e}")
        return None


def compute_placement_timestamps(track_duration_ms: int,
                                  num_effects: int,
                                  sections: list = None,
                                  bpm: int = 120) -> List[int]:
    """
    Compute musically sensible timestamps for SFX placement.
    Places effects at section boundaries, drops, and builds.
    Returns list of (timestamp_ms, slot_type) tuples.
    slot_type: "intro", "drop", "buildup", "transition" — for logging.
    """
    if track_duration_ms < 5000:
        return [(500, "intro")]

    bar_ms = int(60000 / bpm * 4)  # one bar in ms
    beat_ms = int(60000 / bpm)     # one beat in ms

    # ── Priority slots (best moments for SFX, in order) ──
    # 1. INTRO — first 2 bars. Effect lands immediately, sets the tone.
    # 2. PRE-DROP — last beat before a new section. The pause before the beat drops.
    # 3. SECTION START — first beat of chorus/verse. Right when energy changes.
    # These are the ONLY places we put effects. No random scattering.

    slots = []

    # Slot 1: INTRO (always — 1 bar in, on the downbeat)
    intro_ts = bar_ms  # end of first bar
    if intro_ts < track_duration_ms:
        slots.append((intro_ts, "intro"))

    if sections and len(sections) >= 2:
        current_ms = 0
        for i, section in enumerate(sections):
            bars = len(section.get("progression", [])) or 4
            section_end_ms = current_ms + (bars * bar_ms)
            section_name = (section.get("name") or "").lower()

            if i > 0:
                # Slot 2: PRE-DROP — one beat before this section starts
                # This is the musical "pause" moment right before the beat drops
                pre_drop = current_ms - beat_ms
                if pre_drop > bar_ms * 2 and pre_drop < track_duration_ms - 2000:
                    slots.append((pre_drop, f"pre-drop→{section_name}"))

                # Slot 3: SECTION HIT — first beat of the new section
                # The moment the new energy lands
                hit = current_ms + beat_ms  # one beat into the section (not on 0 — needs the downbeat clear)
                if hit < track_duration_ms - 2000:
                    # Only for high-energy sections (chorus, drop, climax)
                    if any(w in section_name for w in ["chorus", "drop", "hook", "climax", "bridge"]):
                        slots.append((hit, f"hit→{section_name}"))

            current_ms = section_end_ms

    # If no sections or very few slots, add a couple of structural guesses
    if len(slots) < 2:
        # Guess: 30% in = verse→chorus transition
        slots.append((int(track_duration_ms * 0.30) - beat_ms, "pre-drop-guess"))
        # Guess: 60% in = second chorus or bridge
        slots.append((int(track_duration_ms * 0.60), "midpoint"))

    # Deduplicate (within 2 bars of each other = same moment)
    slots.sort(key=lambda x: x[0])
    deduped = [slots[0]]
    for ts, label in slots[1:]:
        if ts - deduped[-1][0] > bar_ms * 2:
            deduped.append((ts, label))
    slots = deduped

    # Limit: each effect appears at most TWICE. Once is fine. Precision > quantity.
    max_slots = num_effects * 2
    if len(slots) > max_slots:
        # Keep intro + best drop moments
        slots = slots[:max_slots]

    print(f"[SFX] Placement plan ({len(slots)} slots):")
    for ts, label in slots:
        print(f"  → {ts}ms ({label})")

    return slots


def mix_sfx_into_track(track_bytes: bytes,
                        sfx_tags: List[str],
                        vocal_text: str = "",
                        sections: list = None,
                        bpm: int = 120,
                        api_key: str = "") -> Tuple[Optional[bytes], List[dict]]:
    """
    Main entry point: takes Suno MP3 + SFX tag list,
    fetches real sounds from Freesound, mixes them in.

    Returns: (composited_mp3_bytes, sfx_report)
    sfx_report = [{"tag": "monkey screams", "sound": "Howler Monkey Call", "timestamps": [3200, 15400]}]
    """
    api_key = api_key or _get_api_key()
    if not api_key:
        logger.warning("[SFX] No FREESOUND_API_KEY — skipping SFX compositing")
        return track_bytes, []

    if not sfx_tags:
        return track_bytes, []

    try:
        from pydub import AudioSegment
    except ImportError:
        print("[SFX] ERROR: pydub not installed! Run: pip install pydub")
        return track_bytes, []

    # Check ffmpeg
    import shutil
    if not shutil.which("ffmpeg"):
        print("[SFX] ERROR: ffmpeg not found in PATH! pydub needs ffmpeg for MP3 processing.")
        print("[SFX] Install: winget install ffmpeg  OR  choco install ffmpeg")
        return track_bytes, []

    try:
        # Load the base track
        base_track = AudioSegment.from_file(io.BytesIO(track_bytes), format="mp3")
        track_duration_ms = len(base_track)
        logger.info(f"[SFX] Base track: {track_duration_ms}ms, mixing {len(sfx_tags)} effects")

        # Search and download each SFX
        sfx_audio = {}  # tag → AudioSegment
        sfx_report = []

        for tag in sfx_tags:
            sound_info = search_freesound(tag, api_key=api_key)
            if not sound_info:
                sfx_report.append({"tag": tag, "sound": None, "error": "Not found on Freesound"})
                continue

            sound_bytes = download_sfx(sound_info, api_key=api_key)
            if not sound_bytes:
                sfx_report.append({"tag": tag, "sound": sound_info["name"], "error": "Download failed"})
                continue

            try:
                sfx_segment = AudioSegment.from_file(io.BytesIO(sound_bytes), format="mp3")
                # SFX volume: BELOW the track, never louder than the music
                track_loudness = base_track.dBFS
                sfx_loudness = sfx_segment.dBFS
                volume_adjust = (track_loudness - sfx_loudness) - 5  # -5dB below track
                sfx_segment = sfx_segment + volume_adjust

                # Trim: max 2s, punchy
                if len(sfx_segment) > 2000:
                    sfx_segment = sfx_segment[:2000].fade_out(300)

                sfx_audio[tag] = sfx_segment
                print(f"[SFX] Loaded '{sound_info['name']}' for '{tag}' "
                      f"({len(sfx_segment)}ms, {volume_adjust:+.1f}dB)")
            except Exception as e:
                sfx_report.append({"tag": tag, "sound": sound_info["name"], "error": str(e)})
                continue

        if not sfx_audio:
            print("[SFX] No usable SFX found — returning original track")
            return track_bytes, sfx_report

        # ── SFX PLACEMENT LIMITS ──
        # 1 effect → max 2 appearances
        # 2 effects → first 1-2x, second 1x
        # 3 effects → each exactly 1x
        num_effects = len(sfx_audio)
        timestamps = compute_placement_timestamps(
            track_duration_ms, num_effects, sections, bpm
        )

        effect_keys = list(sfx_audio.keys())
        composited = base_track
        placements_by_tag = {tag: [] for tag in effect_keys}

        # Compute max appearances per effect
        if num_effects == 1:
            max_per_effect = 2
        elif num_effects == 2:
            max_per_effect = {effect_keys[0]: 2, effect_keys[1]: 1}
        else:
            max_per_effect = 1  # 3 effects: each once

        for i, (ts, label) in enumerate(timestamps):
            tag = effect_keys[i % len(effect_keys)]
            sfx_seg = sfx_audio[tag]

            # Check per-effect limit
            if isinstance(max_per_effect, dict):
                limit = max_per_effect.get(tag, 1)
            else:
                limit = max_per_effect
            if len(placements_by_tag[tag]) >= limit:
                continue

            # Don't place past track end
            if ts + len(sfx_seg) > track_duration_ms:
                continue

            composited = composited.overlay(sfx_seg, position=ts)
            placements_by_tag[tag].append(ts)
            print(f"[SFX] Placed '{tag}' at {ts}ms ({label})")

        # Build report
        for tag in effect_keys:
            sfx_report.append({
                "tag": tag,
                "sound": tag,
                "timestamps_ms": placements_by_tag[tag],
                "count": len(placements_by_tag[tag]),
            })

        output = io.BytesIO()
        composited.export(output, format="mp3", bitrate="192k")
        result_bytes = output.getvalue()
        total = sum(len(v) for v in placements_by_tag.values())
        print(f"[SFX] Composited {total} SFX instances into track ({len(result_bytes)//1024}KB)")

        return result_bytes, sfx_report

    except Exception as e:
        print(f"[SFX] Mix failed: {e}")
        import traceback
        logger.error(traceback.format_exc()[:500])
        return track_bytes, [{"error": str(e)}]


def is_available() -> bool:
    """Check if Freesound SFX mixing is available."""
    key = _get_api_key()
    if not key:
        print("[SFX] is_available=False: FREESOUND_API_KEY not set")
        return False
    try:
        from pydub import AudioSegment
        import shutil
        if not shutil.which("ffmpeg"):
            print("[SFX] is_available=False: ffmpeg not in PATH")
            return False
        return True
    except ImportError:
        print("[SFX] is_available=False: pydub not installed")
        return False


def generate_vocal_clip_suno(phrases: List[str],
                              genre: str = "rock",
                              mood: str = "aggressive",
                              key: str = "C",
                              bpm: int = 120,
                              voice_gender: str = "male",
                              kie_api_key: str = "") -> Optional[bytes]:
    """
    Generate a vocal clip via Suno. Genre-aware:
    - ANIME: phrases become hook lyrics with Japanese filler between them
    - OTHER: raw crowd chant, colosseum style
    """
    kie_api_key = kie_api_key or os.environ.get("KIE_API_KEY", "")
    if not kie_api_key:
        print("[VOCAL] No KIE_API_KEY")
        return None

    n = len(phrases)
    is_anime = genre in ("anime",)

    # ── BUILD LYRICS ──
    if is_anime:
        # ANIME STYLE: user phrases are the hook words, Japanese filler between
        # Like: "Dubito! sorekara unmei no... Passato! hikari ga terasu..."
        jp_fillers = [
            "sorekara unmei no", "hikari ga terasu", "kokoro no naka de",
            "tatakae tatakae", "ima koso toki da", "yami wo kirisake",
            "chikara wo misero", "kaze ga fuku nara", "sono te de tsukame",
            "dare mo tomerarenai", "saa ikuzo", "owari wa nai",
        ]
        random.shuffle(jp_fillers)

        lines = []
        for i, phrase in enumerate(phrases):
            filler = jp_fillers[i % len(jp_fillers)]
            lines.append(f"{phrase}! {filler}")

        if n == 1:
            p = phrases[0]
            f1, f2, f3 = jp_fillers[0], jp_fillers[1], jp_fillers[2]
            lyrics_text = (
                f"[Intro]\n{p}!\n\n"
                f"[Verse]\n{f1}... {p}!\n{f2}... {p}!\n\n"
                f"[Chorus]\n{p}! {p}! {p}!\n{f3}!\n{p}! {p}!\n\n"
                f"[Verse 2]\n{f1}... {p}!\n{f2}...\n\n"
                f"[Chorus]\n{p}! {p}! {p}!\n{f3}!\n{p}! {p}!\n"
            )
        elif n == 2:
            a, b = phrases[0], phrases[1]
            f1, f2 = jp_fillers[0], jp_fillers[1]
            lyrics_text = (
                f"[Intro]\n{a}!\n\n"
                f"[Verse]\n{f1}... {a}!\n{f2}... {b}!\n\n"
                f"[Chorus]\n{a}! {b}! {a}! {b}!\n\n"
                f"[Verse 2]\n{f1}... {b}!\n{f2}... {a}!\n\n"
                f"[Chorus]\n{a}! {b}! {a}! {b}!\n"
            )
        else:
            lyrics_text = f"[Verse]\n"
            for i, p in enumerate(phrases):
                lyrics_text += f"{jp_fillers[i % len(jp_fillers)]}... {p}!\n"
            lyrics_text += f"\n[Chorus]\n"
            lyrics_text += " ".join(f"{p}!" for p in phrases) + "\n"
            lyrics_text += " ".join(f"{p}!" for p in phrases) + "\n"

        prompt = (
            f"[anime vocal] key of {key}, exactly {bpm} BPM, "
            f"anime opening/OST vocal style, J-pop rock energy, "
            f"powerful Japanese singing with the exact hook words from lyrics, "
            f"sing the non-Japanese words clearly with correct pronunciation, "
            f"dramatic and emotional, anime battle anthem energy, "
            f"NO instruments, acapella vocal track only"
        )
        style_tags = f"anime, j-pop, acapella, vocal, energetic, {mood}"
    else:
        # NON-ANIME: crowd chant style
        if n == 1:
            p = phrases[0]
            lyrics_text = (
                f"[Intro]\n{p}\n{p}\n\n"
                f"[Verse]\n{p}\n{p}\n{p}\n\n"
                f"[Chorus]\n{p}\n{p}\n{p}\n{p}\n\n"
                f"[Verse 2]\n{p}\n{p}\n{p}\n\n"
                f"[Chorus]\n{p}\n{p}\n{p}\n{p}\n"
            )
        elif n == 2:
            a, b = phrases[0], phrases[1]
            lyrics_text = (
                f"[Intro]\n{a}\n{b}\n\n"
                f"[Verse]\n{a}\n{a}\n{b}\n{b}\n\n"
                f"[Chorus]\n{a}\n{b}\n{a}\n{b}\n\n"
                f"[Verse 2]\n{b}\n{b}\n{a}\n{a}\n\n"
                f"[Chorus]\n{a}\n{b}\n{a}\n{b}\n"
            )
        else:
            lyrics_text = f"[Verse]\n" + "\n".join(phrases) + "\n\n"
            lyrics_text += f"[Chorus]\n" + "\n".join(phrases) + "\n\n"
            lyrics_text += f"[Chorus]\n" + "\n".join(phrases) + "\n"

        # Language detection
        all_text = " ".join(phrases).lower()
        italian = ["mmm", "dubito", "passato", "andiamo", "forza", "vai", "che"]
        if any(m in all_text for m in italian):
            lang_hint = "Italian pronunciation"
        else:
            lang_hint = "natural pronunciation"

        prompt = (
            f"[acapella] key of {key}, exactly {bpm} BPM, "
            f"raw {voice_gender} crowd chant, colosseum war cry, boxing arena crowd, "
            f"aggressive group of {voice_gender} voices shouting in unison, "
            f"NO instruments, ONLY raw human voices, {lang_hint}, "
            f"sing ONLY the exact lyrics, NO other words or ad-libs"
        )
        style_tags = f"acapella, {voice_gender} voices, crowd chant, war cry, {mood}"

    print(f"[VOCAL] {n} phrases, {'anime J-pop' if is_anime else 'crowd chant'} style:")
    print(lyrics_text[:250])

    # Combine prompt + lyrics
    full_prompt = prompt[:250] + "\n\n" + lyrics_text[:240]
    if len(full_prompt) > 500:
        full_prompt = full_prompt[:497] + "..."

    try:
        headers = {
            "Authorization": f"Bearer {kie_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "prompt": full_prompt,
            "style": style_tags,
            "title": "Vocal Track",
            "customMode": True,
            "instrumental": False,
            "model": "V5",
            "callBackUrl": "https://hook.pyxeloracle.com/suno",
            "negativeTags": (
                "guitar, bass, drums, piano, synth, beat, instrumental, "
                "keyboard, soft, ethereal, whisper, lo-fi, clipping"
            ),
        }

        print(f"[VOCAL] Submitting ({len(full_prompt)} chars)...")
        resp = requests.post(f"{KIE_BASE}/api/v1/generate",
                             headers=headers, json=payload, timeout=30)
        data = resp.json()
        print(f"[VOCAL] Submit: {resp.status_code} -> {str(data)[:200]}")

        inner = data.get("data") or {}
        task_id = inner.get("taskId") or inner.get("task_id") or data.get("taskId")
        if not task_id:
            print(f"[VOCAL] No task_id")
            return None

        import time as _time
        start = _time.time()
        while _time.time() - start < MAX_WAIT:
            try:
                poll_resp = requests.get(
                    f"{KIE_BASE}/api/v1/generate/record-info",
                    headers=headers, params={"taskId": task_id}, timeout=15)
                poll_data = poll_resp.json()
                outer = poll_data.get("data", poll_data)
                status = (outer.get("status") or "").upper()
                print(f"[VOCAL] Status: {status}")
                if status == "SUCCESS":
                    suno_data = outer.get("response", {}).get("sunoData", [])
                    if suno_data:
                        url = suno_data[0].get("audioUrl") or suno_data[0].get("sourceAudioUrl")
                        if url:
                            audio_resp = requests.get(url, timeout=90)
                            if audio_resp.status_code == 200:
                                print(f"[VOCAL] Downloaded: {len(audio_resp.content)//1024}KB")
                                return audio_resp.content
                    return None
                elif status in ("FAILED", "ERROR", "FAIL", "GENERATE_AUDIO_FAILED"):
                    print("[VOCAL] Failed")
                    return None
            except Exception as e:
                print(f"[VOCAL] Poll error: {e}")
            _time.sleep(POLL_INTERVAL)
        print(f"[VOCAL] Timeout")
        return None
    except Exception as e:
        print(f"[VOCAL] Error: {e}")
        return None


def mix_vocal_samples_into_track(track_bytes: bytes,
                                  vocal_text: str,
                                  genre: str = "rock",
                                  mood: str = "aggressive",
                                  key: str = "C",
                                  sections: list = None,
                                  bpm: int = 120,
                                  voice_gender: str = "male") -> Optional[bytes]:
    """
    Generate a SUNG vocal clip via Suno and mix into the instrumental.
    LOOPS the vocal track to cover at least 50% of the song.
    """
    if not vocal_text or not vocal_text.strip():
        return track_bytes

    try:
        from pydub import AudioSegment
    except ImportError:
        print("[VOCAL] ERROR: pydub not installed!")
        return track_bytes

    import shutil
    if not shutil.which("ffmpeg"):
        print("[VOCAL] ERROR: ffmpeg not found!")
        return track_bytes

    phrases = [p.strip() for p in vocal_text.split(",") if p.strip()]
    if not phrases:
        return track_bytes

    print(f"[VOCAL] Generating vocal clip: {len(phrases)} phrases, genre={genre}")

    try:
        vocal_bytes = generate_vocal_clip_suno(
            phrases=phrases, genre=genre, mood=mood, key=key, bpm=bpm,
            voice_gender=voice_gender)

        if not vocal_bytes:
            print("[VOCAL] Generation failed — no overlay")
            return track_bytes

        base_track = AudioSegment.from_file(io.BytesIO(track_bytes), format="mp3")
        vocal_track = AudioSegment.from_file(io.BytesIO(vocal_bytes), format="mp3")

        base_len = len(base_track)
        vocal_len = len(vocal_track)
        target_len = int(base_len * 0.5)  # vocal present for at least 50% of song

        # LOOP the vocal track to reach target length
        if vocal_len < target_len:
            loops_needed = (target_len // vocal_len) + 1
            print(f"[VOCAL] Looping vocal {loops_needed}x to cover {target_len}ms (50% of {base_len}ms)")
            looped = vocal_track
            for _ in range(loops_needed - 1):
                # Small crossfade between loops for smooth transition
                looped = looped.append(vocal_track, crossfade=min(500, vocal_len // 4))
            vocal_track = looped[:target_len]
            # Fade out at the end of the vocal section
            vocal_track = vocal_track.fade_out(2000)
        elif vocal_len > base_len:
            vocal_track = vocal_track[:base_len]

        # Volume: background level
        # Anime hook = -6dB (more prominent, it's part of the song)
        # Crowd chant = -8dB (background texture)
        is_anime = genre in ("anime",)
        bg_offset = -6 if is_anime else -8

        base_loudness = base_track.dBFS
        vocal_loudness = vocal_track.dBFS
        volume_adjust = (base_loudness - vocal_loudness) + bg_offset
        vocal_track = vocal_track + volume_adjust
        print(f"[VOCAL] Volume: {volume_adjust:+.1f}dB ({'anime hook' if is_anime else 'crowd chant'})")

        # Pad with silence if vocal is shorter than base
        if len(vocal_track) < base_len:
            silence = AudioSegment.silent(duration=base_len - len(vocal_track))
            vocal_track = vocal_track + silence

        composited = base_track.overlay(vocal_track)

        output = io.BytesIO()
        composited.export(output, format="mp3", bitrate="192k")
        result = output.getvalue()
        print(f"[VOCAL] Done: {len(result)//1024}KB, vocal covers {min(target_len, vocal_len)*100//base_len}%+ of track")
        return result

    except Exception as e:
        print(f"[VOCAL] Mix failed: {e}")
        import traceback
        print(traceback.format_exc()[:500])
        return track_bytes
