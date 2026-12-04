"""
voice_mirror/realtime_conv.py
==============================
Real-time oral exam conversation via WebSocket.

ARCHITECTURE (target < 2s end-to-end latency):
  Client mic → MediaRecorder (1s chunks, webm/mp3)
  → WebSocket → Whisper STT (~400ms)
  → GPT-4o mini interrupt check (~200ms)    ← runs in parallel with next chunk
  → Fish Audio / OpenAI TTS (~400ms)
  → WebSocket → browser Audio API
  Total: ~1.0–1.3s ✓

PROTOCOL (JSON over WebSocket):
  Client → Server:
    {type: "audio",           data: "<base64 audio chunk>"}
    {type: "student_done"}    ← student explicitly signals end of answer
    {type: "end_exam"}        ← student requests final grade

  Server → Client:
    {type: "ready",      text: "...", audio_b64: "..."}   ← opening question
    {type: "transcript", text: "..."}                      ← live student transcript
    {type: "professor",  text: "...", audio_b64: "...", interrupt: bool}
    {type: "grade",      grade: 25,  notes: "...", audio_b64: "..."}
    {type: "error",      message: "..."}

INTERRUPTION LOGIC:
  After each transcribed chunk, a fast LLM call checks:
  - Student said something factually wrong → interrupt immediately
  - Student is rambling off-topic → interrupt with redirect
  - Student shows excellent understanding → interrupt to probe deeper
  - Student is reasoning toward correct answer → do NOT interrupt
"""

import os
import re
import json
import base64
import logging
import asyncio
import tempfile
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger("voice_mirror.realtime_conv")


# ─────────────────────────────────────────────────────────────────────────────
# STT
# ─────────────────────────────────────────────────────────────────────────────

