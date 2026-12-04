"""
Pyxel Oracle — Narrative Memory Agent
Builds and maintains the global + rolling memory for book-to-movie generation.
Keeps token usage minimal while ensuring visual and narrative consistency.
"""

import json
from typing import Dict, List
from openai import AsyncOpenAI
from pathlib import Path
import yaml, os, sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from movie_utils.book_project_store import (
    save_global_memory, load_global_memory,
    save_rolling_memory, load_rolling_memory,
    update_rolling_memory, load_scene_text,
)


def _get_client() -> AsyncOpenAI:
    config_path = Path(__file__).parent.parent / "configs" / "model_config.yaml"
    if config_path.exists():
        cfg = yaml.safe_load(config_path.read_text()) or {}
        key = (cfg.get("api_keys") or {}).get("openai_api_key", "") or os.getenv("OPENAI_API_KEY", "")
    else:
        key = os.getenv("OPENAI_API_KEY", "")
    return AsyncOpenAI(api_key=key)


async def build_global_memory(user_id: str, project_id: str,
                               full_text: str, title: str,
                               narrative_overview: dict) -> dict:
    """
    Build the global memory from the full book text.
    Costs ~1 GPT-4o call (~$0.05). Done once per project.
    Extracts: characters, themes, setting, tone, visual style.
    """
    client = _get_client()

    # Truncate to 60k words for very long books
    words = full_text.split()
    if len(words) > 60000:
        sample = " ".join(words[:20000]) + "\n...[middle omitted]...\n" + " ".join(words[-10000:])
    else:
        sample = full_text

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": (
                "You are a film production designer building a visual bible for a movie adaptation. "
                "Extract precise, visually specific information from this book. "
                "Be specific about appearance — hair color, clothing style, age, distinguishing features. "
                "Respond ONLY with JSON."
            )},
            {"role": "user", "content": (
                f"Book: '{title}'\n"
                f"Genre: {narrative_overview.get('genre', 'drama')}\n"
                f"Tone: {narrative_overview.get('tone', 'dramatic')}\n\n"
                f"Text sample:\n{sample[:40000]}\n\n"
                "Extract:\n"
                "{\n"
                "  \"characters\": [\n"
                "    {\"name\": \"...\", \"role\": \"protagonist/antagonist/supporting\",\n"
                "     \"appearance\": \"very specific visual description for AI video generation\",\n"
                "     \"personality\": \"...\", \"arc\": \"...\",\n"
                "     \"signature_items\": [\"hat\", \"scar\", etc]}\n"
                "  ],\n"
                "  \"setting\": {\"era\": \"...\", \"location\": \"...\", \"visual_style\": \"...\"},\n"
                "  \"color_palette\": \"describe the dominant color mood (e.g. desaturated blues, warm sepia)\",\n"
                "  \"cinematography_style\": \"e.g. handheld intimate, wide epic, noir high-contrast\",\n"
                "  \"themes\": [\"...\"],\n"
                "  \"recurring_motifs\": [\"...\"],\n"
                "  \"tone\": \"...\",\n"
                "  \"pacing\": \"slow-burn/intense/balanced\"\n"
                "}"
            )}
        ],
        response_format={"type": "json_object"},
        max_tokens=3000,
        temperature=0.2,
    )

    memory = json.loads(response.choices[0].message.content)
    save_global_memory(user_id, project_id, memory)
    return memory


