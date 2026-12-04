"""
Pyxel Oracle — Dialogue Attributor (Phase 2)
===========================================
Replaces the Italian-only regex-based speaker inference in manga_planner.py
with a single Claude Sonnet 4.6 pass per chapter.

Rationale
---------
The existing regex at `manga_planner._infer_speaker_from_source` only returns
a speaker when exactly one candidate name is found within ±180 chars of the
quoted line, using a hard-coded Italian speech-verb list. It fails on:
  - ambiguous pronouns ("lei rispose", "he said" with 2+ male characters)
  - implicit speakers (dialogue with no speech tag)
  - dialogue split across panel boundaries
  - non-Italian / non-English text
  - sarcasm, reported speech, interior monologue

Strategy
--------
After the deterministic regex pipeline has done its best, ask Claude Sonnet
4.6 to attribute every dialogue line using the full chapter text + character
bible as context. Produce a `mini_mappings`-shaped dict that slots directly
into the existing `_resolve_remaining_unknown_speakers` hook, plus a
higher-confidence override pass for lines the regex got wrong.

Caching
-------
The character bible + chapter text are sent in a cache_control=ephemeral
block, so re-running attribution on the same chapter (e.g. after the user
edits a panel) hits Claude's prompt cache (~90% input token savings).

Env toggles
-----------
  MANGA_DIALOGUE_LLM        "1"/"true"/"on" → enabled (default on when
                            ANTHROPIC_API_KEY is set; off otherwise)
  MANGA_DIALOGUE_LLM_MODEL  override the model slug
                            (default: "gpt-5.4")
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

import httpx

from manga_agents.openai_client import chat_json


# ── Config ───────────────────────────────────────────────────────────────────
# Speaker attribution is quality-sensitive, especially for Italian scene flow,
# implicit speakers, and narrator/action sentences. Use the strong planning
# model by default; override with MANGA_DIALOGUE_LLM_MODEL for budget tests.
_DEFAULT_MODEL = "gpt-5.4"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_DEEPSEEK_URL  = "https://api.deepseek.com/chat/completions"
_OPENAI_URL    = "https://api.openai.com/v1/chat/completions"

# Maximum dialogue lines per LLM call. Long chapters are split into chunks so
# a single call's output stays bounded. Source text + bible are repeated per
# chunk (cached, so ~free after first hit).
_MAX_LINES_PER_CALL = 200

# Confidence thresholds
_OVERRIDE_THRESHOLD = 0.80   # if LLM ≥ this and disagrees with current → override
_FILL_THRESHOLD     = 0.55   # if current is empty/unknown and LLM ≥ this → fill

# Output response types mirror the current pipeline's dialog["type"] values
_VALID_TYPES = {"speech", "thought", "shout", "whisper", "narration"}


# ── Gating ───────────────────────────────────────────────────────────────────
def llm_dialogue_enabled(api_key: str | None = None) -> bool:
    key = _resolve_api_key(api_key) or ""
    if not key.strip():
        return False
    override = (os.getenv("MANGA_DIALOGUE_LLM") or "").strip().lower()
    if override in ("0", "false", "no", "off"):
        return False
    if override in ("1", "true", "yes", "on"):
        return True
    return True


def _resolve_model() -> str:
    return _normalize_deepseek_model(
        (os.getenv("MANGA_DIALOGUE_LLM_MODEL") or _DEFAULT_MODEL).strip()
    )


def _normalize_deepseek_model(model: str) -> str:
    """Use explicit V4 names instead of deprecated DeepSeek chat aliases."""
    m = (model or "").strip()
    if m in {"deepseek-chat", "deepseek-reasoner"}:
        return "deepseek-v4-pro"
    return m


def _read_config_yaml() -> str:
    try:
        from pathlib import Path
        cfg = Path(__file__).resolve().parent.parent / "configs" / "model_config.yaml"
        if cfg.is_file():
            return cfg.read_text(encoding="utf-8")
    except Exception:
        pass
    return ""


def _resolve_anthropic_key(api_key: str | None = None) -> str | None:
    if api_key and api_key.strip():
        return api_key.strip()
    env = os.getenv("ANTHROPIC_API_KEY") or ""
    if env.strip():
        return env.strip()
    txt = _read_config_yaml()
    if txt:
        m = re.search(r'anthropic_api_key:\s*["\']([^"\']+)["\']', txt)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _resolve_deepseek_key(api_key: str | None = None) -> str | None:
    if api_key and api_key.strip():
        return api_key.strip()
    env = os.getenv("DEEPSEEK_API_KEY") or ""
    if env.strip():
        return env.strip()
    txt = _read_config_yaml()
    if txt:
        m = re.search(r'deepseek_api_key:\s*["\']([^"\']+)["\']', txt)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _resolve_openai_key(api_key: str | None = None) -> str | None:
    if api_key and api_key.strip():
        return api_key.strip()
    env = os.getenv("OPENAI_API_KEY") or ""
    if env.strip():
        return env.strip()
    txt = _read_config_yaml()
    if txt:
        m = re.search(r'openai_api_key:\s*["\']([^"\']+)["\']', txt)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _resolve_api_key(api_key: str | None = None) -> str | None:
    """Pick the key matching the configured model's provider."""
    model = _resolve_model().lower()
    if model.startswith("claude"):
        return _resolve_anthropic_key(api_key)
    if model.startswith("deepseek"):
        return _resolve_deepseek_key(api_key)
    return _resolve_openai_key(api_key)


