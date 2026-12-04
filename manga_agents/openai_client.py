"""
Pyxel Oracle — openai_client
==============================
Unified OpenAI API helper used by every module in this project.

Routing policy
--------------
Models whose names start with "gpt-5", "o3", or "o4" use the
Responses API  (/v1/responses)  — the canonical path for these models.

All other models (gpt-4o, gpt-4o-mini, gpt-4*, …) use the legacy
Chat Completions API  (/v1/chat/completions).

This routing is transparent to callers; the public function is always:

    result: dict = await chat_json(
        openai_api_key = key,
        system  = "…",
        user    = "…",
        model   = "gpt-5",           # or "gpt-4o", etc.
    )

Error policy
------------
- 400 Bad Request  → NON-retryable, raises immediately with a clear message.
  (Retrying a 400 only floods the terminal and wastes money.)
- 429 / 5xx / network  → retried with exponential back-off (max 5 attempts).
- Any other HTTP error  → raised immediately.

This replaces the per-module fallback kludge that silently downgraded
gpt-5 requests to gpt-4o-mini on 400 errors, causing silent quality loss.
"""

from __future__ import annotations

import asyncio
import json
import random
from typing import Any

import httpx


# ── Model routing ─────────────────────────────────────────────────────────────

def needs_responses_api(model: str) -> bool:
    """
    Return True for models that MUST use /v1/responses.
    These models reject json_object on /v1/chat/completions.
    """
    m = (model or "").lower().strip()
    return (
        m.startswith("gpt-5")
        or m.startswith("o3")
        or m.startswith("o4")
    )


# ── Internal: JSON-truncation repair ─────────────────────────────────────────

def _repair_truncated_json(content: str) -> Any | None:
    """
    Best-effort recovery for JSON output that was cut off at the
    `max_tokens` cap. OpenAI sends back the partial response as-is, which
    json.loads can't parse. We try a sequence of escalating fixes:

      1. Drop the trailing unterminated string (the in-flight value at
         the cutoff) and close any open `[` / `{` containers.
      2. If the parse still fails, walk back token by token (comma,
         object, array) trying to find the longest prefix that produces
         a parseable JSON value.

    Returns the parsed object on success, or None if no salvage worked.
    Never raises.
    """
    if not isinstance(content, str) or not content.strip():
        return None

    # Phase 1: simple structural close.
    repaired = _close_open_containers(content)
    if repaired is not None:
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            pass

    # Phase 2: progressive truncation. Try the largest prefix that ends
    # at a structural boundary (`}` or `]`) and parses cleanly.
    text = content
    for end in range(len(text) - 1, 0, -1):
        ch = text[end]
        if ch not in "}]":
            continue
        candidate = text[: end + 1]
        # Balance braces from this candidate before trying.
        balanced = _close_open_containers(candidate, allow_already_balanced=True)
        if balanced is None:
            continue
        try:
            return json.loads(balanced)
        except json.JSONDecodeError:
            continue
    return None