async def _transcribe_buffer(audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
    """
    Transcribe an accumulated audio buffer via Whisper.
    Requires at least ~3-4 seconds of audio so ffmpeg has a valid container to decode.
    Writes to a named temp file with the correct extension so Whisper detects format.
    """
    import subprocess
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    mime_to_ext = {
        "audio/webm": ".webm",
        "audio/ogg":  ".ogg",
        "audio/mp4":  ".mp4",
        "audio/wav":  ".wav",
    }
    in_ext = mime_to_ext.get(mime_type.split(";")[0].strip(), ".webm")
    in_path = out_path = None

    try:
        # Write accumulated buffer to a properly-named temp file
        fd, in_path = tempfile.mkstemp(suffix=in_ext)
        with os.fdopen(fd, "wb") as f:
            f.write(audio_bytes)

        # Transcode to 16kHz mono wav — self-contained, always valid
        fd2, out_path = tempfile.mkstemp(suffix=".wav")
        os.close(fd2)

        result = subprocess.run(
            ["ffmpeg", "-y", "-i", in_path,
             "-ar", "16000", "-ac", "1",
             "-acodec", "pcm_s16le", "-f", "wav", out_path],
            capture_output=True, timeout=15,
        )

        if result.returncode != 0 or os.path.getsize(out_path) < 200:
            logger.warning(f"ffmpeg failed: {result.stderr.decode()[:200]}")
            return ""

        # Open the wav by path — real file object with correct .wav extension
        with open(out_path, "rb") as wav_file:
            resp = await client.audio.transcriptions.create(
                model="whisper-1",
                file=wav_file,
                response_format="text",
            )
        return (resp or "").strip()

    except Exception as e:
        logger.warning(f"Whisper error: {e}")
        return ""
    finally:
        for p in [in_path, out_path]:
            if p:
                try: os.unlink(p)
                except Exception: pass


# Keep old name as alias so call sites don't need updating
async def _transcribe_chunk(audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
    return await _transcribe_buffer(audio_bytes, mime_type)


# ─────────────────────────────────────────────────────────────────────────────
# LLM helpers
# ─────────────────────────────────────────────────────────────────────────────

def _build_history_text(conversation_history: list, last_n: int = 6) -> str:
    lines = []
    for h in conversation_history[-last_n:]:
        role = "Professor" if h["role"] == "professor" else "Student"
        lines.append(f"{role}: {h['text']}")
    return "\n".join(lines)


async def _interrupt_check(
    profile: dict,
    accumulated_transcript: str,
    conversation_history: list,
    exam_state: dict,
) -> dict:
    """
    Fast LLM call: should professor interrupt right now?
    Uses the fastest available provider.
    Returns {"should_interrupt": bool, "response": str|None, "assessment": str}
    """
    from voice_mirror.providers import llm_call

    history = _build_history_text(conversation_history, last_n=4)
    questions_asked = exam_state.get("questions_asked", 0)
    correct = exam_state.get("correct_answers", 0)
    difficulty = exam_state.get("difficulty_level", 1)

    prompt = f"""Oral exam in progress. React to student's current speech.

RECENT EXCHANGE:
{history}

STUDENT IS CURRENTLY SAYING: "{accumulated_transcript}"

EXAM PROGRESS: {questions_asked} questions, {correct} correct answers, difficulty {difficulty}/5.

Reply with JSON only:
{{
  "should_interrupt": true or false,
  "response": "what professor says now (null if not interrupting, keep under 2 sentences)",
  "assessment": "correct" or "partial" or "wrong" or "reasoning" or "rambling" or null
}}

Interrupt ONLY if:
- Student states something factually wrong (correct them now)
- Student is clearly making things up or going off-topic (redirect)
- Student said something impressively correct mid-sentence (probe deeper immediately)
Do NOT interrupt if student seems to be building toward a correct answer."""

    try:
        raw = await llm_call(
            system_prompt="Oral exam monitor. Reply only with valid JSON, no markdown.",
            user_content=prompt,
            provider="openai_gpt4o",
            temperature=0.2,
            max_tokens=150,
        )
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if match:
            return json.loads(match.group())
    except Exception as e:
        logger.warning(f"Interrupt check error: {e}")

    return {"should_interrupt": False, "response": None, "assessment": None}


async def _generate_professor_response(
    profile: dict,
    student_text: str,
    conversation_history: list,
    exam_state: dict,
    is_interrupt: bool = False,
) -> str:
    """Generate professor's next response or question. Uses persona + adaptive difficulty."""
    from voice_mirror.providers import llm_call
    from voice_mirror.persona_chat import build_system_prompt

    questions_asked = exam_state.get("questions_asked", 0)
    correct = exam_state.get("correct_answers", 0)
    difficulty = exam_state.get("difficulty_level", 1)
    avg_grade = profile.get("avg_exam_grade", 25)
    topic = exam_state.get("topic", "your lecture material")

    difficulty_guide = {
        1: "Ask ONE foundational question — a basic definition or core concept from your lectures.",
        2: "Ask ONE application question — how or why something works, a real example.",
        3: "Ask ONE nuanced question — edge case, comparison between concepts, or a tradeoff.",
        4: "Ask ONE challenging question — synthesis across topics, an unexpected scenario.",
        5: "Push BEYOND standard curriculum — deep understanding, original thinking required.",
    }.get(difficulty, "Ask an appropriate question.")

    interrupt_note = (
        "INTERRUPT the student naturally mid-sentence — like a real professor would. "
        "Start with something like 'Aspetti—', 'No no—', or 'Sì, ma—'. Keep it 1-2 sentences."
        if is_interrupt else
        "Respond to the student's answer, then ask your next question. "
        "Keep the response focused — acknowledge briefly, correct if needed, then move on."
    )

    base = build_system_prompt(profile)
    mode_ext = f"""
REAL-TIME ORAL EXAM — {topic}
Progress: {questions_asked} questions asked, {correct} correct, difficulty {difficulty}/5.
Avg grade you give: {avg_grade}/30.

{interrupt_note}
Next question guidance: {difficulty_guide}

GRADING CONTEXT (for your final assessment when asked):
- 18 or below = FAIL — student cannot answer basic questions
- 19-21 = Sufficient — minimal understanding
- 22-24 = Discrete — reasoning shown, partial answers  
- 25-27 = Good — mostly correct
- 28-30 = Excellent/Exceptional
Calibrate to your avg of {avg_grade}/30.

Keep your response SHORT and natural — this is a live conversation, not an essay.
Max 3 sentences unless explaining a correction."""

    msgs = []
    for h in conversation_history[-10:]:
        role = "user" if h["role"] == "student" else "assistant"
        msgs.append({"role": role, "content": h["text"]})
    msgs.append({"role": "user", "content": student_text})

    return await llm_call(
        system_prompt=base + mode_ext,
        user_content=student_text,
        provider="openai_gpt4o",
        temperature=0.7,
        max_tokens=250,
        messages=msgs,
    )


async def _generate_final_grade(
    profile: dict,
    conversation_history: list,
    exam_state: dict,
) -> tuple:
    """Generate final grade. Returns (grade: int, notes: str)."""
    from voice_mirror.providers import llm_call
    from voice_mirror.persona_chat import build_system_prompt

    avg_grade = profile.get("avg_exam_grade", 25)
    correct = exam_state.get("correct_answers", 0)
    questions = exam_state.get("questions_asked", 1)
    assessments = exam_state.get("assessments", [])

    history_text = _build_history_text(conversation_history, last_n=30)

    grade_prompt = f"""The oral exam is over. Give the final grade based on the full conversation.

FULL EXAM TRANSCRIPT:
{history_text}

STATS: {correct}/{questions} questions answered correctly or partially.
ANSWER QUALITY LOG: {assessments}

GRADING RULES — MANDATORY:
- 18 or below = FAIL. Give this if student could not correctly answer any question.
- 19-21 = Sufficient. Basic knowledge, major gaps, passed by a hair.
- 22-24 = Discrete. Showed reasoning, got parts right, some errors.
- 25-27 = Good. Mostly correct, handled standard questions well.
- 28-30 = Excellent. Precise, complete, handled hard questions.
- Your avg grade is {avg_grade}/30 — calibrate accordingly.
- If student got ZERO questions right: grade must be 18 or below (FAIL).
- If student showed pure reasoning with no correct answers: max 19.

Announce: GRADE: XX/30
Then give your justification in your natural professor style (2-4 sentences)."""

    base = build_system_prompt(profile)
    response = await llm_call(
        system_prompt=base,
        user_content=grade_prompt,
        provider="openai_gpt4o",
        temperature=0.3,
        max_tokens=400,
    )

    grade = None
    match = re.search(r"GRADE:\s*(\d+)\s*/\s*30", response, re.IGNORECASE)
    if match:
        grade = min(30, max(0, int(match.group(1))))
        # Enforce fail threshold
        if correct == 0 and grade > 18:
            grade = 18

    return grade, response


# ─────────────────────────────────────────────────────────────────────────────
# TTS
# ─────────────────────────────────────────────────────────────────────────────

async def _tts(text: str, profile: dict, context: str = "", is_interrupt: bool = False) -> bytes:
    """
    Generate speech using the best available provider for this profile.
    Priority order:
      1. ElevenLabs cloned voice — if elevenlabs_voice_id in profile AND ELEVENLABS_API_KEY set
         Uses the professor's actual cloned voice with context-driven expressiveness.
      2. Fish Audio cloned voice — if fish_voice_id in profile AND FISH_AUDIO_API_KEY set
         Good identity, flatter prosody.
      3. OpenAI TTS — generic fallback, always available.

    The thought process / persona is entirely in the LLM layer and is unaffected by TTS choice.
    """
    text = _sanitize_for_tts(text)
    if not text:
        return b""

    # 1. Fish Humanized — cloned voice with emotion post-processing
    fish_voice_id = profile.get("fish_voice_id")
    if fish_voice_id and os.environ.get("FISH_AUDIO_API_KEY"):
        try:
            from voice_mirror.avatar import tts_fish_humanized
            return await tts_fish_humanized(
                text,
                model_id=fish_voice_id,
                pacing_data=profile.get("pacing_data", []),
                style_notes=profile.get("style_notes", {}),
                context=context,
                voice_style=profile.get("voice_style", "professor"),
                speech_personality=profile.get("speech_personality", {}),
            )
        except Exception as e:
            logger.warning(f"Fish humanized TTS failed, trying ElevenLabs: {e}")

    # 2. ElevenLabs — cloned voice with emotional expressiveness
    elevenlabs_voice_id = profile.get("elevenlabs_voice_id")
    if elevenlabs_voice_id and os.environ.get("ELEVENLABS_API_KEY"):
        try:
            from voice_mirror.avatar import tts_elevenlabs_cloned
            return await tts_elevenlabs_cloned(
                text,
                voice_id=elevenlabs_voice_id,
                context=context,
                is_interrupt=is_interrupt,
            )
        except Exception as e:
            logger.warning(f"ElevenLabs TTS failed, trying Fish: {e}")

    # 3. Fish Audio — cloned voice, flat prosody (no humanization)
    fish_voice_id = profile.get("fish_voice_id")
    if fish_voice_id and os.environ.get("FISH_AUDIO_API_KEY"):
        try:
            from voice_mirror.avatar import tts_fish
            return await tts_fish(text, fish_voice_id, pacing_data=profile.get("pacing_data", []))
        except Exception as e:
            logger.warning(f"Fish TTS failed, falling back to OpenAI: {e}")

    # 4. OpenAI fallback
    from voice_mirror.avatar import tts_openai
    return await tts_openai(text, profile.get("openai_tts_voice", "onyx"))


# ─────────────────────────────────────────────────────────────────────────────
# Main WebSocket handler
# ─────────────────────────────────────────────────────────────────────────────

async def handle_conversation(
    websocket: WebSocket,
    profile: dict,
    topic: str = "",
    mode: str = "normal",       # "normal" | "traumatize"
    language: str = "it",       # ISO-639-1 — passed to Whisper
    student_name: str = "",     # real name so professor doesn't invent one
):
    """
    Main conversation loop. Call this from the FastAPI WebSocket endpoint.
    """
    await websocket.accept()

    conversation_history = []
    exam_state = {
        "questions_asked": 0,
        "correct_answers": 0,
        "difficulty_level": 1,
        "topic": topic or profile.get("topic_reference", ""),
        "assessments": [],
        "mime_type": "audio/webm",
        "accumulated_transcript": "",
        "last_checked_len": 0,
        "interrupt_cooldown_len": 0,
        "wrong_streak": 0,
        "professor_mode": mode,
        "language": language,
        "student_name": student_name,
    }

    # ── Opening greeting + first question ────────────────────────────────────
    try:
        student_address = (
            f"The student's name is {student_name}. Address them by name in your greeting."
            if student_name else
            "Do NOT use any student name — you don't know it."
        )
        greeting_input = (
            f"Start the oral exam on '{exam_state['topic'] or 'your lecture material'}'. "
            "Greet the student briefly (1 sentence) then immediately ask your first question. "
            f"Keep it natural — like you'd actually start an exam in your office. {student_address}"
        )
        greeting = await _generate_professor_response(
            profile, greeting_input, [], exam_state, is_interrupt=False
        )
        exam_state["questions_asked"] += 1
        conversation_history.append({"role": "professor", "text": greeting})

        greeting_audio = await _tts(greeting, profile, context=greeting)

        await websocket.send_json({
            "type": "ready",
            "text": greeting,
            "audio_b64": base64.b64encode(greeting_audio).decode(),
        })
        logger.info("Conversation started, greeting sent.")

    except Exception as e:
        logger.error(f"Failed to generate greeting: {e}", exc_info=True)
        await websocket.send_json({"type": "error", "message": f"Failed to start exam: {e}"})
        return

    # ── Main loop ─────────────────────────────────────────────────────────────
    audio_buffer = b""
    accumulated_transcript = ""
    last_checked_len = 0       # length of transcript at last interrupt check
    professor_speaking = False  # don't interrupt-check while professor is talking

    try:
        while True:
            try:
                msg = await asyncio.wait_for(websocket.receive_json(), timeout=90.0)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "error", "message": "Session timed out (90s inactivity)"})
                break

            msg_type = msg.get("type", "")

            # ── End exam ──────────────────────────────────────────────────────
            if msg_type == "end_exam":
                if accumulated_transcript.strip():
                    conversation_history.append({
                        "role": "student",
                        "text": accumulated_transcript.strip(),
                    })
                # Persist conversation to disk so it survives restarts
                try:
                    from voice_mirror.profile_store import append_chat
                    for i, h in enumerate(conversation_history):
                        if h["role"] == "student":
                            for j in range(i + 1, len(conversation_history)):
                                if conversation_history[j]["role"] == "professor":
                                    append_chat(
                                        profile["user_id"], profile["profile_id"],
                                        question=h["text"],
                                        answer=conversation_history[j]["text"],
                                        mode="conversation",
                                    )
                                    break
                    if grade is not None:
                        append_chat(
                            profile["user_id"], profile["profile_id"],
                            question="[FINAL GRADE]",
                            answer="GRADE: " + str(grade) + "/30 — " + str(notes),
                            mode="conversation",
                        )
                    logger.info("Conversation saved for profile " + str(profile.get("profile_id")))
                except Exception as e:
                    logger.error("Failed to save conversation: " + str(e))
                grade, notes = await _generate_final_grade(profile, conversation_history, exam_state)
                grade_audio = await _tts(notes, profile, context=notes)
                await websocket.send_json({
                    "type": "grade",
                    "grade": grade,
                    "notes": notes,
                    "audio_b64": base64.b64encode(grade_audio).decode(),
                })
                break

            # ── Student signals they finished their answer ────────────────────
            elif msg_type == "student_done":
                if not accumulated_transcript.strip():
                    continue

                student_text = accumulated_transcript.strip()
                conversation_history.append({"role": "student", "text": student_text})
                accumulated_transcript = ""
                last_checked_len = 0
                professor_speaking = True

                try:
                    response = await _generate_professor_response(
                        profile, student_text, conversation_history, exam_state, is_interrupt=False
                    )
                    exam_state["questions_asked"] += 1
                    conversation_history.append({"role": "professor", "text": response})
                    prof_audio = await _tts(response, profile, context=student_text)

                    await websocket.send_json({
                        "type": "professor",
                        "text": response,
                        "audio_b64": base64.b64encode(prof_audio).decode(),
                        "interrupt": False,
                    })
                except Exception as e:
                    logger.error(f"Response generation failed: {e}")
                    await websocket.send_json({"type": "error", "message": str(e)})
                finally:
                    professor_speaking = False

            # ── Audio chunk arrived ───────────────────────────────────────────
            elif msg_type == "audio":
                if professor_speaking:
                    continue  # discard mic input while professor is speaking

                # Capture mime type from first audio message
                if msg.get("mime_type"):
                    exam_state["mime_type"] = msg["mime_type"]

                raw = msg.get("data", "")
                if not raw:
                    continue

                try:
                    chunk_bytes = base64.b64decode(raw)
                except Exception:
                    continue

                audio_buffer += chunk_bytes

                # Transcribe when buffer is large enough (~1s of webm ≈ 6-20KB)
                # Accumulate ~4-5 seconds before transcribing (partial 1s chunks are not
                # valid webm containers — ffmpeg needs a multi-second buffer to decode them)
                if len(audio_buffer) >= 50000:
                    buf_to_transcribe = audio_buffer
                    audio_buffer = b""

                    asyncio.create_task(
                        _process_audio_chunk(
                            buf_to_transcribe,
                            websocket,
                            profile,
                            conversation_history,
                            exam_state,
                            accumulated_transcript,
                            last_checked_len,
                            professor_speaking,
                        )
                    )

    except WebSocketDisconnect:
        logger.info("Client disconnected from conversation WebSocket")
    except Exception as e:
        logger.error(f"Conversation loop error: {e}", exc_info=True)
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass


