"""
voice_mirror/api_endpoint.py
==============================
FastAPI router for Voice Mirror — 3-tier processing.

TIERS:
  budget:   Text files only (.txt .pdf .docx). No audio. 1 credit flat.
  standard: Audio/video accepted. 25% sampled transcription + pyannote diarization.
            Cost: 1 credit per sampled minute (e.g. 3h lecture → ~50 min sampled → 50 credits).
  premium:  Full Whisper + full pyannote + keyframe slide detection (video only).
            Cost: 1 credit per minute of audio + 1 credit per 5 keyframes analyzed.
"""

import os
import math
import asyncio
import tempfile
import shutil
import base64
import json
import logging
from pathlib import Path
from typing import Optional, List

from fastapi import APIRouter, HTTPException, UploadFile, File, Form, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

logger = logging.getLogger("voice_mirror.api")

mirror_router = APIRouter()

# ── Request models ────────────────────────────────────────────────────────────

class CreateProfileRequest(BaseModel):
    user_id: str = "default_user"
    name: str = "My Teaching Profile"
    topic_reference: str = ""
    avg_exam_grade: Optional[int] = None  # 0-30, typical grade this professor gives

class TextPasteRequest(BaseModel):
    text: str
    source_label: str = "Pasted text"

class ChatRequest(BaseModel):
    question: str
    mode: str = "freeform"       # "freeform", "oral_exam", "explain_topic"
    mode_context: str = ""       # topic for oral_exam or explain_topic
    avatar: bool = False         # generate talking avatar video
    avatar_tier: str = "budget"  # "budget", "premium", "fish_default", "fish_reference", "fish_humanized", "elevenlabs_cloned", "elevenlabs_v3", "hume"
    restricted_memory: bool = False  # True = clone can ONLY discuss uploaded material

class FeedbackRequest(BaseModel):
    question: str
    answer: str
    rating: str

class UpdateTopicRequest(BaseModel):
    topic_reference: str


# ── Profile CRUD ──────────────────────────────────────────────────────────────

@mirror_router.post("/api/mirror/profile")
async def create_profile_endpoint(req: CreateProfileRequest):
    from voice_mirror.profile_store import create_profile, update_profile
    profile = create_profile(req.user_id, req.name)
    updates = {}
    if req.topic_reference:
        updates["topic_reference"] = req.topic_reference
    if req.avg_exam_grade is not None:
        updates["avg_exam_grade"] = max(0, min(30, req.avg_exam_grade))
    if updates:
        update_profile(req.user_id, profile["profile_id"], updates)
        profile.update(updates)
    return profile


@mirror_router.post("/api/mirror/profile/{user_id}/{profile_id}/topic")
async def update_topic_endpoint(user_id: str, profile_id: str, req: UpdateTopicRequest):
    from voice_mirror.profile_store import load_profile, update_profile
    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")
    update_profile(user_id, profile_id, {"topic_reference": req.topic_reference})
    return {"status": "updated", "topic_reference": req.topic_reference}


@mirror_router.get("/api/mirror/profiles/{user_id}")
async def list_profiles_endpoint(user_id: str):
    from voice_mirror.profile_store import list_profiles
    return list_profiles(user_id)


@mirror_router.get("/api/mirror/profile/{user_id}/{profile_id}")
async def get_profile_endpoint(user_id: str, profile_id: str):
    from voice_mirror.profile_store import load_profile
    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    return profile


@mirror_router.delete("/api/mirror/profile/{user_id}/{profile_id}")
async def delete_profile_endpoint(user_id: str, profile_id: str):
    from voice_mirror.profile_store import delete_profile
    delete_profile(user_id, profile_id)
    return {"status": "deleted"}


# ── Cost Estimation ──────────────────────────────────────────────────────────

@mirror_router.get("/api/mirror/estimate-cost")
async def estimate_cost(duration_minutes: float, tier: str = "standard"):
    """Preview cost before uploading."""
    if tier == "budget":
        return {"tier": "budget", "credits": 1, "dollars": 0.01, "note": "Text only — flat rate"}

    if tier == "standard":
        sampled_min = math.ceil(duration_minutes * 0.25)
        credits = max(1, sampled_min)
        return {"tier": "standard", "credits": credits, "dollars": round(credits * 0.01, 2),
                "sampled_minutes": sampled_min, "note": f"~{sampled_min} min transcribed from {duration_minutes:.0f} min"}

    # premium
    credits = max(1, math.ceil(duration_minutes))
    keyframe_credits = math.ceil(duration_minutes / 5)  # 1 frame per 5 min
    total = credits + keyframe_credits
    return {"tier": "premium", "credits": total, "dollars": round(total * 0.01, 2),
            "transcription_credits": credits, "keyframe_credits": keyframe_credits}


# ── BUDGET: Text file upload ─────────────────────────────────────────────────

@mirror_router.post("/api/mirror/upload-text/{user_id}/{profile_id}")
async def upload_text_file(
    user_id: str, profile_id: str,
    file: UploadFile = File(...),
):
    """Budget tier: upload .txt, .pdf, .docx — extract text, store. 1 credit."""
    from voice_mirror.profile_store import load_profile, save_transcript

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    suffix = Path(file.filename).suffix.lower()
    allowed = {".txt", ".pdf", ".docx", ".doc", ".md", ".rtf"}
    if suffix not in allowed:
        raise HTTPException(400, f"Budget tier supports text files only: {', '.join(sorted(allowed))}")

    content_bytes = await file.read()
    text = ""

    if suffix == ".txt" or suffix == ".md":
        text = content_bytes.decode("utf-8", errors="replace")

    elif suffix == ".pdf":
        # Extract text with pymupdf or pdfplumber
        try:
            import fitz  # pymupdf
            doc = fitz.open(stream=content_bytes, filetype="pdf")
            text = "\n".join(page.get_text() for page in doc)
            doc.close()
        except ImportError:
            try:
                import pdfplumber, io
                with pdfplumber.open(io.BytesIO(content_bytes)) as pdf:
                    text = "\n".join(page.extract_text() or "" for page in pdf.pages)
            except ImportError:
                raise HTTPException(500, "PDF reading requires pymupdf or pdfplumber. Install: pip install pymupdf")

    elif suffix in (".docx", ".doc"):
        try:
            import docx, io
            doc = docx.Document(io.BytesIO(content_bytes))
            text = "\n".join(p.text for p in doc.paragraphs)
        except ImportError:
            raise HTTPException(500, "DOCX reading requires python-docx. Install: pip install python-docx")

    text = text.strip()
    if len(text.split()) < 20:
        raise HTTPException(400, "Extracted text too short. File may be empty or unreadable.")

    est_duration = len(text.split()) / 2.5
    tx_id = save_transcript(user_id, profile_id, file.filename, text, est_duration)

    return {
        "status": "saved", "tier": "budget", "transcript_id": tx_id,
        "word_count": len(text.split()), "credits_charged": 1,
        "note": "Text only — no pacing, filler, or speaker data.",
        "preview": text[:500] + ("..." if len(text) > 500 else ""),
    }


