"""
voice_mirror/audio_processing.py
==================================
Tiered audio/video processing pipeline.

BUDGET:   Text files only — no audio processing needed.
STANDARD: Extract audio → sample 25% → Whisper on samples → pyannote diarization on samples.
PREMIUM:  Extract audio → Whisper full → pyannote full → keyframe extraction → GPT-4o Vision.

SAMPLING STRATEGY (Standard):
  For a 3-hour lecture:
  - Skip first 10 minutes (intro/admin)
  - Skip last 10 minutes (wrap-up)
  - From remaining ~160 min: pick 4 random 10-min chunks from the middle
  - Add 1 chunk ending 10 minutes before the real end (fatigue detection)
  - Total sampled: ~50 min ≈ 28% (close to 25% target)

DIARIZATION (pyannote.audio):
  - Free, local, needs PyTorch + HuggingFace token
  - Outputs: [{"speaker": "SPEAKER_00", "start": 0.5, "end": 45.2}, ...]
  - Majority speaker = teacher, minority speakers = students
  - We tag transcript segments with speaker labels

KEYFRAME EXTRACTION (Premium only):
  - ffmpeg extracts 1 frame per 5 minutes
  - GPT-4o Vision reads each frame: "is this a slide? if so, what does it say?"
  - Gives us actual slide content for off-topic + slide_independence scoring
  - ~$0.04/hour — negligible cost
"""

import os
import math
import random
import subprocess
import logging
import json
from pathlib import Path
from typing import List, Tuple, Optional

logger = logging.getLogger("voice_mirror.audio_processing")


def measure_audio_loudness(audio_path: str) -> dict:
    """Measure integrated loudness/true peak with FFmpeg loudnorm."""
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-i", str(audio_path),
                "-af", "loudnorm=I=-20:TP=-2:LRA=7:print_format=json",
                "-f", "null", "-",
            ],
            capture_output=True,
            timeout=60,
        )
        text = result.stderr.decode(errors="replace")
        start = text.rfind("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            data = json.loads(text[start:end + 1])
            return {
                "integrated_lufs": float(data.get("input_i")),
                "true_peak_db": float(data.get("input_tp")),
                "lra": float(data.get("input_lra")),
                "threshold_lufs": float(data.get("input_thresh")),
            }
    except Exception as e:
        logger.warning(f"Audio loudness measurement failed: {e}")
    return {}


# ─────────────────────────────────────────────────────────────────────────────
# CORE: EXTRACT & COMPRESS AUDIO
# ─────────────────────────────────────────────────────────────────────────────

def extract_and_compress_audio(input_path: str, output_dir: str) -> Tuple[str, float]:
    """
    Extract audio from any video/audio file, compress to mono 16kHz MP3.
    Returns (output_path, duration_seconds).
    """
    out_path = os.path.join(output_dir, "audio.mp3")
    cmd = [
        "ffmpeg", "-i", input_path,
        "-vn",              # strip video
        "-ac", "1",         # mono
        "-ar", "16000",     # 16kHz (Whisper optimal)
        "-b:a", "32k",      # 32kbps → ~15MB/hour
        "-y", out_path,
    ]
    result = subprocess.run(cmd, capture_output=True, timeout=600)
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace")[-500:]
        raise RuntimeError(f"ffmpeg audio extraction failed: {stderr}")

    duration = _get_duration(out_path)
    return out_path, duration


def _get_duration(file_path: str) -> float:
    """Get audio/video duration in seconds via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", file_path,
    ]
    result = subprocess.run(cmd, capture_output=True, timeout=30)
    try:
        return float(result.stdout.decode().strip())
    except (ValueError, AttributeError):
        return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# STANDARD TIER: SMART SAMPLING
# ─────────────────────────────────────────────────────────────────────────────

def sample_audio_chunks(
    audio_path: str,
    output_dir: str,
    total_duration_sec: float,
    target_pct: float = 0.25,
    chunk_duration_sec: float = 600,  # 10-minute chunks
    skip_start_sec: float = 600,      # skip first 10 min
    skip_end_sec: float = 600,        # skip last 10 min
    fatigue_buffer_sec: float = 600,  # fatigue sample ends 10 min before real end
) -> List[dict]:
    """
    Smart sampling: pick random 10-min chunks from the middle of a recording,
    plus one near-end chunk for fatigue detection.

    Returns list of {"path": str, "start_sec": float, "end_sec": float, "label": str}
    """
    # Usable window
    usable_start = skip_start_sec
    usable_end = total_duration_sec - skip_end_sec

    if usable_end - usable_start < chunk_duration_sec * 2:
        # Recording too short to sample — just use the whole thing
        return [{"path": audio_path, "start_sec": 0, "end_sec": total_duration_sec, "label": "full"}]

    # How many chunks to sample (target 25% of total, in 10-min chunks)
    target_seconds = total_duration_sec * target_pct
    num_middle_chunks = max(1, int(target_seconds / chunk_duration_sec) - 1)  # -1 for fatigue chunk

    # Build pool of possible 10-min windows in the middle zone
    # Fatigue zone: from (end - skip_end - fatigue_buffer - chunk_duration) to (end - skip_end - fatigue_buffer)
    fatigue_end = total_duration_sec - skip_end_sec
    fatigue_start = fatigue_end - fatigue_buffer_sec - chunk_duration_sec
    if fatigue_start < usable_start:
        fatigue_start = usable_start

    # Middle zone: usable_start to fatigue_start (don't overlap with fatigue chunk)
    middle_end = fatigue_start
    if middle_end - usable_start < chunk_duration_sec:
        # Not enough room — just take what we can
        middle_end = usable_end - chunk_duration_sec

    # Generate random non-overlapping start points in the middle zone
    possible_starts = []
    cursor = usable_start
    while cursor + chunk_duration_sec <= middle_end:
        possible_starts.append(cursor)
        cursor += chunk_duration_sec  # non-overlapping grid

    # Randomly select from the grid
    random.shuffle(possible_starts)
    selected_starts = sorted(possible_starts[:num_middle_chunks])

    chunks = []

    # Extract middle chunks
    for i, start in enumerate(selected_starts):
        chunk_path = os.path.join(output_dir, f"sample_mid_{i:02d}.mp3")
        _extract_segment(audio_path, chunk_path, start, chunk_duration_sec)
        if os.path.exists(chunk_path) and os.path.getsize(chunk_path) > 0:
            chunks.append({
                "path": chunk_path,
                "start_sec": start,
                "end_sec": start + chunk_duration_sec,
                "label": f"middle_{i}",
            })

    # Extract fatigue chunk (near end)
    fatigue_chunk_path = os.path.join(output_dir, "sample_fatigue.mp3")
    _extract_segment(audio_path, fatigue_chunk_path, fatigue_start, chunk_duration_sec)
    if os.path.exists(fatigue_chunk_path) and os.path.getsize(fatigue_chunk_path) > 0:
        chunks.append({
            "path": fatigue_chunk_path,
            "start_sec": fatigue_start,
            "end_sec": fatigue_start + chunk_duration_sec,
            "label": "fatigue",
        })

    logger.info(
        f"Sampled {len(chunks)} chunks ({sum(c['end_sec']-c['start_sec'] for c in chunks)/60:.0f} min) "
        f"from {total_duration_sec/60:.0f} min recording"
    )
    return chunks


def _extract_segment(audio_path: str, output_path: str, start_sec: float, duration_sec: float):
    """Extract a segment from audio file using ffmpeg stream copy (fast, no re-encode)."""
    cmd = [
        "ffmpeg", "-i", audio_path,
        "-ss", str(start_sec),
        "-t", str(duration_sec),
        "-c", "copy",
        "-y", output_path,
    ]
    subprocess.run(cmd, capture_output=True, timeout=120)


# ─────────────────────────────────────────────────────────────────────────────
# PREMIUM TIER: SPLIT FULL AUDIO INTO WHISPER-SIZED CHUNKS
# ─────────────────────────────────────────────────────────────────────────────

def split_audio_for_whisper(audio_path: str, output_dir: str, max_size_mb: float = 24.0) -> List[str]:
    """Split audio into chunks under Whisper's 25MB limit. Returns list of paths."""
    file_size_mb = os.path.getsize(audio_path) / (1024 * 1024)

    if file_size_mb <= max_size_mb:
        return [audio_path]

    num_chunks = math.ceil(file_size_mb / max_size_mb)
    total_duration = _get_duration(audio_path)
    chunk_duration = total_duration / num_chunks

    chunks = []
    for i in range(num_chunks):
        start = i * chunk_duration
        chunk_path = os.path.join(output_dir, f"whisper_chunk_{i:03d}.mp3")
        _extract_segment(audio_path, chunk_path, start, chunk_duration)
        if os.path.exists(chunk_path) and os.path.getsize(chunk_path) > 0:
            chunks.append(chunk_path)

    return chunks


# ─────────────────────────────────────────────────────────────────────────────
# SPEAKER DIARIZATION (pyannote.audio)
# ─────────────────────────────────────────────────────────────────────────────

_diarization_pipeline = None

def _get_diarization_pipeline():
    """
    Lazy-load pyannote.audio pipeline.
    REQUIRES CUDA GPU — diarization on CPU takes hours for even short clips.
    Returns None (gracefully skipped) if no GPU available.
    """
    global _diarization_pipeline
    if _diarization_pipeline is not None:
        return _diarization_pipeline

    try:
        import torch
        if not torch.cuda.is_available():
            logger.info("No CUDA GPU — diarization disabled (would take hours on CPU). "
                        "Transcription + pacing + GPT-4o analysis still work.")
            return None

        import torchaudio
        if not hasattr(torchaudio, "list_audio_backends"):
            torchaudio.list_audio_backends = lambda: ["ffmpeg"]

        from pyannote.audio import Pipeline
        hf_token = os.environ.get("HF_TOKEN", "")
        _diarization_pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
            token=hf_token,
        )
        _diarization_pipeline.to(torch.device("cuda"))
        logger.info("pyannote.audio diarization pipeline loaded (CUDA)")
        return _diarization_pipeline
    except ImportError:
        logger.warning("pyannote.audio not installed — diarization disabled")
        return None
    except Exception as e:
        logger.warning(f"pyannote.audio failed to load: {e}")
        return None