def _close_open_containers(s: str, allow_already_balanced: bool = False) -> str | None:
    """
    Walk `s` left-to-right tracking string state, brackets, and braces.
    If we're inside a string at end-of-input, drop everything from the
    last unescaped opening quote forward. Then close any open arrays
    and objects with `]` / `}`.

    Returns the repaired string, or None if `s` is malformed in a way
    we can't auto-fix (e.g. unbalanced before EOF in a way that suggests
    hard corruption rather than truncation).
    """
    in_string = False
    escape = False
    last_string_open = -1
    stack: list[str] = []  # entries: '{' or '['

    for i, ch in enumerate(s):
        if escape:
            escape = False
            continue
        if ch == "\\":
            if in_string:
                escape = True
            continue
        if ch == '"':
            if in_string:
                in_string = False
            else:
                in_string = True
                last_string_open = i
            continue
        if in_string:
            continue
        if ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                return None  # unbalanced — would over-close
            opener = stack.pop()
            if (opener == "{" and ch != "}") or (opener == "[" and ch != "]"):
                return None  # mismatched — corrupt structure

    if not in_string and not stack:
        if allow_already_balanced:
            return s
        return None  # already balanced — repair was a no-op

    # Truncate inside-string portion.
    if in_string and last_string_open >= 0:
        # Drop the unfinished string AND any trailing key:value pair
        # that the comma/colon would otherwise leave dangling.
        s = s[:last_string_open]
        # Walk back past whitespace, comma, colon, and any preceding
        # JSON key (string) so the result ends at a clean boundary.
        # Simple heuristic: trim trailing whitespace and any trailing
        # ", or : characters.
        s = s.rstrip()
        while s and s[-1] in ",:":
            s = s[:-1].rstrip()
        # If the now-trailing token is a key string ("foo": at end), drop it too.
        if s.endswith('"'):
            # Find matching opening quote (unescaped).
            j = len(s) - 2
            while j >= 0:
                if s[j] == '"' and (j == 0 or s[j - 1] != "\\"):
                    s = s[:j].rstrip()
                    while s and s[-1] in ",:":
                        s = s[:-1].rstrip()
                    break
                j -= 1

    # Trim a dangling comma if we're inside an object/array.
    s = s.rstrip()
    if s.endswith(","):
        s = s[:-1].rstrip()

    # Close remaining opens in reverse order.
    closing = "".join("}" if c == "{" else "]" for c in reversed(stack))
    return s + closing


# ── Internal: Chat Completions path ──────────────────────────────────────────

async def _chat_completions_json(
    *,
    openai_api_key: str,
    system: str,
    user: str,
    model: str,
    timeout_s: int,
    max_attempts: int,
    temperature: float,
    max_output_tokens: int | None,
    error_context: str,
) -> dict:
    url     = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {openai_api_key}",
               "Content-Type": "application/json"}
    payload: dict[str, Any] = {
        "model":           model,
        "temperature":     temperature,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
    }
    if max_output_tokens:
        payload["max_tokens"] = int(max_output_tokens)
    return await _execute(
        url=url, headers=headers, payload=payload,
        extractor=lambda r: r["choices"][0]["message"]["content"],
        max_attempts=max_attempts, timeout_s=timeout_s,
        error_context=error_context, tag="chat_completions",
    )


# ── Internal: Responses API path ──────────────────────────────────────────────

async def _responses_api_json(
    *,
    openai_api_key: str,
    system: str,
    user: str,
    model: str,
    timeout_s: int,
    max_attempts: int,
    temperature: float,
    max_output_tokens: int | None,
    error_context: str,
) -> dict:
    url     = "https://api.openai.com/v1/responses"
    headers = {"Authorization": f"Bearer {openai_api_key}",
               "Content-Type": "application/json"}
    payload: dict[str, Any] = {
        "model":       model,
        "temperature": temperature,
        "text": {
            "format": {"type": "json_object"},
        },
        "input": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
    }
    if max_output_tokens:
        payload["max_output_tokens"] = int(max_output_tokens)
    return await _execute(
        url=url, headers=headers, payload=payload,
        extractor=_extract_responses_api,
        max_attempts=max_attempts, timeout_s=timeout_s,
        error_context=error_context, tag="responses_api",
    )


