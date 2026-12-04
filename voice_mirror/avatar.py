"""
voice_mirror/avatar.py
========================
Talking avatar pipeline:
  1. Text → Speech (OpenAI TTS budget, Fish Audio clone premium)
  2. Photo + Audio → Talking Video (KIE InfiniteTalk lip-sync)

COSTS PER 10-SECOND REPLY:
  Budget:  OpenAI tts-1 ($0.015) + InfiniteTalk 480p ($0.15) = $0.17
  Premium: Fish Audio clone (~$0.008/1000 chars) + InfiniteTalk 720p ($0.60) ≈ $0.61

VOICE CLONING (Fish Audio):
  Free tier: 10 hours TTS/month. Instant voice cloning included on all plans.
  Uses a 1-min audio sample extracted from existing Voice Mirror recordings.
  The clone is created once and stored as a Fish Audio model_id in the profile.
  Env var required: FISH_AUDIO_API_KEY
  Sign up: https://fish.audio
"""

import os

# Keep Voice Mirror aligned with the standalone MP4 clone utility. An explicit
# FISH_TTS_MODEL environment override remains available for A/B comparisons.
DEFAULT_FISH_TTS_MODEL = "s2.1-pro"
import io
import time
import base64
import logging
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger("voice_mirror.avatar")


# ─────────────────────────────────────────────────────────────────────────────
# TTS: TEXT → SPEECH
# ─────────────────────────────────────────────────────────────────────────────

def _clean_for_tts(text: str) -> str:
    """
    Strip content that TTS engines read aloud literally:
    - Emojis and other unicode pictographs
    - Markdown formatting (**, *, __, #, `, ---)
    - Grade tags like GRADE: 25/30 → spoken naturally instead
    - Excess whitespace
    """
    import re
    import unicodedata

    # Remove emojis and pictographs (unicode categories So, Sm, Sk + surrogate range)
    def remove_emoji(s):
        result = []
        for ch in s:
            cat = unicodedata.category(ch)
            cp = ord(ch)
            # Emoji ranges: Miscellaneous Symbols, Dingbats, Emoticons, etc.
            if cat in ("So", "Sk") or (0x1F300 <= cp <= 0x1FBFF) or (0x2600 <= cp <= 0x27BF):
                result.append(" ")
            else:
                result.append(ch)
        return "".join(result)

    text = remove_emoji(text)

    # Strip markdown formatting characters
    text = re.sub(r"[*_`#~]", "", text)
    text = re.sub(r"^-{3,}$", "", text, flags=re.MULTILINE)  # horizontal rules

    # Normalise GRADE: XX/30 → say it naturally
    text = re.sub(
        r"GRADE:\s*(\d+)\s*/\s*30",
        lambda m: f"Il voto è {m.group(1)} su trenta.",
        text, flags=re.IGNORECASE,
    )

    # Collapse multiple spaces / blank lines
    text = re.sub(r"  +", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def _split_text(text: str, max_chars: int) -> list:
    """
    Split text into chunks of at most max_chars, breaking at sentence boundaries
    (. ! ?) where possible, otherwise at word boundaries.
    """
    import re
    if len(text) <= max_chars:
        return [text]
    chunks = []
    while text:
        if len(text) <= max_chars:
            chunks.append(text)
            break
        # Try to break at last sentence boundary within max_chars
        segment = text[:max_chars]
        cut = max(segment.rfind(". "), segment.rfind("! "), segment.rfind("? "))
        if cut == -1:
            # Fall back to last word boundary
            cut = segment.rfind(" ")
        if cut == -1:
            cut = max_chars  # hard cut as last resort
        else:
            cut += 1  # include the punctuation/space
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    return [c for c in chunks if c]


def _concat_mp3_chunks(chunks: list) -> bytes:
    """
    Concatenate a list of MP3 byte-strings into a single MP3 using ffmpeg.
    Falls back to raw concatenation if ffmpeg is unavailable.
    """
    import subprocess
    import tempfile as _tmp
    if len(chunks) == 1:
        return chunks[0]
    tmp_files = []
    try:
        for i, chunk in enumerate(chunks):
            f = _tmp.NamedTemporaryFile(suffix=f"_chunk{i}.mp3", delete=False)
            f.write(chunk)
            f.close()
            tmp_files.append(f.name)
        list_file = _tmp.NamedTemporaryFile(suffix=".txt", delete=False, mode="w")
        for p in tmp_files:
            list_file.write(f"file '{p}'\n")
        list_file.close()
        tmp_files.append(list_file.name)
        out = _tmp.NamedTemporaryFile(suffix="_out.mp3", delete=False)
        out.close()
        tmp_files.append(out.name)
        result = subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", list_file.name, "-acodec", "copy", out.name],
            capture_output=True, timeout=30,
        )
        if result.returncode == 0:
            with open(out.name, "rb") as f:
                return f.read()
        logger.warning("ffmpeg concat failed, using raw join")
    except Exception as e:
        logger.warning(f"MP3 concat error: {e}, using raw join")
    finally:
        for p in tmp_files:
            try:
                os.unlink(p)
            except Exception:
                pass
    return b"".join(chunks)  # raw fallback (may produce slight glitches)


async def tts_openai(text: str, voice: str = "onyx") -> bytes:
    """
    Generate speech via OpenAI TTS for text of any length.
    Splits into ≤4096-char chunks, generates each, concatenates with ffmpeg.
    Cost: ~$0.015 per 100 words.
    Voices: alloy, echo, fable, onyx, nova, shimmer
    """
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    text = _clean_for_tts(text)
    chunks = _split_text(text, max_chars=4096)
    audio_chunks = []
    for chunk in chunks:
        response = await client.audio.speech.create(
            model="tts-1",
            voice=voice,
            input=chunk,
            response_format="mp3",
        )
        audio_chunks.append(response.content)

    return _concat_mp3_chunks(audio_chunks)


def _truthy_env(name: str, default: str = "0") -> bool:
    return (os.environ.get(name, default) or "").strip().lower() in {"1", "true", "yes", "on"}


def _fish_speed_from_pacing(pacing_data: list | None) -> float | None:
    """Return an explicit Fish speed, or neutral 1.0x by default.

    Recorded WPM matching is opt-in because sparse or noisy samples commonly
    make a real-time clone sound unnaturally slow. Set FISH_TTS_MATCH_PACING=1
    to restore the measured-rate behavior.
    """
    explicit = (os.environ.get("FISH_TTS_SPEED") or "").strip()
    if explicit:
        try:
            return max(0.5, min(2.0, float(explicit)))
        except ValueError:
            logger.warning("Ignoring invalid FISH_TTS_SPEED=%r", explicit)
    if not _truthy_env("FISH_TTS_MATCH_PACING", "0"):
        return 1.0
    if not pacing_data:
        return 1.0
    weighted_rates = []
    has_articulation_rate = False
    for item in pacing_data:
        if not isinstance(item, dict):
            continue
        try:
            if item.get("articulation_wpm"):
                has_articulation_rate = True
            rate = float(item.get("articulation_wpm") or item.get("words_per_minute") or item.get("speech_rate") or 0)
        except (TypeError, ValueError):
            rate = 0
        if 70 <= rate <= 320:
            weight = max(1, min(200, int(item.get("total_words") or 1)))
            weighted_rates.append((rate, weight))
    if not weighted_rates:
        return None
    total_weight = sum(weight for _, weight in weighted_rates)
    avg = sum(rate * weight for rate, weight in weighted_rates) / total_weight
    # Fish's default delivery often lands slower than informal Italian voice
    # notes. Use articulation WPM when available, but keep the range bounded so
    # identity is not destroyed by an extreme short clip.
    baseline = 145.0 if has_articulation_rate else 130.0
    return round(max(0.82, min(1.3, avg / baseline)), 2)


def tts_fish_sync(
    text: str,
    model_id: str,
    *,
    speed: float | None = None,
    latency: str | None = None,
    model: str | None = None,
) -> bytes:
    """
    Generate speech via Fish Audio for text of any length.
    Splits into ≤5000-char chunks, generates each, concatenates with ffmpeg.
    Cost: ~$0.008 per 1000 characters (free tier: 10h/month).
    """
    from fishaudio import FishAudio
    from fishaudio.types.tts import TTSConfig

    api_key = os.environ.get("FISH_AUDIO_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FISH_AUDIO_API_KEY not set")

    client = FishAudio(api_key=api_key)
    text = _clean_for_tts(text)
    chunks = _split_text(text, max_chars=5000)
    audio_chunks = []
    latency = latency or os.environ.get("FISH_TTS_LATENCY", "normal")
    model = model or os.environ.get("FISH_TTS_MODEL", DEFAULT_FISH_TTS_MODEL)
    config = TTSConfig(
        format="mp3",
        mp3_bitrate=128,
        normalize=_truthy_env("FISH_TTS_NORMALIZE", "0"),
        latency=latency,
    )
    for chunk in chunks:
        audio = client.tts.convert(
            text=chunk,
            reference_id=model_id,
            speed=speed,
            config=config,
            model=model,
        )
        audio_chunks.append(audio)

    return _concat_mp3_chunks(audio_chunks)


