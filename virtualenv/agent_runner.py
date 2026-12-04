"""
Calls the appropriate LLM API for each agent's model choice.

Supports:
  - OpenAI:    gpt-4o-mini, gpt-4o
  - Google:    gemini-3.5-flash-lite, gemini-2.5-pro
"""

from __future__ import annotations

import json
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)


# ── Model routing ─────────────────────────────────────────────────────────────

MODEL_MAP = {
    # OpenAI
    "gpt-4o-mini":       {"provider": "openai",    "model": "gpt-4o-mini"},
    "gpt-4o":            {"provider": "openai",    "model": "gpt-4o"},
    # Google Gemini
    # Gemini 2.0 Flash was shut down; Flash-Lite is the current low-cost
    # Google replacement for this simulation workload.
    "gemini-3.5-flash-lite": {"provider": "google", "model": "gemini-3.5-flash-lite"},
    "gemini-2.5-pro":    {"provider": "google",    "model": "gemini-2.5-pro"},
}

DEFAULT_MODEL = "gpt-4o-mini"


# ── Provider clients (lazy-initialised) ───────────────────────────────────────

_openai_client = None
_google_client = None


def _get_openai():
    global _openai_client
    if _openai_client is None:
        from openai import OpenAI
        _openai_client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    return _openai_client


def _get_google():
    global _google_client
    if _google_client is None:
        from google import genai
        _google_client = genai.Client(api_key=os.environ.get("GOOGLE_API_KEY"))
    return _google_client


# ── Core call ─────────────────────────────────────────────────────────────────

async def call_agent_model(
    model_id: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 800,
    temperature: float = 0.7,
) -> dict:
    """
    Call the specified model and return the parsed JSON decision.

    Returns a dict with keys: reasoning, action, capital_change,
    status_update, message_to_others. Falls back to a safe default
    if the model response can't be parsed.
    """
    spec = MODEL_MAP.get(model_id, MODEL_MAP[DEFAULT_MODEL])
    provider = spec["provider"]
    model = spec["model"]

    try:
        if provider == "openai":
            raw = await _call_openai(model, system_prompt, user_prompt, max_tokens, temperature)
        elif provider == "google":
            raw = await _call_google(model, system_prompt, user_prompt, max_tokens, temperature)
        else:
            raw = '{"reasoning":"Unknown provider","action":"wait","capital_change":0}'

        return _parse_response(raw)

    except Exception as e:
        logger.error(f"Agent model call failed ({model_id}): {e}")
        return {
            "analysis": f"Model call failed: {e}",
            "action": "skip — model error",
            "capital_change": 0,
            "capital_breakdown": "",
            "risk_assessment": "",
            "competitive_position": "",
            "status_update": "error",
            "message_to_others": "",
            "formulas_used": "",
        }


# ── Provider-specific calls ───────────────────────────────────────────────────

async def _call_openai(
    model: str, system: str, user: str, max_tokens: int, temperature: float
) -> str:
    """Call OpenAI chat completions (sync client, run in thread for async compat)."""
    import asyncio
    client = _get_openai()

    def _sync():
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
            response_format={"type": "json_object"},
        )
        return resp.choices[0].message.content

    return await asyncio.to_thread(_sync)


async def _call_google(
    model: str, system: str, user: str, max_tokens: int, temperature: float
) -> str:
    """Call Google Gemini."""
    import asyncio
    from google.genai import types
    client = _get_google()

    async def _async():
        response = await client.aio.models.generate_content(
            model=model,
            contents=user,
            config=types.GenerateContentConfig(
                system_instruction=system,
                max_output_tokens=max_tokens,
                temperature=temperature,
                response_mime_type="application/json",
            ),
        )
        return response.text

    return await _async()


# ── Response parsing ──────────────────────────────────────────────────────────

def _parse_response(raw: str) -> dict:
    """
    Extract the JSON decision from a model response.
    Handles markdown fences, trailing text, etc.
    """
    text = raw.strip()

    # Strip markdown code fences
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]  # remove first line
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()

    # Try direct parse
    try:
        obj = json.loads(text)
        return _normalise(obj)
    except json.JSONDecodeError:
        pass

    # Try to find a JSON object in the text
    start = text.find("{")
    end = text.rfind("}") + 1
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end])
            return _normalise(obj)
        except json.JSONDecodeError:
            pass

    # Fallback
    return {
        "analysis": "Could not parse model response",
        "action": text[:200] if text else "no response",
        "capital_change": 0,
        "capital_breakdown": "",
        "risk_assessment": "",
        "competitive_position": "",
        "status_update": "",
        "message_to_others": "",
        "formulas_used": "",
    }


def _normalise(obj: dict) -> dict:
    """Ensure all expected keys exist with sensible defaults."""
    return {
        "analysis":          str(obj.get("analysis", obj.get("reasoning", ""))),
        "action":            str(obj.get("action", "wait")),
        "capital_change":    float(obj.get("capital_change", 0)),
        "capital_breakdown": str(obj.get("capital_breakdown", "")),
        "risk_assessment":   str(obj.get("risk_assessment", "")),
        "competitive_position": str(obj.get("competitive_position", "")),
        "status_update":     str(obj.get("status_update", "")),
        "message_to_others": str(obj.get("message_to_others", "")),
        "formulas_used":     str(obj.get("formulas_used", "")),
    }
