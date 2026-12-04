"""Small provider router for JSON planning calls."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from manga_agents.openai_client import chat_json
from manga_agents.planning_profile import provider_for_model


DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"


def normalize_model(model: str) -> str:
    m = (model or "").strip()
    if m in {"deepseek-chat", "deepseek-reasoner"}:
        return "deepseek-v4-pro"
    return m


def _read_config_yaml() -> str:
    cfg = Path(__file__).resolve().parent.parent / "configs" / "model_config.yaml"
    if cfg.is_file():
        try:
            return cfg.read_text(encoding="utf-8")
        except Exception:
            return ""
    return ""


def _config_key(name: str) -> str | None:
    txt = _read_config_yaml()
    if not txt:
        return None
    m = re.search(rf'{re.escape(name)}:\s*["\']([^"\']+)["\']', txt)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return None


def resolve_api_key(model: str, openai_api_key: str | None = None) -> str | None:
    import os

    provider = provider_for_model(model)
    if provider == "deepseek":
        return (os.getenv("DEEPSEEK_API_KEY") or _config_key("deepseek_api_key") or "").strip() or None
    if provider == "anthropic":
        return (os.getenv("ANTHROPIC_API_KEY") or _config_key("anthropic_api_key") or "").strip() or None
    return (openai_api_key or os.getenv("OPENAI_API_KEY") or _config_key("openai_api_key") or "").strip() or None


def _flatten_user(user: str | list[dict[str, Any]]) -> str:
    if isinstance(user, list):
        return "\n\n".join(
            str(block.get("text") or "")
            for block in user
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return str(user or "")


async def _call_deepseek(
    *,
    api_key: str,
    model: str,
    system: str,
    user: str,
    timeout_s: int,
    temperature: float,
    max_output_tokens: int | None,
) -> dict:
    import os

    thinking_enabled = (os.getenv("MANGA_DEEPSEEK_THINKING") or "1").strip().lower() not in {
        "0", "false", "off", "no"
    }
    effort = (os.getenv("MANGA_DEEPSEEK_THINKING_EFFORT") or "max").strip().lower()
    if effort not in {"high", "max"}:
        effort = "max"
    payload: dict[str, Any] = {
        "model": model,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if thinking_enabled:
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = effort
    else:
        payload["thinking"] = {"type": "disabled"}
        payload["temperature"] = temperature
    if max_output_tokens:
        payload["max_tokens"] = int(max_output_tokens)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        resp = await client.post(DEEPSEEK_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    out = json.loads(data["choices"][0]["message"]["content"] or "{}")
    if isinstance(out, dict):
        out["_usage"] = data.get("usage") or {}
        out["_model"] = model
        out["_provider"] = "deepseek"
        out["_thinking_effort"] = effort if thinking_enabled else "disabled"
    return out


async def _call_anthropic(
    *,
    api_key: str,
    model: str,
    system: str,
    user: str,
    timeout_s: int,
    max_output_tokens: int | None,
) -> dict:
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": int(max_output_tokens or 8192),
        "system": system,
        "messages": [{"role": "user", "content": [{"type": "text", "text": user}]}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        resp = await client.post(ANTHROPIC_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    raw = ""
    for part in data.get("content") or []:
        if part.get("type") == "text":
            raw += part.get("text") or ""
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        return json.loads(raw[start:end + 1])
    return {}


async def chat_json_any(
    *,
    model: str,
    system: str,
    user: str | list[dict[str, Any]],
    openai_api_key: str | None = None,
    timeout_s: int = 240,
    max_attempts: int = 5,
    temperature: float = 0.0,
    max_output_tokens: int | None = None,
    error_context: str = "",
) -> dict:
    model = normalize_model(model)
    provider = provider_for_model(model)
    key = resolve_api_key(model, openai_api_key)
    if not key:
        raise RuntimeError(f"no API key available for {provider} model {model}")
    user_text = _flatten_user(user)
    if provider == "deepseek":
        return await _call_deepseek(
            api_key=key,
            model=model,
            system=system,
            user=user_text,
            timeout_s=timeout_s,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )
    if provider == "anthropic":
        return await _call_anthropic(
            api_key=key,
            model=model,
            system=system,
            user=user_text,
            timeout_s=timeout_s,
            max_output_tokens=max_output_tokens,
        )
    return await chat_json(
        openai_api_key=key,
        system=system,
        user=user_text,
        model=model,
        timeout_s=timeout_s,
        max_attempts=max_attempts,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        error_context=error_context,
    )