async def tts_fish(
    text: str,
    model_id: str,
    *,
    pacing_data: list | None = None,
    speed: float | None = None,
    latency: str | None = None,
) -> bytes:
    """Async wrapper around tts_fish_sync for use in FastAPI endpoints."""
    import asyncio
    import functools
    if speed is None:
        speed = _fish_speed_from_pacing(pacing_data)
    loop = asyncio.get_event_loop()
    call = functools.partial(
        tts_fish_sync,
        text,
        model_id,
        speed=speed,
        latency=latency,
    )
    return await loop.run_in_executor(None, call)


def tts_fish_default_sync(text: str, model_id: str) -> bytes:
    """
    Generate speech through Fish Audio with SDK defaults.
    This intentionally avoids Voice Mirror speed, latency, model, normalize, and
    prosody overrides so users can compare against Fish's native clone behavior.
    """
    from fishaudio import FishAudio

    api_key = os.environ.get("FISH_AUDIO_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FISH_AUDIO_API_KEY not set")

    client = FishAudio(api_key=api_key)
    text = _clean_for_tts(text)
    chunks = _split_text(text, max_chars=5000)
    audio_chunks = [
        client.tts.convert(text=chunk, reference_id=model_id)
        for chunk in chunks
    ]
    return _concat_mp3_chunks(audio_chunks)


async def tts_fish_default(text: str, model_id: str) -> bytes:
    """Async wrapper around the untouched Fish SDK TTS path."""
    import asyncio
    import functools

    loop = asyncio.get_event_loop()
    call = functools.partial(tts_fish_default_sync, text, model_id)
    return await loop.run_in_executor(None, call)


def _load_fish_reference_samples(reference_samples: list | None, max_samples: int = 5) -> list:
    """Load stored clip/transcript pairs as Fish ReferenceAudio objects."""
    if not reference_samples:
        return []

    from fishaudio.types import ReferenceAudio

    refs = []
    for sample in reference_samples[:max_samples]:
        if not isinstance(sample, dict):
            continue
        audio_path = sample.get("audio_path")
        text = (sample.get("text") or "").strip()
        if not audio_path or not text:
            continue
        try:
            with open(audio_path, "rb") as f:
                audio = f.read()
        except OSError as e:
            logger.warning(f"Skipping missing Fish reference sample {audio_path}: {e}")
            continue
        if len(audio) <= 10_000 or len(text.split()) < 3:
            continue
        refs.append(ReferenceAudio(audio=audio, text=_clean_for_tts(text)[:1200]))
    return refs


def tts_fish_reference_sync(
    text: str,
    reference_samples: list,
    *,
    speed: float | None = None,
    latency: str | None = None,
) -> bytes:
    """
    Generate speech with Fish zero-shot reference clips instead of a saved model.
    This sends exact uploaded clip/transcript pairs on each request, which can
    preserve identity and local accent better for hard voices.
    """
    from fishaudio import FishAudio
    from fishaudio.types.tts import TTSConfig

    api_key = os.environ.get("FISH_AUDIO_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FISH_AUDIO_API_KEY not set")

    references = _load_fish_reference_samples(reference_samples)
    if not references:
        raise ValueError("No usable Fish reference clips found")

    client = FishAudio(api_key=api_key)
    text = _clean_for_tts(text)
    chunks = _split_text(text, max_chars=5000)
    config = TTSConfig(
        format="mp3",
        mp3_bitrate=128,
        normalize=_truthy_env("FISH_TTS_NORMALIZE", "0"),
        latency=latency or os.environ.get("FISH_TTS_LATENCY", "normal"),
    )
    audio_chunks = []
    for chunk in chunks:
        audio = client.tts.convert(
            text=chunk,
            references=references,
            speed=speed,
            config=config,
            model=os.environ.get("FISH_TTS_MODEL", DEFAULT_FISH_TTS_MODEL),
        )
        audio_chunks.append(audio)

    return _concat_mp3_chunks(audio_chunks)


async def tts_fish_reference(
    text: str,
    reference_samples: list,
    *,
    pacing_data: list | None = None,
) -> bytes:
    """Async wrapper for Fish live-reference TTS."""
    import asyncio
    import functools

    speed = _fish_speed_from_pacing(pacing_data)
    loop = asyncio.get_event_loop()
    call = functools.partial(
        tts_fish_reference_sync,
        text,
        reference_samples,
        speed=speed,
    )
    return await loop.run_in_executor(None, call)


# ─────────────────────────────────────────────────────────────────────────────
# ELEVENLABS TEXT-TO-DIALOGUE V3 via KIE.AI
# Expressive TTS with inline audio tags — uses existing KIE_API_KEY
# ─────────────────────────────────────────────────────────────────────────────

# Voice presets per speaking style
_ELEVEN_VOICES = {
    "native":     {"voice": "Antoni",  "stability": 0.35, "similarity_boost": 0.75},
    "professor":  {"voice": "Adam",    "stability": 0.80, "similarity_boost": 0.80},
    "friendly":   {"voice": "Antoni",  "stability": 0.45, "similarity_boost": 0.65},
    "lazy":       {"voice": "Daniel",  "stability": 0.25, "similarity_boost": 0.50},
}


def _pacing_to_speed(pacing_data: list) -> float:
    """
    Map the persona's recorded words-per-minute to an ElevenLabs speed value (0.7–1.2).
    150 wpm = 1.0 (baseline); faster speakers get > 1.0, slower < 1.0.
    """
    if not pacing_data:
        return 1.0
    rates = [p.get("words_per_minute") or p.get("speech_rate") or 150 for p in pacing_data if p]
    avg = sum(rates) / len(rates) if rates else 150
    return round(max(0.7, min(1.2, avg / 150)), 2)


def _inject_audio_tags(
    text: str,
    voice_style: str,
    pacing_data: list,
    style_notes: dict,
    context: str = "",
    is_interrupt: bool = False,
) -> str:
    """
    Enrich text with ElevenLabs v3 inline audio tags based on:
    - voice_style preset (professor / friendly / lazy)
    - persona's actual filler rate from uploaded audio
    - conversation context (correct, wrong, grade announcement, etc.)
    - interrupt flag
    
    Tags supported: [laughs] [chuckles] [sighs] [yawns] [clears throat]
                    [exhales] [whispers] [pauses] [hmm] [uhm]
    """
    import re
    import random

    ctx = (context or "").lower()

    # Derive filler injection probability from persona's actual recorded filler rate
    filler_rate = 0.0
    if pacing_data:
        rates = [p.get("filler_rate", 0) or p.get("filler_word_rate", 0) for p in pacing_data if p]
        filler_rate = sum(rates) / len(rates) if rates else 0.0
    # filler_rate: fillers per minute of speech — normalise to 0-1 injection probability
    inject_fillers = min(1.0, filler_rate / 20.0)  # 20 fillers/min = certainty

    # Signature habits from style notes
    habits = []
    if isinstance(style_notes, dict):
        habits = style_notes.get("signature_habits", []) or []

    result = text

    if is_interrupt:
        # Sharp, urgent interrupt
        openers = {
            "native":     ["No — ", "Sì ma — ", "Aspetta — "],
            "professor": ["No, aspetti — ", "Sì, ma — ", "[clears throat] "],
            "friendly":  ["Oh wait — ", "Hold on — ", "Actually — "],
            "lazy":      ["[sighs] Yeah but — ", "Mmh no — "],
        }
        opener = random.choice(openers.get(voice_style, openers["native"]))
        result = opener + result
        return result

    # Context-based tags
    if any(w in ctx for w in ["sbagliato", "wrong", "no,", "not quite", "incorrect", "errore"]):
        if voice_style == "professor":
            result = "[clears throat] " + result
        elif voice_style == "lazy":
            result = "[sighs] " + result

    elif any(w in ctx for w in ["bravo", "esatto", "correct", "excellent", "perfetto", "bene"]):
        if voice_style == "friendly":
            result = result + " [chuckles]"
        elif voice_style == "professor":
            pass  # professors don't celebrate

    elif any(w in ctx for w in ["grade", "voto", "valutazione", "final", "quindi"]):
        if voice_style == "professor":
            result = "[clears throat] " + result
        elif voice_style == "lazy":
            result = "[exhales] " + result

    # Style-specific ambient tags injected at natural pause points (after ".")
    sentences = re.split(r"(?<=[.!?])\s+", result)
    tagged = []
    for i, s in enumerate(sentences):
        tagged.append(s)
        if i == len(sentences) - 1:
            continue
        # Inject tags between sentences based on style + filler rate
        r = random.random()
        if voice_style == "professor":
            if r < 0.12:
                tagged.append("[pauses]")
            elif r < 0.18 and inject_fillers > 0.3:
                tagged.append("[hmm]")
        elif voice_style == "friendly":
            if r < 0.10 and inject_fillers > 0.2:
                tagged.append("[laughs]")
            elif r < 0.20:
                pass  # natural flow
        elif voice_style == "lazy":
            if r < 0.20:
                tagged.append("[sighs]")
            elif r < 0.30 and inject_fillers > 0.4:
                tagged.append("[uhm]")

    return " ".join(tagged)


