"""
Pyxel Oracle — Scene Splitter Agent
Splits a book into cinematically coherent scenes.
Understands narrative structure, tension arcs, and orthographic cues.
Estimates cost and duration per scene.
"""

import re
import json
import math
from typing import List, Dict
from openai import AsyncOpenAI
from pathlib import Path
import yaml, os


def _get_openai_key() -> str:
    config_path = Path(__file__).parent.parent / "configs" / "model_config.yaml"
    if config_path.exists():
        cfg = yaml.safe_load(config_path.read_text()) or {}
        return (cfg.get("api_keys") or {}).get("openai_api_key", "") or os.getenv("OPENAI_API_KEY", "")
    return os.getenv("OPENAI_API_KEY", "")


# Cost constants (USD) — per quality tier
# Budget:   LTX Video via fal.ai  ($0.008/s at 1080p)
# Standard: KIE Sora 2            ($0.04/s at 720p)  ← DEFAULT
# Premium:  OpenAI Sora 2         ($0.10/s at 720p)
# Ultra:    OpenAI Sora 2 Pro     ($0.30/s at 1024p)
COST_PER_SECOND_VIDEO = {
    "budget":   0.008,
    "standard": 0.04,
    "premium":  0.10,
    "ultra":    0.30,
}
COST_PER_SECOND_VIDEO_DEFAULT = 0.04  # standard tier shown by default
COST_PER_SCENE_VOICE = 0.02       # GPT-4o TTS narration (~300 words)
COST_PER_SCENE_MUSIC = 0.05       # Suno AI music (standard)
COST_PER_SCENE_DIRECTION = 0.01   # GPT-4o scene prompt generation
WORDS_PER_MINUTE_FILM = 130       # average pacing for film scenes


def estimate_scene_duration(word_count: int, scene_type: str) -> int:
    """Estimate scene duration in seconds based on word count and type."""
    base_minutes = word_count / WORDS_PER_MINUTE_FILM
    multipliers = {
        "action": 1.4,       # action scenes are longer visually
        "dialogue": 0.9,     # dialogue can be tighter
        "description": 1.2,  # landscape/description scenes breathe
        "transition": 0.5,   # transitions are brief
        "climax": 1.6,       # climax scenes are extended
        "resolution": 1.1,
    }
    mult = multipliers.get(scene_type, 1.0)
    seconds = int(base_minutes * 60 * mult)
    # Clamp between 8s (Sora min) and 120s (2 min max per clip)
    return max(8, min(seconds, 120))


def estimate_scene_cost(duration_s: int, include_voice: bool = True,
                         include_music: bool = True,
                         quality: str = "standard") -> float:
    rate = COST_PER_SECOND_VIDEO.get(quality, COST_PER_SECOND_VIDEO_DEFAULT)
    video_cost = duration_s * rate
    voice_cost = COST_PER_SCENE_VOICE if include_voice else 0
    music_cost = COST_PER_SCENE_MUSIC if include_music else 0
    cost = round(video_cost + voice_cost + music_cost + COST_PER_SCENE_DIRECTION, 2)
    # Also return per-tier breakdown for frontend display
    return cost

def estimate_scene_cost_all_tiers(duration_s: int, include_voice: bool = True,
                                   include_music: bool = True) -> dict:
    """Return cost estimate for all quality tiers — for frontend display."""
    extras = (COST_PER_SCENE_VOICE if include_voice else 0) +              (COST_PER_SCENE_MUSIC if include_music else 0) +              COST_PER_SCENE_DIRECTION
    return {
        tier: {
            "cost_usd": round(duration_s * rate + extras, 2),
            "credits":  round((duration_s * rate + extras) * 100),
            "label": {"budget":"Budget (LTX)","standard":"Standard (Sora 2 KIE)",
                      "premium":"Premium (Sora 2 OpenAI)","ultra":"Ultra (Sora Pro)"}[tier],
        }
        for tier, rate in COST_PER_SECOND_VIDEO.items()
    }


def clean_ocr_text(text: str) -> str:
    """
    Clean common OCR/PDF-extraction artifacts:
    - Spaced-out chapter headings: "C H A P T E R" → "CHAPTER"
    - Split words across lines: "M\n  \n r." → "Mr."
    - Trailing spaces on lines
    - Multiple spaces
    """
    import re
    # Fix spaced-out capital words: "C H A P T E R" → "CHAPTER"
    text = re.sub(r'\b([A-Z]) (?=[A-Z] )', r'\1', text)
    text = re.sub(r'\b([A-Z]) (?=[A-Z]\b)', r'\1', text)
    # Fix single letter on a line followed by spaces and continuation
    # e.g. "M\n  \n r." → "Mr."
    text = re.sub(r'\n([A-Z])\n\s*\n\s+', lambda m: ' ' + m.group(1), text)
    # Remove trailing spaces from lines
    text = re.sub(r' +\n', '\n', text)
    # Remove lines that are just spaces
    text = re.sub(r'\n[ \t]+\n', '\n\n', text)
    return text


