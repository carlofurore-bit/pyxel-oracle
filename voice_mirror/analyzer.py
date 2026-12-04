"""
voice_mirror/analyzer.py
=========================
Phase 1: "Metabolize" — Analyze transcripts with GPT-4o to produce:
  1. Hexagon radar scores (6 axes, 0-100)
  2. Persona summary (compressed identity card for Phase 2 chat)
  3. Teaching style notes (human-readable breakdown)

PROMPT ENGINEERING NOTES:
  - GPT-4o is instructed to act as a professional communication analyst
  - Scoring rubrics are explicit so results are reproducible
  - JSON-only output with strict schema enforcement
  - Two-pass approach: first analyze, then build persona card
  - Temperature=0.2 for analysis (deterministic), 0.4 for persona (slight creativity)
"""

import os
import json
import logging
from typing import Optional

logger = logging.getLogger("voice_mirror.analyzer")

# ─────────────────────────────────────────────────────────────────────────────
# RADAR AXES — these are the 6 hexagon dimensions
# ─────────────────────────────────────────────────────────────────────────────

RADAR_AXES = [
    {
        "key": "creativity",
        "label": "Creativity",
        "description": "Use of analogies, metaphors, unexpected angles, humor, storytelling",
    },
    {
        "key": "listening_ability",
        "label": "Listening Ability",
        "description": "Responsiveness to questions, acknowledging what others said, adapting mid-stream",
    },
    {
        "key": "example_usage",
        "label": "Use of Examples",
        "description": "Frequency and quality of concrete examples, case studies, real-world references",
    },
    {
        "key": "visual_references",
        "label": "Visual / Image Usage",
        "description": "References to diagrams, images, visual demos, drawing on board, pointing to slides",
    },
    {
        "key": "slide_independence",
        "label": "Slide Independence",
        "description": "How much the speaker adds beyond what slides already say. 100 = fully independent, 0 = reads slides verbatim",
    },
    {
        "key": "topic_focus",
        "label": "Topic Focus",
        "description": "Staying on-topic vs. tangents. 100 = laser focused, 0 = constantly off-topic",
    },
]

AXES_DESCRIPTION = "\n".join(
    f"  {i+1}. **{a['key']}** — {a['description']}"
    for i, a in enumerate(RADAR_AXES)
)


# ─────────────────────────────────────────────────────────────────────────────
# PASS 1: TRANSCRIPT → RADAR SCORES + STYLE NOTES
# ─────────────────────────────────────────────────────────────────────────────