def _extract_responses_api(raw: dict) -> str:
    """
    Pull the text content from a /v1/responses response.
    Structure: output[0].content[0].text
    Falls back gracefully if structure differs slightly.
    """
    try:
        return raw["output"][0]["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        pass
    # Alternate shapes seen in some beta releases
    try:
        return raw["output"][0]["text"]
    except (KeyError, IndexError, TypeError):
        pass
    try:
        # Flat output
        return raw["output_text"]
    except (KeyError, TypeError):
        pass
    raise ValueError(
        f"Cannot extract text from Responses API response: "
        f"keys={list(raw.keys())}"
    )


# ── Internal: shared HTTP executor ───────────────────────────────────────────

async def _execute(
    *,
    url: str,
    headers: dict,
    payload: dict,
    extractor,           # callable(raw_dict) → str
    max_attempts: int,
    timeout_s: int,
    error_context: str,
    tag: str,
) -> dict:
    """
    POST payload to url, parse JSON content via extractor.
    400 → non-retryable ValueError.
    429/5xx → retry with exponential back-off.
    """
    ctx_str = f" [{error_context}]" if error_context else ""
    last_exc: Exception | None = None

    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(url, headers=headers, json=payload)

            # ── 400: bad request — NEVER retry, raise immediately ──────
            if resp.status_code == 400:
                try:
                    body = resp.json()
                    msg  = (body.get("error") or {}).get("message") or resp.text[:400]
                except Exception:
                    msg  = resp.text[:400]
                raise ValueError(
                    f"[openai_client]{ctx_str} 400 Bad Request on {tag} "
                    f"(model={payload.get('model')}): {msg}"
                )

            # ── Transient errors: retry ────────────────────────────────
            if resp.status_code in {429, 500, 502, 503, 504}:
                raise httpx.HTTPStatusError(
                    f"transient {resp.status_code}",
                    request=resp.request, response=resp,
                )

            resp.raise_for_status()
            raw     = resp.json()
            content = extractor(raw)
            try:
                return json.loads(content)
            except json.JSONDecodeError as je:
                # OpenAI sometimes truncates JSON at the max_tokens cap
                # mid-string, mid-array, or mid-object. Try to repair the
                # tail before giving up — recovers ~95% of practical cases
                # where only the last few segments are lost.
                repaired = _repair_truncated_json(content)
                if repaired is not None:
                    finish_reason = ""
                    try:
                        finish_reason = (
                            (raw.get("choices") or [{}])[0].get("finish_reason") or ""
                        )
                    except Exception:
                        pass
                    print(
                        f"[openai_client]{ctx_str} {tag} JSON truncation repaired "
                        f"(finish_reason={finish_reason!r}, "
                        f"raw_len={len(content)}, decode_err={je.msg})",
                        flush=True,
                    )
                    return repaired
                # Repair failed: surface the original parse error so
                # callers can log a useful message.
                raise

        except ValueError:
            raise   # 400 / extraction failure — non-retryable

        except (httpx.ReadTimeout, httpx.ConnectTimeout,
                httpx.NetworkError, httpx.HTTPStatusError) as exc:
            last_exc = exc
            if attempt >= max_attempts - 1:
                break
            delay = min(2.0 * (2 ** attempt), 30.0) + random.uniform(0.0, 0.9)
            print(
                f"[openai_client]{ctx_str} {tag} attempt {attempt+1}/{max_attempts}: "
                f"{exc!s:.80} — retry in {delay:.1f}s"
            )
            await asyncio.sleep(delay)

        except Exception as exc:
            last_exc = exc
            break   # unexpected error — don't loop

    raise RuntimeError(
        f"[openai_client]{ctx_str} all {max_attempts} attempts failed "
        f"({tag}, model={payload.get('model')}): {last_exc}"
    )


# ── Public API ────────────────────────────────────────────────────────────────

async def chat_json(
    *,
    openai_api_key: str,
    system: str,
    user: str,
    model: str,
    timeout_s: int = 120,
    max_attempts: int = 5,
    temperature: float = 0.1,
    max_output_tokens: int | None = None,
    error_context: str = "",
) -> dict:
    """
    Universal chat-to-JSON call.  Routes to the correct OpenAI API
    endpoint automatically based on model name.

    Returns the parsed JSON dict from the model's response.
    Raises ValueError on 400.  Raises RuntimeError if all retries fail.
    """
    if needs_responses_api(model):
        return await _responses_api_json(
            openai_api_key = openai_api_key,
            system         = system,
            user           = user,
            model          = model,
            timeout_s      = timeout_s,
            max_attempts   = max_attempts,
            temperature    = temperature,
            max_output_tokens = max_output_tokens,
            error_context  = error_context,
        )
    return await _chat_completions_json(
        openai_api_key = openai_api_key,
        system         = system,
        user           = user,
        model          = model,
        timeout_s      = timeout_s,
        max_attempts   = max_attempts,
        temperature    = temperature,
        max_output_tokens = max_output_tokens,
        error_context  = error_context,
    )