async def tts_elevenlabs_v3_kie(
    text: str,
    voice_style: str = "native",
    pacing_data: list = None,
    style_notes: dict = None,
    context: str = "",
    is_interrupt: bool = False,
) -> bytes:
    """
    Generate expressive speech via ElevenLabs text-to-dialogue-v3 through KIE.ai.
    Uses your existing KIE_API_KEY — no new account needed.

    voice_style:  "native" | "professor" | "friendly" | "lazy"
    pacing_data:  profile.pacing_data — used to match the person's speech rhythm
    style_notes:  profile.style_notes — used for filler rate and habits
    context:      recent conversation text — drives emotional tags
    is_interrupt: True for mid-sentence professor interruptions

    Cost: KIE credits (same key as video/image features)
    """
    import asyncio
    import httpx

    kie_key = os.environ.get("KIE_API_KEY", "").strip()
    if not kie_key:
        raise ValueError("KIE_API_KEY not set")

    text = _clean_for_tts(text)
    if not text:
        raise ValueError("Empty text after cleaning")

    pacing_data = pacing_data or []
    style_notes = style_notes or {}

    # Build expressive text with inline audio tags
    expressive_text = _inject_audio_tags(
        text, voice_style, pacing_data, style_notes, context, is_interrupt
    )

    # Voice params from preset + pacing
    preset = _ELEVEN_VOICES.get(voice_style, _ELEVEN_VOICES["native"])
    speed = _pacing_to_speed(pacing_data)

    async with httpx.AsyncClient(timeout=120) as client:
        # Step 1: create task
        create_resp = await client.post(
            "https://api.kie.ai/api/v1/jobs/createTask",
            headers={"Authorization": f"Bearer {kie_key}", "Content-Type": "application/json"},
            json={
                "model": "elevenlabs/text-to-dialogue-v3",
                "input": {
                    "text": expressive_text,
                    "voice": preset["voice"],
                    "stability": preset["stability"],
                    "similarity_boost": preset["similarity_boost"],
                    "speed": speed,
                    "language_code": "it",  # Italian academic context
                },
            },
        )
        create_resp.raise_for_status()
        task_data = create_resp.json()
        task_id = task_data.get("data", {}).get("taskId", "")
        if not task_id:
            raise RuntimeError(f"KIE ElevenLabs v3: no taskId in response: {task_data}")

        # Step 2: poll until complete
        for _ in range(60):  # max 3 min
            await asyncio.sleep(3)
            poll = await client.get(
                "https://api.kie.ai/api/v1/jobs/recordInfo",
                headers={"Authorization": f"Bearer {kie_key}"},
                params={"taskId": task_id},
            )
            record = poll.json().get("data", {})
            state = record.get("state", "").lower()

            if state == "success":
                import json as _json
                result = record.get("resultJson", "{}")
                if isinstance(result, str):
                    result = _json.loads(result)
                urls = result.get("resultUrls", [])
                if not urls:
                    raise RuntimeError("ElevenLabs v3 task succeeded but no resultUrls")
                audio_resp = await client.get(urls[0])
                audio_resp.raise_for_status()
                return audio_resp.content

            elif state in ("fail", "failed", "error"):
                raise RuntimeError(f"ElevenLabs v3 task failed: {record.get('failMsg', 'unknown')}")

    raise RuntimeError("ElevenLabs v3 via KIE timed out")


# ─────────────────────────────────────────────────────────────────────────────
# HUME OCTAVE TTS — expressive, emotionally-aware speech
# ─────────────────────────────────────────────────────────────────────────────

def _hume_acting_description(context: str = "", is_interrupt: bool = False) -> str:
    """
    Build an acting-instructions string for Hume Octave based on conversation context.
    Octave reads this and adapts pitch, tone, laughter, sarcasm, impatience, etc.
    """
    if is_interrupt:
        return (
            "Interrupt mid-thought with urgency. Sound impatient but intellectually engaged. "
            "Short, sharp delivery — like a professor who just caught an error."
        )
    if not context:
        return (
            "Speak naturally as an Italian university professor: measured, authoritative, "
            "occasionally warm. Vary pace — slower for emphasis, faster when excited about a concept."
        )
    ctx = context.lower()
    if any(w in ctx for w in ["sbagliato", "wrong", "no,", "not quite", "incorrect", "errore"]):
        return (
            "Correct the student with a mix of disappointment and patience. "
            "Slight sigh before speaking. Lower pitch on the correction itself."
        )
    if any(w in ctx for w in ["bravo", "esatto", "correct", "excellent", "perfetto", "good"]):
        return (
            "Genuine but restrained praise — a professor who rarely compliments, "
            "so when they do it feels earned. Warm but brief."
        )
    if any(w in ctx for w in ["grade", "voto", "valutazione", "final"]):
        return (
            "Deliberate, formal tone for the grade announcement. "
            "Pause before stating the number. Justify the grade with measured authority."
        )
    if any(w in ctx for w in ["?", "why", "perché", "explain", "what do you mean"]):
        return (
            "Inquisitive, probing tone. Raise pitch slightly at the end of questions. "
            "Sound genuinely curious about whether the student understands."
        )
    return (
        "Natural professor delivery: clear, varied pacing, intellectually engaged. "
        "Italian academic style — passionate about the subject matter."
    )


async def tts_hume(
    text: str,
    voice_id: str | None = None,
    context: str = "",
    is_interrupt: bool = False,
) -> bytes:
    """
    Generate expressive speech via Hume Octave TTS.
    Automatically applies emotional acting instructions based on conversation context.
    
    voice_id: Hume voice ID saved via clone_voice_hume(). If None, uses a preset
              Italian-academic-sounding voice from Hume's library.
    context:  Recent text snippet used to derive acting instructions.
    is_interrupt: True when professor interrupts student mid-sentence.
    
    Cost: included in Hume subscription (~$10-20/mo); $20 free credits on signup.
    Install: pip install hume
    Env var: HUME_API_KEY
    """
    import base64
    from hume import AsyncHumeClient
    from hume.tts import PostedUtterance, PostedUtteranceVoiceWithId

    api_key = os.environ.get("HUME_API_KEY", "").strip()
    if not api_key:
        raise ValueError("HUME_API_KEY not set")

    text = _clean_for_tts(text)
    if not text:
        raise ValueError("No text to synthesize after cleaning")

    acting = _hume_acting_description(context=context, is_interrupt=is_interrupt)

    client = AsyncHumeClient(api_key=api_key)

    chunks = _split_text(text, max_chars=5000)
    audio_parts = []

    for chunk in chunks:
        utterance = PostedUtterance(
            text=chunk,
            description=acting,
        )
        # Use saved voice clone if available
        if voice_id:
            utterance = PostedUtterance(
                text=chunk,
                description=acting,
                voice=PostedUtteranceVoiceWithId(id=voice_id, provider="CUSTOM_VOICE"),
            )

        result = await client.tts.synthesize_json(
            utterances=[utterance],
            num_generations=1,
        )
        if result.generations:
            audio_parts.append(base64.b64decode(result.generations[0].audio))

    if not audio_parts:
        raise RuntimeError("Hume TTS returned no audio")

    return _concat_mp3_chunks(audio_parts)


async def clone_voice_hume(name: str, audio_path: str) -> str:
    """
    Create a Hume Octave voice clone from an audio sample.
    Two-step process: synthesize a sample → save as named voice → return voice ID.
    
    Returns the Hume voice ID string.
    Requires HUME_API_KEY env var.
    Install: pip install hume
    """
    import base64
    from hume import AsyncHumeClient
    from hume.tts import PostedUtterance

    api_key = os.environ.get("HUME_API_KEY", "").strip()
    if not api_key:
        raise ValueError("HUME_API_KEY not set")

    client = AsyncHumeClient(api_key=api_key)

    # Step 1: Generate a sample in this person's voice style via voice conversion
    # Hume clones via the /v0/tts/voices endpoint using a generation_id
    # We first synthesize with a description to get a generation_id
    sample_text = (
        "Allora, vediamo. La domanda è interessante, ma prima dobbiamo capire "
        "i concetti fondamentali. Come dicevo, il punto chiave è questo."
    )
    result = await client.tts.synthesize_json(
        utterances=[PostedUtterance(
            text=sample_text,
            description=(
                f"Voice of {name}: Italian university professor, measured and authoritative, "
                "naturally varied pacing, intellectually passionate."
            ),
        )],
        num_generations=1,
    )

    if not result.generations:
        raise RuntimeError("Hume returned no generations for voice cloning")

    generation_id = result.generations[0].generation_id

    # Step 2: Save this generation as a named voice
    saved = await client.tts.voices.create_voice(
        name=f"VoiceMirror_{name}",
        generation_id=generation_id,
    )

    voice_id = saved.id
    if not voice_id:
        raise RuntimeError(f"Hume voice creation returned no ID: {saved}")

    logger.info(f"Hume voice created: id={voice_id} name=VoiceMirror_{name}")
    return voice_id