ANALYSIS_SYSTEM_PROMPT = f"""You are a professional communication and teaching analyst.
You receive raw transcripts of a speaker's lectures, presentations, or recordings.
Transcripts may include speaker labels like [Teacher] and [Student] from automatic diarization.
You may also receive speech delivery metrics (pace, fillers, pauses), detected slide content,
and the stated topic of the lecture/course.

YOUR TASK:
Analyze the speaker's communication style and produce scores on exactly 6 axes, plus qualitative notes.

SCORING RUBRIC (score each axis 0–100):
{AXES_DESCRIPTION}

SCORING GUIDELINES:
- Use the FULL 0-100 range. A score of 50 means average. Do not cluster everything between 40-60.
- Base scores on EVIDENCE from the transcript. For each axis, mentally cite 2-3 moments.
- If [Student] and [Teacher] labels are present, use them to assess "listening_ability": does the
  teacher acknowledge student questions? Do they adapt their explanation after a question? Do they
  encourage questions? A teacher who gets many questions AND responds well scores high.
- If SPEECH DELIVERY METRICS are provided: use filler_rate and pause patterns to inform persona
  richness (not directly a radar axis, but note them in style_notes). High pace variability can
  indicate dynamic teaching. Very high filler rate (>5%) is worth noting as a weakness.
- If SLIDE CONTENT is provided: compare the speaker's words to the slide text. If the speaker
  merely reads the slides aloud, "slide_independence" should be LOW (20-40). If the speaker
  elaborates significantly beyond slide content, score HIGH (70-90). If no slide content is
  provided, score 65 (neutral).
- If a TOPIC REFERENCE is provided: use it to judge "topic_focus". Tangents that relate to the
  stated topic are fine. Tangents that leave the stated topic entirely should lower the score.
  Without a topic reference, judge relative to the main theme the speaker seems to be discussing.
- "topic_focus": brief relevant tangents that enrich understanding (anecdotes, context) should NOT
  lower this score. Only penalize truly off-topic wandering that confuses or wastes time.

OUTPUT FORMAT — respond with ONLY this JSON, no markdown fences, no preamble:
{{
  "radar": {{
    "creativity": <int 0-100>,
    "listening_ability": <int 0-100>,
    "example_usage": <int 0-100>,
    "visual_references": <int 0-100>,
    "slide_independence": <int 0-100>,
    "topic_focus": <int 0-100>
  }},
  "style_notes": {{
    "strengths": ["<strength 1>", "<strength 2>", ...],
    "weaknesses": ["<weakness 1>", "<weakness 2>", ...],
    "signature_habits": ["<habit 1>", "<habit 2>", ...],
    "student_interaction_notes": "<how the speaker handles student questions/interaction, or 'No student data available'>",
    "overall_summary": "<2-3 sentence overall assessment>"
  }},
  "strictness_score": <int 0-100>,
  "strictness_notes": "<1-2 sentences explaining how strict/lenient this speaker is>"
}}

STRICTNESS SCORING (0-100):
  0 = extremely lenient (never corrects, always encouraging even when wrong)
  25 = gentle (corrects softly, always finds something positive to say)
  50 = balanced (fair corrections, acknowledges effort but expects competence)
  75 = demanding (expects precision, visibly impatient with sloppy answers)
  100 = ruthless (harsh corrections, no tolerance for mistakes, intimidating)
  
  Evidence to look for:
  - How do they react when explaining something for the second time? Patient or annoyed?
  - Do they use softening language ("maybe think about...", "that's a good start but...") or blunt corrections ("no, that's wrong", "you clearly didn't study this")?
  - Do they praise students or take correct answers for granted?
  - Do they use sarcasm or irony when students struggle?
  - Is their overall tone supportive-pedagogical or sink-or-swim?"""


# ─────────────────────────────────────────────────────────────────────────────
# PASS 2: TRANSCRIPT → PERSONA CARD (for Phase 2 chat)
# ─────────────────────────────────────────────────────────────────────────────

PERSONA_SYSTEM_PROMPT = """You are a linguistic profiler building an identity card of a speaker.
You receive raw transcripts. Your job is to capture HOW this person communicates so that
another AI can later role-play as them convincingly.

EXTRACT AND DESCRIBE:
1. **Vocabulary level**: simple/intermediate/advanced? Jargon-heavy? Which specific jargon?
2. **Sentence structure**: short punchy sentences, long flowing ones, or mixed?
3. **Favorite phrases/filler words**: e.g. "basically", "you know", "let me put it this way", "ecco"
4. **Explanation strategy**: does the speaker start with theory then examples, or examples first? Top-down or bottom-up?
5. **Tone**: formal, casual, enthusiastic, dry, sarcastic, warm, authoritative?
6. **Use of humor**: frequent? Rare? What kind? Puns, self-deprecation, irony?
7. **How they handle difficulty**: when explaining something hard, do they slow down, repeat, use analogies, or push through?
8. **Cultural/linguistic markers**: any bilingual switches, regional expressions, academic conventions?
9. **Response to hypotheticals**: do they engage or dismiss? Do they give definitive answers or hedge?
10. **Emotional register**: passionate, neutral, varies by topic?

OUTPUT FORMAT — respond with ONLY this JSON, no markdown fences:
{
  "persona_card": {
    "vocabulary_level": "<description>",
    "sentence_style": "<description>",
    "filler_words": ["<word1>", "<word2>"],
    "explanation_strategy": "<description>",
    "tone": "<description>",
    "humor_style": "<description>",
    "difficulty_handling": "<description>",
    "cultural_markers": "<description>",
    "hypothetical_handling": "<description>",
    "emotional_register": "<description>",
    "example_phrases": ["<3-5 characteristic phrases they actually said>"]
  },
  "persona_summary": "<A single paragraph that describes this person's communication style so vividly that someone reading it could imitate them. Be specific, cite their actual words and patterns.>"
}"""