async def build_scene_prompt(user_id: str, project_id: str,
                              scene_idx: int, scene_text: str,
                              scene_type: str,
                              dialogue_lines: list = None,
                              quality: str = "standard") -> dict:
    """
    Generate a model-optimised video prompt for a specific scene.
    Uses global memory + rolling memory for consistency.
    Dialogue is PROTECTED — passed verbatim, not summarised.

    quality → prompt style:
      "budget"   → Hailuo (short, atmospheric, [bracket] cameras, no audio)
      "standard" → Kling 3.0 (multi-shot, [bracket] cameras, native audio, dialogue)
      "premium"/"ultra" → Veo 3.1 (film terminology, quoted dialogue for lip-sync, audio desc)

    Returns: {video_prompt, voice_script, music_mood, scene_summary}
    """
    client = _get_client()
    global_mem = load_global_memory(user_id, project_id)
    rolling_mem = load_rolling_memory(user_id, project_id)

    past_scenes = rolling_mem.get("past_scenes", [])
    next_scenes = rolling_mem.get("next_scenes", [])

    past_context = "\n".join(
        f"- Scene {s['idx']+1}: {s['summary']}" for s in past_scenes[-5:]
    ) or "None yet (this is the opening scene)"

    next_context = "\n".join(
        f"- Scene {s['idx']+1} ({s['type']}): {s['title']}" for s in next_scenes[:3]
    ) or "Final scenes of the story"

    char_refs = "\n".join(
        f"- {c['name']}: {c['appearance']}"
        for c in global_mem.get("characters", [])[:5]
    )

    # Build protected dialogue block
    dialogue_lines = dialogue_lines or []
    if dialogue_lines:
        dialogue_block = "\n".join(
            f'  {d["speaker"]}: "{d["text"]}"'
            for d in dialogue_lines
        )
        dialogue_instruction = (
            f"\n\nPROTECTED DIALOGUE — COPY VERBATIM INTO voice_script:\n"
            f"The following lines are exact quotes from the book. "
            f"They MUST appear word-for-word in voice_script, in order. "
            f"Do NOT paraphrase, summarise, or alter them in any way:\n"
            f"{dialogue_block}\n"
            f"The voice_script must contain ALL {len(dialogue_lines)} lines above, "
            f"verbatim. You may add brief narration between lines but never replace them."
        )
        # No word limit when there's protected dialogue — it must fit everything
        voice_script_instruction = (
            f"voice_script with ALL {len(dialogue_lines)} protected dialogue lines verbatim "
            f"plus brief narration to connect them. Include every single quoted line."
        )
    else:
        dialogue_instruction = ""
        voice_script_instruction = (
            "voice_script: narration for this scene, max 120 words, "
            "written as spoken text describing the action and atmosphere."
        )

    # ── Model-specific video prompt instruction ─────────────────────────────
    if quality in ("premium", "ultra"):
        video_prompt_instruction = (
            '"video_prompt": "Veo 3.1 prompt, 80-120 words. '
            'Use film terminology (close-up, tracking shot, wide shot). '
            'Place spoken dialogue in double quotes so Veo lip-syncs it. '
            'Describe ambient sounds explicitly (rain, footsteps, wind). '
            'Focus on a single sustained shot — no multi-shot, no [bracket] notation. '
            'Include lighting quality, depth of field, and color grading."'
        )
        director_note = (
            "You are directing for Google Veo 3.1 — photorealistic AI video with native lip-sync. "
            "Dialogue in double quotes will be spoken by characters with lip-sync. "
            "Describe ambient sound and atmosphere explicitly — Veo generates audio natively. "
            "Focus on ONE continuous shot per scene (8s max). Use film camera terminology."
        )
    elif quality == "budget":
        video_prompt_instruction = (
            '"video_prompt": "Hailuo 2.3 prompt, 60-100 words. '
            'Use [bracket] camera notation: [Truck left], [Pan right], [Zoom in]. Max 3 moves. '
            'Focus on visual atmosphere, physics, and motion. '
            'Do NOT include dialogue, speech, or audio references — Hailuo is silent. '
            'Convert any speaking into body language and facial expressions. '
            'Keep prompt concise and focused on a single continuous shot."'
        )
        director_note = (
            "You are directing for Hailuo 2.3 — great physics and atmosphere but NO audio. "
            "Camera moves use [bracket] notation. Keep prompts short and atmospheric. "
            "Convert dialogue into visual storytelling: expressions, gestures, reactions."
        )
    else:  # standard = Kling 3.0
        video_prompt_instruction = (
            '"video_prompt": "Kling 3.0 prompt, 80-150 words. '
            'Use [bracket] camera notation: [Truck left], [Pan right], [Zoom in], [Crane up]. Max 3 moves per shot. '
            'For dialogue scenes: structure as multi-shot with Shot 1: / Shot 2: / Shot 3: format. '
            'Each shot gets its own [camera], character focus, and action. '
            'Assign dialogue to characters by name — Kling generates native speech audio. '
            'Kling excels at anime and stylized aesthetics — lean into the visual style. '
            'Include lighting, color grading, and atmospheric detail."'
        )
        director_note = (
            "You are directing for Kling 3.0 — multi-shot AI video with native audio. "
            "Camera moves use [bracket] notation. For dialogue, create Shot 1: / Shot 2: structure "
            "with different camera angles per speaker. Kling generates speech audio natively. "
            "Anime and stylized looks are Kling's strength — embrace the style."
        )

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": (
                f"You are a film director and screenwriter adapting a book to film. "
                f"{director_note} "
                "Your most important rule: any dialogue marked as PROTECTED must appear "
                "word-for-word in the voice script. No exceptions. "
                "Respond ONLY with JSON."
            )},
            {"role": "user", "content": (
                f"SCENE {scene_idx+1} ({scene_type.upper()}):\n{scene_text[:3000]}\n"
                f"VISUAL STYLE: {global_mem.get('cinematography_style', 'cinematic')}\n"
                f"COLOR PALETTE: {global_mem.get('color_palette', 'natural')}\n"
                f"ERA/SETTING: {(global_mem.get('setting') or {}).get('era', 'unspecified')} — "
                f"{(global_mem.get('setting') or {}).get('location', 'unspecified')}\n"
                f"CHARACTERS:\n{char_refs}\n"
                f"PREVIOUS SCENES:\n{past_context}\n"
                f"COMING UP:\n{next_context}"
                f"{dialogue_instruction}\n\n"
                "Generate JSON:\n"
                "{\n"
                f'  {video_prompt_instruction},\n'
                f'  "voice_script": "{voice_script_instruction}",\n'
                f'  "music_mood": "one line: tempo, instruments, emotion",\n'
                f'  "scene_summary": "one sentence max 30 words for continuity memory"\n'
                "}"
            )}
        ],
        response_format={"type": "json_object"},
        max_tokens=2000,
        temperature=0.5,
    )

    result = json.loads(response.choices[0].message.content)

    # Post-validation: check protected dialogue actually made it in
    if dialogue_lines:
        voice = result.get("voice_script", "")
        missing = []
        for d in dialogue_lines:
            # Check first 30 chars of each line are present
            snippet = d["text"][:30].lower()
            if snippet not in voice.lower():
                missing.append(d)
        if missing:
            # Append any missing lines rather than silently lose them
            appended = "\n".join(f'{d["speaker"]}: "{d["text"]}"' for d in missing)
            result["voice_script"] = voice + "\n\n[Additional dialogue from scene:]\n" + appended
            result["dialogue_fidelity_warning"] = (
                f"{len(missing)} dialogue line(s) were not included by the AI and were appended."
            )
        else:
            result["dialogue_fidelity_warning"] = None

    result["dialogue_count"] = len(dialogue_lines)
    return result


async def update_memory_after_approval(user_id: str, project_id: str,
                                        scene_idx: int, scene_summary: str,
                                        project: dict):
    """Called after user approves a scene. Updates rolling memory."""
    update_rolling_memory(user_id, project_id, scene_idx, scene_summary, project)
