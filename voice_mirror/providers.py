"""
voice_mirror/providers.py
===========================
Unified provider router for Voice Mirror.
Abstracts away which API handles which task. Configurable per-tier.

TRANSCRIPTION PROVIDERS:
  openai_whisper:   $0.006/min, no diarization, word timestamps
  assemblyai:       $0.0025/min base, +$0.00033/min diarization, word timestamps, speaker labels

LLM PROVIDERS (for analysis + chat):
  openai_gpt4o:     $2.50/$10 per 1M tokens — best quality, most expensive
  openai_gpt4o_mini:$0.15/$0.60 per 1M tokens — good enough for analysis
  gemini_flash:     $0.50/$3 per 1M tokens — cheapest for structured analysis
  openrouter:       Routes to any model via OpenRouter API (unified billing)

RECOMMENDED CONFIG:
  budget:   No transcription (text only), gemini_flash for analysis
  standard: assemblyai (with diarization), gemini_flash for analysis, gpt4o for chat
  premium:  assemblyai (with diarization), gpt4o for analysis + chat + keyframes
"""

import os
import json
import logging
from typing import Optional

logger = logging.getLogger("voice_mirror.providers")


# ─────────────────────────────────────────────────────────────────────────────
# PROVIDER CONFIG — edit these or override via env vars
# ─────────────────────────────────────────────────────────────────────────────