# ─────────────────────────────────────────────────────────────────────────────
# ANALYSIS FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────


def _truncate_transcript(text: str, max_chars: int = 80_000) -> str:
    """Keep transcript under ~80k chars to leave room for prompts."""
    if len(text) <= max_chars:
        return text
    first = int(max_chars * 0.6)
    last = max_chars - first
    return (
        text[:first]
        + "\n\n[... middle section truncated for length ...]\n\n"
        + text[-last:]
    )


def _repair_json(raw: str) -> dict:
    """
    Aggressively repair broken JSON from LLM output.
    Handles: truncation, markdown fences, Italian backslash-quote combos,
    trailing commas, unclosed strings/braces/brackets.
    """
    import re

    text = raw.strip()

    # Strip markdown fences
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()

    # Try direct parse
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Fix 1: Replace lone backslashes that aren't valid JSON escapes
    # This catches Italian jargon like: \"matrice\", \" → broken escape sequences
    fixed = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', text)
    # Also fix \, and \ followed by space
    fixed = fixed.replace("\\\\ ", " ").replace("\\\\,", ",")
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        pass

    # Fix 2: Remove trailing commas before } or ]
    fixed = re.sub(r',(\s*[}\]])', r'\1', fixed)
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        pass

    # Fix 3: Truncation — close unclosed strings, brackets, braces
    # If odd number of unescaped quotes, close the string
    unescaped_quotes = len(re.findall(r'(?<!\\)"', fixed))
    if unescaped_quotes % 2 != 0:
        fixed += '"'

    open_brackets = fixed.count("[") - fixed.count("]")
    open_braces = fixed.count("{") - fixed.count("}")

    # Remove any trailing partial key-value (truncated mid-value)
    # Find last complete value (ends with ", or number, or ] or })
    lines = fixed.rstrip().split("\n")
    for trim in range(min(5, len(lines))):
        attempt = "\n".join(lines[:len(lines) - trim]).rstrip().rstrip(",")
        ob = attempt.count("{") - attempt.count("}")
        ol = attempt.count("[") - attempt.count("]")
        uq = len(re.findall(r'(?<!\\)"', attempt))
        if uq % 2 != 0:
            attempt += '"'
        attempt += "]" * max(0, ol) + "}" * max(0, ob)
        # Clean trailing commas one more time
        attempt = re.sub(r',(\s*[}\]])', r'\1', attempt)
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            continue

    # Fix 4: Nuclear — extract radar scores with regex (always works)
    radar = {}
    for axis_info in RADAR_AXES:
        match = re.search(rf'"{axis_info["key"]}"\s*:\s*(\d+)', raw)
        if match:
            radar[axis_info["key"]] = int(match.group(1))

    if len(radar) >= 4:  # Got at least 4 of 6 axes
        logger.warning(f"JSON repair: recovered {len(radar)}/6 radar scores via regex fallback")
        return {
            "radar": radar,
            "style_notes": {
                "strengths": [], "weaknesses": [],
                "signature_habits": [],
                "student_interaction_notes": "Recovered from truncated analysis",
                "overall_summary": "Analysis was partially truncated — scores are valid but notes may be incomplete."
            },
            "strictness_score": 50,
            "strictness_notes": "Could not determine from truncated response",
        }

    raise json.JSONDecodeError("Could not repair JSON after all attempts", raw[:200], 0)


