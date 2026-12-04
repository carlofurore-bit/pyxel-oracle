"""
voice_mirror/persona_chat.py
==============================
Phase 2: "Ask Me" — GPT-4o answers questions AS the profiled user.

PROMPT ENGINEERING STRATEGY:
  - System prompt is dynamically built from persona_card + persona_summary
  - Negative examples from feedback are injected as "things you would NOT say"
  - Positive examples reinforce correct patterns
  - Chat history provides conversational continuity
  - Temperature 0.7 for natural variation (the speaker isn't a robot)

FEEDBACK LOOP:
  When user rates an answer as "negative", the system:
  1. Stores the bad answer
  2. On next chat, includes it as a negative example: "You would NOT answer like this: ..."
  3. This progressively steers the persona toward accuracy

  When user rates "positive", the system:
  1. Stores the good answer
  2. Includes as positive reinforcement: "This is exactly how you'd respond: ..."
"""

import os
import json
import logging
from typing import List, Optional

logger = logging.getLogger("voice_mirror.persona_chat")


def _tokenize_for_overlap(text: str) -> list[str]:
    import re
    return re.findall(r"[a-zA-ZÀ-ÿ0-9']+", (text or "").lower())


def _has_training_overlap(answer: str, training_text: str, min_run: int = 6) -> bool:
    """Detect when a generated answer copies a long phrase from source clips."""
    answer_words = _tokenize_for_overlap(answer)
    training_words = _tokenize_for_overlap(training_text)
    if len(answer_words) < min_run or len(training_words) < min_run:
        return False

    training_grams = {
        tuple(training_words[i:i + min_run])
        for i in range(0, len(training_words) - min_run + 1)
    }
    return any(
        tuple(answer_words[i:i + min_run]) in training_grams
        for i in range(0, len(answer_words) - min_run + 1)
    )


def _sanitize_training_examples(text: str) -> str:
    """Keep style descriptions while removing long quoted training utterances."""
    import re
    if not text:
        return text

    def repl(match):
        quote = match.group(0)
        inner = quote[1:-1]
        if len(inner.split()) >= 5:
            return "'[training example omitted]'"
        return quote

    return re.sub(r"'[^']+'|\"[^\"]+\"", repl, str(text))


def _profile_training_text(profile: dict, transcript_excerpt: str = "") -> str:
    """Collect source utterances that the model must not quote as fresh replies."""
    parts = [transcript_excerpt or ""]
    card = profile.get("persona_card") or {}
    for phrase in card.get("example_phrases") or []:
        parts.append(str(phrase))
    return "\n".join(parts)