def diarize_audio(audio_path: str) -> List[dict]:
    """
    Run speaker diarization on an audio file.
    Returns list of segments: [{"speaker": "SPEAKER_00", "start": 0.5, "end": 45.2}, ...]
    """
    pipeline = _get_diarization_pipeline()
    if pipeline is None:
        return []

    try:
        diarization = pipeline(audio_path)
    except Exception as e:
        logger.error(f"Diarization failed: {e}")
        return []

    segments = []
    for turn, _, speaker in diarization.itertracks(yield_label=True):
        segments.append({
            "speaker": speaker,
            "start": round(turn.start, 2),
            "end": round(turn.end, 2),
        })

    return segments


def analyze_speakers(diarization_segments: List[dict]) -> dict:
    """
    From diarization output, determine:
    - Who is the teacher (majority speaker)
    - How many students spoke
    - Student interaction frequency and duration
    - Question moments (short student segments followed by long teacher segments)
    """
    if not diarization_segments:
        return {"available": False}

    # Calculate total time per speaker
    speaker_times = {}
    for seg in diarization_segments:
        spk = seg["speaker"]
        dur = seg["end"] - seg["start"]
        speaker_times[spk] = speaker_times.get(spk, 0) + dur

    if not speaker_times:
        return {"available": False}

    # Sort by total time — majority speaker is the teacher
    sorted_speakers = sorted(speaker_times.items(), key=lambda x: x[1], reverse=True)
    teacher_id = sorted_speakers[0][0]
    teacher_time = sorted_speakers[0][1]
    total_time = sum(speaker_times.values())

    student_speakers = [s for s, _ in sorted_speakers[1:]]
    student_time = sum(t for s, t in sorted_speakers[1:])

    # Detect likely Q&A moments:
    # A student segment (< 30s) followed by a teacher segment (> 30s) = likely question+answer
    qa_moments = []
    for i in range(len(diarization_segments) - 1):
        curr = diarization_segments[i]
        nxt = diarization_segments[i + 1]
        curr_dur = curr["end"] - curr["start"]
        nxt_dur = nxt["end"] - nxt["start"]

        if curr["speaker"] != teacher_id and curr_dur < 30 and nxt["speaker"] == teacher_id and nxt_dur > 30:
            qa_moments.append({
                "question_at_sec": round(curr["start"], 1),
                "question_duration": round(curr_dur, 1),
                "answer_duration": round(nxt_dur, 1),
                "student_speaker": curr["speaker"],
            })

    # Count student interventions (any non-teacher segment > 2 seconds)
    student_interventions = [
        seg for seg in diarization_segments
        if seg["speaker"] != teacher_id and (seg["end"] - seg["start"]) > 2
    ]

    return {
        "available": True,
        "teacher_speaker_id": teacher_id,
        "teacher_pct": round(teacher_time / total_time * 100, 1),
        "student_count": len(student_speakers),
        "student_pct": round(student_time / total_time * 100, 1),
        "total_student_interventions": len(student_interventions),
        "qa_moments_detected": len(qa_moments),
        "qa_moments": qa_moments[:20],  # Cap at 20 for prompt size
        "speaker_summary": {s: round(t / 60, 1) for s, t in sorted_speakers[:5]},
    }