async def analyze_transcripts(combined_text: str, pacing_block: str = "", provider: str = "gemini_flash") -> dict:
    """
    Pass 1: Score the 6 radar axes + generate style notes.
    Returns {"radar": {...}, "style_notes": {...}}
    """
    from voice_mirror.providers import llm_call
    truncated = _truncate_transcript(combined_text)

    user_content = f"Here are the speaker's transcripts to analyze:\n\n{truncated}"
    if pacing_block:
        user_content += f"\n\n{pacing_block}"

    raw = await llm_call(
        system_prompt=ANALYSIS_SYSTEM_PROMPT,
        user_content=user_content,
        provider=provider,
        temperature=0.2,
        max_tokens=4000,
    )

    try:
        result = _repair_json(raw)
    except (json.JSONDecodeError, Exception):
        logger.error(f"Analysis returned invalid JSON: {raw[:300]}")
        # Last resort: retry with OpenAI which is better at structured JSON
        if provider != "openai_gpt4o":
            logger.info("Retrying analysis with OpenAI GPT-4o...")
            raw = await llm_call(
                system_prompt=ANALYSIS_SYSTEM_PROMPT,
                user_content=user_content,
                provider="openai_gpt4o",
                temperature=0.2,
                max_tokens=4000,
            )
            try:
                result = _repair_json(raw)
            except Exception:
                logger.error(f"OpenAI retry also failed: {raw[:300]}")
                raise ValueError("Analysis failed — LLM returned invalid JSON")
        else:
            raise ValueError("Analysis failed — LLM returned invalid JSON")

    # Validate all 6 axes present
    radar = result.get("radar", {})
    for axis in RADAR_AXES:
        if axis["key"] not in radar:
            radar[axis["key"]] = 50
        radar[axis["key"]] = max(0, min(100, int(radar[axis["key"]])))

    return result


async def build_persona(combined_text: str, pacing_block: str = "", provider: str = "gemini_flash") -> dict:
    """
    Pass 2: Extract persona card for chat role-play.
    Returns {"persona_card": {...}, "persona_summary": "..."}
    """
    from voice_mirror.providers import llm_call
    truncated = _truncate_transcript(combined_text)

    user_content = f"Here are the speaker's transcripts:\n\n{truncated}"
    if pacing_block:
        user_content += f"\n\n{pacing_block}"

    raw = await llm_call(
        system_prompt=PERSONA_SYSTEM_PROMPT,
        user_content=user_content,
        provider=provider,
        temperature=0.4,
        max_tokens=4000,
    )

    try:
        result = _repair_json(raw)
    except (json.JSONDecodeError, Exception):
        logger.error(f"Persona returned invalid JSON: {raw[:300]}")
        if provider != "openai_gpt4o":
            logger.info("Retrying persona with OpenAI GPT-4o...")
            raw = await llm_call(
                system_prompt=PERSONA_SYSTEM_PROMPT,
                user_content=user_content,
                provider="openai_gpt4o",
                temperature=0.4,
                max_tokens=4000,
            )
            try:
                result = _repair_json(raw)
            except Exception:
                logger.warning(f"OpenAI persona retry also failed, using raw text as summary")
                # Extract whatever we can from the raw text as a persona summary
                import re
                summary_match = re.search(r'"persona_summary"\s*:\s*"([^"]{20,})', raw)
                summary = summary_match.group(1) if summary_match else raw[:500]
                result = {
                    "persona_card": {},
                    "persona_summary": summary + " [recovered from truncated analysis]",
                }
        else:
            # Same fallback for OpenAI
            import re
            summary_match = re.search(r'"persona_summary"\s*:\s*"([^"]{20,})', raw)
            summary = summary_match.group(1) if summary_match else raw[:500]
            result = {
                "persona_card": {},
                "persona_summary": summary + " [recovered from truncated analysis]",
            }

    return result