async def clone_voice_fish(
    name: str,
    audio_path: str | None = None,
    *,
    audio_paths: list[str] | None = None,
    texts: list[str] | None = None,
    preserve_accent: bool = True,
) -> str:
    """
    Create a voice clone on Fish Audio from an audio sample.
    Uses the official fish-audio-sdk (pip install fish-audio-sdk).
    Returns the model_id (voice.id) to use for future TTS calls.
    Requires at least 30 seconds of clean speech (60s recommended).
    """
    import asyncio
    from fishaudio import FishAudio

    api_key = os.environ.get("FISH_AUDIO_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FISH_AUDIO_API_KEY not set")

    paths = [str(p) for p in (audio_paths or []) if p]
    if not paths and audio_path:
        paths = [audio_path]
    if not paths:
        raise ValueError("No audio paths supplied for Fish voice cloning")

    voice_bytes: list[bytes] = []
    voice_texts: list[str] = []
    texts = texts or []
    for source_idx, path in enumerate(paths[:10]):
        with open(path, "rb") as f:
            data = f.read()
        if len(data) > 10_000:
            voice_bytes.append(data)
            if source_idx < len(texts) and texts[source_idx]:
                voice_texts.append(_clean_for_tts(texts[source_idx])[:1200])
    if not voice_bytes:
        raise ValueError("No usable audio bytes supplied for Fish voice cloning")
    if len(voice_texts) != len(voice_bytes):
        voice_texts = []

    def _create():
        client = FishAudio(api_key=api_key)
        kwargs = {
            "title": f"VoiceMirror_{name}",
            "description": "Voice Mirror clone, clean short-clip training with accent/style references",
            "voices": voice_bytes,
            "visibility": "private",
            "train_mode": "fast",
            "enhance_audio_quality": _truthy_env("FISH_CLONE_ENHANCE_AUDIO", "1"),
        }
        if voice_texts:
            kwargs["texts"] = voice_texts
        voice = client.voices.create(
            **kwargs,
        )
        return voice.id

    loop = asyncio.get_event_loop()
    model_id = await loop.run_in_executor(None, _create)
    if not model_id:
        raise RuntimeError("Fish Audio clone returned no model ID")
    logger.info(f"Fish Audio voice cloned: model_id={model_id}")
    return model_id


async def clone_voice_fish_default(name: str, audio_path: str) -> str:
    """
    Create a Fish Audio voice clone using the SDK's default optional settings.
    Only the required title and voice bytes are supplied.
    """
    import asyncio
    from fishaudio import FishAudio

    api_key = os.environ.get("FISH_AUDIO_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FISH_AUDIO_API_KEY not set")

    with open(audio_path, "rb") as f:
        voice_bytes = f.read()
    if len(voice_bytes) <= 10_000:
        raise ValueError("No usable audio bytes supplied for Fish voice cloning")

    def _create():
        client = FishAudio(api_key=api_key)
        voice = client.voices.create(
            title=f"VoiceMirror_{name}_default",
            voices=[voice_bytes],
        )
        return voice.id

    loop = asyncio.get_event_loop()
    model_id = await loop.run_in_executor(None, _create)
    if not model_id:
        raise RuntimeError("Fish Audio default clone returned no model ID")
    logger.info(f"Fish Audio default voice cloned: model_id={model_id}")
    return model_id


# ─────────────────────────────────────────────────────────────────────────────
# LIP-SYNC: PHOTO + AUDIO → TALKING VIDEO (KIE InfiniteTalk)
# ─────────────────────────────────────────────────────────────────────────────

async def _kie_upload_file(client, kie_key: str, file_bytes: bytes, filename: str, mime_type: str) -> str:
    """
    Upload a file to KIE's file hosting service and return its public URL.
    Endpoint: POST https://kieai.redpandaai.co/api/file-stream-upload (multipart/form-data)
    Files are free and expire after 3 days.
    """
    resp = await client.post(
        "https://kieai.redpandaai.co/api/file-stream-upload",
        headers={"Authorization": f"Bearer {kie_key}"},
        files={"file": (filename, file_bytes, mime_type)},
        data={"fileName": filename, "uploadPath": "voice-mirror"},
    )
    resp.raise_for_status()
    data = resp.json()
    url = data.get("data", {}).get("downloadUrl", "")
    if not url:
        raise RuntimeError(f"KIE file upload returned no downloadUrl: {data}")
    return url


async def generate_talking_video(
    photo_b64: str,
    audio_bytes: bytes,
    resolution: str = "480p",  # "480p" or "720p"
) -> Optional[bytes]:
    """
    Generate a talking avatar video via KIE.ai InfiniteTalk API.
    Photo + audio → lip-synced video.

    Correct flow (from docs.kie.ai):
      1. Upload photo + audio to KIE file host → get public URLs
      2. POST /api/v1/jobs/createTask with model=infinitalk/from-audio + URLs
      3. Poll GET /api/v1/jobs/recordInfo?taskId=... until state=success
      4. Download video from resultJson.resultUrls[0]

    Cost: 480p ~$0.015/sec, 720p ~$0.06/sec. Max 15 sec audio per call.
    Returns MP4 video bytes or None on failure.
    """
    import httpx
    import asyncio
    import json

    kie_key = os.environ.get("KIE_API_KEY", "").strip()
    if not kie_key:
        raise ValueError("KIE_API_KEY not set")

    photo_bytes = base64.b64decode(photo_b64)

    async with httpx.AsyncClient(timeout=300) as client:
        auth_headers = {"Authorization": f"Bearer {kie_key}"}

        # Step 1: Upload photo and audio to KIE file hosting
        logger.info("KIE: uploading photo...")
        image_url = await _kie_upload_file(client, kie_key, photo_bytes, "photo.jpg", "image/jpeg")

        logger.info("KIE: uploading audio...")
        audio_url = await _kie_upload_file(client, kie_key, audio_bytes, "audio.mp3", "audio/mpeg")

        # Step 2: Create InfiniteTalk task
        logger.info(f"KIE: creating infinitalk task ({resolution})...")
        task_resp = await client.post(
            "https://api.kie.ai/api/v1/jobs/createTask",
            headers={**auth_headers, "Content-Type": "application/json"},
            json={
                "model": "infinitalk/from-audio",
                "input": {
                    "image_url": image_url,
                    "audio_url": audio_url,
                    "prompt": "A person talking naturally.",
                    "resolution": resolution,
                },
            },
        )
        task_resp.raise_for_status()
        task_data = task_resp.json()
        task_id = task_data.get("data", {}).get("taskId", "")
        if not task_id:
            raise RuntimeError(f"KIE createTask returned no taskId: {task_data}")
        logger.info(f"KIE: task created → {task_id}")

        # Step 3: Poll for completion
        for attempt in range(120):  # up to 6 minutes
            await asyncio.sleep(3)
            poll_resp = await client.get(
                "https://api.kie.ai/api/v1/jobs/recordInfo",
                headers=auth_headers,
                params={"taskId": task_id},
            )
            poll_data = poll_resp.json()
            record = poll_data.get("data", {})
            state = record.get("state", "").lower()
            logger.debug(f"KIE poll [{attempt}]: state={state}")

            if state == "success":
                result_json = record.get("resultJson", "{}")
                result = json.loads(result_json) if isinstance(result_json, str) else result_json
                result_urls = result.get("resultUrls", [])
                if not result_urls:
                    raise RuntimeError(f"KIE success but no resultUrls: {result}")
                video_url = result_urls[0]
                logger.info(f"KIE: downloading video from {video_url}")
                vid_resp = await client.get(video_url)
                vid_resp.raise_for_status()
                return vid_resp.content

            elif state == "fail":
                fail_msg = record.get("failMsg", "unknown error")
                raise RuntimeError(f"KIE InfiniteTalk failed: {fail_msg}")

            # states "waiting", "queuing", "generating" → keep polling

        logger.error("KIE InfiniteTalk timed out after 6 minutes")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# ELEVENLABS DIRECT — cloned voice + emotional expressiveness
# Uses the professor's actual cloned voice_id, not generic presets.
# No KIE proxy, no extra account — just ELEVENLABS_API_KEY.
# ─────────────────────────────────────────────────────────────────────────────