def tag_transcript_with_speakers(
    transcript_text: str,
    diarization_segments: List[dict],
    whisper_segments: list,
    teacher_id: str,
) -> str:
    """
    Merge Whisper transcript with diarization to produce speaker-tagged text.
    Output: "[Teacher] So today we'll discuss...\n[Student] Can you explain...?\n[Teacher] Sure, so..."
    """
    if not diarization_segments or not whisper_segments:
        return transcript_text

    tagged_lines = []
    for wseg in whisper_segments:
        seg_start = wseg.get("start", 0)
        seg_end = wseg.get("end", seg_start + 1)
        seg_text = wseg.get("text", "").strip()
        if not seg_text:
            continue

        # Find which speaker owns the majority of this segment's time
        speaker_overlap = {}
        for dseg in diarization_segments:
            overlap_start = max(seg_start, dseg["start"])
            overlap_end = min(seg_end, dseg["end"])
            overlap = max(0, overlap_end - overlap_start)
            if overlap > 0:
                spk = dseg["speaker"]
                speaker_overlap[spk] = speaker_overlap.get(spk, 0) + overlap

        if speaker_overlap:
            dominant_speaker = max(speaker_overlap, key=speaker_overlap.get)
            label = "Teacher" if dominant_speaker == teacher_id else "Student"
        else:
            label = "Teacher"  # default assumption

        tagged_lines.append(f"[{label}] {seg_text}")

    return "\n".join(tagged_lines)


# ─────────────────────────────────────────────────────────────────────────────
# PREMIUM: KEYFRAME EXTRACTION FROM VIDEO
# ─────────────────────────────────────────────────────────────────────────────

def extract_keyframes(
    video_path: str,
    output_dir: str,
    interval_sec: int = 300,  # 1 frame per 5 minutes
) -> List[dict]:
    """
    Extract keyframes from video at regular intervals.
    Returns list of {"path": str, "timestamp_sec": float}
    """
    duration = _get_duration(video_path)
    if duration == 0:
        return []

    frames_dir = os.path.join(output_dir, "keyframes")
    os.makedirs(frames_dir, exist_ok=True)

    frames = []
    for t in range(0, int(duration), interval_sec):
        out_path = os.path.join(frames_dir, f"frame_{t:06d}.jpg")
        cmd = [
            "ffmpeg", "-i", video_path,
            "-ss", str(t),
            "-frames:v", "1",
            "-q:v", "5",        # JPEG quality (2=best, 31=worst, 5=good enough)
            "-y", out_path,
        ]
        result = subprocess.run(cmd, capture_output=True, timeout=30)
        if result.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            frames.append({"path": out_path, "timestamp_sec": t})

    logger.info(f"Extracted {len(frames)} keyframes from {duration/60:.0f}min video")
    return frames


async def analyze_keyframes_for_slides(frames: List[dict]) -> List[dict]:
    """
    Send keyframes to GPT-4o Vision to detect and OCR slide content.
    Returns list of {"timestamp_sec": float, "is_slide": bool, "slide_text": str}
    """
    import base64
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    results = []

    for frame in frames:
        with open(frame["path"], "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode()

        try:
            response = await client.chat.completions.create(
                model="gpt-4o",
                temperature=0.0,
                max_tokens=500,
                messages=[{
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Is this image a presentation slide, whiteboard, or document being displayed? "
                                "If YES: respond with JSON {\"is_slide\": true, \"slide_text\": \"<all readable text on the slide>\"}\n"
                                "If NO (e.g. just a person talking, a classroom, etc.): respond with JSON {\"is_slide\": false, \"slide_text\": \"\"}\n"
                                "Respond ONLY with JSON, no other text."
                            ),
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{img_b64}", "detail": "low"},
                        },
                    ],
                }],
            )

            raw = response.choices[0].message.content.strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]

            import json
            parsed = json.loads(raw)
            results.append({
                "timestamp_sec": frame["timestamp_sec"],
                "is_slide": parsed.get("is_slide", False),
                "slide_text": parsed.get("slide_text", ""),
            })

        except Exception as e:
            logger.warning(f"Keyframe analysis failed at {frame['timestamp_sec']}s: {e}")
            results.append({
                "timestamp_sec": frame["timestamp_sec"],
                "is_slide": False,
                "slide_text": "",
            })

    slides_found = sum(1 for r in results if r["is_slide"])
    logger.info(f"Keyframe analysis: {slides_found}/{len(results)} frames contain slides")
    return results


# ─────────────────────────────────────────────────────────────────────────────
# PACING METRICS (from Whisper word timestamps)
# ─────────────────────────────────────────────────────────────────────────────