async def _process_audio_chunk(
    audio_bytes: bytes,
    websocket: WebSocket,
    profile: dict,
    conversation_history: list,
    exam_state: dict,
    accumulated_transcript: str,
    last_checked_len: int,
    professor_speaking: bool,
):
    """
    Async task: transcribe one audio chunk, send transcript update,
    and optionally trigger an interruption.
    Runs concurrently so the main loop keeps receiving audio.
    """
    if professor_speaking:
        return

    chunk_text = await _transcribe_chunk(audio_bytes, mime_type=exam_state.get("mime_type", "audio/webm"))
    if not chunk_text:
        return

    accumulated_transcript = (accumulated_transcript + " " + chunk_text).strip()

    # Send live transcript to client
    try:
        await websocket.send_json({
            "type": "transcript",
            "text": accumulated_transcript,
        })
    except Exception:
        return

    # Only interrupt-check when enough new content since last check
    new_content_len = len(accumulated_transcript) - last_checked_len
    if new_content_len < 25 or professor_speaking:
        return

    decision = await _interrupt_check(
        profile, accumulated_transcript, conversation_history, exam_state
    )
    last_checked_len = len(accumulated_transcript)

    assessment = decision.get("assessment")
    if assessment:
        exam_state["assessments"].append(assessment)
        if assessment == "correct":
            exam_state["correct_answers"] += 1
            exam_state["difficulty_level"] = min(5, exam_state["difficulty_level"] + 1)
        elif assessment == "wrong":
            # Don't decrease difficulty — just stay here
            pass

    if decision.get("should_interrupt") and decision.get("response"):
        interrupt_text = decision["response"]
        conversation_history.append({
            "role": "student",
            "text": accumulated_transcript + " [interrupted]",
        })

        try:
            interrupt_audio = await _tts(interrupt_text, profile, context=accumulated_transcript, is_interrupt=True)
            exam_state["questions_asked"] += 1
            conversation_history.append({"role": "professor", "text": interrupt_text})

            await websocket.send_json({
                "type": "professor",
                "text": interrupt_text,
                "audio_b64": base64.b64encode(interrupt_audio).decode(),
                "interrupt": True,
            })
        except Exception as e:
            logger.error(f"Interrupt delivery failed: {e}")