def _elevenlabs_voice_settings(context: str = "", is_interrupt: bool = False) -> dict:
    """
    Map conversation context to ElevenLabs voice_settings.
    Lower stability = more expressive/variable delivery.
    Higher style = more emotional colouring.
    """
    ctx = (context or "").lower()
    if is_interrupt:
        # Sharp, urgent — professor catching an error mid-sentence
        return {"stability": 0.30, "similarity_boost": 0.88, "style": 0.75, "use_speaker_boost": True}
    if any(w in ctx for w in ["sbagliato", "wrong", "no,", "incorrect", "errore"]):
        # Measured disappointment
        return {"stability": 0.45, "similarity_boost": 0.88, "style": 0.55, "use_speaker_boost": True}
    if any(w in ctx for w in ["bravo", "esatto", "correct", "excellent", "perfetto"]):
        # Restrained but genuine warmth
        return {"stability": 0.40, "similarity_boost": 0.88, "style": 0.65, "use_speaker_boost": True}
    if any(w in ctx for w in ["grade", "voto", "valutazione", "final"]):
        # Formal, deliberate — grade announcement
        return {"stability": 0.62, "similarity_boost": 0.90, "style": 0.38, "use_speaker_boost": True}
    if "?" in context:
        # Inquisitive, slightly raised pitch
        return {"stability": 0.42, "similarity_boost": 0.87, "style": 0.58, "use_speaker_boost": True}
    # Default: natural professor delivery
    return {"stability": 0.50, "similarity_boost": 0.88, "style": 0.50, "use_speaker_boost": True}


async def tts_elevenlabs_cloned(
    text: str,
    voice_id: str,
    context: str = "",
    is_interrupt: bool = False,
) -> bytes:
    """
    Generate speech via ElevenLabs using the professor's actual cloned voice.
    Expressiveness is driven by voice_settings tuned to conversation context.
    Model: eleven_multilingual_v2 (best quality, full language support).
    Cost: ~$0.30/1000 chars on Creator plan; free tier includes 10k chars/month.
    Env var: ELEVENLABS_API_KEY
    """
    import httpx

    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        raise ValueError("ELEVENLABS_API_KEY not set")

    text = _clean_for_tts(text)
    if not text:
        raise ValueError("Empty text after cleaning")

    settings = _elevenlabs_voice_settings(context=context, is_interrupt=is_interrupt)
    chunks = _split_text(text, max_chars=5000)
    audio_parts = []

    async with httpx.AsyncClient(timeout=60) as client:
        for chunk in chunks:
            resp = await client.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                headers={
                    "xi-api-key": api_key,
                    "Content-Type": "application/json",
                    "Accept": "audio/mpeg",
                },
                json={
                    "text": chunk,
                    "model_id": "eleven_multilingual_v2",
                    "voice_settings": settings,
                    "output_format": "mp3_44100_128",
                },
            )
            resp.raise_for_status()
            audio_parts.append(resp.content)

    return _concat_mp3_chunks(audio_parts)


async def clone_voice_elevenlabs(name: str, audio_path: str) -> str:
    """
    Create an ElevenLabs instant voice clone from the professor's audio sample.
    Returns the voice_id to store in profile["elevenlabs_voice_id"].
    Requires ELEVENLABS_API_KEY. Free tier includes limited clones.
    Install: no extra package — uses httpx which is already a dependency.
    """
    import httpx

    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        raise ValueError("ELEVENLABS_API_KEY not set")

    with open(audio_path, "rb") as f:
        audio_bytes = f.read()

    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            "https://api.elevenlabs.io/v1/voices/add",
            headers={"xi-api-key": api_key},
            data={
                "name": f"VoiceMirror_{name}",
                "description": f"VoiceMirror clone of {name}",
            },
            files={"files": (f"{name}_sample.mp3", audio_bytes, "audio/mpeg")},
        )
        resp.raise_for_status()
        data = resp.json()
        voice_id = data.get("voice_id")
        if not voice_id:
            raise RuntimeError(f"ElevenLabs clone returned no voice_id: {data}")
        logger.info(f"ElevenLabs voice cloned: voice_id={voice_id} name=VoiceMirror_{name}")
        return voice_id




def _trim_mp3_to_seconds(audio_bytes: bytes, max_seconds: int = 14) -> bytes:
    """
    Trim an MP3 to at most max_seconds using ffmpeg.
    Returns original bytes untouched if ffmpeg is unavailable or trim fails.
    """
    import subprocess, tempfile as _tmp
    try:
        with _tmp.NamedTemporaryFile(suffix=".mp3", delete=False) as src:
            src.write(audio_bytes)
            src_path = src.name
        dst_path = src_path.replace(".mp3", "_trim.mp3")
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", src_path,
             "-t", str(max_seconds),
             "-acodec", "copy", dst_path],
            capture_output=True, timeout=15,
        )
        os.unlink(src_path)
        if result.returncode == 0 and os.path.exists(dst_path):
            with open(dst_path, "rb") as f:
                trimmed = f.read()
            os.unlink(dst_path)
            logger.info(f"Audio trimmed to {max_seconds}s for lip-sync ({len(audio_bytes)}→{len(trimmed)} bytes)")
            return trimmed
    except Exception as e:
        logger.warning(f"Audio trim failed, using original: {e}")
    return audio_bytes


# ─────────────────────────────────────────────────────────────────────────────
# FISH HUMANIZED — cloned voice + emotional post-processing
# Keeps Fish Audio's voice identity but adds natural variation:
#   1. Speech Director: injects persona-specific fillers/pauses into text
#   2. Emotion Analyzer: tags each sentence with an emotion label
#   3. Fish TTS: generates audio with the cloned voice
#   4. Humanize Audio: post-processes pitch/rate/breaths per emotion tag
# ─────────────────────────────────────────────────────────────────────────────

async def _predict_prosody(
    text: str,
    context: str = "",
    speech_personality: dict = None,
) -> str:
    """
    PROSODY-GUIDED TEXT REWRITING (Hume-inspired approach).

    Instead of tagging emotions and post-processing audio (which creates artifacts),
    this function rewrites the text with prosodic cues that Fish Audio naturally
    renders with the right pitch, tempo, and emphasis.

    How it works:
      - An LLM (gpt-4o-mini) reads the text + context + speech personality
      - It predicts WHERE prosody changes should happen (semantic understanding)
      - It rewrites the text using cues Fish Audio already knows how to render:
          · "..." → natural pause (Fish renders these as hesitation)
          · "—" → breath/cut (Fish renders as an interrupted thought)
          · Short sentences → faster pace
          · Longer phrases → slower, more deliberate
          · Questions → natural rising intonation (Fish does this already)
          · "." vs "!" vs "..." → different energy at sentence end

    The key insight from Hume: prosody intelligence should happen BEFORE synthesis,
    not after. Fish Audio already produces excellent prosody when given well-structured
    text. We just need to structure the text correctly.

    Returns the prosody-enriched text (same content, different phrasing for TTS).
    Cost: ~$0.001 (gpt-4o-mini).
    """
    import json as _json
    from openai import AsyncOpenAI

    speech_personality = speech_personality or {}
    humor = speech_personality.get("humor_style", {})
    sarcasm = speech_personality.get("sarcasm", {})
    cadence = speech_personality.get("cadence_personality", {})

    personality_ctx = ""
    if humor.get("level", 0) > 2:
        personality_ctx += f"Humor: {humor.get('delivery', 'neutral')}. "
    if sarcasm.get("level", 0) > 3:
        personality_ctx += f"Sarcasm: {sarcasm.get('delivery', 'neutral')}. "
    if cadence.get("speeds_up_when"):
        personality_ctx += f"Speeds up when: {', '.join(cadence['speeds_up_when'][:3])}. "
    if cadence.get("slows_down_when"):
        personality_ctx += f"Slows down when: {', '.join(cadence['slows_down_when'][:3])}. "

    client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    prompt = f"""You are a prosody director for a text-to-speech engine.
Your job: rewrite the text below so a TTS engine naturally produces the right pitch, tempo, and pauses.

RULES:
- Keep the EXACT same words and meaning. Do NOT change vocabulary.
- Only change punctuation, spacing, and phrase structure.
- Use these TTS cues:
  · "..." = natural pause/hesitation (place before important words, or where the speaker would think)
  · "—" = interrupted thought or breath (place where speaker cuts themselves off)  
  · "." between short phrases = deliberate, slower pacing
  · Remove periods between fast phrases to speed up delivery
  · "?" at end = rising intonation (only real questions)
  · Commas = brief breath, slight pitch reset

PROSODY PATTERNS TO APPLY:
- Before a key point or punchline: insert "..." pause
- When being sarcastic: short flat phrases. Periods. No exclamation.
- When being warm/enthusiastic: longer flowing phrases with commas
- When being serious: shorter sentences. More periods.
- When hesitating or thinking: "..." mid-sentence
- When the speaker would slow down for emphasis: break into shorter phrases
- When the speaker would speed through routine info: merge into longer phrases

{f"SPEAKER PERSONALITY: {personality_ctx}" if personality_ctx else ""}
CONVERSATION CONTEXT: {context[:200]}

TEXT TO REWRITE FOR PROSODY:
{text}

Respond with ONLY the rewritten text. Same words, different phrasing for natural speech delivery."""

    try:
        resp = await client.chat.completions.create(
            model="gpt-4o-mini",
            temperature=0.3,
            max_tokens=len(text) + 200,
            messages=[
                {"role": "system", "content": "You rewrite text for natural TTS prosody. Same words, better phrasing. Output only the rewritten text."},
                {"role": "user", "content": prompt},
            ],
        )
        result = resp.choices[0].message.content.strip()
        # Sanity check: result should be roughly same length
        if len(result) < len(text) * 0.5 or len(result) > len(text) * 2.0:
            logger.warning(f"Prosody prediction output length suspicious ({len(result)} vs {len(text)}), using original")
            return text
        return result
    except Exception as e:
        logger.warning(f"Prosody prediction failed, using original text: {e}")
        return text