# ── Text normalization (must match manga_planner._normalize_dialog_text) ─────
def _normalize(text: str) -> str:
    t = (text or "").strip().lower()
    t = t.replace("\u2019", "'").replace("\u2018", "'")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"[^a-z0-9à-ú]+", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


# ── Prompt construction ──────────────────────────────────────────────────────
def _build_bible_summary(bible: dict | None) -> str:
    """Compact bible — just what's needed for attribution decisions."""
    if not bible:
        return "{}"
    chars = (bible.get("characters") or {})
    slim: dict[str, dict] = {}
    for name, desc in chars.items():
        slim[name] = {
            "aliases": desc.get("aliases") or [],
            "gender":  desc.get("gender_presentation") or "",
            "age":     desc.get("age_appearance") or "",
            "voice":   desc.get("voice_visual_cue") or "",
            "role":    desc.get("role") or desc.get("presence") or "",
        }
    return json.dumps(slim, ensure_ascii=False, indent=1)


def _collect_lines(panels: list[dict]) -> list[dict]:
    """
    Flatten dialogue lines across panels into a list for the LLM, preserving
    chapter order. Each entry carries its `(panel_idx, line_idx)` so we can
    map results back.
    """
    out: list[dict] = []
    for p_idx, p in enumerate(panels):
        dialog = p.get("dialog") or []
        for l_idx, d in enumerate(dialog):
            text = (d.get("text") or "").strip()
            if not text:
                continue
            out.append({
                "id":             len(out),
                "panel_idx":      p_idx,
                "line_idx":       l_idx,
                "panel_id":       p.get("panel_id") or f"p{p_idx}",
                "text":           text,
                "current":        (d.get("character") or "").strip(),
                "type":           (d.get("type") or "").strip().lower(),
                "panel_chars":    list(p.get("characters_present") or []),
                "panel_setting":  (p.get("setting") or "").strip()[:120],
            })
    return out


_SYSTEM_PROMPT = (
    "You are a dialogue attribution expert for long-form fiction translated "
    "into manga panels. For every dialogue line you receive, identify which "
    "named character from the provided Character Bible is speaking. "
    "Use the full chapter text as authoritative context: who is in the scene, "
    "who is addressed, who was last speaking, narrative tags ('he said', "
    "'rispose', '云う'), interior monologue markers. "
    "Treat any provided current_guess as a weak heuristic only; it may be wrong. "
    "Prefer explicit chapter evidence and the characters present in the panel. "
    "If the speaker is genuinely ambiguous, return confidence ≤ 0.5 and your "
    "single best guess. If the line is narration with no named speaker, use "
    "\"Narrator\" with high confidence. "
    "Never invent a character name not in the bible. Always return strict JSON "
    "inside a ```json code fence and nothing else."
)