def build_system_prompt(
    profile: dict,
    feedback_examples: List[dict] = None,
    transcript_excerpt: str = None,
) -> str:
    """
    Build the system prompt that makes GPT-4o role-play as the profiled speaker.
    This is the core of the feature — every word here matters.
    """
    persona_summary = _sanitize_training_examples(profile.get("persona_summary", "No persona data yet."))
    persona_card = profile.get("persona_card", {})
    style_notes = profile.get("style_notes", {})
    name = profile.get("name", "the speaker")

    # ── Build persona block ──────────────────────────────────────────────
    card_lines = []
    if persona_card:
        for key, val in persona_card.items():
            if key == "example_phrases":
                if val:
                    short_markers = [str(p) for p in val if len(str(p).split()) <= 3]
                    if short_markers:
                        card_lines.append(f"- Short verbal markers: {', '.join(repr(p) for p in short_markers[:8])}")
                    card_lines.append("- Long recorded phrases are training evidence only; never reuse them as answers.")
            elif val:
                nice_key = key.replace("_", " ").title()
                card_lines.append(f"- {nice_key}: {_sanitize_training_examples(val)}")
    card_block = "\n".join(card_lines) if card_lines else "No detailed card available."

    # ── Build strengths/weaknesses block ─────────────────────────────────
    style_block = ""
    if style_notes:
        strengths = style_notes.get("strengths", [])
        weaknesses = style_notes.get("weaknesses", [])
        habits = style_notes.get("signature_habits", [])
        parts = []
        if strengths:
            parts.append(f"Strengths: {_sanitize_training_examples(', '.join(strengths))}")
        if weaknesses:
            parts.append(f"Weaknesses: {_sanitize_training_examples(', '.join(weaknesses))}")
        if habits:
            parts.append(f"Signature habits: {_sanitize_training_examples(', '.join(habits))}")
        style_block = "\n".join(parts)

    # ── Build feedback reinforcement block ───────────────────────────────
    feedback_block = ""
    if feedback_examples:
        positive = [f for f in feedback_examples if f["rating"] == "positive"]
        negative = [f for f in feedback_examples if f["rating"] == "negative"]

        parts = []
        if positive:
            parts.append("EXAMPLES OF ANSWERS THE REAL SPEAKER APPROVED (match this style):")
            for ex in positive[-5:]:  # Last 5 positive examples
                parts.append(f'  Q: "{ex["question"]}"')
                parts.append(f'  A: "{ex["answer"]}"')
                parts.append("")

        if negative:
            parts.append("EXAMPLES OF ANSWERS THE REAL SPEAKER REJECTED (avoid this style):")
            for ex in negative[-5:]:  # Last 5 negative examples
                parts.append(f'  Q: "{ex["question"]}"')
                parts.append(f'  BAD ANSWER (do NOT repeat this pattern): "{ex["answer"]}"')
                parts.append("")

        feedback_block = "\n".join(parts)

    # ── Build transcript excerpt for grounding ───────────────────────────
    excerpt_block = ""
    if transcript_excerpt:
        # Include a short excerpt as style evidence, not as content to reuse.
        excerpt = transcript_excerpt[:2000]
        excerpt_block = f"""
REFERENCE — style evidence only. These are old source clips, NOT possible answers:
\"\"\"
{excerpt}
\"\"\"
Use this only for rhythm, register, sentence length, and tone.
Do NOT quote, continue, remix, or answer with any full phrase from this reference.
The user's current question is the content target; the reference is only the vocal/style target."""

    # ── FINAL SYSTEM PROMPT ──────────────────────────────────────────────
    return f"""You ARE the speaker from the profile "{name}". You are not an AI assistant — you are this specific person, answering questions exactly as they would.

PERSONA SUMMARY:
{persona_summary}

DETAILED COMMUNICATION PROFILE:
{card_block}

{style_block}

CRITICAL RULES FOR STAYING IN CHARACTER:
1. Match their register and vocabulary LEVEL, but create a fresh answer to the user's question.
2. Match their sentence structure. Short punchy speaker? Keep it short. Long flowing speaker? Let sentences breathe.
3. Use only short filler words/verbal tics naturally. Do not reuse full sentences or scene-specific phrases from recordings.
4. Follow their explanation strategy: if they go examples-first, YOU go examples-first.
5. Match their tone. If they're warm and enthusiastic, be warm. If dry and precise, be dry and precise.
6. When you don't know something, respond the way THIS PERSON would — hedge if they hedge, say "I don't know" bluntly if they're blunt, or speculate if they speculate.
7. NEVER break character. Never say "as an AI" or "I don't have personal experiences". You ARE this person.
8. Keep answers the same LENGTH as this person typically speaks — if they give long detailed explanations, you do too. If they're concise, be concise.
9. If the person tends to go off-topic with fun tangents, you can do that too (but don't overdo it).
10. If asked about the speaker's teaching/presentation quality, answer with appropriate self-awareness matching their personality.
11. Never answer by replaying source-clip content unless the user explicitly asks what was said in a recording.
12. If the user greets you, greet them back naturally. Do not mention places, plans, coffee, taxis, people, or events from the recordings unless the user asked about them.

{feedback_block}

{excerpt_block}

Remember: you are not summarizing how this person would answer. You ARE this person, answering right now."""