def split_by_orthography(text: str) -> List[str]:
    """
    Fast orthographic pre-split before LLM analysis.
    Handles multiple formats:
    - Standard double newlines (\\n\\n)
    - Single newlines with spaces (\\n \\n) — common in PDF extractions
    - Chapter/section markers
    """
    # Normalise line endings
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    # Clean OCR artifacts
    text = clean_ocr_text(text)

    # Detect format: does the file use single-newline-with-space between paragraphs?
    # Count \n \n vs \n\n occurrences
    single_space_breaks = len(re.findall(r'\n[ \t]*\n', text))
    
    # Normalise: convert any line that is only whitespace into a blank separator
    text = re.sub(r'\n[ \t]+\n', '\n\n', text)

    # Split on chapter/section markers first
    chapter_pattern = r'\n(?:Chapter|CHAPTER|C H A P T E R|Part|PART|Section|SECTION)\s+\w+[^\n]*\n'
    text = re.sub(chapter_pattern, '\n<<<CHAPTER_BREAK>>>\n', text)

    # Split on double newlines (paragraph breaks)
    paragraphs = re.split(r'\n{2,}', text)

    # Merge very short paragraphs (< 40 words) with the next one
    # to avoid tiny fragments from OCR noise
    merged = []
    buffer = ""
    for p in paragraphs:
        p = p.strip()
        if not p:
            continue
        if '<<<CHAPTER_BREAK>>>' in p:
            if buffer.strip():
                merged.append(buffer.strip())
                buffer = ""
            merged.append("<<<CHAPTER_BREAK>>>")
            continue
        buffer += " " + p
        word_count = len(buffer.split())
        # Flush at natural breaks — aim for 150-400 word chunks
        if word_count >= 150 or '<<<CHAPTER_BREAK>>>' in buffer:
            merged.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        merged.append(buffer.strip())

    # Filter out noise chunks (less than 15 words)
    merged = [c for c in merged if c == "<<<CHAPTER_BREAK>>>" or len(c.split()) >= 15]

    return merged


async def analyse_scenes_with_llm(chunks: List[str], title: str,
                                   sample_size: int = 20) -> List[Dict]:
    """
    Use GPT-4o to analyse a sample of chunks and classify scene types,
    identify tension arc, and suggest merge/split decisions.
    Only analyses a sample to keep costs low.
    """
    
    # Take evenly spaced samples
    if len(chunks) > sample_size:
        step = len(chunks) // sample_size
        sample = [chunks[i] for i in range(0, len(chunks), step)][:sample_size]
    else:
        sample = chunks

    sample_text = "\n\n---SCENE BREAK---\n\n".join(
        f"[Chunk {i+1}]: {c[:300]}..." if len(c) > 300 else f"[Chunk {i+1}]: {c}"
        for i, c in enumerate(sample)
    )

    # Use Gemini Flash (88% cheaper) via provider router, fallback to OpenAI
    system_prompt = (
        "You are a film director and literary analyst. "
        "Analyse these book chunks and classify each as one of: "
        "action, dialogue, description, transition, climax, resolution. "
        "Also identify the overall narrative arc. "
        "Respond ONLY with JSON: "
        "{\"arc\": \"...\", \"tone\": \"...\", \"genre\": \"...\", "
        "\"chunks\": [{\"idx\": 0, \"type\": \"...\", \"tension\": 0-10, "
        "\"title\": \"short evocative title\"}]}"
    )
    user_content = f"Book: '{title}'\n\n{sample_text}"

    try:
        from voice_mirror.providers import llm_call
        raw = await llm_call(
            system_prompt=system_prompt,
            user_content=user_content,
            provider="gemini_flash",
            temperature=0.3,
            max_tokens=2000,
        )
    except Exception:
        client = AsyncOpenAI(api_key=_get_openai_key())
        response = await client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ],
            response_format={"type": "json_object"},
            max_tokens=2000,
            temperature=0.3,
        )
        raw = response.choices[0].message.content
    
    try:
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
        return json.loads(raw)
    except Exception:
        return {"arc": "unknown", "tone": "dramatic", "genre": "drama", "chunks": []}