def _build_user_content(
    bible_summary: str,
    chapter_text: str,
    lines_chunk: list[dict],
) -> list[dict]:
    """
    Two content blocks:
      1) Bible + chapter text — cacheable (stable across runs for same chapter).
      2) Current batch of dialogue lines — not cached.
    """
    stable = (
        "### CHARACTER BIBLE (canonical names + aliases)\n"
        f"{bible_summary}\n\n"
        "### FULL CHAPTER SOURCE TEXT\n"
        f"{chapter_text}"
    )

    lines_for_prompt = [
        {
            "id":       entry["id"],
            "text":     entry["text"],
            "in_panel": {
                "id":       entry["panel_id"],
                "setting":  entry["panel_setting"],
                "present":  entry["panel_chars"],
            },
            "current_guess": entry["current"],
            "type_hint": entry["type"],
        }
        for entry in lines_chunk
    ]

    request = (
        "### DIALOGUE LINES TO ATTRIBUTE\n"
        f"{json.dumps(lines_for_prompt, ensure_ascii=False, indent=1)}\n\n"
        "### REQUIRED OUTPUT FORMAT (strict JSON inside ```json ... ``` fence)\n"
        "{\n"
        '  "attributions": [\n'
        '    {"id": <int>, "speaker": <canonical bible name or "Narrator">, '
        '"type": <"speech"|"thought"|"shout"|"whisper"|"narration">, '
        '"confidence": <float 0..1>, "reason": <short string>},\n'
        "    ...\n"
        "  ]\n"
        "}\n\n"
        "Rules:\n"
        "- One entry per input id; no duplicates, no missing ids.\n"
        "- `current_guess` may be wrong; do not copy it unless chapter evidence supports it.\n"
        "- `speaker` MUST be a name from the Character Bible or exactly "
        '"Narrator".\n'
        "- If you cannot decide, still emit an entry with confidence ≤ 0.5.\n"
        "- Do not include any prose outside the JSON fence."
    )

    return [
        {
            "type": "text",
            "text": stable,
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": request,
        },
    ]


# ── Provider-routed LLM call ─────────────────────────────────────────────────
async def _call_claude(
    api_key: str,
    model: str,
    system_prompt: str,
    user_content: list[dict] | str,
    max_output_tokens: int = 8192,
) -> str:
    """Routes to Anthropic / DeepSeek / OpenAI based on `model` slug."""
    model = _normalize_deepseek_model(model)
    m = (model or "").lower().strip()
    if m.startswith("claude"):
        return await _call_anthropic_payload(
            api_key, model, system_prompt, user_content, max_output_tokens,
        )
    if m.startswith("deepseek"):
        return await _call_openai_compat_payload(
            _DEEPSEEK_URL, api_key, model,
            system_prompt, user_content, max_output_tokens,
        )
    return await _call_openai_compat_payload(
        _OPENAI_URL, api_key, model,
        system_prompt, user_content, max_output_tokens,
    )