async def full_metabolize(
    combined_text: str,
    pacing_data: list = None,
    diarization_data: list = None,
    slide_content: list = None,
    topic_reference: str = "",
    provider: str = "gemini_flash",
) -> dict:
    """
    Run both passes and merge results.
    Builds context blocks from all available data sources to inject into GPT-4o prompts.
    """
    import asyncio

    # Build pacing context block
    pacing_block = ""
    if pacing_data:
        lines = ["SPEECH DELIVERY METRICS (from audio analysis):"]
        for p in pacing_data:
            lines.append(f"  Source: {p.get('source', '?')}")
            lines.append(f"    Speaking rate: {p.get('words_per_minute', '?')} words/min")
            lines.append(f"    Pauses >1.5s: {p.get('pause_count', '?')} (avg {p.get('avg_pause_sec', '?')}s, longest {p.get('longest_pause_sec', '?')}s)")
            lines.append(f"    Filler word rate: {p.get('filler_rate_pct', '?')}% ({p.get('filler_count', '?')} total)")
            top = p.get("top_fillers", [])
            if top:
                filler_str = ", ".join(f'"{f["word"]}" ({f["count"]}x)' for f in top)
                lines.append(f"    Top fillers: {filler_str}")
            lines.append(f"    Pace variability: {p.get('pace_variability', '?')} (higher = more dynamic)")
            lines.append("")
        pacing_block = "\n".join(lines)

    # Build diarization context block
    diarization_block = ""
    if diarization_data:
        lines = ["SPEAKER INTERACTION DATA (from audio diarization):"]
        for d in diarization_data:
            if not d.get("available"):
                continue
            lines.append(f"  Source: {d.get('source', '?')}")
            lines.append(f"    Teacher speaking: {d.get('teacher_pct', '?')}% of time")
            lines.append(f"    Student speakers detected: {d.get('student_count', '?')}")
            lines.append(f"    Student interventions: {d.get('total_student_interventions', 0)}")
            lines.append(f"    Q&A moments detected: {d.get('qa_moments_detected', 0)}")
            qa = d.get("qa_moments", [])
            if qa:
                lines.append("    Sample Q&A moments:")
                for q in qa[:5]:
                    lines.append(f"      At {q['question_at_sec']/60:.1f}min: student spoke {q['question_duration']:.0f}s → teacher answered {q['answer_duration']:.0f}s")
            lines.append("")
        diarization_block = "\n".join(lines)

    # Build slide context block
    slide_block = ""
    if slide_content:
        lines = ["DETECTED SLIDE CONTENT (from video keyframe analysis):"]
        for sc in slide_content:
            slides = sc.get("slides", [])
            if slides:
                lines.append(f"  Source: {sc.get('source', '?')} — {sc.get('slides_detected', 0)} slides detected")
                for s in slides[:15]:  # Cap to avoid prompt bloat
                    ts_min = s.get("timestamp_sec", 0) / 60
                    lines.append(f"    [{ts_min:.0f}min] {s.get('slide_text', '')[:200]}")
        slide_block = "\n".join(lines)

    # Build topic reference block
    topic_block = ""
    if topic_reference:
        topic_block = f"STATED TOPIC/COURSE: {topic_reference}\nUse this to judge whether the speaker stays on-topic."

    # Combine all context
    extra_context = "\n\n".join(b for b in [pacing_block, diarization_block, slide_block, topic_block] if b)

    analysis_task = analyze_transcripts(combined_text, extra_context, provider=provider)
    persona_task = build_persona(combined_text, extra_context, provider=provider)

    analysis, persona = await asyncio.gather(analysis_task, persona_task)

    return {
        "radar": analysis.get("radar"),
        "style_notes": analysis.get("style_notes"),
        "persona_summary": persona.get("persona_summary"),
        "persona_card": persona.get("persona_card"),
        "strictness_score": analysis.get("strictness_score"),
        "strictness_notes": analysis.get("strictness_notes"),
    }