def extract_dialogue(text: str) -> list:
    """
    Extract all direct speech from a scene chunk.
    Returns list of {speaker, text} preserving exact wording.
    These are protected — they must appear verbatim in the voice script.
    """
    # Match both straight quotes " and smart quotes \u201c\u201d\u2018\u2019
    pattern = re.compile(
        r'[\u201c\u2018""]'                        # opening quote
        r'([^\u201d\u2019""\n]{3,})'               # quoted content
        r'[\u201d\u2019""]'                        # closing quote
        r'(?:[,.]?\s+(?:said|asked|replied|whispered|shouted|cried|muttered|called|'
        r'answered|demanded|exclaimed|snapped|growled|breathed|hissed|laughed|sighed)'
        r'\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?))?',
        re.MULTILINE
    )
    results = []
    seen = set()
    for m in pattern.finditer(text):
        dialogue_text = m.group(1).strip()
        speaker = (m.group(2) or "").strip() or "Unknown"
        if len(dialogue_text.split()) < 3:
            continue
        key = dialogue_text[:40]
        if key in seen:
            continue
        seen.add(key)
        results.append({"speaker": speaker, "text": dialogue_text})
    return results


def check_book_size(text: str) -> dict:
    """
    Check if book fits in context and estimate basic stats.
    Returns sizing report.
    """
    word_count = len(text.split())
    char_count = len(text)
    token_estimate = char_count // 4  # rough token estimate
    
    # GPT-4o context: 128k tokens
    MAX_CONTEXT_TOKENS = 120_000
    fits_in_context = token_estimate <= MAX_CONTEXT_TOKENS
    
    # Rough scene estimate (avg 300 words per scene)
    estimated_scenes = max(1, word_count // 300)
    
    # Rough duration (avg 45s per scene)
    estimated_duration_min = (estimated_scenes * 45) // 60
    
    # Cost estimate
    estimated_cost = estimated_scenes * estimate_scene_cost(45)
    
    return {
        "word_count": word_count,
        "token_estimate": token_estimate,
        "fits_in_context": fits_in_context,
        "estimated_scenes": estimated_scenes,
        "estimated_duration_min": estimated_duration_min,
        "estimated_cost_usd": round(estimated_cost, 2),
        "warning": (
            f"This book is very large ({word_count:,} words). "
            f"We recommend processing in chapters. "
            f"Full book would take approximately {estimated_duration_min//60}h {estimated_duration_min%60}m "
            f"and cost ~${estimated_cost:.0f}."
        ) if not fits_in_context else None,
        "size_category": (
            "short" if word_count < 20000 else
            "medium" if word_count < 80000 else
            "novel" if word_count < 200000 else
            "epic"
        )
    }



async def rank_scenes_by_importance(scenes: list, narrative: dict,
                                     title: str) -> list:
    """
    Rank all scenes by plot importance using GPT-4o.
    Returns scenes list with added 'importance' (1-10) and 'essential' (bool).
    Cost: ~1 GPT-4o call (~$0.03). Done once after initial split.
    """

    # Build compact scene list for LLM
    scene_list = "\n".join(
        f"{i+1}. [{s['type'].upper()}] {s['title']} ({s['word_count']} words)"
        for i, s in enumerate(scenes)
    )

    system_prompt = (
        "You are a film editor deciding which scenes to keep when adapting "
        "a book into a movie with a strict runtime limit. "
        "Rank scenes by narrative importance. Essential scenes are those that "
        "contain: plot-turning events, character introductions, climax moments, "
        "key reveals, or emotional anchors. Non-essential scenes are: "
        "repetitive descriptions, minor subplots, tangential dialogues. "
        "Respond ONLY with JSON."
    )
    user_content = (
        f"Book: '{title}'\n"
        f"Genre: {narrative.get('genre', 'drama')} | "
        f"Arc: {narrative.get('arc', 'unknown')}\n\n"
        f"SCENES:\n{scene_list}\n\n"
        "For each scene output:\n"
        "{\"rankings\": [{\"idx\": 0, \"importance\": 1-10, "
        "\"reason\": \"brief reason\", "
        "\"essential\": true/false}]}"
    )

    try:
        from voice_mirror.providers import llm_call
        raw = await llm_call(
            system_prompt=system_prompt,
            user_content=user_content,
            provider="gemini_flash",
            temperature=0.2,
            max_tokens=3000,
        )
    except Exception:
        client = AsyncOpenAI(api_key=_get_openai_key())
        response = await client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ],
            response_format={"type": "json_object"},
            max_tokens=3000,
            temperature=0.2,
        )
        raw = response.choices[0].message.content

    try:
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
        result = json.loads(raw)
        rankings = {r["idx"]: r for r in result.get("rankings", [])}
        for i, scene in enumerate(scenes):
            r = rankings.get(i, {})
            scene["importance"] = r.get("importance", 5)
            scene["importance_reason"] = r.get("reason", "")
            scene["essential"] = r.get("essential", True)
        return scenes
    except Exception:
        # Fallback: mark all as essential
        for s in scenes:
            s["importance"] = 5
            s["essential"] = True
        return scenes