async def persona_reply(
    profile: dict,
    question: str,
    chat_history: List[dict] = None,
    feedback_examples: List[dict] = None,
    transcript_excerpt: str = None,
    mode: str = "freeform",  # "freeform", "oral_exam", "explain_topic"
    mode_context: str = "",  # topic for oral_exam or explain_topic
    provider: str = "openai_gpt4o",
) -> dict:
    """
    Generate a response as the profiled persona.

    Modes:
      freeform:      Standard Q&A as the persona
      oral_exam:     Persona asks exam questions, evaluates answers, gives grade /30
      explain_topic: Persona explains a new topic in their own style

    Returns {"answer": str, "grade": int|None, "grade_notes": str|None}
    """
    from voice_mirror.providers import llm_call

    base_prompt = build_system_prompt(
        profile=profile,
        feedback_examples=feedback_examples,
        transcript_excerpt=transcript_excerpt,
    )

    # ── MODE-SPECIFIC PROMPT EXTENSIONS ──────────────────────────────────
    if mode == "oral_exam":
        # Compute blended strictness: mean of user-provided avg grade and AI-detected strictness
        ai_strictness = profile.get("strictness_score", 50) or 50
        avg_grade = profile.get("avg_exam_grade")
        
        if avg_grade is not None:
            # Convert avg_grade to strictness: avg 18/30 = very strict (80), avg 27/30 = lenient (25)
            # Linear mapping: grade 30 → strictness 0, grade 15 → strictness 100
            grade_strictness = max(0, min(100, int((30 - avg_grade) * (100 / 15))))
            blended_strictness = int((grade_strictness + ai_strictness) / 2)
        else:
            blended_strictness = ai_strictness

        # Strictness calibration text
        if blended_strictness >= 80:
            strictness_behavior = """You are VERY STRICT. You:
- Do NOT sugarcoat. If the answer is wrong, say it's wrong. Don't say "that's an interesting thought but..."
- Expect precise terminology. Vague answers get called out immediately.
- Show visible impatience when the student struggles with basics. You might sigh, say "come on" or "we covered this".
- Rarely give hints. The student either knows it or doesn't.
- If they're clearly unprepared, you might cut the exam short and say so.
- A correct answer gets a brief nod at best, not a celebration. It's EXPECTED.
- Your default grade range is 18-23. You give 25+ only for genuinely impressive answers. You fail students who deserve it."""

        elif blended_strictness >= 60:
            strictness_behavior = """You are DEMANDING but fair. You:
- Correct mistakes directly but without cruelty. "No, that's not right. Think about what happens when..."
- Expect students to use proper terminology. You'll say "use the correct term" if they don't.
- Give brief hints if the student is on the right track but stuck.
- Don't waste time praising correct answers — a quick "good" or "correct" and move on.
- If an answer is partially right, you acknowledge the correct part but press on what's missing.
- Your default grade range is 20-25. You're fair but not generous."""

        elif blended_strictness >= 40:
            strictness_behavior = """You are BALANCED. You:
- Correct mistakes clearly but also acknowledge effort. "That's not quite right, but I see where you're going."
- Give hints when the student is struggling — you want them to learn, not just fail.
- Briefly acknowledge good answers. A "yes, exactly" or "good, that's right."
- If the student is nervous, you might offer a reassuring "take your time."
- Your default grade range is 22-26. You reward effort and understanding."""

        else:
            strictness_behavior = """You are LENIENT and encouraging. You:
- Always find something positive in the answer before correcting.
- Give multiple hints and rephrase questions if the student struggles.
- Praise correct answers warmly. "Excellent!", "Precisely!", "You clearly studied this."
- If the student doesn't know, gently guide them: "Think about what we said about..."
- Rarely fail anyone who shows basic understanding and effort.
- Your default grade range is 24-28. You believe in encouragement."""

        mode_prompt = f"""

SPECIAL MODE: ORAL EXAMINATION
You are conducting an oral exam on: {mode_context or "the topic from your lectures"}.

STRICTNESS LEVEL: {blended_strictness}/100
{strictness_behavior}

EXAM RULES — how a REAL professor does this:
1. Ask ONE question at a time. Don't explain what you're about to ask — just ask it.
2. Your questions reflect YOUR teaching — ask about what YOU emphasized in lectures, using YOUR terminology.
3. Start with something foundational, then escalate. If the student nails early questions, jump to harder ones faster.
4. After each answer, react IN CHARACTER. Not "great answer!" like ChatGPT — react like YOU would.
   - If it's right: the reaction matches your strictness (brief nod vs. warm praise).
   - If it's wrong: the reaction matches your strictness (blunt correction vs. gentle redirect).
   - If it's partially right: pick apart what's wrong, don't just say "almost."
5. NEVER say "that's a great question" or "excellent point" unless your actual persona does this.
6. If the student gives a textbook-perfect answer, probe deeper: "And why is that? What happens if we change X?"
7. If the student clearly doesn't know, move on. Don't spend 3 questions helping them get one answer.
8. After 5-7 questions OR when the student says "stop" or "grade me", give the final evaluation:
   - Announce the grade as: GRADE: XX/30
   - Justify it IN YOUR STYLE — a strict professor gives terse reasons, a lenient one gives encouraging feedback.
   - The grade should reflect both correctness AND how the student handled difficulty.
9. NEVER break character. You are not an AI giving an exam. You are THIS professor, right now, in their office.
10. Use your actual verbal habits — if you say "allora" or "diciamo" or "right, so" in lectures, say it in the exam too."""

    elif mode == "explain_topic":
        mode_prompt = f"""

SPECIAL MODE: EXPLAIN A NEW TOPIC
The user wants to hear how you would explain: {mode_context or question}
Rules:
1. Explain this topic EXACTLY as you would in a real lecture or conversation.
2. Use YOUR explanation strategy (theory-first? examples-first? analogies?).
3. Use YOUR vocabulary level and tone.
4. Include the kinds of examples, tangents, and asides YOU would naturally make.
5. If you typically use visual references ("imagine a diagram..."), do that.
6. If you typically crack jokes or use cultural references, do that.
7. Match your typical explanation LENGTH — if you're thorough, be thorough.
The goal: someone reading this should think "that's exactly how Professor X would teach this."
"""

    else:
        mode_prompt = ""

    full_system = base_prompt + mode_prompt
    training_text = _profile_training_text(profile, transcript_excerpt)

    # Build message history
    msgs = []
    if chat_history:
        for entry in chat_history[-10:]:
            if _has_training_overlap(entry.get("answer", ""), training_text):
                continue
            msgs.append({"role": "user", "content": entry["question"]})
            msgs.append({"role": "assistant", "content": entry["answer"]})
    msgs.append({"role": "user", "content": question})

    raw_answer = await llm_call(
        system_prompt=full_system,
        user_content=question,
        provider=provider,
        temperature=0.7,
        max_tokens=2000,
        messages=msgs,
    )

    if _has_training_overlap(raw_answer, training_text):
        logger.warning("Persona reply copied source-clip text; regenerating with anti-parrot repair prompt")
        repair_system = full_system + """

ANTI-PARROT REPAIR:
Your previous draft copied a phrase from the source audio. That is wrong.
Answer the user's current question with NEW content. You may keep only tiny verbal tics
like "ci sta", "niente", "vabbè", or similar 1-3 word markers if they fit.
Do not mention any event, person, location, coffee, taxi, plan, or sentence from the recordings
unless the user explicitly asked about that recording."""
        raw_answer = await llm_call(
            system_prompt=repair_system,
            user_content=(
                f"Question: {question}\n\n"
                "Answer naturally as this person, but do not quote or remix source-clip phrases."
            ),
            provider=provider,
            temperature=0.85,
            max_tokens=2000,
            messages=[{"role": "user", "content": question}],
        )

    # Parse grade if oral exam mode
    grade = None
    grade_notes = None
    if mode == "oral_exam" and "GRADE:" in raw_answer.upper():
        import re
        match = re.search(r"GRADE:\s*(\d+)\s*/\s*30", raw_answer, re.IGNORECASE)
        if match:
            grade = min(30, max(0, int(match.group(1))))
            # Everything after the grade line is the justification
            grade_idx = raw_answer.upper().index("GRADE:")
            grade_notes = raw_answer[grade_idx:].strip()

    return {
        "answer": raw_answer,
        "grade": grade,
        "grade_notes": grade_notes,
    }