async def _call_anthropic_payload(
    api_key: str,
    model: str,
    system_prompt: str,
    user_content: list[dict] | str,
    max_output_tokens: int,
) -> str:
    if isinstance(user_content, str):
        user_content = [{"type": "text", "text": user_content}]
    payload = {
        "model":       model,
        "max_tokens":  max_output_tokens,
        "system":      system_prompt,
        "messages": [
            {"role": "user", "content": user_content},
        ],
    }
    headers = {
        "x-api-key":         api_key,
        "anthropic-version": _ANTHROPIC_VERSION,
        "content-type":      "application/json",
    }
    async with httpx.AsyncClient(timeout=240) as client:
        resp = await client.post(_ANTHROPIC_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    for part in (data.get("content") or []):
        if part.get("type") == "text":
            return part.get("text") or ""
    return ""


async def _call_openai_compat_payload(
    url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_content: list[dict] | str,
    max_output_tokens: int,
) -> str:
    if isinstance(user_content, list):
        user_text = "\n\n".join(
            (block.get("text") or "") for block in user_content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    else:
        user_text = user_content
    if url == _OPENAI_URL:
        obj = await chat_json(
            openai_api_key=api_key,
            system=system_prompt,
            user=user_text,
            model=model,
            timeout_s=300,
            max_attempts=5,
            temperature=0.0,
            max_output_tokens=max_output_tokens,
            error_context="dialogue-attributor",
        )
        return json.dumps(obj, ensure_ascii=False)
    payload = {
        "model":           model,
        "temperature":     0.1,
        "max_tokens":      max_output_tokens,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_text},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type":  "application/json",
    }
    async with httpx.AsyncClient(timeout=240) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"] or ""


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?)(?:```|$)", re.IGNORECASE)


def _parse_json_response(raw: str) -> dict:
    if not raw:
        return {}
    m = _JSON_FENCE_RE.search(raw)
    candidate = m.group(1) if m else None
    if candidate is None:
        # Tolerant fallback: grab first {...} blob.
        start = raw.find("{")
        end   = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            candidate = raw[start:end + 1]
    if not candidate:
        return {}
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        # Retry after stripping trailing commas (a frequent LLM mistake).
        cleaned = re.sub(r",(\s*[}\]])", r"\1", candidate)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return {}


# ── Public API ───────────────────────────────────────────────────────────────
async def attribute_dialogue_with_claude(
    panels: list[dict],
    bible: dict | None,
    source_text: str,
    anthropic_api_key: str | None = None,
    model: str | None = None,
) -> tuple[dict[str, dict], list[dict]]:
    """
    Run the Claude pass. Returns:
      - mini_mappings:  dict keyed by normalized line text → {"character",
                        "confidence", "type"}. Compatible with
                        manga_planner._resolve_remaining_unknown_speakers.
      - raw_records:    one dict per attributed line with panel_idx/line_idx
                        so callers can also do targeted overrides.

    On any API / parsing failure, returns ({}, []) so callers fall back to the
    regex pipeline silently.
    """
    api_key = _resolve_api_key(anthropic_api_key)
    if not api_key:
        return {}, []
    if not panels:
        return {}, []

    lines = _collect_lines(panels)
    if not lines:
        return {}, []

    bible_summary = _build_bible_summary(bible)
    chapter_text = source_text or ""
    resolved_model = _normalize_deepseek_model(model or _resolve_model())

    all_records: list[dict] = []

    # Chunk if many dialogue lines; bible+chapter go in every chunk (cached).
    for chunk_start in range(0, len(lines), _MAX_LINES_PER_CALL):
        chunk = lines[chunk_start:chunk_start + _MAX_LINES_PER_CALL]
        try:
            user_content = _build_user_content(bible_summary, chapter_text, chunk)
            raw = await _call_claude(
                api_key=api_key,
                model=resolved_model,
                system_prompt=_SYSTEM_PROMPT,
                user_content=user_content,
            )
        except httpx.HTTPStatusError as e:
            body = ""
            try:
                body = e.response.text[:300]
            except Exception:
                pass
            print(
                f"[dialogue_attributor] Claude HTTP {e.response.status_code}: "
                f"{body}"
            )
            return {}, []
        except Exception as e:
            print(f"[dialogue_attributor] Claude call failed: "
                  f"{type(e).__name__}: {str(e)[:160]}")
            return {}, []

        parsed = _parse_json_response(raw)
        attributions = parsed.get("attributions") or []
        if not isinstance(attributions, list):
            print(f"[dialogue_attributor] unexpected response shape for chunk "
                  f"{chunk_start}: {raw[:160]}")
            continue
        if not attributions:
            print(f"[dialogue_attributor] empty attributions for chunk "
                  f"{chunk_start}; raw[:200]={raw[:200]!r}")
            continue

        # Build id→chunk-entry lookup for this chunk
        by_id = {entry["id"]: entry for entry in chunk}
        for a in attributions:
            try:
                aid = int(a.get("id"))
            except (TypeError, ValueError):
                continue
            entry = by_id.get(aid)
            if not entry:
                continue
            speaker = (a.get("speaker") or "").strip()
            if not speaker:
                continue
            try:
                conf = float(a.get("confidence") or 0.0)
            except (TypeError, ValueError):
                conf = 0.0
            conf = max(0.0, min(1.0, conf))
            typ = (a.get("type") or "").strip().lower()
            if typ not in _VALID_TYPES:
                typ = entry["type"] if entry["type"] in _VALID_TYPES else "speech"
            all_records.append({
                "panel_idx":  entry["panel_idx"],
                "line_idx":   entry["line_idx"],
                "text":       entry["text"],
                "current":    entry["current"],
                "speaker":    speaker,
                "type":       typ,
                "confidence": conf,
                "reason":     (a.get("reason") or "")[:200],
            })

    # Build mini_mappings keyed by normalized text.
    mini_mappings: dict[str, dict] = {}
    for rec in all_records:
        key = _normalize(rec["text"])
        if not key:
            continue
        # If a line appears multiple times, keep the highest confidence.
        prev = mini_mappings.get(key)
        if prev and float(prev.get("confidence") or 0) >= rec["confidence"]:
            continue
        mini_mappings[key] = {
            "character":  rec["speaker"],
            "confidence": rec["confidence"],
            "type":       rec["type"],
        }

    return mini_mappings, all_records


def apply_llm_attributions_to_panels(
    panels: list[dict],
    records: list[dict],
    bible: dict | None,
    override_threshold: float = _OVERRIDE_THRESHOLD,
    fill_threshold: float = _FILL_THRESHOLD,
) -> tuple[list[dict], dict[str, int]]:
    """
    Apply per-line LLM attributions, mutating panels in place.
      - If current speaker is empty/unknown and conf ≥ fill_threshold:   fill.
      - If current speaker differs and conf ≥ override_threshold:         override.
      - Otherwise leave the regex attribution intact.

    Returns (panels, stats) where stats = {"filled", "overridden", "kept"}.
    """
    stats = {"filled": 0, "overridden": 0, "kept": 0, "invalid": 0}
    if not panels or not records:
        return panels, stats

    known = set((bible or {}).get("characters", {}).keys())
    known.add("Narrator")

    # Build alias resolution
    alias_map: dict[str, str] = {}
    for primary, desc in ((bible or {}).get("characters") or {}).items():
        alias_map[primary.lower()] = primary
        for alias in (desc.get("aliases") or []):
            alias_map[alias.lower()] = primary

    def _canon(name: str) -> str:
        key = (name or "").strip().lower()
        if key == "narrator":
            return "Narrator"
        return alias_map.get(key, name.strip())

    for rec in records:
        try:
            panel = panels[rec["panel_idx"]]
            d = (panel.get("dialog") or [])[rec["line_idx"]]
        except (IndexError, KeyError, TypeError):
            stats["invalid"] += 1
            continue

        speaker = _canon(rec["speaker"])
        if speaker not in known:
            stats["invalid"] += 1
            continue

        current = (d.get("character") or "").strip()
        current_is_empty = not current or current.lower() in ("", "unknown", "?")
        conf = float(rec.get("confidence") or 0.0)

        if current_is_empty:
            if conf >= fill_threshold:
                d["character"] = speaker
                if rec["type"] in _VALID_TYPES:
                    d["type"] = rec["type"]
                d["attribution_source"] = "llm_fill"
                d["attribution_confidence"] = conf
                stats["filled"] += 1
            else:
                stats["kept"] += 1
            continue

        if _canon(current) == speaker:
            stats["kept"] += 1
            continue

        if conf >= override_threshold:
            d["character"] = speaker
            if rec["type"] in _VALID_TYPES:
                d["type"] = rec["type"]
            d["attribution_source"] = "llm_override"
            d["attribution_confidence"] = conf
            stats["overridden"] += 1
        else:
            stats["kept"] += 1

    return panels, stats


async def run_llm_dialogue_pass(
    panels: list[dict],
    bible: dict | None,
    source_text: str,
    anthropic_api_key: str | None = None,
    model: str | None = None,
) -> tuple[list[dict], dict[str, dict], dict[str, int]]:
    """
    Convenience wrapper used by manga_planner: runs the LLM pass and applies
    both the high-confidence overrides and returns the mini_mappings for the
    downstream `_resolve_remaining_unknown_speakers` hook.

    Returns (panels, mini_mappings, stats). `mini_mappings` is {} and `stats`
    carries only zeroes when the pass is disabled or fails — callers should
    always proceed with panels unchanged in that case.
    """
    empty_stats = {"filled": 0, "overridden": 0, "kept": 0, "invalid": 0}
    if not llm_dialogue_enabled(anthropic_api_key):
        return panels, {}, {**empty_stats, "disabled": 1}

    mini_mappings, records = await attribute_dialogue_with_claude(
        panels=panels,
        bible=bible,
        source_text=source_text,
        anthropic_api_key=anthropic_api_key,
        model=model,
    )
    if not records:
        return panels, mini_mappings, {**empty_stats, "no_records": 1}

    panels, stats = apply_llm_attributions_to_panels(
        panels=panels,
        records=records,
        bible=bible,
    )
    return panels, mini_mappings, stats