def extract_pacing_metrics(segments: list, total_duration: float) -> dict:
    """Extract speech pacing data from Whisper word-level timestamps."""
    if not segments:
        return {}

    all_words = []
    for seg in segments:
        words = seg.get("words", [])
        for w in words:
            all_words.append({
                "word": w.get("word", "").strip(),
                "start": w.get("start", 0),
                "end": w.get("end", 0),
            })

    if not all_words:
        return {}

    total_words = len(all_words)
    duration_min = total_duration / 60 if total_duration > 0 else 1
    wpm = round(total_words / duration_min, 1)

    # Articulation rate ignores long silences. This is usually closer to the
    # perceived tempo of short voice notes than raw WPM over full file duration.
    speech_span_sec = 0.0
    active_speech_sec = 0.0
    median_word_duration = 0.0
    median_gap_sec = 0.0
    if all_words:
        import statistics
        speech_span_sec = max(0.01, all_words[-1]["end"] - all_words[0]["start"])
        word_durations = [
            max(0.01, w["end"] - w["start"])
            for w in all_words
            if w.get("end", 0) > w.get("start", 0)
        ]
        gaps_all = [
            max(0.0, all_words[i]["start"] - all_words[i - 1]["end"])
            for i in range(1, len(all_words))
        ]
        long_silence_sec = sum(g for g in gaps_all if g > 0.7)
        active_speech_sec = max(0.01, speech_span_sec - long_silence_sec)
        if word_durations:
            median_word_duration = round(statistics.median(word_durations), 3)
        if gaps_all:
            median_gap_sec = round(statistics.median(gaps_all), 3)
    articulation_wpm = round(total_words / max(active_speech_sec / 60, 0.01), 1)

    # Pauses > 1.5 seconds
    pauses = []
    for i in range(1, len(all_words)):
        gap = all_words[i]["start"] - all_words[i - 1]["end"]
        if gap > 1.5:
            pauses.append(round(gap, 1))

    # Filler words
    FILLERS = {
        "um", "uh", "uhm", "er", "ah", "like", "basically", "actually",
        "you know", "i mean", "sort of", "kind of", "right",
        "ecco", "cioè", "diciamo", "praticamente", "allora", "insomma",
        "tipo", "niente", "vabbè", "comunque",
    }
    filler_count = sum(1 for w in all_words if w["word"].lower().strip(".,!?") in FILLERS)
    filler_rate = round(filler_count / max(total_words, 1) * 100, 1)

    # Pace variability
    window_sec = 10
    windows = []
    for start in range(0, int(total_duration), window_sec):
        end = start + window_sec
        count = sum(1 for w in all_words if start <= w["start"] < end)
        windows.append(count)

    pace_variability = 0
    if len(windows) > 1:
        import statistics
        pace_variability = round(statistics.stdev(windows), 1)

    # Top fillers
    from collections import Counter
    filler_counts = Counter()
    for w in all_words:
        clean = w["word"].lower().strip(".,!?")
        if clean in FILLERS:
            filler_counts[clean] += 1
    top_fillers = [{"word": w, "count": c} for w, c in filler_counts.most_common(5)]

    return {
        "words_per_minute": wpm,
        "articulation_wpm": articulation_wpm,
        "speech_span_sec": round(speech_span_sec, 1),
        "active_speech_sec": round(active_speech_sec, 1),
        "median_word_duration_sec": median_word_duration,
        "median_gap_sec": median_gap_sec,
        "total_words": total_words,
        "pause_count": len(pauses),
        "avg_pause_sec": round(sum(pauses) / max(len(pauses), 1), 1),
        "longest_pause_sec": round(max(pauses), 1) if pauses else 0,
        "filler_count": filler_count,
        "filler_rate_pct": filler_rate,
        "pace_variability": pace_variability,
        "top_fillers": top_fillers,
        "words": all_words[:800],
    }


def analyze_voice_acoustics(audio_paths: list, max_files: int = 6, max_seconds: int = 20) -> dict:
    """
    Measure the speaker's acoustic fingerprint from uploaded clips.

    This captures traits that a text/persona prompt cannot: median F0, falling
    pitch contour, and spectral brightness. The TTS pipeline can then lightly
    bias generated audio toward the real voice trace instead of staying flat.
    """
    if not audio_paths:
        return {}

    try:
        import hashlib
        import librosa
        import numpy as np
    except Exception as e:
        logger.warning(f"Voice acoustic analysis unavailable: {e}")
        return {}

    unique_paths = []
    seen = set()
    for path in audio_paths:
        p = Path(path)
        if not p.exists() or p.stat().st_size <= 10_000:
            continue
        try:
            digest = hashlib.sha1(p.read_bytes()).hexdigest()
        except OSError:
            continue
        if digest in seen:
            continue
        seen.add(digest)
        unique_paths.append(p)
        if len(unique_paths) >= max_files:
            break

    clips = []
    all_f0 = []
    centroids = []
    rolloffs = []
    drops = []
    ranges = []
    lufs_values = []

    for path in unique_paths:
        try:
            y, sr = librosa.load(str(path), sr=16000, mono=True, duration=max_seconds)
            if y.size < sr:
                continue
            y, _ = librosa.effects.trim(y, top_db=35)
            if y.size < sr:
                continue

            f0 = librosa.yin(y, fmin=60, fmax=450, sr=sr, frame_length=1024, hop_length=256)
            f0 = f0[np.isfinite(f0)]
            f0 = f0[(f0 > 60) & (f0 < 450)]
            if f0.size < 6:
                continue

            median_f0 = float(np.median(f0))
            p10 = float(np.percentile(f0, 10))
            p90 = float(np.percentile(f0, 90))
            f0_st = 12 * np.log2(f0 / median_f0)
            third = max(1, f0_st.size // 3)
            contour_drop = float(np.median(f0_st[:third]) - np.median(f0_st[-third:]))
            f0_range = float(12 * np.log2(max(p90, p10 + 0.01) / max(p10, 0.01)))

            centroid = librosa.feature.spectral_centroid(y=y, sr=sr)[0]
            rolloff = librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.85)[0]
            centroid_med = float(np.median(centroid))
            rolloff_med = float(np.median(rolloff))
            loudness = measure_audio_loudness(str(path))
            if loudness.get("integrated_lufs") is not None:
                lufs_values.append(loudness["integrated_lufs"])

            clip = {
                "source": path.name,
                "median_f0_hz": round(median_f0, 1),
                "f0_p10_hz": round(p10, 1),
                "f0_p90_hz": round(p90, 1),
                "falling_contour_drop_st": round(contour_drop, 2),
                "f0_range_st": round(f0_range, 2),
                "spectral_centroid_hz": round(centroid_med, 1),
                "spectral_rolloff85_hz": round(rolloff_med, 1),
            }
            if loudness:
                clip["loudness"] = loudness
            clips.append(clip)
            all_f0.extend(f0.tolist())
            centroids.append(centroid_med)
            rolloffs.append(rolloff_med)
            drops.append(contour_drop)
            ranges.append(f0_range)
        except Exception as e:
            logger.warning(f"Voice acoustic analysis skipped {path}: {e}")

    if not clips or not all_f0:
        return {}

    median_f0 = float(np.median(np.array(all_f0)))
    f0_p10 = float(np.percentile(np.array(all_f0), 10))
    f0_p90 = float(np.percentile(np.array(all_f0), 90))
    centroid = float(np.median(np.array(centroids)))
    rolloff = float(np.median(np.array(rolloffs)))
    contour_drop = float(np.median(np.array(drops)))
    f0_range = float(np.median(np.array(ranges)))
    target_lufs = float(np.median(np.array(lufs_values))) if lufs_values else -20.0

    # Bright voices get a small shelf lift; low-pitched voices are explicitly
    # biased downward because Fish can otherwise sound too high/formant-light.
    # Keep this modest: too much high shelf turns Fish's clone roughness into
    # a "sore throat" texture instead of a cleaner sharp voice.
    high_shelf_gain = max(0.0, min(0.8, (centroid - 850.0) / 320.0))
    contour_strength = max(0.0, min(1.0, contour_drop / 1.2))
    pitch_shift = 0.0
    if median_f0 < 145:
        pitch_shift = -max(0.0, min(0.65, (145.0 - median_f0) / 70.0))
    else:
        pitch_shift = max(0.0, min(0.35, (median_f0 - 145.0) / 160.0))

    return {
        "samples_analyzed": len(clips),
        "median_f0_hz": round(median_f0, 1),
        "f0_p10_hz": round(f0_p10, 1),
        "f0_p90_hz": round(f0_p90, 1),
        "median_f0_range_st": round(f0_range, 2),
        "falling_contour_drop_st": round(contour_drop, 2),
        "falling_contour_ratio": round(sum(1 for d in drops if d > 0.35) / len(drops), 2),
        "spectral_centroid_hz": round(centroid, 1),
        "spectral_rolloff85_hz": round(rolloff, 1),
        "recommended_high_shelf_db": round(high_shelf_gain, 2),
        "recommended_contour_strength": round(contour_strength, 2),
        "recommended_pitch_shift_st": round(pitch_shift, 2),
        "target_lufs": round(max(-24.0, min(-18.5, target_lufs)), 2),
        "clips": clips,
    }