# ── Paste text (any tier, always available) ──────────────────────────────────

@mirror_router.post("/api/mirror/paste/{user_id}/{profile_id}")
async def paste_text_endpoint(user_id: str, profile_id: str, req: TextPasteRequest):
    from voice_mirror.profile_store import load_profile, save_transcript
    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    text = req.text.strip()
    if len(text.split()) < 20:
        raise HTTPException(400, "Text too short. Paste at least a few paragraphs.")

    est_duration = len(text.split()) / 2.5
    tx_id = save_transcript(user_id, profile_id, req.source_label, text, est_duration)

    return {
        "status": "saved", "transcript_id": tx_id,
        "word_count": len(text.split()), "credits_charged": 1,
        "note": "Text only — no pacing/filler data. Audio upload recommended for richer analysis.",
    }


# ── STANDARD: Sampled transcription + diarization ───────────────────────────

@mirror_router.post("/api/mirror/upload-standard/{user_id}/{profile_id}")
async def upload_standard(
    user_id: str, profile_id: str,
    file: UploadFile = File(...),
):
    """
    Standard tier: extract audio → sample 25% → Whisper → pyannote diarization.
    Cost: 1 credit per sampled minute.
    """
    from voice_mirror.profile_store import load_profile, save_transcript, update_profile
    from voice_mirror.audio_processing import (
        extract_and_compress_audio, sample_audio_chunks,
        extract_pacing_metrics, diarize_audio, analyze_speakers,
        tag_transcript_with_speakers, analyze_voice_acoustics,
    )
    from openai import AsyncOpenAI

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    suffix = Path(file.filename).suffix or ".mp4"
    allowed_av = {".mp4", ".mp3", ".wav", ".m4a", ".webm", ".ogg", ".flac", ".mpeg", ".mpga", ".mov", ".mkv"}
    if suffix.lower() not in allowed_av:
        raise HTTPException(400, f"Unsupported format. Use: {', '.join(sorted(allowed_av))}")

    work_dir = tempfile.mkdtemp(prefix="mirror_std_")
    input_path = os.path.join(work_dir, f"input{suffix}")

    try:
        content = await file.read()
        with open(input_path, "wb") as f:
            f.write(content)
        del content

        # Step 1: Extract & compress audio
        audio_path, duration_sec = extract_and_compress_audio(input_path, work_dir)
        duration_min = duration_sec / 60

        # Persist compressed audio to profile dir for voice cloning — must happen
        # before work_dir is deleted at the end of this request.
        from voice_mirror.profile_store import _profile_dir as _get_pdir
        _pdir = _get_pdir(user_id, profile_id)
        _saved_audio = str(_pdir / "audio_source.mp3")
        if not os.path.exists(_saved_audio):
            shutil.copy2(audio_path, _saved_audio)

        # Step 2: Sample chunks (25%, skip intro/outro, fatigue chunk)
        chunks = sample_audio_chunks(audio_path, work_dir, duration_sec)
        sampled_min = sum((c["end_sec"] - c["start_sec"]) / 60 for c in chunks)
        credit_cost = max(1, math.ceil(sampled_min))

        # Step 3: Transcribe sampled chunks with Whisper
        client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
        all_text_parts = []
        all_segments = []
        sampled_duration = 0

        for chunk in chunks:
            with open(chunk["path"], "rb") as af:
                resp = await client.audio.transcriptions.create(
                    model="whisper-1", file=af,
                    response_format="verbose_json",
                    timestamp_granularities=["word", "segment"],
                )
            all_text_parts.append(f"[{chunk['label']} — {chunk['start_sec']/60:.0f}min mark]\n{resp.text}")

            # Words are at resp.words (NOT inside segments)
            offset = chunk["start_sec"]
            chunk_words = []
            for w in getattr(resp, "words", []) or []:
                wd = dict(w) if isinstance(w, dict) else w.__dict__.copy()
                wd["start"] = wd.get("start", 0) + offset
                wd["end"] = wd.get("end", 0) + offset
                chunk_words.append(wd)

            # Build a segment-like structure with words for pacing extraction
            seg_d = {
                "start": offset,
                "end": offset + getattr(resp, "duration", chunk["end_sec"] - chunk["start_sec"]),
                "text": resp.text,
                "words": chunk_words,
            }
            all_segments.append(seg_d)

            sampled_duration += getattr(resp, "duration", chunk["end_sec"] - chunk["start_sec"])

        combined_text = "\n\n".join(all_text_parts)

        # Step 4: Pacing metrics from sampled segments
        pacing = extract_pacing_metrics(all_segments, sampled_duration)

        # Step 5: Diarization on sampled chunks
        diarization_segments = []
        for chunk in chunks:
            chunk_diar = diarize_audio(chunk["path"])
            # Offset to real time
            for seg in chunk_diar:
                seg["start"] += chunk["start_sec"]
                seg["end"] += chunk["start_sec"]
            diarization_segments.extend(chunk_diar)

        speaker_analysis = analyze_speakers(diarization_segments)

        # Step 6: Tag transcript with speaker labels if diarization succeeded
        if speaker_analysis.get("available") and all_segments:
            combined_text = tag_transcript_with_speakers(
                combined_text, diarization_segments, all_segments,
                speaker_analysis["teacher_speaker_id"],
            )

        # Save
        tx_id = save_transcript(user_id, profile_id, file.filename, combined_text, duration_sec)

        # Save compressed audio for voice cloning (survives temp dir cleanup)
        from voice_mirror.profile_store import _profile_dir
        audio_save_dir = _profile_dir(user_id, profile_id) / "audio"
        audio_save_dir.mkdir(exist_ok=True)
        shutil.copy2(audio_path, str(audio_save_dir / f"{tx_id}.mp3"))

        existing_pacing = profile.get("pacing_data", [])
        existing_pacing.append({"source": file.filename, "duration_min": round(duration_min, 1), **pacing})
        updates = {"pacing_data": existing_pacing}
        if speaker_analysis.get("available"):
            existing_diar = profile.get("diarization_data", [])
            existing_diar.append({"source": file.filename, **speaker_analysis})
            updates["diarization_data"] = existing_diar
        updates["voice_acoustics"] = analyze_voice_acoustics(_voice_clone_audio_files(audio_save_dir))
        update_profile(user_id, profile_id, updates)

        return {
            "status": "transcribed", "tier": "standard", "transcript_id": tx_id,
            "total_duration_min": round(duration_min, 1),
            "sampled_min": round(sampled_min, 1),
            "chunks_processed": len(chunks),
            "word_count": len(combined_text.split()),
            "credits_charged": credit_cost,
            "pacing": pacing,
            "speakers": speaker_analysis,
            "preview": combined_text[:500] + ("..." if len(combined_text) > 500 else ""),
        }

    except Exception as e:
        logger.error(f"Standard upload failed: {e}", exc_info=True)
        raise HTTPException(500, f"Processing failed: {str(e)}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ── PREMIUM: Full transcription + diarization + keyframes ────────────────────

@mirror_router.post("/api/mirror/upload-premium/{user_id}/{profile_id}")
async def upload_premium(
    user_id: str, profile_id: str,
    file: UploadFile = File(...),
):
    """
    Premium tier: full Whisper + full pyannote + keyframe slide detection (if video).
    Cost: 1 credit/min audio + 1 credit per 5 keyframes.
    """
    from voice_mirror.profile_store import load_profile, save_transcript, update_profile
    from voice_mirror.audio_processing import (
        extract_and_compress_audio, split_audio_for_whisper,
        extract_pacing_metrics, diarize_audio, analyze_speakers,
        tag_transcript_with_speakers, extract_keyframes, analyze_keyframes_for_slides,
        analyze_voice_acoustics,
    )
    from openai import AsyncOpenAI

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    suffix = Path(file.filename).suffix or ".mp4"
    allowed_av = {".mp4", ".mp3", ".wav", ".m4a", ".webm", ".ogg", ".flac", ".mpeg", ".mpga", ".mov", ".mkv"}
    if suffix.lower() not in allowed_av:
        raise HTTPException(400, f"Unsupported format. Use: {', '.join(sorted(allowed_av))}")

    is_video = suffix.lower() in {".mp4", ".webm", ".mov", ".mkv"}

    work_dir = tempfile.mkdtemp(prefix="mirror_prem_")
    input_path = os.path.join(work_dir, f"input{suffix}")

    try:
        content = await file.read()
        with open(input_path, "wb") as f:
            f.write(content)
        del content

        # Step 1: Extract audio
        audio_path, duration_sec = extract_and_compress_audio(input_path, work_dir)
        duration_min = duration_sec / 60
        credit_cost = max(1, math.ceil(duration_min))

        # Persist compressed audio to profile dir for voice cloning — must happen
        # before work_dir is deleted at the end of this request.
        from voice_mirror.profile_store import _profile_dir as _get_pdir
        _pdir = _get_pdir(user_id, profile_id)
        _saved_audio = str(_pdir / "audio_source.mp3")
        if not os.path.exists(_saved_audio):
            shutil.copy2(audio_path, _saved_audio)

        # Step 2: Split for Whisper if needed
        chunks = split_audio_for_whisper(audio_path, work_dir)

        # Step 3: Full Whisper transcription
        client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
        all_text_parts = []
        all_segments = []
        cumulative_offset = 0.0

        for chunk_path in chunks:
            with open(chunk_path, "rb") as af:
                resp = await client.audio.transcriptions.create(
                    model="whisper-1", file=af,
                    response_format="verbose_json",
                    timestamp_granularities=["word", "segment"],
                )
            all_text_parts.append(resp.text)

            # Words are at resp.words (NOT inside segments)
            chunk_words = []
            for w in getattr(resp, "words", []) or []:
                wd = dict(w) if isinstance(w, dict) else w.__dict__.copy()
                wd["start"] = wd.get("start", 0) + cumulative_offset
                wd["end"] = wd.get("end", 0) + cumulative_offset
                chunk_words.append(wd)

            chunk_dur = getattr(resp, "duration", 0) or 0
            seg_d = {
                "start": cumulative_offset,
                "end": cumulative_offset + chunk_dur,
                "text": resp.text,
                "words": chunk_words,
            }
            all_segments.append(seg_d)
            cumulative_offset += chunk_dur

        combined_text = "\n".join(all_text_parts)
        pacing = extract_pacing_metrics(all_segments, duration_sec)

        # Step 4: Full diarization
        diarization_segments = diarize_audio(audio_path)
        speaker_analysis = analyze_speakers(diarization_segments)

        if speaker_analysis.get("available") and all_segments:
            combined_text = tag_transcript_with_speakers(
                combined_text, diarization_segments, all_segments,
                speaker_analysis["teacher_speaker_id"],
            )

        # Step 5: Keyframe slide detection (video only)
        slide_data = []
        keyframe_credits = 0
        if is_video:
            frames = extract_keyframes(input_path, work_dir)
            if frames:
                slide_data = await analyze_keyframes_for_slides(frames)
                keyframe_credits = math.ceil(len(frames) / 5)
                credit_cost += keyframe_credits

        # Save everything
        tx_id = save_transcript(user_id, profile_id, file.filename, combined_text, duration_sec)

        # Save compressed audio for voice cloning (survives temp dir cleanup)
        from voice_mirror.profile_store import _profile_dir
        audio_save_dir = _profile_dir(user_id, profile_id) / "audio"
        audio_save_dir.mkdir(exist_ok=True)
        shutil.copy2(audio_path, str(audio_save_dir / f"{tx_id}.mp3"))

        updates = {}
        existing_pacing = profile.get("pacing_data", [])
        existing_pacing.append({"source": file.filename, "duration_min": round(duration_min, 1), **pacing})
        updates["pacing_data"] = existing_pacing

        if speaker_analysis.get("available"):
            existing_diar = profile.get("diarization_data", [])
            existing_diar.append({"source": file.filename, **speaker_analysis})
            updates["diarization_data"] = existing_diar

        if slide_data:
            slides_text = [s for s in slide_data if s.get("is_slide") and s.get("slide_text")]
            existing_slides = profile.get("slide_content", [])
            existing_slides.append({
                "source": file.filename,
                "slides_detected": len(slides_text),
                "slides": slides_text,
            })
            updates["slide_content"] = existing_slides

        updates["voice_acoustics"] = analyze_voice_acoustics(_voice_clone_audio_files(audio_save_dir))

        update_profile(user_id, profile_id, updates)

        return {
            "status": "transcribed", "tier": "premium", "transcript_id": tx_id,
            "duration_min": round(duration_min, 1),
            "word_count": len(combined_text.split()),
            "credits_charged": credit_cost,
            "transcription_credits": credit_cost - keyframe_credits,
            "keyframe_credits": keyframe_credits,
            "pacing": pacing,
            "speakers": speaker_analysis,
            "slides_detected": len([s for s in slide_data if s.get("is_slide")]) if slide_data else 0,
            "preview": combined_text[:500] + ("..." if len(combined_text) > 500 else ""),
        }

    except Exception as e:
        logger.error(f"Premium upload failed: {e}", exc_info=True)
        raise HTTPException(500, f"Processing failed: {str(e)}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ── Metabolize (all tiers) ───────────────────────────────────────────────────

@mirror_router.post("/api/mirror/metabolize/{user_id}/{profile_id}")
async def metabolize_endpoint(user_id: str, profile_id: str):
    from voice_mirror.profile_store import load_profile, load_all_transcripts, update_profile
    from voice_mirror.analyzer import full_metabolize
    from voice_mirror.audio_processing import extract_cadence_patterns, extract_speech_personality

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    combined = load_all_transcripts(user_id, profile_id)
    if not combined or len(combined.split()) < 50:
        raise HTTPException(400, "Not enough data. Upload recordings or paste text first.")

    pacing_data = profile.get("pacing_data", [])
    diarization_data = profile.get("diarization_data", [])
    slide_content = profile.get("slide_content", [])
    topic_reference = profile.get("topic_reference", "")

    try:
        result = await full_metabolize(
            combined,
            pacing_data=pacing_data,
            diarization_data=diarization_data,
            slide_content=slide_content,
            topic_reference=topic_reference,
        )
    except Exception as e:
        logger.error(f"Metabolize failed: {e}", exc_info=True)
        raise HTTPException(500, f"Analysis failed: {str(e)}")

    # ── Speech Personality Extraction (Hume-inspired) ────────────────────────
    # Analyzes humor, sarcasm, cadence shifts, stuttering from transcript+pacing.
    # Stored in profile for use by humanized TTS pipeline.
    cadence_patterns = {}
    speech_personality = {}
    try:
        # Build segments from pacing_data if available (word-level timestamps)
        raw_segments = []
        for p in pacing_data:
            if isinstance(p, dict) and "words" in p:
                raw_segments.append(p)
        total_dur = sum(p.get("duration_min", 0) * 60 for p in pacing_data) if pacing_data else 0
        if raw_segments and total_dur > 0:
            cadence_patterns = extract_cadence_patterns(raw_segments, total_dur)

        speech_personality = await extract_speech_personality(
            combined, pacing_data=pacing_data, cadence_patterns=cadence_patterns
        )
        logger.info(f"Speech personality extracted: humor={speech_personality.get('humor_style', {}).get('level', '?')}, "
                     f"sarcasm={speech_personality.get('sarcasm', {}).get('level', '?')}")
    except Exception as e:
        logger.warning(f"Speech personality extraction failed (non-fatal): {e}")

    update_profile(user_id, profile_id, {
        "radar": result["radar"],
        "style_notes": result["style_notes"],
        "persona_summary": result["persona_summary"],
        "persona_card": result.get("persona_card"),
        "strictness_score": result.get("strictness_score"),
        "strictness_notes": result.get("strictness_notes"),
        "cadence_patterns": cadence_patterns,
        "speech_personality": speech_personality,
    })

    return {
        "status": "analyzed",
        "radar": result["radar"],
        "style_notes": result["style_notes"],
        "persona_summary": result["persona_summary"],
        "strictness_score": result.get("strictness_score"),
        "strictness_notes": result.get("strictness_notes"),
        "speech_personality": speech_personality,
        "cadence_patterns": cadence_patterns,
        "had_pacing_data": len(pacing_data) > 0,
        "had_diarization": len(diarization_data) > 0,
        "had_slide_data": len(slide_content) > 0,
        "had_topic_reference": bool(topic_reference),
    }


# ── Chat & Feedback (unchanged) ─────────────────────────────────────────────

@mirror_router.post("/api/mirror/chat/{user_id}/{profile_id}")
async def chat_endpoint(user_id: str, profile_id: str, req: ChatRequest):
    from voice_mirror.profile_store import (
        load_profile, load_chat_history, load_feedback,
        load_all_transcripts, append_chat,
    )
    from voice_mirror.persona_chat import persona_reply
    from voice_mirror.providers import PROVIDER_CONFIG

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")
    if not profile.get("persona_summary"):
        raise HTTPException(400, "Profile not analyzed yet. Run metabolize first.")

    chat_history = load_chat_history(user_id, profile_id, last_n=20, mode=req.mode)
    feedback = load_feedback(user_id, profile_id, last_n=20)

    # Restricted memory: load full transcript. Normal mode: still need substantial
    # excerpt so the LLM can mimic the person's ACTUAL vocabulary and sentence patterns.
    # 2000 chars was too little — the LLM defaulted to generic ChatGPT Italian.
    transcript_limit = 12000 if req.restricted_memory else 5000
    transcript_excerpt = load_all_transcripts(user_id, profile_id)[:transcript_limit]

    # Use standard tier provider for chat by default
    chat_provider = PROVIDER_CONFIG.get("chat", {}).get("standard", "openai_gpt4o")

    # ── Build effective profile with style + memory constraints ───────────────
    effective_profile = {**profile}
    voice_style = effective_profile.get("voice_style", "native")
    persona_base = effective_profile.get("persona_summary") or ""

    # ── UNIVERSAL: Anti-ChatGPT rules (apply to ALL styles) ──────────────────
    # This is the #1 priority: the clone must sound like the PERSON, not like an AI.
    ANTI_CHATGPT = (
        "\n\n═══ CRITICAL: YOU ARE A HUMAN, NOT AN AI ═══\n"
        "The transcript excerpts below show HOW THIS PERSON TALKS, not WHAT you should say.\n"
        "Your #1 job is to answer the user's current question with fresh content while matching "
        "the same register, sentence length, formality level, and quirks.\n\n"
        "BANNED PATTERNS (these instantly reveal you as ChatGPT):\n"
        "- Cliché expressions: 'niente di nuovo sotto il sole', 'immerso nel caos quotidiano',\n"
        "  'non esitare a', 'fammi sapere', 'spero che tu stia bene', 'in bocca al lupo'\n"
        "- Asking multiple questions in a row ('E tu? Come stai? Hai fatto X?')\n"
        "- Exclamation marks on every sentence\n"
        "- Closing with 'Fammi sapere!' or 'In bocca al lupo!' or 'Un abbraccio!'\n"
        "- Perfectly balanced sentence structure (real people are messy)\n"
        "- Using 4+ different synonyms to sound varied (real people repeat words)\n"
        "- Hedging with 'potrebbe essere', 'è importante considerare', 'dipende da...'\n"
        "- Motivational/uplifting tone unless the person actually talks that way\n"
        "- Giving unsolicited advice or life lessons\n"
        "- Being excessively polite or formal unless the transcripts show this\n\n"
        "INSTEAD:\n"
        "- Copy the vocabulary level/register from the transcripts, not the full phrases\n"
        "- Match sentence length to the transcripts (if they use short sentences, you use short sentences)\n"
        "- If the person swears in transcripts, you can swear the same way\n"
        "- If the person is blunt, be blunt. If they ramble, ramble.\n"
        "- Leave thoughts half-finished if that's how they talk\n"
        "- Do NOT quote or remix old source-clip sentences as the answer\n"
        "- Do NOT mention old clip events/people/places unless the user asks about them\n"
        "- ONE question per response maximum, and only if natural\n"
        "- Respond in 1-3 sentences unless the question demands more\n"
        "═══════════════════════════════════════════════\n"
    )
    persona_base = persona_base + ANTI_CHATGPT

    # ── Voice Style: additional personality layer ────────────────────────────
    STYLE_PERSONALITIES = {
        "native": (
            "\n═══ MODE: NATIVE PROFILE ═══\n"
            "Do not impose a professor, friendly, lazy, assistant, narrator, or actor persona. "
            "Use the uploaded transcripts only as style evidence. Preserve the speaker's real "
            "register, bluntness, sentence length, vulgarity level, rhythm, and unfinished thoughts, "
            "but answer the current question with new content.\n"
            "══════════════════════════════"
        ),
        "professor": (
            "\n═══ MODE: PROFESSOR ═══\n"
            "Academic mode. Be structured and precise, but still sound like THIS person — "
            "use their vocabulary and speech patterns from the transcripts, not generic academic language.\n"
            "═══════════════════════"
        ),
        "friendly": (
            "\n═══ MODE: CASUAL CONVERSATION ═══\n"
            "Talk like you're texting a friend. Maximum 2 sentences unless asked something complex.\n"
            "No advice. No questions back unless genuinely curious.\n"
            "If someone says 'come stai', reply how YOU actually feel — don't deflect with 'e tu?'\n"
            "═════════════════════════════════"
        ),
        "lazy": (
            "\n═══ MODE: LAZY ═══\n"
            "You can't be bothered. Short answers. No enthusiasm. No exclamation marks.\n"
            "If asked to do something: reluctance first, maybe agreement later.\n"
            "If something is funny, a dry 'heh' or 'vabbè' — never 'ahaha che bello!'.\n"
            "One sentence answers preferred. Trail off if the thought isn't worth finishing.\n"
            "═══════════════════"
        ),
    }

    style_block = STYLE_PERSONALITIES.get(voice_style, STYLE_PERSONALITIES["native"])
    persona_base = persona_base + style_block

    # ── Restricted Memory: inject constraint ─────────────────────────────────
    if req.restricted_memory:
        restriction_block = (
            "\n\n═══ RESTRICTED MEMORY MODE (ACTIVE) ═══\n"
            "You can ONLY discuss topics explicitly covered in the provided transcript/source material.\n"
            "Rules:\n"
            "- NEVER introduce facts, examples, definitions, or information that is not in the source material.\n"
            "- If a question falls outside the uploaded material, respond naturally: "
            "'Non ho trattato questo argomento' or 'This wasn't covered in my lectures' "
            "(match the persona's language and style).\n"
            "- You MAY make small logical inferences directly from the source material.\n"
            "- You MAY rephrase or reorganize ideas from the source material in your own words.\n"
            "- You MUST NOT fill knowledge gaps with external knowledge, even if you know the answer.\n"
            "- When uncertain whether something was in the source material, err on the side of saying "
            "you haven't covered it.\n"
            "═══════════════════════════════════════════"
        )
        persona_base = persona_base + restriction_block

    effective_profile["persona_summary"] = persona_base

    # Call persona_reply — try with restricted_memory kwarg first,
    # fall back to without it if persona_chat.py hasn't been updated yet.
    try:
        result = await persona_reply(
            profile=effective_profile, question=req.question,
            chat_history=chat_history, feedback_examples=feedback,
            transcript_excerpt=transcript_excerpt,
            mode=req.mode,
            mode_context=req.mode_context,
            provider=chat_provider,
            restricted_memory=req.restricted_memory,
        )
    except TypeError:
        # persona_chat.py doesn't accept restricted_memory yet — that's fine,
        # the constraint is already injected into effective_profile.persona_summary.
        result = await persona_reply(
            profile=effective_profile, question=req.question,
            chat_history=chat_history, feedback_examples=feedback,
            transcript_excerpt=transcript_excerpt,
            mode=req.mode,
            mode_context=req.mode_context,
            provider=chat_provider,
        )

    # ── Restricted Memory enforcement ────────────────────────────────────────
    # If persona_reply doesn't natively support restricted_memory yet,
    # we enforce it here by wrapping the call with a constrained profile.
    # This block is safe to keep even after persona_chat.py is updated —
    # it acts as a defense-in-depth layer.
    if req.restricted_memory and result.get("answer"):
        # Double-check: if the answer seems to go beyond source material,
        # run a quick validation pass
        try:
            from voice_mirror.providers import llm_call
            check = await llm_call(
                system_prompt=(
                    "You are a strict content validator. Given a RESPONSE and the SOURCE MATERIAL "
                    "it should be based on, determine if the response introduces any facts, examples, "
                    "or claims that are NOT grounded in the source material. "
                    "Reply ONLY with JSON: {\"grounded\": true} or {\"grounded\": false, \"fix\": \"corrected response that only uses source material\"}"
                ),
                user_content=(
                    f"SOURCE MATERIAL (excerpt):\n{transcript_excerpt[:4000]}\n\n"
                    f"RESPONSE TO CHECK:\n{result['answer']}"
                ),
                provider="openai_gpt4o",
                temperature=0.0,
                max_tokens=500,
            )
            import json as _json, re as _re
            match = _re.search(r'\{.*\}', check, _re.DOTALL)
            if match:
                parsed = _json.loads(match.group())
                if not parsed.get("grounded", True) and parsed.get("fix"):
                    logger.info("Restricted memory: response corrected by validator")
                    result["answer"] = parsed["fix"]
                    result["restricted_memory_corrected"] = True
        except Exception as e:
            logger.warning(f"Restricted memory validation failed (using original): {e}")
    append_chat(user_id, profile_id, req.question, result["answer"], mode=req.mode)

    response = {
        "question": req.question,
        "answer": result["answer"],
        "mode": req.mode,
        "grade": result.get("grade"),
        "grade_notes": result.get("grade_notes"),
    }

    # Generate audio/avatar if requested.
    # Audio-only tiers (elevenlabs_cloned, premium, budget) work without a photo.
    # Video (lip-sync) requires photo_b64.
    audio_tiers = {"elevenlabs_cloned", "premium", "fish_default", "fish_reference", "fish_humanized", "budget", "elevenlabs_v3", "hume"}
    wants_audio = req.avatar and req.avatar_tier in audio_tiers
    wants_video = req.avatar and bool(profile.get("photo_b64"))

    if wants_audio or wants_video:
        try:
            from voice_mirror.avatar import generate_talking_reply
            from voice_mirror.profile_store import _profile_dir
            pdir = _profile_dir(user_id, profile_id)
            if req.avatar_tier == "elevenlabs_cloned":
                avatar_voice_id = profile.get("elevenlabs_voice_id")
            elif req.avatar_tier == "fish_default":
                avatar_voice_id = profile.get("fish_default_voice_id")
            else:
                avatar_voice_id = profile.get("fish_voice_id")
            fish_reference_samples = _fish_reference_samples(pdir) if req.avatar_tier == "fish_reference" else []
            avatar_result = await generate_talking_reply(
                text=result["answer"],
                photo_b64=profile.get("photo_b64", ""),
                tier=req.avatar_tier,
                voice_id=avatar_voice_id,
                hume_voice_id=profile.get("hume_voice_id"),
                openai_voice=profile.get("openai_tts_voice", "onyx"),
                tts_context=req.question,
                voice_style=profile.get("voice_style", "native"),
                pacing_data=profile.get("pacing_data", []),
                style_notes=profile.get("style_notes", {}),
                speech_personality=profile.get("speech_personality", {}),
                fish_reference_samples=fish_reference_samples,
                voice_acoustics=profile.get("voice_acoustics", {}),
            )
            response["avatar_video_b64"] = avatar_result.get("video_b64")
            response["avatar_audio_b64"] = avatar_result.get("audio_b64")
            response["avatar_tier"] = avatar_result.get("tier")
            response["tts_provider"] = avatar_result.get("tts_provider")
            debug_audio = _save_generated_avatar_audio(
                pdir,
                audio_b64=avatar_result.get("audio_b64", ""),
                question=req.question,
                answer=result["answer"],
                tier=avatar_result.get("tier") or req.avatar_tier,
                provider=avatar_result.get("tts_provider") or "",
                voice_acoustics=profile.get("voice_acoustics", {}),
            )
            if debug_audio:
                response["avatar_audio_debug"] = {
                    "audio_id": debug_audio.get("audio_id"),
                    "deltas": debug_audio.get("deltas"),
                    "generated_summary": debug_audio.get("generated_summary"),
                    "reference_summary": debug_audio.get("reference_summary"),
                }
        except Exception as e:
            logger.error(f"Avatar/audio generation failed: {e}")
            response["avatar_error"] = str(e)

    return response


@mirror_router.get("/api/mirror/chat-history/{user_id}/{profile_id}")
async def get_chat_history_endpoint(user_id: str, profile_id: str, last_n: int = 50, mode: str = "freeform"):
    """Return stored chat history for a given mode so the frontend can restore it on reload."""
    from voice_mirror.profile_store import load_profile, load_chat_history
    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")
    history = load_chat_history(user_id, profile_id, last_n=last_n, mode=mode)
    return {"history": history}


@mirror_router.delete("/api/mirror/chat-history/{user_id}/{profile_id}")
async def clear_chat_history_endpoint(user_id: str, profile_id: str, mode: str = "freeform"):
    """Clear chat history for one mode (voice clone is untouched)."""
    from voice_mirror.profile_store import load_profile, clear_chat_history
    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")
    clear_chat_history(user_id, profile_id, mode=mode)
    return {"status": "cleared", "mode": mode}


@mirror_router.post("/api/mirror/feedback/{user_id}/{profile_id}")
async def feedback_endpoint(user_id: str, profile_id: str, req: FeedbackRequest):
    from voice_mirror.profile_store import record_feedback, load_profile

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")
    if req.rating not in ("positive", "negative"):
        raise HTTPException(400, "Rating must be 'positive' or 'negative'")

    record_feedback(user_id, profile_id, req.question, req.answer, req.rating)
    return {
        "status": "recorded", "rating": req.rating,
        "total_positive": profile.get("feedback_positive", 0) + (1 if req.rating == "positive" else 0),
        "total_negative": profile.get("feedback_negative", 0) + (1 if req.rating == "negative" else 0),
    }


# ── Avatar: Photo upload + Voice clone ───────────────────────────────────────

@mirror_router.post("/api/mirror/photo/{user_id}/{profile_id}")
async def upload_photo(user_id: str, profile_id: str, file: UploadFile = File(...)):
    """Upload a frontal photo for lip-sync avatar. Stored as base64 in profile."""
    from voice_mirror.profile_store import load_profile, update_profile

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    suffix = Path(file.filename).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise HTTPException(400, "Upload a JPG, PNG, or WebP photo")

    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(400, "Photo must be under 10MB")

    photo_b64 = base64.b64encode(content).decode()
    update_profile(user_id, profile_id, {"photo_b64": photo_b64})

    return {"status": "uploaded", "size_kb": round(len(content) / 1024, 1)}


def _voice_clone_audio_files(audio_dir: Path, max_files: int = 10) -> list[Path]:
    if not audio_dir.exists():
        return []
    import hashlib

    deduped = []
    seen_hashes = set()
    files = [p for p in audio_dir.glob("*.mp3") if p.is_file() and p.stat().st_size > 10_000]
    for path in sorted(files, key=lambda p: p.stat().st_size, reverse=True):
        try:
            digest = hashlib.sha1(path.read_bytes()).hexdigest()
        except OSError:
            continue
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        deduped.append(path)
        if len(deduped) >= max_files:
            break
    return deduped


def _transcript_text_for_audio(audio_path: Path, transcript_dir: Path) -> str:
    transcript_path = transcript_dir / f"{audio_path.stem}.txt"
    if not transcript_path.exists():
        return ""
    text = transcript_path.read_text(encoding="utf-8", errors="ignore").strip()
    # Remove chunk labels and speaker tags that should not be spoken or used as
    # reference transcript content.
    cleaned_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            continue
        if stripped.startswith("SPEAKER_") and ":" in stripped[:20]:
            stripped = stripped.split(":", 1)[1].strip()
        cleaned_lines.append(stripped)
    return " ".join(cleaned_lines).strip()


def _voice_clone_audio_references(pdir: Path, max_files: int = 10) -> list[dict]:
    audio_dir = pdir / "audio"
    transcript_dir = pdir / "transcripts"
    refs = []
    seen_texts = set()
    for audio_path in _voice_clone_audio_files(audio_dir, max_files=max_files * 2):
        text = _transcript_text_for_audio(audio_path, transcript_dir)
        if len(text.split()) < 3:
            continue
        text_key = " ".join(text.lower().split())
        if text_key in seen_texts:
            continue
        seen_texts.add(text_key)
        refs.append({
            "audio_path": audio_path,
            "text": text,
            "size": audio_path.stat().st_size,
            "word_count": len(text.split()),
        })
    refs.sort(key=lambda r: (r["word_count"], r["size"]), reverse=True)
    return refs[:max_files]


def _fish_reference_samples(pdir: Path, max_samples: int = 5) -> list[dict]:
    refs = _voice_clone_audio_references(pdir, max_files=max_samples)
    return [
        {"audio_path": str(ref["audio_path"]), "text": ref["text"]}
        for ref in refs
    ]


def _save_generated_avatar_audio(
    pdir: Path,
    *,
    audio_b64: str,
    question: str,
    answer: str,
    tier: str,
    provider: str,
    voice_acoustics: dict | None = None,
) -> dict:
    """Persist generated clone audio so we can compare it against references."""
    import uuid
    from datetime import datetime, timezone
    from voice_mirror.audio_processing import audio_acoustic_summary

    if not audio_b64:
        return {}
    out_dir = pdir / "generated_audio"
    out_dir.mkdir(exist_ok=True)
    audio_id = uuid.uuid4().hex[:10]
    audio_path = out_dir / f"{audio_id}.mp3"
    meta_path = out_dir / f"{audio_id}.json"
    audio_path.write_bytes(base64.b64decode(audio_b64))

    generated_summary = audio_acoustic_summary(str(audio_path))
    reference_summary = {}
    if voice_acoustics:
        reference_summary = {
            "median_f0_hz": voice_acoustics.get("median_f0_hz"),
            "falling_contour_drop_st": voice_acoustics.get("falling_contour_drop_st"),
            "spectral_centroid_hz": voice_acoustics.get("spectral_centroid_hz"),
            "target_lufs": voice_acoustics.get("target_lufs"),
        }

    deltas = {}
    if reference_summary and generated_summary:
        gen_lufs = (generated_summary.get("loudness") or {}).get("integrated_lufs")
        ref_lufs = reference_summary.get("target_lufs")
        for key in ("median_f0_hz", "falling_contour_drop_st", "spectral_centroid_hz"):
            if generated_summary.get(key) is not None and reference_summary.get(key) is not None:
                deltas[key] = round(generated_summary[key] - reference_summary[key], 2)
        if gen_lufs is not None and ref_lufs is not None:
            deltas["integrated_lufs"] = round(gen_lufs - ref_lufs, 2)

    meta = {
        "audio_id": audio_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tier": tier,
        "provider": provider,
        "question": question,
        "answer": answer,
        "path": str(audio_path),
        "reference_summary": reference_summary,
        "generated_summary": generated_summary,
        "deltas": deltas,
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return meta


@mirror_router.post("/api/mirror/clone-voice/{user_id}/{profile_id}")
async def clone_voice_endpoint(user_id: str, profile_id: str, force: bool = False, mode: str = "accent"):
    """
    Create a Fish Audio voice clone from existing recordings.
    Extracts a 60-second sample from the best available recording.
    Requires FISH_AUDIO_API_KEY.
    """
    from voice_mirror.profile_store import load_profile, update_profile
    from voice_mirror.avatar import clone_voice_fish, clone_voice_fish_default, extract_voice_sample

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    clone_mode = (mode or "accent").strip().lower()
    if clone_mode in {"default", "fish_default", "sdk_default"}:
        clone_mode = "default"
        voice_key = "fish_default_voice_id"
        profile_mode_key = "fish_default_clone_mode"
        profile_mode_value = "fish_sdk_default"
    elif clone_mode in {"accent", "closest", "preserve_accent", "accent_preserving"}:
        clone_mode = "accent"
        voice_key = "fish_voice_id"
        profile_mode_key = "fish_voice_clone_mode"
        profile_mode_value = "accent_preserving"
    else:
        raise HTTPException(400, "Unknown Fish clone mode. Use mode=accent or mode=default.")

    if profile.get(voice_key) and not force:
        return {"status": "already_cloned", "voice_id": profile[voice_key], "mode": clone_mode}

    if not os.environ.get("FISH_AUDIO_API_KEY"):
        raise HTTPException(400, "FISH_AUDIO_API_KEY not set. Voice cloning requires a Fish Audio account.")

    # Find recordings directory
    from voice_mirror.profile_store import _profile_dir
    pdir = _profile_dir(user_id, profile_id)
    audio_dir = pdir / "audio"

    # Extract voice sample from saved audio recordings
    sample_path = str(pdir / "voice_sample.mp3")

    audio_files = _voice_clone_audio_files(audio_dir)
    audio_refs = _voice_clone_audio_references(pdir)

    if force and audio_files:
        success = extract_voice_sample(str(audio_dir), sample_path)
    elif os.path.exists(sample_path) and os.path.getsize(sample_path) > 10000:
        # Already extracted — reuse
        success = True
    elif audio_files:
        # Saved audio from uploads exists — extract a clean 60s sample
        success = extract_voice_sample(str(audio_dir), sample_path)
    else:
        success = False

    if not success:
        detail = (
            "Audio recordings were found, but they are too short or could not be combined into a "
            "30+ second voice sample. Upload at least 30 seconds of clear speech, or several short "
            "clips totaling 30+ seconds, then try Clone voice again."
            if audio_files else
            "No audio recordings found. Upload an audio/video file (MP4/MP3/WAV) "
            "using Standard or Premium tier first — text-only uploads don't have audio."
        )
        raise HTTPException(
            400,
            detail,
        )

    try:
        if clone_mode == "default":
            voice_id = await clone_voice_fish_default(profile["name"], sample_path)
        else:
            voice_id = await clone_voice_fish(
                profile["name"],
                sample_path,
                audio_paths=[str(ref["audio_path"]) for ref in audio_refs] if audio_refs else ([str(p) for p in audio_files] if audio_files else None),
                texts=[ref["text"] for ref in audio_refs] if audio_refs else None,
                preserve_accent=True,
            )
        update_profile(user_id, profile_id, {voice_key: voice_id, profile_mode_key: profile_mode_value})
        return {"status": "cloned", "voice_id": voice_id, "mode": clone_mode}
    except Exception as e:
        raise HTTPException(500, f"Voice cloning failed: {str(e)}")


@mirror_router.post("/api/mirror/clone-voice-hume/{user_id}/{profile_id}")
async def clone_voice_hume_endpoint(user_id: str, profile_id: str):
    """
    Create a Hume Octave voice clone (emotionally expressive).
    Uses Hume's voice design API — no audio upload needed, uses text description.
    Requires HUME_API_KEY.
    """
    from voice_mirror.profile_store import load_profile, update_profile
    from voice_mirror.avatar import clone_voice_hume

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    if profile.get("hume_voice_id"):
        return {"status": "already_cloned", "voice_id": profile["hume_voice_id"]}

    if not os.environ.get("HUME_API_KEY"):
        raise HTTPException(400, "HUME_API_KEY not set. Sign up at hume.ai — $20 free credits included.")

    try:
        voice_id = await clone_voice_hume(profile["name"], audio_path="")
        update_profile(user_id, profile_id, {"hume_voice_id": voice_id})
        return {"status": "cloned", "voice_id": voice_id}
    except Exception as e:
        raise HTTPException(500, f"Hume voice creation failed: {str(e)}")


@mirror_router.post("/api/mirror/clone-voice-elevenlabs/{user_id}/{profile_id}")
async def clone_voice_elevenlabs_endpoint(user_id: str, profile_id: str):
    """
    Create an ElevenLabs instant voice clone from existing recordings.
    Stores elevenlabs_voice_id in profile. Requires ELEVENLABS_API_KEY.
    This is the recommended cloning path: real identity + emotional expressiveness.
    """
    from voice_mirror.profile_store import load_profile, update_profile
    from voice_mirror.avatar import clone_voice_elevenlabs, extract_voice_sample

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    if profile.get("elevenlabs_voice_id"):
        return {"status": "already_cloned", "voice_id": profile["elevenlabs_voice_id"]}

    if not os.environ.get("ELEVENLABS_API_KEY"):
        raise HTTPException(400, "ELEVENLABS_API_KEY not set. Get a free key at elevenlabs.io — 10k chars/month free.")

    from voice_mirror.profile_store import _profile_dir
    pdir = _profile_dir(user_id, profile_id)
    audio_dir = pdir / "audio"
    sample_path = str(pdir / "voice_sample.mp3")

    audio_files = _voice_clone_audio_files(audio_dir)

    if os.path.exists(sample_path) and os.path.getsize(sample_path) > 10000:
        success = True
    elif audio_files:
        success = extract_voice_sample(str(audio_dir), sample_path)
    else:
        success = False

    if not success:
        detail = (
            "Audio recordings were found, but they are too short or could not be combined into a "
            "30+ second voice sample. Upload at least 30 seconds of clear speech, or several short "
            "clips totaling 30+ seconds, then try Clone voice again."
            if audio_files else
            "No audio recordings found. Upload an audio/video file using Standard or Premium tier first."
        )
        raise HTTPException(
            400,
            detail,
        )

    try:
        voice_id = await clone_voice_elevenlabs(profile["name"], sample_path)
        update_profile(user_id, profile_id, {"elevenlabs_voice_id": voice_id})
        return {"status": "cloned", "voice_id": voice_id}
    except Exception as e:
        raise HTTPException(500, f"ElevenLabs voice cloning failed: {str(e)}")



@mirror_router.post("/api/mirror/voice-style/{user_id}/{profile_id}")
async def set_voice_style_endpoint(user_id: str, profile_id: str, style: str = "native"):
    """Set the speaking style preset: native | professor | friendly | lazy"""
    from voice_mirror.profile_store import load_profile, update_profile
    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")
    valid = {"native", "professor", "friendly", "lazy"}
    if style not in valid:
        raise HTTPException(400, f"Style must be one of: {', '.join(sorted(valid))}")
    update_profile(user_id, profile_id, {"voice_style": style})
    return {"status": "set", "voice_style": style}


@mirror_router.post("/api/mirror/tts-voice/{user_id}/{profile_id}")
async def set_tts_voice(user_id: str, profile_id: str, voice: str = "onyx"):
    """Set the OpenAI TTS voice for budget avatar tier."""
    from voice_mirror.profile_store import load_profile, update_profile

    profile = load_profile(user_id, profile_id)
    if not profile:
        raise HTTPException(404, "Profile not found")

    valid = {"alloy", "echo", "fable", "onyx", "nova", "shimmer"}
    if voice not in valid:
        raise HTTPException(400, f"Voice must be one of: {', '.join(sorted(valid))}")

    update_profile(user_id, profile_id, {"openai_tts_voice": voice})
    return {"status": "set", "voice": voice}

# ── Real-time Conversation (WebSocket) ──────────────────────────────────────

@mirror_router.websocket("/api/mirror/conversation/{user_id}/{profile_id}")
async def conversation_websocket(
    websocket: WebSocket,
    user_id: str,
    profile_id: str,
    topic: str = "",
    mode: str = "normal",
    language: str = "it",
    student_name: str = "",
):
    """
    WebSocket endpoint for real-time oral exam conversation.
    Connect via: ws://host/api/mirror/conversation/{user_id}/{profile_id}?topic=...&mode=...&language=...&student_name=...
    """
    from voice_mirror.profile_store import load_profile
    from voice_mirror.realtime_conv import handle_conversation

    profile = load_profile(user_id, profile_id)
    if not profile:
        await websocket.close(code=4004, reason="Profile not found")
        return
    if not profile.get("persona_summary"):
        await websocket.close(code=4003, reason="Profile not analyzed yet — run metabolize first")
        return

    logger.info(f"Conversation started: user={user_id} profile={profile_id} topic='{topic}' mode={mode} lang={language}")
    await handle_conversation(
        websocket, profile,
        topic=topic, mode=mode, language=language, student_name=student_name,
    )
