"""
voice_mirror/profile_store.py
==============================
Persistence layer for Voice Mirror profiles.
Each user can have multiple "profiles" (e.g. "My Lectures", "Conference Talks").
Each profile accumulates transcripts, a radar analysis, and persona memory.

Structure:
  data/voice_mirror/{user_id}/{profile_id}/
    ├── profile.json          ← radar scores, persona summary, metadata
    ├── transcripts/          ← raw Whisper transcripts (.txt)
    ├── chat_history.jsonl    ← Q&A log for persona refinement
    └── feedback.jsonl        ← user thumbs-up/down on persona answers
"""

import json
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional, List

PROFILES_ROOT = Path(__file__).resolve().parent.parent / "data" / "voice_mirror"


def _user_dir(user_id: str) -> Path:
    d = PROFILES_ROOT / user_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _profile_dir(user_id: str, profile_id: str) -> Path:
    d = _user_dir(user_id) / profile_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── Profile CRUD ──────────────────────────────────────────────────────────────

def create_profile(user_id: str, name: str) -> dict:
    """Create a new empty voice profile."""
    profile_id = str(uuid.uuid4())[:8]
    pdir = _profile_dir(user_id, profile_id)
    (pdir / "transcripts").mkdir(exist_ok=True)

    profile = {
        "profile_id": profile_id,
        "user_id": user_id,
        "name": name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "transcript_count": 0,
        "total_minutes": 0.0,
        # Radar scores (0-100 each, null until first analysis)
        "radar": None,
        # Persona summary — the compressed "personality card" used for chat
        "persona_summary": None,
        # Teaching style notes (freeform, from analysis)
        "style_notes": None,
        # Feedback stats
        "feedback_positive": 0,
        "feedback_negative": 0,
        # Avatar
        "photo_b64": None,
        "elevenlabs_voice_id": None,
        "openai_tts_voice": "onyx",
        "voice_style": "native",
        # Oral exam calibration
        "avg_exam_grade": None,      # User-provided: typical grade this professor gives (0-30)
        "strictness_score": None,    # AI-derived from transcript analysis (0-100)
    }
    _save_profile(user_id, profile_id, profile)
    return profile


def load_profile(user_id: str, profile_id: str) -> Optional[dict]:
    f = _profile_dir(user_id, profile_id) / "profile.json"
    if not f.exists():
        return None
    return json.loads(f.read_text(encoding="utf-8"))


def list_profiles(user_id: str) -> List[dict]:
    udir = _user_dir(user_id)
    profiles = []
    for d in sorted(udir.iterdir()):
        pf = d / "profile.json"
        if pf.exists():
            profiles.append(json.loads(pf.read_text(encoding="utf-8")))
    return profiles


def update_profile(user_id: str, profile_id: str, updates: dict):
    """Merge updates into profile.json."""
    profile = load_profile(user_id, profile_id)
    if not profile:
        return None
    profile.update(updates)
    profile["updated_at"] = datetime.now(timezone.utc).isoformat()
    _save_profile(user_id, profile_id, profile)
    return profile


def delete_profile(user_id: str, profile_id: str):
    import shutil
    pdir = _profile_dir(user_id, profile_id)
    if pdir.exists():
        shutil.rmtree(pdir)


def _save_profile(user_id: str, profile_id: str, data: dict):
    f = _profile_dir(user_id, profile_id) / "profile.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(f)


# ── Transcript storage ────────────────────────────────────────────────────────

def save_transcript(user_id: str, profile_id: str,
                    filename: str, text: str, duration_sec: float) -> str:
    """Save a transcript and return its ID."""
    tx_id = str(uuid.uuid4())[:8]
    tdir = _profile_dir(user_id, profile_id) / "transcripts"
    tdir.mkdir(exist_ok=True)

    meta = {
        "tx_id": tx_id,
        "original_filename": filename,
        "duration_sec": duration_sec,
        "word_count": len(text.split()),
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    (tdir / f"{tx_id}.txt").write_text(text, encoding="utf-8")
    (tdir / f"{tx_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")

    # Update profile counts
    profile = load_profile(user_id, profile_id)
    if profile:
        profile["transcript_count"] = profile.get("transcript_count", 0) + 1
        profile["total_minutes"] = round(
            profile.get("total_minutes", 0) + duration_sec / 60, 1
        )
        _save_profile(user_id, profile_id, profile)

    return tx_id


def load_all_transcripts(user_id: str, profile_id: str) -> str:
    """Concatenate all transcripts for analysis. Returns combined text."""
    tdir = _profile_dir(user_id, profile_id) / "transcripts"
    if not tdir.exists():
        return ""
    texts = []
    for f in sorted(tdir.glob("*.txt")):
        texts.append(f.read_text(encoding="utf-8"))
    return "\n\n---\n\n".join(texts)


# ── Chat history & feedback ───────────────────────────────────────────────────

# Valid modes — each gets its own history file so they never mix.
CHAT_MODES = {"freeform", "oral_exam", "explain_topic", "conversation"}

def _chat_file(user_id: str, profile_id: str, mode: str) -> Path:
    safe = mode if mode in CHAT_MODES else "freeform"
    return _profile_dir(user_id, profile_id) / f"chat_history_{safe}.jsonl"


def append_chat(user_id: str, profile_id: str, question: str, answer: str, mode: str = "freeform"):
    f = _chat_file(user_id, profile_id, mode)
    entry = {
        "question": question,
        "answer": answer,
        "mode": mode,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def load_chat_history(user_id: str, profile_id: str, last_n: int = 20, mode: str = "freeform") -> list:
    f = _chat_file(user_id, profile_id, mode)
    if not f.exists():
        return []
    lines = f.read_text(encoding="utf-8").strip().split("\n")
    return [json.loads(l) for l in lines[-last_n:] if l.strip()]


def clear_chat_history(user_id: str, profile_id: str, mode: str = "freeform"):
    """Delete the chat history file for a given mode. Voice clone is untouched."""
    f = _chat_file(user_id, profile_id, mode)
    if f.exists():
        f.unlink()


def record_feedback(user_id: str, profile_id: str,
                    question: str, answer: str, rating: str):
    """rating = 'positive' or 'negative'"""
    f = _profile_dir(user_id, profile_id) / "feedback.jsonl"
    entry = {
        "question": question,
        "answer": answer,
        "rating": rating,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")

    # Update counters
    profile = load_profile(user_id, profile_id)
    if profile:
        key = f"feedback_{rating}"
        profile[key] = profile.get(key, 0) + 1
        _save_profile(user_id, profile_id, profile)


def load_feedback(user_id: str, profile_id: str, last_n: int = 50) -> list:
    f = _profile_dir(user_id, profile_id) / "feedback.jsonl"
    if not f.exists():
        return []
    lines = f.read_text(encoding="utf-8").strip().split("\n")
    return [json.loads(l) for l in lines[-last_n:] if l.strip()]