PROVIDER_CONFIG = {
    # Transcription
    "transcription": {
        "budget": None,  # text only
        "standard": os.environ.get("MIRROR_TRANSCRIPTION_PROVIDER", "assemblyai"),
        "premium": os.environ.get("MIRROR_TRANSCRIPTION_PROVIDER", "assemblyai"),
    },
    # LLM for radar scoring + persona extraction (needs good JSON output)
    "analysis": {
        "budget": os.environ.get("MIRROR_ANALYSIS_PROVIDER", "gemini_flash"),
        "standard": os.environ.get("MIRROR_ANALYSIS_PROVIDER", "gemini_flash"),
        "premium": os.environ.get("MIRROR_ANALYSIS_PROVIDER", "openai_gpt4o"),
    },
    # LLM for persona chat (needs personality/creativity)
    "chat": {
        "budget": os.environ.get("MIRROR_CHAT_PROVIDER", "gemini_flash"),
        "standard": os.environ.get("MIRROR_CHAT_PROVIDER", "openai_gpt4o"),
        "premium": os.environ.get("MIRROR_CHAT_PROVIDER", "openai_gpt4o"),
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# ASSEMBLYAI TRANSCRIPTION
# ─────────────────────────────────────────────────────────────────────────────

async def transcribe_assemblyai(
    audio_path: str,
    with_diarization: bool = True,
    with_word_timestamps: bool = True,
) -> dict:
    """
    Transcribe via AssemblyAI. Returns:
    {
        "text": str,
        "words": [{"word": str, "start": float, "end": float, "speaker": str|None}],
        "utterances": [{"speaker": str, "text": str, "start": float, "end": float}],
        "duration_sec": float,
    }
    """
    import httpx

    api_key = os.environ.get("ASSEMBLYAI_API_KEY", "")
    if not api_key:
        raise ValueError("ASSEMBLYAI_API_KEY not set")

    base_url = "https://api.assemblyai.com/v2"
    headers = {"authorization": api_key, "content-type": "application/json"}

    # Step 1: Upload the file
    async with httpx.AsyncClient(timeout=300) as client:
        with open(audio_path, "rb") as f:
            upload_resp = await client.post(
                f"{base_url}/upload",
                headers={"authorization": api_key},
                content=f.read(),
            )
        upload_resp.raise_for_status()
        audio_url = upload_resp.json()["upload_url"]

        # Step 2: Request transcription
        transcript_req = {
            "audio_url": audio_url,
            "speaker_labels": with_diarization,
            "word_boost": [],
            "language_detection": True,
        }

        create_resp = await client.post(
            f"{base_url}/transcript",
            headers=headers,
            json=transcript_req,
        )
        create_resp.raise_for_status()
        transcript_id = create_resp.json()["id"]

        # Step 3: Poll until complete
        import asyncio
        while True:
            poll_resp = await client.get(
                f"{base_url}/transcript/{transcript_id}",
                headers=headers,
            )
            poll_resp.raise_for_status()
            data = poll_resp.json()

            if data["status"] == "completed":
                break
            elif data["status"] == "error":
                raise RuntimeError(f"AssemblyAI error: {data.get('error', 'unknown')}")

            await asyncio.sleep(3)

    # Step 4: Parse results
    words = []
    if data.get("words"):
        for w in data["words"]:
            words.append({
                "word": w.get("text", ""),
                "start": w.get("start", 0) / 1000.0,  # ms → sec
                "end": w.get("end", 0) / 1000.0,
                "speaker": w.get("speaker", None),
                "confidence": w.get("confidence", 0),
            })

    utterances = []
    if data.get("utterances"):
        for u in data["utterances"]:
            utterances.append({
                "speaker": u.get("speaker", "?"),
                "text": u.get("text", ""),
                "start": u.get("start", 0) / 1000.0,
                "end": u.get("end", 0) / 1000.0,
            })

    duration_sec = (data.get("audio_duration") or 0)

    # Build speaker-tagged text
    if utterances:
        tagged_text = "\n".join(f"[{u['speaker']}] {u['text']}" for u in utterances)
    else:
        tagged_text = data.get("text", "")

    return {
        "text": data.get("text", ""),
        "tagged_text": tagged_text,
        "words": words,
        "utterances": utterances,
        "duration_sec": duration_sec,
        "language": data.get("language_code", ""),
    }


# ─────────────────────────────────────────────────────────────────────────────
# OPENAI WHISPER TRANSCRIPTION (fallback)
# ─────────────────────────────────────────────────────────────────────────────

async def transcribe_whisper(audio_path: str) -> dict:
    """Transcribe via OpenAI Whisper. No diarization."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    with open(audio_path, "rb") as f:
        resp = await client.audio.transcriptions.create(
            model="whisper-1",
            file=f,
            response_format="verbose_json",
            timestamp_granularities=["word", "segment"],
        )

    words = []
    for seg in getattr(resp, "segments", []) or []:
        for w in seg.get("words", []):
            wd = dict(w) if isinstance(w, dict) else w.__dict__.copy()
            words.append({
                "word": wd.get("word", "").strip(),
                "start": wd.get("start", 0),
                "end": wd.get("end", 0),
                "speaker": None,
            })

    return {
        "text": resp.text,
        "tagged_text": resp.text,
        "words": words,
        "utterances": [],
        "duration_sec": getattr(resp, "duration", 0),
        "language": getattr(resp, "language", ""),
    }


# ─────────────────────────────────────────────────────────────────────────────
# LLM CALLS (analysis + chat)
# ─────────────────────────────────────────────────────────────────────────────

async def llm_call(
    system_prompt: str,
    user_content: str,
    provider: str = "openai_gpt4o",
    temperature: float = 0.3,
    max_tokens: int = 2000,
    messages: list = None,
) -> str:
    """
    Unified LLM call. Returns the raw text response.
    Provider options: openai_gpt4o, openai_gpt4o_mini, gemini_flash, openrouter
    """
    if provider.startswith("openai"):
        return await _llm_openai(system_prompt, user_content, provider, temperature, max_tokens, messages)
    elif provider == "gemini_flash":
        return await _llm_gemini(system_prompt, user_content, temperature, max_tokens, messages)
    elif provider == "openrouter":
        return await _llm_openrouter(system_prompt, user_content, temperature, max_tokens, messages)
    else:
        # Default to OpenAI
        return await _llm_openai(system_prompt, user_content, "openai_gpt4o", temperature, max_tokens, messages)


async def _llm_openai(system_prompt, user_content, provider, temperature, max_tokens, messages=None):
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    model_map = {
        "openai_gpt4o": "gpt-4o",
        "openai_gpt4o_mini": "gpt-4o-mini",
    }
    model = model_map.get(provider, "gpt-4o")

    if messages is None:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
    else:
        messages = [{"role": "system", "content": system_prompt}] + messages

    resp = await client.chat.completions.create(
        model=model, temperature=temperature, max_tokens=max_tokens, messages=messages,
    )
    return resp.choices[0].message.content.strip()


async def _llm_gemini(system_prompt, user_content, temperature, max_tokens, messages=None):
    """Call Google Gemini via their REST API."""
    import httpx

    api_key = os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        logger.warning("GOOGLE_API_KEY not set — falling back to OpenAI")
        return await _llm_openai(system_prompt, user_content, "openai_gpt4o_mini", temperature, max_tokens, messages)

    model = "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    # Build Gemini-format messages
    contents = []
    if messages:
        for m in messages:
            role = "user" if m["role"] == "user" else "model"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})
    else:
        contents.append({"role": "user", "parts": [{"text": user_content}]})

    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        },
    }

    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()

    # Extract text from response
    candidates = data.get("candidates", [])
    if candidates:
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts).strip()

    raise RuntimeError(f"Gemini returned no candidates: {data}")


async def _llm_openrouter(system_prompt, user_content, temperature, max_tokens, messages=None):
    """Call any model via OpenRouter's OpenAI-compatible API."""
    import httpx

    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        logger.warning("OPENROUTER_API_KEY not set — falling back to OpenAI")
        return await _llm_openai(system_prompt, user_content, "openai_gpt4o_mini", temperature, max_tokens, messages)

    model = os.environ.get("OPENROUTER_MODEL", "google/gemini-2.5-flash")

    if messages is None:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
    else:
        messages = [{"role": "system", "content": system_prompt}] + messages

    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()

    return data["choices"][0]["message"]["content"].strip()


# ─────────────────────────────────────────────────────────────────────────────
# COST TRACKING (per call)
# ─────────────────────────────────────────────────────────────────────────────

COST_TABLE = {
    "openai_whisper": {"per_min": 0.006},
    "assemblyai": {"per_min": 0.0025, "per_min_diarization": 0.00033},
    "openai_gpt4o": {"input_1m": 2.50, "output_1m": 10.00},
    "openai_gpt4o_mini": {"input_1m": 0.15, "output_1m": 0.60},
    "gemini_flash": {"input_1m": 0.50, "output_1m": 3.00},
}

def estimate_provider_cost(provider: str, duration_min: float = 0, input_tokens: int = 0, output_tokens: int = 0) -> float:
    """Estimate real API cost in dollars."""
    info = COST_TABLE.get(provider, {})
    cost = 0.0
    if "per_min" in info:
        cost += duration_min * info["per_min"]
        if "per_min_diarization" in info:
            cost += duration_min * info["per_min_diarization"]
    if "input_1m" in info:
        cost += (input_tokens / 1_000_000) * info["input_1m"]
    if "output_1m" in info:
        cost += (output_tokens / 1_000_000) * info["output_1m"]
    return round(cost, 4)