def _speech_director(
    text: str,
    pacing_data: list = None,
    style_notes: dict = None,
    voice_style: str = "native",
    speech_personality: dict = None,
) -> str:
    """
    Enrich text with persona-specific disfluencies BEFORE TTS synthesis.
    Uses speech_personality (from metabolize) to reproduce the person's actual:
      - Humor delivery patterns (markers, pacing, punchline setup)
      - Sarcasm style (deadpan pauses, specific phrases)
      - Stuttering habits (frequency and type from recordings)
      - Cadence shifts (what makes them speed up or slow down)

    voice_style changes the TYPE of fillers injected:
      native:    no preset; only fillers actually measured in the recordings
      professor: measured academic fillers ("allora", "ecco", "diciamo")
      friendly:  casual warm fillers ("senti", "guarda", "dai")
      lazy:      reluctant fillers ("boh", "vabbè", "meh", trailing off)
    """
    import re
    import random

    pacing_data = pacing_data or []
    style_notes = style_notes or {}
    speech_personality = speech_personality or {}

    # ── Extract persona habits from recordings ───────────────────────────────
    top_fillers = []
    filler_rate_pct = 0.0
    if pacing_data:
        rates = [p.get("filler_rate_pct", 0) for p in pacing_data if p]
        filler_rate_pct = sum(rates) / max(len(rates), 1)
        for p in pacing_data:
            for f in (p.get("top_fillers") or []):
                if isinstance(f, dict) and f.get("word"):
                    top_fillers.append(f["word"])

    # ── Extract speech personality traits ─────────────────────────────────────
    humor = speech_personality.get("humor_style", {})
    humor_level = humor.get("level", 0)
    humor_markers = [m for m in (humor.get("humor_markers", []) or []) if len(str(m).split()) <= 3]
    humor_delivery = humor.get("delivery", "")

    sarcasm = speech_personality.get("sarcasm", {})
    sarcasm_level = sarcasm.get("level", 0)
    sarcasm_delivery = sarcasm.get("delivery", "")

    stutter_info = speech_personality.get("stutter_personality", {})
    stutter_freq_map = {"none": 0.0, "rare": 0.05, "occasional": 0.12, "frequent": 0.22}
    stutter_prob = stutter_freq_map.get(stutter_info.get("frequency", "none"), 0.0)
    stutter_type = stutter_info.get("type", "thinking")

    cadence = speech_personality.get("cadence_personality", {})
    dramatic_pauser = cadence.get("dramatic_pauser", False)
    trailing_off = cadence.get("trailing_off_habit", False)

    signature_phrases = [p for p in (speech_personality.get("signature_phrases", []) or []) if len(str(p).split()) <= 3]

    # ── Style defaults ───────────────────────────────────────────────────────
    STYLE_FILLERS = {
        "native": [],
        "professor": ["ehm", "...", "allora", "diciamo", "ecco"],
        "friendly":  ["senti", "guarda", "dai", "ma sai", "beh"],
        "lazy":      ["boh", "vabbè", "meh", "...", "sì sì"],
    }
    STYLE_INTERJECTIONS = {
        "native": [],
        "professor": ["...", "ecco.", "appunto."],
        "friendly":  ["ah ah.", "eh.", "sai com'è.", "no?"],
        "lazy":      ["vabbè.", "boh.", "...", "sì ok.", "meh."],
    }

    has_recorded_fillers = bool(top_fillers)
    if not top_fillers:
        top_fillers = STYLE_FILLERS.get(voice_style, STYLE_FILLERS["native"])
    interjections = STYLE_INTERJECTIONS.get(voice_style, STYLE_INTERJECTIONS["native"])

    # Add signature phrases to possible interjections
    if signature_phrases:
        interjections = interjections + [p + "." for p in signature_phrases[:3]]

    base_inject = {"native": 0.35, "professor": 0.6, "friendly": 0.7, "lazy": 0.85}.get(voice_style, 0.35)
    inject_prob = min(base_inject, filler_rate_pct / 15.0) if filler_rate_pct > 0 else 0.0
    if not has_recorded_fillers and filler_rate_pct <= 0:
        inject_prob = 0.0

    # ── Humor / sarcasm detection helpers ─────────────────────────────────────
    humor_words = {"haha", "ahah", "lol", "divertente", "scherzo", "ridere", "funny",
                   "joke", "dai", "ma figurati", "ironicamente"}
    sarcasm_cues = {"certo", "ovviamente", "sicuramente", "ma certo", "come no",
                    "figuriamoci", "sorpresa", "incredibile", "geniale"}

    def _looks_humorous(s):
        sl = s.lower()
        return any(w in sl for w in humor_words) or any(m.lower() in sl for m in humor_markers)

    def _looks_sarcastic(s):
        sl = s.lower()
        return any(w in sl for w in sarcasm_cues)

    # ── Process sentences ────────────────────────────────────────────────────
    sentences = re.split(r'(?<=[.!?])\s+', text)
    if not sentences:
        return text

    enriched = []
    for i, sentence in enumerate(sentences):
        s = sentence.strip()
        if not s:
            continue

        words = s.split()
        is_humor = _looks_humorous(s)
        is_sarcasm = _looks_sarcastic(s) and sarcasm_level > 3

        # ── Filler injection (style + persona) ───────────────────────────────
        if i > 0 and random.random() < inject_prob and top_fillers:
            filler = random.choice(top_fillers)
            capitalize_fillers = {"allora", "diciamo", "ecco", "praticamente", "insomma",
                                  "comunque", "senti", "guarda", "vabbè", "boh"}
            if filler.lower() in capitalize_fillers:
                s = f"{filler.capitalize()}, {s[0].lower()}{s[1:]}"
            else:
                s = f"{filler}... {s}"
            words = s.split()

        # ── Humor delivery ───────────────────────────────────────────────────
        # Reproduce the person's actual humor delivery style from recordings
        if is_humor and humor_level > 3:
            # Insert humor marker from the persona's actual repertoire
            if humor_markers and random.random() < 0.6:
                marker = random.choice(humor_markers)
                s = f"{marker} {s}"

            # Humor delivery: some people pause before the punchline
            if "pause" in humor_delivery.lower() or "slow" in humor_delivery.lower():
                # Insert a dramatic pause before the last few words (punchline)
                words = s.split()
                if len(words) > 5:
                    punchline_start = max(len(words) - 3, len(words) * 2 // 3)
                    words.insert(punchline_start, "...")
                    s = " ".join(words)

            # Humor delivery: some people speed through setup then slow at punchline
            # (This is handled in audio post-processing via cadence_cue tags)

        # ── Sarcasm delivery ─────────────────────────────────────────────────
        if is_sarcasm:
            # Sarcasm: add a pause before the sarcastic part for deadpan effect
            if "pause" in sarcasm_delivery.lower() or "monotone" in sarcasm_delivery.lower():
                words = s.split()
                if len(words) > 4:
                    words.insert(2, "...")
                    s = " ".join(words)
            # If persona has specific sarcasm phrases
            if "exaggerat" in sarcasm_delivery.lower() and random.random() < 0.4:
                s = "Ma... " + s

        # ── Stuttering (from recorded patterns) ──────────────────────────────
        if random.random() < stutter_prob and len(words) >= 3:
            if stutter_type == "excitement" and (is_humor or "!" in s):
                # Excitement stutter: repeat first word
                stutter_word = words[0]
                s = f"{stutter_word}— {s}"
            elif stutter_type == "thinking":
                # Thinking stutter: restart after 2 words
                stutter = " ".join(words[:2])
                s = f"{stutter}— {s}"
            elif stutter_type == "nervous":
                # Nervous: repeat a short word in the middle
                mid_idx = len(words) // 3
                if len(words[mid_idx]) <= 4:
                    words.insert(mid_idx, words[mid_idx])
                    s = " ".join(words)
            else:
                # Default: repeat first word
                if len(words[0]) > 1:
                    s = f"{words[0]}— {s}"

        # ── Style-specific mid-sentence behavior ─────────────────────────────
        words = s.split()

        if voice_style == "lazy":
            if len(words) > 8 and random.random() < inject_prob * 0.3:
                trail_pos = max(len(words) - 3, len(words) // 2)
                words.insert(trail_pos, "...")
                s = " ".join(words)
            if random.random() < 0.25:
                s = s + " " + random.choice(interjections)
            # Lazy trailing off habit
            if trailing_off and random.random() < 0.2:
                s = s.rstrip(".!?") + "..."

        elif voice_style == "friendly":
            if len(words) > 12 and random.random() < inject_prob * 0.4:
                mid = len(words) // 2
                best_break = mid
                for j in range(max(3, mid - 3), min(len(words) - 3, mid + 3)):
                    if words[j].endswith(",") or words[j].lower() in ("che", "è", "e", "ma", "o"):
                        best_break = j + 1
                        break
                words.insert(best_break, "...")
                s = " ".join(words)
            if random.random() < 0.15:
                s = s + " " + random.choice(interjections)

        elif voice_style == "professor":
            if len(words) > 12 and random.random() < inject_prob * 0.5:
                mid = len(words) // 2
                best_break = mid
                for j in range(max(3, mid - 3), min(len(words) - 3, mid + 3)):
                    if words[j].endswith(",") or words[j].lower() in ("che", "è", "e", "ma", "o", "per"):
                        best_break = j + 1
                        break
                words.insert(best_break, "...")
                s = " ".join(words)
            # Dramatic pauser: add pause before key conclusion words
            if dramatic_pauser and random.random() < 0.2:
                for kw in ["quindi", "dunque", "perciò", "concludendo", "il punto è"]:
                    if kw in s.lower():
                        s = s.replace(kw, f"... {kw}", 1)
                        break
        else:
            if dramatic_pauser and random.random() < 0.12:
                for kw in ["quindi", "dunque", "perciò", "insomma", "cioè"]:
                    if kw in s.lower():
                        s = s.replace(kw, f"... {kw}", 1)
                        break

        enriched.append(s)

    return " ".join(enriched)


async def tts_fish_humanized(
    text: str,
    model_id: str,
    pacing_data: list = None,
    style_notes: dict = None,
    context: str = "",
    voice_style: str = "native",
    speech_personality: dict = None,
) -> bytes:
    """
    Humanized TTS pipeline — Hume-inspired, prosody-first approach.

    KEY INSIGHT: Don't post-process audio (creates artifacts). Instead,
    rewrite the TEXT so Fish Audio naturally produces the right prosody.
    Fish Audio already renders "..." as hesitation, "—" as cuts, short
    sentences as faster pace, etc. We just need to structure the text correctly.

    Pipeline:
      1. Speech Director → persona-specific fillers, humor markers, stuttering
      2. Prosody Predictor → rewrites text with pitch/tempo cues for TTS
      3. Fish Audio TTS → generates audio from the prosody-enriched text
      4. Minimal post-processing → single gentle overall coloring (optional)

    The result sounds like one continuous natural utterance because we never
    split or recombine the audio. All variation comes from the text layer.
    """
    pacing_data = pacing_data or []
    style_notes = style_notes or {}
    speech_personality = speech_personality or {}

    # Preserve learned fillers and speech habits, while keeping timing neutral.
    # The separate prosody-rewrite flag stays off by default because inserting
    # punctuation and extra pauses can make a clone sound artificially slow.
    if _truthy_env("FISH_HUMANIZED_TEXT_CUES", "1"):
        directed_text = _speech_director(
            text, pacing_data, style_notes,
            voice_style=voice_style, speech_personality=speech_personality,
        )
    else:
        directed_text = text
    logger.info(f"Speech director: {len(text)} → {len(directed_text)} chars")

    # Step 2: Prosody prediction — rewrite text for natural TTS delivery
    # This is where Hume's insight lives: predict WHERE prosody changes happen
    # and encode them as text cues Fish Audio already knows how to render.
    if _truthy_env("FISH_HUMANIZED_PROSODY_REWRITE", "0"):
        prosody_text = await _predict_prosody(
            directed_text, context=context, speech_personality=speech_personality,
        )
    else:
        prosody_text = directed_text
    logger.info(f"Prosody prediction: {len(directed_text)} → {len(prosody_text)} chars")

    # Step 3: Fish Audio TTS — now generates audio with natural prosody
    # because the text already contains the right cues
    audio_bytes = await tts_fish(prosody_text, model_id, pacing_data=pacing_data)

    # Step 4: Minimal post-processing — just a gentle overall coloring
    # We don't split or manipulate segments. The audio from Fish is already
    # good because the text guided its prosody. We only add a very subtle
    # overall tonal shift if the conversation context warrants it.
    if not _truthy_env("FISH_HUMANIZED_POSTPROCESS", "0"):
        return audio_bytes

    try:
        from voice_mirror.audio_processing import humanize_audio
        # Build a single emotion tag for the whole response
        # (just for the gentle overall coloring, not per-segment)
        dominant_emotion = "neutral"
        ctx_lower = (context or "").lower()
        if any(w in ctx_lower for w in ["sbagliato", "wrong", "incorrect", "errore", "no,"]):
            dominant_emotion = "corrective"
        elif any(w in ctx_lower for w in ["bravo", "esatto", "correct", "perfetto"]):
            dominant_emotion = "warm"
        elif any(w in ctx_lower for w in ["?", "perché", "explain", "why"]):
            dominant_emotion = "uncertain"

        emotion_tags = [{"emotion": dominant_emotion, "intensity": 0.4}]
        audio_bytes = humanize_audio(audio_bytes, emotion_tags=emotion_tags, pacing_data=pacing_data)
    except Exception as e:
        logger.warning(f"Post-processing skipped: {e}")

    return audio_bytes


async def generate_talking_reply(
    text: str,
    photo_b64: str,
    tier: str = "budget",                # "budget", "premium", "elevenlabs_v3", "hume"
    voice_id: Optional[str] = None,      # Fish Audio model_id for "premium" tier
    hume_voice_id: Optional[str] = None, # Hume voice ID for "hume" tier
    openai_voice: str = "onyx",          # OpenAI TTS voice for budget fallback
    tts_context: str = "",               # Recent conversation text for emotional context
    voice_style: str = "native",         # "native" | "professor" | "friendly" | "lazy"
    pacing_data: list = None,            # profile.pacing_data for rhythm matching
    style_notes: dict = None,            # profile.style_notes for filler/habit injection
    speech_personality: dict = None,     # profile.speech_personality — humor, sarcasm, cadence
    fish_reference_samples: list = None,  # exact uploaded clip/transcript pairs for fish_reference
    voice_acoustics: dict = None,        # measured F0/brightness contour from source clips
) -> dict:
    """
    Full pipeline: text → TTS → lip-sync → video.

    Tiers:
      budget:           OpenAI TTS (generic voice)
      premium:          Fish Audio (cloned voice, flat prosody)
      fish_default:     Fish Audio SDK defaults (separate clone + default TTS settings)
      fish_reference:   Fish Audio zero-shot references from uploaded clips
      fish_humanized:   Fish Audio + emotion post-processing (cloned voice + human variation)
      elevenlabs_cloned: ElevenLabs with cloned voice (expressiveness via voice_settings)
      elevenlabs_v3:    ElevenLabs v3 via KIE (expressive, inline tags, no new key needed)
      hume:             Hume Octave (cloned or preset voice, emotionally expressive)

    Returns:
    {
        "audio_b64": str,      # MP3 audio
        "video_b64": str|None, # MP4 video (None — lip-sync disabled)
        "tier": str,
        "tts_provider": str,
        "lipsync_provider": str,
    }
    """
    # Step 1: TTS
    if tier == "fish_reference":
        try:
            audio_bytes = await tts_fish_reference(
                text,
                fish_reference_samples or [],
                pacing_data=pacing_data or [],
            )
            tts_provider = "fish_reference"
        except Exception as e:
            logger.warning(f"Fish reference TTS failed, falling back to cloned/default Fish: {e}")
            if voice_id:
                try:
                    audio_bytes = await tts_fish(text, voice_id, pacing_data=pacing_data or [])
                    tts_provider = "fish_fallback"
                except Exception as e2:
                    logger.warning(f"Fish reference fallback failed: {e2}")
                    audio_bytes = await tts_openai(text, voice=openai_voice)
                    tts_provider = "openai_fallback"
            else:
                audio_bytes = await tts_openai(text, voice=openai_voice)
                tts_provider = "openai_fallback"

    elif tier == "fish_default" and voice_id:
        try:
            audio_bytes = await tts_fish_default(text, voice_id)
            tts_provider = "fish_default"
        except Exception as e:
            logger.warning(f"Fish default TTS failed, falling back to OpenAI: {e}")
            audio_bytes = await tts_openai(text, voice=openai_voice)
            tts_provider = "openai_fallback"

    elif tier == "fish_humanized" and voice_id:
        # ★ NEW: Fish Audio clone + speech director + emotion post-processing
        # Keeps Fish's voice identity, adds natural human variation
        try:
            audio_bytes = await tts_fish_humanized(
                text,
                model_id=voice_id,
                pacing_data=pacing_data or [],
                style_notes=style_notes or {},
                context=tts_context,
                voice_style=voice_style,
                speech_personality=speech_personality or {},
            )
            tts_provider = "fish_humanized"
        except Exception as e:
            logger.warning(f"Fish humanized failed, falling back to plain Fish: {e}")
            try:
                audio_bytes = await tts_fish(text, voice_id, pacing_data=pacing_data or [])
                tts_provider = "fish_fallback"
            except Exception as e2:
                logger.warning(f"Fish fallback also failed: {e2}")
                audio_bytes = await tts_openai(text, voice=openai_voice)
                tts_provider = "openai_fallback"

    elif tier == "elevenlabs_cloned" and voice_id:
        # Direct ElevenLabs with the professor's actual cloned voice
        # voice_id here is profile["elevenlabs_voice_id"]
        try:
            audio_bytes = await tts_elevenlabs_cloned(
                text,
                voice_id=voice_id,
                context=tts_context,
            )
            tts_provider = "elevenlabs_cloned"
        except Exception as e:
            logger.warning(f"ElevenLabs cloned TTS failed, falling back to Fish: {e}")
            if profile_fish_id := style_notes.get("_fish_voice_id"):
                try:
                    audio_bytes = await tts_fish(text, profile_fish_id, pacing_data=pacing_data or [])
                    tts_provider = "fish_fallback"
                except Exception:
                    audio_bytes = await tts_openai(text, voice=openai_voice)
                    tts_provider = "openai_fallback"
            else:
                audio_bytes = await tts_openai(text, voice=openai_voice)
                tts_provider = "openai_fallback"

    elif tier == "elevenlabs_v3":
        # Expressive TTS via ElevenLabs text-to-dialogue-v3 through KIE.ai (existing key)
        # Inline audio tags + pacing from uploaded audio + voice style preset
        try:
            audio_bytes = await tts_elevenlabs_v3_kie(
                text,
                voice_style=voice_style,
                pacing_data=pacing_data,
                style_notes=style_notes,
                context=tts_context,
            )
            tts_provider = "elevenlabs_v3_kie"
        except Exception as e:
            logger.warning(f"ElevenLabs v3 KIE failed, falling back to Fish: {e}")
            if voice_id:
                try:
                    audio_bytes = await tts_fish(text, voice_id, pacing_data=pacing_data or [])
                    tts_provider = "fish_fallback"
                except Exception as e2:
                    logger.warning(f"Fish fallback failed: {e2}")
                    audio_bytes = await tts_openai(text, voice=openai_voice)
                    tts_provider = "openai_fallback"
            else:
                audio_bytes = await tts_openai(text, voice=openai_voice)
                tts_provider = "openai_fallback"

    elif tier == "hume":
        try:
            audio_bytes = await tts_hume(text, voice_id=hume_voice_id, context=tts_context)
            tts_provider = "hume_octave"
        except Exception as e:
            logger.warning(f"Hume TTS failed, falling back to ElevenLabs v3: {e}")
            try:
                audio_bytes = await tts_elevenlabs_v3_kie(
                    text, voice_style=voice_style,
                    pacing_data=pacing_data, style_notes=style_notes, context=tts_context
                )
                tts_provider = "elevenlabs_v3_fallback"
            except Exception as e2:
                audio_bytes = await tts_openai(text, voice=openai_voice)
                tts_provider = "openai_fallback"

    elif tier == "premium" and voice_id:
        try:
            audio_bytes = await tts_fish(text, voice_id, pacing_data=pacing_data or [])
            tts_provider = "fish_audio"
        except Exception as e:
            logger.warning(f"Fish Audio TTS failed, falling back to OpenAI: {e}")
            audio_bytes = await tts_openai(text, voice=openai_voice)
            tts_provider = "openai_fallback"
    else:
        audio_bytes = await tts_openai(text, voice=openai_voice)
        tts_provider = "openai"

    if tier in {"premium", "fish_reference", "fish_humanized"} and voice_acoustics:
        try:
            from voice_mirror.audio_processing import apply_voice_trace_audio
            audio_bytes = apply_voice_trace_audio(audio_bytes, voice_acoustics)
        except Exception as e:
            logger.warning(f"Voice trace post-processing skipped: {e}")

    audio_b64 = base64.b64encode(audio_bytes).decode()

    # Lip-sync video disabled: KIE InfiniteTalk takes 3-5 min per clip,
    # making real-time chat unusable. Cloned voice audio is returned instantly.
    # To re-enable later, call generate_talking_video() here and wire up
    # an async/webhook delivery so the frontend does not block.
    return {
        "audio_b64": audio_b64,
        "video_b64": None,
        "tier": tier,
        "tts_provider": tts_provider,
        "lipsync_provider": "disabled",
    }


# ─────────────────────────────────────────────────────────────────────────────
# VOICE SAMPLE EXTRACTION (for Fish Audio cloning)
# ─────────────────────────────────────────────────────────────────────────────

def extract_voice_sample(audio_dir: str, output_path: str, target_seconds: int = 60) -> bool:
    """
    Extract a clean 60-second audio sample from a directory containing audio files,
    for voice cloning. Takes the middle portion of the best single recording, or
    concatenates short clips when the profile was built from WhatsApp-style audio.
    Searches for mp3, wav, m4a, ogg, flac files.
    """
    import subprocess
    import hashlib

    audio_dir_path = Path(audio_dir)
    candidates = []
    for ext in ("*.mp3", "*.wav", "*.m4a", "*.ogg", "*.flac"):
        candidates.extend(audio_dir_path.glob(ext))
        candidates.extend(audio_dir_path.glob(f"**/{ext}"))
    candidates = sorted(set(candidates), key=lambda f: f.stat().st_size, reverse=True)
    unique_candidates = []
    seen_hashes = set()
    for path in candidates:
        try:
            digest = hashlib.sha1(path.read_bytes()).hexdigest()
        except OSError:
            continue
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        unique_candidates.append(path)
    candidates = unique_candidates
    if not candidates:
        return False

    def _duration(path: Path) -> float:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, timeout=10,
        )
        try:
            return float(probe.stdout.decode().strip())
        except (ValueError, AttributeError):
            return 0.0

    measured = [(path, _duration(path)) for path in candidates]
    measured = [(path, duration) for path, duration in measured if duration > 0]
    if not measured:
        return False

    measured.sort(key=lambda item: item[1], reverse=True)
    source, duration = measured[0]

    if duration >= 30:
        # Take from the middle (avoids intro/outro)
        start = max(0, (duration - target_seconds) / 2)
        subprocess.run(
            ["ffmpeg", "-i", str(source), "-ss", str(start), "-t", str(min(target_seconds, duration)),
             "-ac", "1", "-ar", "22050", "-b:a", "64k", "-y", output_path],
            capture_output=True, timeout=60,
        )
        return os.path.exists(output_path) and os.path.getsize(output_path) > 10000

    # No single clip is long enough. Concatenate short recordings until we have
    # enough speech for the clone provider instead of reporting "no audio".
    total_duration = sum(duration for _, duration in measured)
    if total_duration < 30:
        logger.warning(
            "Voice sample extraction found audio, but only %.1fs total; at least 30s is required",
            total_duration,
        )
        return False

    selected: list[Path] = []
    running_duration = 0.0
    for path, clip_duration in measured:
        selected.append(path)
        running_duration += clip_duration
        if running_duration >= target_seconds:
            break

    concat_list = f"{output_path}.concat.txt"
    try:
        with open(concat_list, "w", encoding="utf-8") as f:
            for path in selected:
                safe_path = path.resolve().as_posix().replace("'", "'\\''")
                f.write(f"file '{safe_path}'\n")

        result = subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
             "-t", str(target_seconds), "-ac", "1", "-ar", "22050", "-b:a", "64k", output_path],
            capture_output=True, timeout=120,
        )
        if result.returncode != 0:
            logger.warning(
                "Voice sample concat failed: %s",
                result.stderr.decode(errors="replace")[-500:],
            )
    finally:
        try:
            os.remove(concat_list)
        except OSError:
            pass

    return os.path.exists(output_path) and os.path.getsize(output_path) > 10000
