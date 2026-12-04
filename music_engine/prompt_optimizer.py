"""
music_engine/prompt_optimizer.py
==================================
Takes a user's free-text description and the midi_builder metadata,
combines them into a perfect Suno prompt under 500 characters.

Uses GPT-4o-mini to:
  1. Extract musical intent from user's words
  2. Combine with key/BPM/chord data from midi_builder
  3. Apply genre-specific Suno prompt best practices
  4. Guarantee under 500 characters

Cost: ~$0.0001 per optimization (negligible)
"""

import os
from typing import Optional

try:
    from openai import OpenAI
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

OPTIMIZER_SYSTEM = """You are a Suno AI prompt engineer specialist.
Your job: take a user's music description + technical metadata and produce
the perfect Suno V5 prompt.

RULES:
1. Output ONLY the final prompt string. No explanation, no quotes, nothing else.
2. Must be under 480 characters total.
3. Always end with: no vocals, instrumental only
4. Include the key, BPM from the metadata.
5. Preserve the user's core intent and mood.
6. Use Suno-optimised language: reference real artists/songs as style anchors.
7. Lead with genre tags, then style descriptors, then technical specs.
8. Remove redundancy — every word must earn its place.

SUNO BEST PRACTICES:
- Genre tags first: "eurobeat, synthwave" not "synthwave eurobeat song"
- Artist references work well: "Deja Vu by Dave Rodgers style"
- Sonic descriptors: "detuned supersaw", "four-on-the-floor kick", "808 bass"
- Mood after genre: "dark, euphoric, aggressive"
- Technical last: "167 BPM, G minor"
- Always close: "no vocals, instrumental only"
"""

def optimize_prompt(
    user_description: str,
    meta: dict,
    api_key: Optional[str] = None
) -> str:
    """
    Combine user description + midi metadata into optimal Suno prompt.
    Falls back to rule-based optimization if OpenAI unavailable.
    """
    if api_key is None:
        api_key = os.environ.get("OPENAI_API_KEY")

    genre  = meta.get("genre", "rock")
    key    = meta.get("key", "C")
    bpm    = meta.get("bpm", 120)
    mood   = meta.get("mood", "melancholic")

    sections = meta.get("sections", [])
    chord_hint = ""
    if sections:
        prog = sections[0].get("progression", [])
        if prog:
            unique = list(dict.fromkeys(prog[:4]))[:2]
            chord_hint = f", chords {' - '.join(unique)}"

    user_msg = f"""User description: "{user_description}"

Technical metadata:
- Genre: {genre}
- Mood: {mood}
- Key: {key} minor/major
- BPM: {bpm}{chord_hint}

Generate the optimised Suno prompt now."""

    # Try GPT-4o-mini
    if OPENAI_AVAILABLE and api_key:
        try:
            client = OpenAI(api_key=api_key)
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": OPTIMIZER_SYSTEM},
                    {"role": "user",   "content": user_msg},
                ],
                temperature=0.7,
                max_tokens=200,
            )
            prompt = response.choices[0].message.content.strip()
            # Strip any quotes GPT added
            prompt = prompt.strip('"\'')
            # Hard truncate if still too long
            if len(prompt) > 490:
                prompt = prompt[:487] + "..."
            return prompt
        except Exception as e:
            print(f"[prompt_optimizer] GPT failed: {e}, using rule-based")

    # Rule-based fallback: combine user description with metadata
    return _rule_based(user_description, genre, key, bpm, mood)


def _rule_based(user_desc: str, genre: str, key: str, bpm: int, mood: str) -> str:
    """Simple rule-based prompt builder when GPT unavailable."""
    from music_engine.suno_render import GENRE_PROMPTS, MOOD_DESCRIPTORS
    base  = GENRE_PROMPTS.get(genre, "instrumental music")
    mood_d = MOOD_DESCRIPTORS.get(mood, "")

    # Truncate user description to fit
    user_short = user_desc[:100] if len(user_desc) > 100 else user_desc

    prompt = f"{base}, {user_short}, {mood_d}, {key} minor, {bpm} BPM, no vocals, instrumental only"
    if len(prompt) > 490:
        prompt = f"{base}, {mood_d}, {key} minor, {bpm} BPM, no vocals, instrumental only"
    return prompt[:490]


def validate_prompt(prompt: str) -> dict:
    """Check prompt quality and return warnings."""
    warnings = []
    if len(prompt) > 500:
        warnings.append(f"Too long: {len(prompt)} chars (max 500)")
    if "vocal" not in prompt.lower() and "instrumental" not in prompt.lower():
        warnings.append("Missing: should include 'no vocals, instrumental only'")
    if len(prompt) < 50:
        warnings.append("Too short: add more style descriptors")
    return {
        "length": len(prompt),
        "valid": len(warnings) == 0,
        "warnings": warnings,
        "prompt": prompt,
    }