def _ffmpeg_filter_bytes(audio_bytes: bytes, audio_filter: str, output_format: str = "mp3") -> bytes:
    import tempfile as _tmp

    src = _tmp.NamedTemporaryFile(suffix=".mp3", delete=False)
    src.write(audio_bytes)
    src.close()
    out_path = src.name.replace(".mp3", f"_filtered.{output_format}")
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", src.name, "-af", audio_filter, "-b:a", "128k", out_path],
            capture_output=True,
            timeout=45,
        )
        if result.returncode == 0 and os.path.exists(out_path):
            with open(out_path, "rb") as f:
                return f.read()
        logger.warning("ffmpeg audio trace filter failed: %s", result.stderr.decode(errors="replace")[-500:])
    except Exception as e:
        logger.warning(f"ffmpeg audio trace filter error: {e}")
    finally:
        for path in (src.name, out_path):
            try:
                os.unlink(path)
            except OSError:
                pass
    return audio_bytes


def _measure_audio_bytes(audio_bytes: bytes, suffix: str = ".mp3") -> dict:
    import tempfile as _tmp

    src = _tmp.NamedTemporaryFile(suffix=suffix, delete=False)
    src.write(audio_bytes)
    src.close()
    try:
        return measure_audio_loudness(src.name)
    finally:
        try:
            os.unlink(src.name)
        except OSError:
            pass


def _rubberband_pitch_segment(segment, semitones: float):
    if abs(semitones) < 0.03 or len(segment) < 120:
        return segment

    import tempfile as _tmp
    from pydub import AudioSegment

    pitch = 2.0 ** (semitones / 12.0)
    src = _tmp.NamedTemporaryFile(suffix=".wav", delete=False)
    out_path = src.name.replace(".wav", "_pitch.wav")
    src.close()
    try:
        segment.export(src.name, format="wav")
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", src.name, "-af", f"rubberband=pitch={pitch:.5f}", out_path],
            capture_output=True,
            timeout=30,
        )
        if result.returncode == 0 and os.path.exists(out_path):
            return AudioSegment.from_file(out_path, format="wav")
        logger.warning("rubberband pitch failed: %s", result.stderr.decode(errors="replace")[-300:])
    except Exception as e:
        logger.warning(f"rubberband pitch error: {e}")
    finally:
        for path in (src.name, out_path):
            try:
                os.unlink(path)
            except OSError:
                pass
    return segment