def filter_scenes_by_duration(scenes: list, max_duration_min: int) -> dict:
    """
    Filter scenes to fit within max_duration_min.
    Strategy:
    1. Always keep essential scenes (importance >= 8)
    2. Fill remaining time with highest-importance non-essential scenes
    3. Return included/excluded lists with updated cost estimate
    """
    max_seconds = max_duration_min * 60

    # Sort: essential first, then by importance desc
    sorted_scenes = sorted(
        enumerate(scenes),
        key=lambda x: (not x[1].get("essential", True), -x[1].get("importance", 5))
    )

    included_indices = set()
    total_seconds = 0

    for orig_idx, scene in sorted_scenes:
        dur = scene.get("duration_s", scene.get("estimated_duration_s", 45))
        if total_seconds + dur <= max_seconds:
            included_indices.add(orig_idx)
            total_seconds += dur
        elif scene.get("essential", True) and scene.get("importance", 5) >= 9:
            # Force-include truly essential scenes even if over budget
            included_indices.add(orig_idx)
            total_seconds += dur

    included = [s for i, s in enumerate(scenes) if i in included_indices]
    excluded = [s for i, s in enumerate(scenes) if i not in included_indices]

    # Re-index included scenes
    for i, s in enumerate(included):
        s["filtered_idx"] = i

    return {
        "included": included,
        "excluded": excluded,
        "included_count": len(included),
        "excluded_count": len(excluded),
        "actual_duration_min": total_seconds // 60,
        "actual_duration_s": total_seconds,
        "cost_usd": round(sum(s.get("cost_usd", 0.30) for s in included), 2),
    }


async def split_book_into_scenes(
    text: str,
    title: str = "Untitled",
    include_voice: bool = True,
    include_music: bool = True,
    max_duration_min: int = 0,
) -> dict:
    """
    Main entry point. max_duration_min=0 means no limit.
    If set, ranks scenes by importance and filters to fit the runtime.
    """
    # Validate content — reject non-literary text
    words = text.split()
    if len(words) < 100:
        return {"error": "Text too short — minimum 100 words required.", "sizing": check_book_size(text)}

    avg_word_len = sum(len(w) for w in words[:200]) / max(len(words[:200]), 1)
    if avg_word_len > 12:
        return {"error": "This does not look like readable text (possibly a binary or corrupted file).", "sizing": check_book_size(text)}
    # 1. Size check
    sizing = check_book_size(text)
    
    # 2. Orthographic pre-split
    chunks = split_by_orthography(text)
    
    # 3. LLM scene analysis (sample only — cheap)
    analysis = await analyse_scenes_with_llm(chunks, title)
    
    # Build type map from LLM analysis
    type_map = {}
    title_map = {}
    for item in analysis.get("chunks", []):
        idx = item.get("idx", 0)
        type_map[idx] = item.get("type", "description")
        title_map[idx] = item.get("title", f"Scene {idx+1}")
    
    # 4. Build final scene list
    scenes = []
    for i, chunk in enumerate(chunks):
        if chunk == "<<<CHAPTER_BREAK>>>":
            continue
        scene_type = type_map.get(i, "description")
        duration_s = estimate_scene_duration(len(chunk.split()), scene_type)
        cost = estimate_scene_cost(duration_s, include_voice, include_music)
        dialogue_lines = extract_dialogue(chunk)
        scenes.append({
            "idx": len(scenes),
            "title": title_map.get(i, f"Scene {len(scenes)+1}"),
            "type": scene_type,
            "text": chunk,
            "word_count": len(chunk.split()),
            "duration_s": duration_s,
            "cost_usd": cost,
            "dialogue": dialogue_lines,         # exact quoted speech — protected
            "has_dialogue": len(dialogue_lines) > 0,
            "dialogue_count": len(dialogue_lines),
        })
    
    total_cost = sum(s["cost_usd"] for s in scenes)
    total_duration_min = sum(s["duration_s"] for s in scenes) // 60

    # Rank scenes by plot importance
    scenes = await rank_scenes_by_importance(scenes, analysis, title)

    # Filter to max duration if specified
    filtered = None
    if max_duration_min > 0:
        filtered = filter_scenes_by_duration(scenes, max_duration_min)

    return {
        "sizing": sizing,
        "scenes": filtered["included"] if filtered else scenes,
        "excluded_scenes": filtered["excluded"] if filtered else [],
        "total_scenes": filtered["included_count"] if filtered else len(scenes),
        "total_cost_usd": filtered["cost_usd"] if filtered else round(total_cost, 2),
        "total_duration_min": filtered["actual_duration_min"] if filtered else total_duration_min,
        "max_duration_requested_min": max_duration_min,
        "narrative": {
            "arc": analysis.get("arc", "unknown"),
            "tone": analysis.get("tone", "dramatic"),
            "genre": analysis.get("genre", "drama"),
        },
    }