def apply_voice_trace_audio(
    audio_bytes: bytes,
    voice_acoustics: dict = None,
    *,
    strength: float = 1.0,
    output_format: str = "mp3",
) -> bytes:
    """
    Lightly match generated speech to the measured source-voice trace.

    Effects are intentionally conservative:
      - tiny high shelf / EQ lift for sharper voices
      - global pitch bias toward the measured source F0
      - three-zone pitch contour so utterances fall without starting too high
    """
    if not voice_acoustics:
        return audio_bytes

    try:
        from pydub import AudioSegment
        import io
    except Exception as e:
        logger.warning(f"voice trace unavailable: {e}")
        return audio_bytes

    strength = max(0.0, min(1.5, float(strength or 1.0)))
    shelf_db = max(0.0, min(0.8, float(voice_acoustics.get("recommended_high_shelf_db") or 0.0) * strength))
    contour = max(0.0, min(1.0, float(voice_acoustics.get("recommended_contour_strength") or 0.0) * strength))
    global_pitch = max(-0.8, min(0.45, float(voice_acoustics.get("recommended_pitch_shift_st") or 0.0) * strength))

    try:
        audio = AudioSegment.from_file(io.BytesIO(audio_bytes), format="mp3")
    except Exception as e:
        logger.warning(f"voice trace load failed: {e}")
        return audio_bytes

    if len(audio) > 900 and (contour > 0.12 or abs(global_pitch) > 0.03):
        part = len(audio) // 3
        segments = [audio[:part], audio[part:2 * part], audio[2 * part:]]
        # Preserve low male pitch overall; create the missing up-to-down behavior
        # without the initial upward bump that made this voice sound too high.
        shifts = [
            global_pitch + 0.04 * contour,
            global_pitch - 0.12 * contour,
            global_pitch - 0.32 * contour,
        ]
        shaped = AudioSegment.empty()
        for idx, segment in enumerate(segments):
            shifted = _rubberband_pitch_segment(segment, shifts[idx])
            shaped = shifted if len(shaped) == 0 else shaped.append(shifted, crossfade=min(18, len(shifted) // 8))
        buf = io.BytesIO()
        try:
            shaped.export(buf, format=output_format, bitrate="128k")
            audio_bytes = buf.getvalue()
        except Exception as e:
            logger.warning(f"voice contour export failed: {e}")

    filters = []
    if os.environ.get("VOICE_TRACE_CLEANUP", "1").lower() not in {"0", "false", "no", "off"}:
        filters.extend([
            "highpass=f=65",
            "afftdn=nr=5:nf=-56:tn=1:ad=0.45",
            "deesser=i=0.16:m=0.32:f=0.55",
            "equalizer=f=620:t=q:w=1.25:g=-0.75",
            "equalizer=f=1500:t=q:w=1.15:g=-0.35",
            "lowpass=f=12500",
        ])
    if shelf_db > 0.25:
        filters.append(f"highshelf=f=3100:g={shelf_db:.2f}:w=0.75")
        filters.append(f"equalizer=f=4600:t=q:w=1.15:g={min(0.65, shelf_db * 0.28):.2f}")
    if filters:
        audio_bytes = _ffmpeg_filter_bytes(audio_bytes, ",".join(filters), output_format=output_format)

    # Match the source clips' conversational loudness. Fish often returns hot,
    # forward audio; turning it down after cleanup prevents the "megaphone" feel.
    loudness = _measure_audio_bytes(audio_bytes)
    target_lufs = float(voice_acoustics.get("target_lufs") or -20.0)
    target_lufs = max(-24.0, min(-18.5, target_lufs))
    current_lufs = loudness.get("integrated_lufs")
    if current_lufs is not None:
        gain_db = max(-8.0, min(3.0, target_lufs - current_lufs))
        if abs(gain_db) > 0.25:
            audio_bytes = _ffmpeg_filter_bytes(
                audio_bytes,
                f"volume={gain_db:.2f}dB,alimiter=limit=0.78",
                output_format=output_format,
            )

    return audio_bytes


def audio_acoustic_summary(audio_path: str) -> dict:
    """Small diagnostic summary for reference-vs-generated comparisons."""
    try:
        import librosa
        import numpy as np
        y, sr = librosa.load(str(audio_path), sr=16000, mono=True)
        if y.size == 0:
            return {}
        y, _ = librosa.effects.trim(y, top_db=35)
        f0 = librosa.yin(y, fmin=60, fmax=450, sr=sr, frame_length=1024, hop_length=256)
        f0 = f0[np.isfinite(f0)]
        f0 = f0[(f0 > 60) & (f0 < 450)]
        centroid = librosa.feature.spectral_centroid(y=y, sr=sr)[0]
        out = {
            "duration_sec": round(float(y.size / sr), 2),
            "spectral_centroid_hz": round(float(np.median(centroid)), 1),
        }
        if f0.size:
            f0_st = 12 * np.log2(f0 / np.median(f0))
            third = max(1, f0_st.size // 3)
            out.update({
                "median_f0_hz": round(float(np.median(f0)), 1),
                "f0_p10_hz": round(float(np.percentile(f0, 10)), 1),
                "f0_p90_hz": round(float(np.percentile(f0, 90)), 1),
                "falling_contour_drop_st": round(float(np.median(f0_st[:third]) - np.median(f0_st[-third:])), 2),
            })
        loudness = measure_audio_loudness(audio_path)
        if loudness:
            out["loudness"] = loudness
        return out
    except Exception as e:
        logger.warning(f"Audio acoustic summary failed for {audio_path}: {e}")
        return {}


# ─────────────────────────────────────────────────────────────────────────────
# SPEECH PERSONALITY EXTRACTION (Hume-inspired)
# Learns HOW the person speaks: cadence shifts, stuttering patterns,
# humor delivery style, sarcasm markers — from Whisper word timestamps.
# Run once during metabolize. Stored in profile["speech_personality"].
# Used later by the humanized TTS pipeline.
# ─────────────────────────────────────────────────────────────────────────────

def extract_cadence_patterns(segments: list, total_duration: float) -> dict:
    """
    Extract cadence variation patterns from Whisper word-level timestamps.
    Detects: speed-up/slow-down moments, stuttering, rhythm breaks.

    Returns dict with patterns the humanizer can replay during TTS.
    """
    if not segments:
        return {}

    all_words = []
    for seg in segments:
        for w in (seg.get("words") or []):
            word = w.get("word", "").strip()
            if word:
                all_words.append({
                    "word": word,
                    "start": w.get("start", 0),
                    "end": w.get("end", 0),
                    "duration": max(0.01, w.get("end", 0) - w.get("start", 0)),
                })

    if len(all_words) < 20:
        return {}

    # ── Stuttering detection ─────────────────────────────────────────────
    # A stutter = same word (or same first syllable) repeated within 0.8s
    stutters = []
    for i in range(1, len(all_words)):
        prev_w = all_words[i-1]["word"].lower().strip(".,!?")
        curr_w = all_words[i]["word"].lower().strip(".,!?")
        gap = all_words[i]["start"] - all_words[i-1]["end"]
        if gap < 0.8:
            # Exact repeat
            if prev_w == curr_w and len(prev_w) > 1:
                stutters.append({"word": curr_w, "gap_sec": round(gap, 2), "type": "repeat"})
            # Partial repeat (first 2+ chars match, short words)
            elif (len(prev_w) >= 2 and len(curr_w) >= 2
                  and prev_w[:2] == curr_w[:2] and prev_w != curr_w
                  and gap < 0.4):
                stutters.append({"word": f"{prev_w}-{curr_w}", "gap_sec": round(gap, 2), "type": "partial"})

    stutter_rate = round(len(stutters) / max(total_duration / 60, 1), 1)  # per minute

    # ── Cadence variation windows ────────────────────────────────────────
    # Measure WPM in sliding 5-second windows to detect speed-up/slow-down
    window_sec = 5
    cadence_windows = []
    for start in range(0, int(total_duration), window_sec):
        end = start + window_sec
        words_in_window = [w for w in all_words if start <= w["start"] < end]
        wpm = len(words_in_window) * (60 / window_sec)
        cadence_windows.append({"start": start, "wpm": round(wpm, 1)})

    if not cadence_windows:
        return {}

    avg_wpm = sum(c["wpm"] for c in cadence_windows) / len(cadence_windows)

    # Detect significant speed changes (>30% deviation from average)
    speed_shifts = []
    for i in range(1, len(cadence_windows)):
        prev_wpm = cadence_windows[i-1]["wpm"]
        curr_wpm = cadence_windows[i]["wpm"]
        if avg_wpm > 0:
            change_pct = (curr_wpm - prev_wpm) / avg_wpm * 100
            if abs(change_pct) > 30:
                speed_shifts.append({
                    "at_sec": cadence_windows[i]["start"],
                    "from_wpm": prev_wpm,
                    "to_wpm": curr_wpm,
                    "change_pct": round(change_pct, 1),
                    "direction": "faster" if change_pct > 0 else "slower",
                })

    # ── Characteristic pause patterns ────────────────────────────────────
    # Some speakers pause dramatically before key points, others speed through
    all_gaps = []
    for i in range(1, len(all_words)):
        gap = all_words[i]["start"] - all_words[i-1]["end"]
        if gap > 0.1:
            all_gaps.append(gap)

    if all_gaps:
        import statistics
        gap_median = statistics.median(all_gaps)
        gap_std = statistics.stdev(all_gaps) if len(all_gaps) > 1 else 0
        # Dramatic pauses = gaps > median + 2*std
        dramatic_threshold = gap_median + 2 * gap_std
        dramatic_pauses = [g for g in all_gaps if g > dramatic_threshold]
    else:
        gap_median = 0.2
        gap_std = 0
        dramatic_pauses = []

    return {
        "stutter_rate_per_min": stutter_rate,
        "stutter_examples": stutters[:10],
        "avg_wpm": round(avg_wpm, 1),
        "speed_shift_count": len(speed_shifts),
        "speed_shifts": speed_shifts[:15],
        "avg_gap_sec": round(gap_median, 3),
        "gap_variability": round(gap_std, 3),
        "dramatic_pause_count": len(dramatic_pauses),
        "dramatic_pause_avg_sec": round(sum(dramatic_pauses) / max(len(dramatic_pauses), 1), 2),
    }


async def extract_speech_personality(
    transcript_text: str,
    pacing_data: list = None,
    cadence_patterns: dict = None,
) -> dict:
    """
    Use GPT-4o to analyze the transcript for personality traits that affect HOW
    the person speaks — humor style, sarcasm level, emotional cadence patterns.

    This is the Hume-inspired layer: we don't just clone the voice (Fish does that),
    we learn the PERSONALITY of the voice — what makes them speed up, slow down,
    laugh, get sarcastic, stutter, pause dramatically.

    Returns a speech_personality dict stored in the profile, used during TTS.
    Run once during metabolize. Cost: 1 GPT-4o call (~$0.01-0.03).
    """
    import json as _json
    from openai import AsyncOpenAI

    client = AsyncOpenAI()

    # Build context about their measured speech patterns
    cadence_ctx = ""
    if cadence_patterns:
        cadence_ctx = (
            f"\nMEASURED SPEECH PATTERNS:"
            f"\n- Average speed: {cadence_patterns.get('avg_wpm', 'unknown')} words/min"
            f"\n- Stutter rate: {cadence_patterns.get('stutter_rate_per_min', 0)}/min"
            f"\n- Speed shifts detected: {cadence_patterns.get('speed_shift_count', 0)}"
            f"\n- Dramatic pauses: {cadence_patterns.get('dramatic_pause_count', 0)}"
            f"\n- Stutter examples: {cadence_patterns.get('stutter_examples', [])[:5]}"
        )

    pacing_ctx = ""
    if pacing_data:
        rates = [p.get("words_per_minute", 150) for p in pacing_data if p]
        fillers = []
        for p in pacing_data:
            for f in (p.get("top_fillers") or []):
                if isinstance(f, dict):
                    fillers.append(f.get("word", ""))
        pacing_ctx = (
            f"\nSPEAKING RATE: {sum(rates)/len(rates):.0f} wpm average"
            f"\nTOP FILLERS: {', '.join(fillers[:8])}"
        )

    # Truncate transcript to fit context
    excerpt = transcript_text[:8000]

    prompt = f"""Analyze this person's SPEAKING PERSONALITY from their transcript.
Focus on HOW they speak, not WHAT they say.

TRANSCRIPT (excerpt):
{excerpt}
{cadence_ctx}
{pacing_ctx}

Analyze and respond with JSON only:
{{
  "humor_style": {{
    "level": 0-10,
    "types": ["dry", "self-deprecating", "absurdist", "sarcastic", "wordplay", "observational", "none"],
    "delivery": "description of how they deliver humor — do they speed up? slow down? pause before punchline? deadpan? change pitch?",
    "frequency": "rare|occasional|frequent|constant",
    "humor_markers": ["phrases or patterns they use when being funny, e.g. 'diciamo...', 'come dire...', trailing off"]
  }},
  "sarcasm": {{
    "level": 0-10,
    "triggers": ["what topics or situations trigger their sarcasm"],
    "delivery": "how they deliver sarcasm — monotone? exaggerated? with a pause? with a specific phrase?"
  }},
  "cadence_personality": {{
    "baseline_energy": "low|medium|high",
    "speeds_up_when": ["excited about a concept", "listing examples", etc.],
    "slows_down_when": ["making an important point", "being sarcastic", etc.],
    "dramatic_pauser": true/false,
    "pause_before_key_points": true/false,
    "trailing_off_habit": true/false
  }},
  "stutter_personality": {{
    "frequency": "none|rare|occasional|frequent",
    "type": "nervous|thinking|emphasis|excitement",
    "typical_pattern": "description — e.g. 'repeats first word when excited', 'restarts sentences when correcting themselves'"
  }},
  "emotional_range": {{
    "expressiveness": 0-10,
    "when_passionate": "what happens to their voice when they care about the topic",
    "when_bored": "what happens when discussing routine material",
    "when_correcting": "how they sound when correcting someone"
  }},
  "signature_phrases": ["catchphrases, repeated expressions, verbal tics"]
}}"""

    try:
        resp = await client.chat.completions.create(
            model="gpt-4o",
            temperature=0.2,
            max_tokens=800,
            messages=[
                {"role": "system", "content": "You are a voice personality analyst. Respond only with valid JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = resp.choices[0].message.content.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
        return _json.loads(raw)
    except Exception as e:
        logger.warning(f"Speech personality extraction failed: {e}")
        return {
            "humor_style": {"level": 3, "types": ["none"], "delivery": "neutral", "frequency": "rare", "humor_markers": []},
            "sarcasm": {"level": 2, "triggers": [], "delivery": "neutral"},
            "cadence_personality": {"baseline_energy": "medium", "speeds_up_when": [], "slows_down_when": [], "dramatic_pauser": False, "pause_before_key_points": False, "trailing_off_habit": False},
            "stutter_personality": {"frequency": "none", "type": "thinking", "typical_pattern": "none detected"},
            "emotional_range": {"expressiveness": 5, "when_passionate": "slightly faster", "when_bored": "monotone", "when_correcting": "firm"},
            "signature_phrases": [],
        }


def humanize_audio(
    audio_bytes: bytes,
    emotion_tags: list,
    pacing_data: list = None,
    output_format: str = "mp3",
) -> bytes:
    """
    Gentle post-processing of Fish Audio TTS output.

    PHILOSOPHY:
      The cloned voice IS the voice. Fish Audio already sounds like the person.
      The speech director already enriched the text with fillers, pauses, humor markers.
      Fish Audio renders those text cues as natural speech variation.

      This function's only job is to add a SINGLE gentle prosodic coloring
      to the entire audio — one pitch offset + one rate adjustment — based on
      the DOMINANT emotion across the whole response.

      WE DO NOT SPLIT THE AUDIO INTO SEGMENTS.
      Splitting and reprocessing segments is what caused the "scene change" effect.
      All variation between sentences comes from the text layer (speech director)
      and Fish Audio's natural rendering of different text patterns.

    The processing is intentionally minimal:
      - One combined pitch+rate pass on the entire audio (~±0.15 semitones, ±2% rate)
      - Subtle overall volume adjustment
      - That's it. No splitting, no zones, no blending, no breath insertion.
    """
    try:
        from pydub import AudioSegment
    except ImportError:
        logger.warning("pydub not installed — returning unprocessed audio")
        return audio_bytes

    import io

    try:
        audio = AudioSegment.from_file(io.BytesIO(audio_bytes), format="mp3")
    except Exception as e:
        logger.warning(f"humanize_audio: failed to load audio: {e}")
        return audio_bytes

    # ── Compute dominant emotion from all tags ───────────────────────────────
    EMOTION_PARAMS = {
        "excited":    {"pitch":  0.12, "rate": 1.02, "vol":  0.4},
        "warm":       {"pitch":  0.08, "rate": 1.00, "vol":  0.2},
        "serious":    {"pitch": -0.15, "rate": 0.98, "vol":  0.0},
        "corrective": {"pitch": -0.10, "rate": 0.99, "vol":  0.3},
        "uncertain":  {"pitch": -0.08, "rate": 0.98, "vol": -0.2},
        "emphatic":   {"pitch":  0.10, "rate": 0.99, "vol":  0.5},
        "humorous":   {"pitch":  0.08, "rate": 1.01, "vol":  0.3},
        "sarcastic":  {"pitch": -0.12, "rate": 0.97, "vol":  0.0},
        "neutral":    {"pitch":  0.00, "rate": 1.00, "vol":  0.0},
    }

    CADENCE_RATE = {
        "normal": 1.00, "slow_down": 0.96, "speed_up": 1.03,
        "dramatic_pause": 0.98, "deadpan": 0.99, "trailing_off": 0.97,
    }

    if not emotion_tags:
        return audio_bytes

    # Weighted average across all tags
    total_weight = 0
    avg_pitch = 0.0
    avg_rate = 0.0
    avg_vol = 0.0

    for tag in emotion_tags:
        emotion = tag.get("emotion", "neutral")
        intensity = max(0.0, min(1.0, tag.get("intensity", 0.5)))
        p = EMOTION_PARAMS.get(emotion, EMOTION_PARAMS["neutral"])

        weight = 0.3 + 0.7 * intensity
        avg_pitch += p["pitch"] * intensity * weight
        avg_rate  += p["rate"] * weight
        avg_vol   += p["vol"] * intensity * weight
        total_weight += weight

        cue = tag.get("cadence_cue", "normal")
        cue_rate = CADENCE_RATE.get(cue, 1.0)
        avg_rate += (cue_rate - 1.0) * weight

    if total_weight > 0:
        avg_pitch /= total_weight
        avg_rate  /= total_weight
        avg_vol   /= total_weight

    # Clamp to very conservative ranges
    MAX_PITCH = 0.20
    avg_pitch = max(-MAX_PITCH, min(MAX_PITCH, avg_pitch))
    avg_rate  = max(0.96, min(1.04, avg_rate))
    avg_vol   = max(-0.5, min(0.6, avg_vol))

    # ── Apply single prosody pass ────────────────────────────────────────────
    pitch_factor = 2.0 ** (avg_pitch / 12.0)
    combined_factor = pitch_factor * avg_rate

    if abs(combined_factor - 1.0) > 0.003:
        original_rate = audio.frame_rate
        warped_rate = int(original_rate * combined_factor)
        audio = audio._spawn(audio.raw_data, overrides={"frame_rate": warped_rate})
        audio = audio.set_frame_rate(original_rate)

    if abs(avg_vol) > 0.05:
        audio = audio + avg_vol

    # Export
    buf = io.BytesIO()
    try:
        audio.export(buf, format=output_format, bitrate="128k")
    except Exception as e:
        logger.warning(f"humanize_audio export failed: {e}")
        return audio_bytes
    return buf.getvalue()
