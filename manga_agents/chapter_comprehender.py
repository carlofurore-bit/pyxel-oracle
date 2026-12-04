"""
Pyxel Oracle — Chapter Comprehender
====================================
Single high-fidelity LLM pass at the START of the planner that reads the
WHOLE chapter and emits a structured comprehension map. Downstream
passes (clause extraction, panel emission, prompt building, contextualizer,
renderer) consume this map so identity, reference resolution, and
continuity are decided ONCE with full context — not re-derived per
clause from local windows.

Failure modes this is built to eliminate:

  * "Character with 3 different hair colors across panels" — solved by
    a global character_visual_locks dict that pins canonical appearance
    (and named alternate forms / transformations) to specific char-offset
    ranges. Renderer prompts reference these locks per panel.

  * "Chimera identified as a wild animal because the last explicit
    reference was 5 sentences ago" — solved by reference_resolution
    occurrences: every deictic ("la creatura", "il mostro", "lui",
    "quello") is resolved to its canonical bible entity for every char
    offset where it appears. Clause-level passes consult this table
    instead of guessing from local context.

  * "Setting drifts then returns to the same scene" — solved by an
    explicit scene_breakdown with [start, end] char ranges + the actual
    location each scene happens in.

  * "POV bug" (a fleeing character running toward a refuge rendered as
    the destination character waiting inside) — solved by per-scene
    `pov_default` and `subject_default` fields that hint the renderer
    when the action verb's subject and the present-character set disagree.

Cost model
----------
  Sonnet 4.6 cold:    ~$0.12/chapter (chapter ≈ 24 KB Italian text + 3 KB
                      bible). Cached: ~$0.02/chapter on re-runs.
  Opus 4.7:           ~$0.20/chapter cold. Use only when comprehension
                      accuracy is paramount; flip via env.
  DeepSeek V4-Pro:    ~$0.043/chapter cold, $0.005 cached. Cheapest
                      strong-reasoning option; route via OpenAI-compatible
                      endpoint.

Env toggles
-----------
  MANGA_COMPREHENDER_LLM         "0"/"false"/"off" → disable
                                 (default on when ANTHROPIC_API_KEY set)
  MANGA_COMPREHENDER_LLM_MODEL   override model slug
                                 default "gpt-5.4"
                                 alternates: "claude-opus-4-7",
                                 "deepseek-v4-pro" (DeepSeek route),
                                 "gpt-4o", "gpt-5", "gpt-5.4"
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

import httpx

from manga_agents.openai_client import chat_json


# ── Defaults ─────────────────────────────────────────────────────────────────
# High-accuracy default: the chapter read is one of the few places where
# paying for the strongest low-hallucination model buys visible quality.
# Override with MANGA_COMPREHENDER_LLM_MODEL for cheaper test runs.
_DEFAULT_MODEL = "gpt-5.4"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"

# Approximate token budget for the comprehension output. Chapters with
# more named entities / scenes need more output room. 8K is enough for
# typical 25K-char Italian chapters; bumped to 12K for safety.
_MAX_OUTPUT_TOKENS = 24000


# ── Config / gating ──────────────────────────────────────────────────────────
def llm_comprehender_enabled() -> bool:
    """True when at least one supported provider key is reachable AND not disabled."""
    override = (os.getenv("MANGA_COMPREHENDER_LLM") or "").strip().lower()
    if override in ("0", "false", "no", "off"):
        return False
    return bool(_resolve_any_key())


def _resolve_model() -> str:
    return _normalize_deepseek_model(
        (os.getenv("MANGA_COMPREHENDER_LLM_MODEL") or _DEFAULT_MODEL).strip()
    )


def _normalize_deepseek_model(model: str) -> str:
    """Avoid deprecated DeepSeek aliases in high-accuracy planning passes."""
    m = (model or "").strip()
    if m in {"deepseek-chat", "deepseek-reasoner"}:
        return "deepseek-v4-pro"
    return m


def _read_config_yaml() -> str:
    from pathlib import Path
    cfg = Path(__file__).resolve().parent.parent / "configs" / "model_config.yaml"
    if cfg.is_file():
        try:
            return cfg.read_text(encoding="utf-8")
        except Exception:
            return ""
    return ""


def _resolve_anthropic_key(explicit: str | None = None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.getenv("ANTHROPIC_API_KEY") or ""
    if env.strip():
        return env.strip()
    txt = _read_config_yaml()
    if txt:
        m = re.search(r'anthropic_api_key:\s*["\']([^"\']+)["\']', txt)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _resolve_openai_key(explicit: str | None = None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.getenv("OPENAI_API_KEY") or ""
    if env.strip():
        return env.strip()
    txt = _read_config_yaml()
    if txt:
        m = re.search(r'openai_api_key:\s*["\']([^"\']+)["\']', txt)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _resolve_deepseek_key(explicit: str | None = None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.getenv("DEEPSEEK_API_KEY") or ""
    if env.strip():
        return env.strip()
    txt = _read_config_yaml()
    if txt:
        m = re.search(r'deepseek_api_key:\s*["\']([^"\']+)["\']', txt)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _resolve_any_key() -> str | None:
    """Return the key matching the configured model's provider, or None."""
    model = _resolve_model().lower()
    if model.startswith("claude"):
        return _resolve_anthropic_key()
    if model.startswith("deepseek"):
        return _resolve_deepseek_key()
    return _resolve_openai_key()


# ── Bible compaction (kept small for input cost) ─────────────────────────────
def _compact_bible(bible: dict | None) -> dict:
    if not bible:
        return {}
    chars = bible.get("characters") or {}
    slim: dict[str, dict] = {}
    for name, desc in chars.items():
        d = desc or {}
        slim[name] = {
            "aliases":    d.get("aliases") or [],
            "gender":     d.get("gender_presentation") or "",
            "age":        d.get("age_appearance") or "",
            "hair":       d.get("hair") or "",
            "eyes":       d.get("eyes") or "",
            "skin":       d.get("skin") or "",
            "outfit":     (d.get("signature_outfit") or "")[:160],
            "voice_cue":  d.get("voice_visual_cue") or "",
            "role":       d.get("role") or d.get("presence") or "",
        }
    return slim


# ── System prompt ────────────────────────────────────────────────────────────
_SYSTEM_PROMPT = (
    "You are a manga production CHAPTER COMPREHENDER. You will read the "
    "ENTIRE chapter once and produce a single authoritative comprehension "
    "map that downstream code uses to render every panel of the chapter "
    "with 100% identity / reference / continuity accuracy.\n"
    "\n"
    "ABSOLUTE RULES:\n"
    "1. FULL COVERAGE IS MANDATORY. Your scene_breakdown MUST cover the "
    "entire char range [0, len(CHAPTER_TEXT)) — no gaps, no overlaps, "
    "the LAST scene's char_range[1] MUST equal len(CHAPTER_TEXT). "
    "Continuity contracts MUST also extend to the chapter end where "
    "applicable. A comprehension that only covers the first quarter of "
    "the chapter is BROKEN — downstream rendering will fail. If the "
    "chapter is long, emit MORE scenes (up to 50) rather than stopping "
    "early. If you are about to hit your output budget, EMIT A SHORT "
    "summary scene covering the remaining chars rather than truncating.\n"
    "2. Every named bible character keeps a SINGLE canonical appearance "
    "across the whole chapter unless the source text explicitly transforms "
    "them. Hair, eye, skin, and outfit colors do NOT change between panels "
    "without explicit narrative cause. List each transformation as a named "
    "alternate form with the exact char-offset range it is active in.\n"
    "3. Every reference word ('la creatura', 'il mostro', 'lui', 'quello', "
    "'quel ragazzo', 'lei', 'la ragazza') is resolved to a specific bible "
    "entity at every char offset where it appears. When ambiguous, pick "
    "the entity most recently introduced/active in the local scene.\n"
    "4. Group the chapter into SCENES (≥1, ≤50). Each scene has ONE macro "
    "location and a defined set of present characters. A new scene starts "
    "at: a paragraph break + a deictic time/place shift, an explicit "
    "transition phrase (Nel frattempo, Più tardi, Quella sera), or when "
    "the active cast changes substantially.\n"
    "5. For every scene, emit a `pov_default` (whose camera) and "
    "`subject_default` (who the panels primarily show). When the source "
    "says a character runs toward another person's house/refuge during "
    "a flee/refuge beat, pov_default and subject_default are the fleeing "
    "character — NOT the destination person.\n"
    "6. Only use names from KNOWN_CHARACTERS. Never invent.\n"
    "\n"
    "Output strict JSON inside a ```json fence; nothing else."
)


def _build_user_content(
    bible_summary: dict,
    chapter_text: str,
    chapter_label: str,
    use_anthropic_caching: bool,
) -> Any:
    stable = (
        "### KNOWN_CHARACTERS (canonical bible)\n"
        f"{json.dumps(bible_summary, ensure_ascii=False, indent=1)}\n\n"
        "### CHAPTER_TEXT (authoritative source — char offsets count from 0)\n"
        f"{chapter_text}"
    )
    request = (
        f"### CHAPTER_LABEL: {chapter_label!r}\n\n"
        "### REQUIRED OUTPUT (strict JSON inside ```json ... ``` fence)\n"
        "{\n"
        '  "scene_breakdown": [\n'
        '    {\n'
        '      "scene_id": <int starting at 1>,\n'
        '      "char_range": [<start_int>, <end_int>],\n'
        '      "macro_location": <short string, e.g. "bedroom (interior)">,\n'
        '      "characters_present": [<bible name>, ...],\n'
        '      "pov_default":     <bible name or "Narrator">,\n'
        '      "subject_default": <bible name or "Scene">,\n'
        '      "summary":         <one Italian sentence>\n'
        '    }, ...\n'
        '  ],\n'
        '  "character_visual_locks": {\n'
        '    "<bible name>": {\n'
        '      "canonical": {\n'
        '        "hair":   <string>,\n'
        '        "eyes":   <string>,\n'
        '        "skin":   <string>,\n'
        '        "outfit": <string>\n'
        '      },\n'
        '      "transformations": [\n'
        '        {\n'
        '          "form_name":         <short name>,\n'
        '          "active_in_ranges":  [[<start>, <end>], ...],\n'
        '          "appearance":        <short prompt-ready string>,\n'
        '          "trigger_evidence":  <exact substring from CHAPTER_TEXT>\n'
        '        }, ...\n'
        '      ]\n'
        '    }, ...\n'
        '  },\n'
        '  "reference_resolution": [\n'
        '    {\n'
        '      "reference":   <surface form, lowercase>,\n'
        '      "occurrences": [\n'
        '        {"at_char": <int>, "resolves_to": <bible name>}\n'
        '      ]\n'
        '    }, ...\n'
        '  ],\n'
        '  "continuity_contracts": [\n'
        '    {\n'
        '      "scope_char_range": [<start>, <end>],\n'
        '      "rule":             <Italian or English directive>\n'
        '    }, ...\n'
        '  ],\n'
        '  "chapter_arc_summary": <2-3 Italian sentences summarising the chapter>\n'
        "}\n\n"
        "Rules:\n"
        "- char_range / at_char / scope_char_range / active_in_ranges are "
        "  zero-based char offsets into CHAPTER_TEXT.\n"
        "- Cover the full [0, len(CHAPTER_TEXT)) span across scenes; no "
        "  gaps and no overlaps.\n"
        "- reference_resolution: include AT MINIMUM these high-risk "
        "  surface forms when they appear in the text: "
        "  'lui', 'lei', 'quello', 'quella', 'questa', 'questo', "
        "  'la creatura', 'il mostro', 'l\\u2019essere', 'la bestia', "
        "  'quel ragazzo', 'la ragazza', 'l\\u2019uomo', 'lo sconosciuto', "
        "  plus any reference of >= 4 occurrences in the chapter.\n"
        "- character_visual_locks MUST list every active+background "
        "  character that appears in any scene.\n"
        "- transformations: emit one entry per distinct alternate form "
        "  (battle form, chimera, transformed state); leave the array "
        "  empty when the character never transforms.\n"
        "- continuity_contracts: 3-15 directives that downstream code "
        "  will append to per-panel prompts in the indicated range.\n"
        "- Do not include any prose outside the JSON fence."
    )

    if use_anthropic_caching:
        return [
            {"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": request},
        ]
    # OpenAI / DeepSeek path: single concatenated string.
    return stable + "\n\n" + request


# ── Provider routing ─────────────────────────────────────────────────────────
async def _call_anthropic(api_key: str, model: str, system: str,
                          user_content: list[dict]) -> str:
    payload = {
        "model":      model,
        "max_tokens": _MAX_OUTPUT_TOKENS,
        "system":     system,
        "messages":   [{"role": "user", "content": user_content}],
    }
    headers = {
        "x-api-key":         api_key,
        "anthropic-version": _ANTHROPIC_VERSION,
        "content-type":      "application/json",
    }
    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.post(_ANTHROPIC_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    for part in (data.get("content") or []):
        if part.get("type") == "text":
            return part.get("text") or ""
    return ""


async def _call_openai_compat(url: str, api_key: str, model: str, system: str,
                              user_text: str) -> str:
    if url == _OPENAI_URL:
        obj = await chat_json(
            openai_api_key=api_key,
            system=system,
            user=user_text,
            model=model,
            timeout_s=420,
            max_attempts=5,
            temperature=0.05,
            max_output_tokens=_MAX_OUTPUT_TOKENS,
            error_context="chapter-comprehender",
        )
        return json.dumps(obj, ensure_ascii=False)
    payload = {
        "model":           model,
        "temperature":     0.1,
        "max_tokens":      _MAX_OUTPUT_TOKENS,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user_text},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type":  "application/json",
    }
    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"]


_JSON_FENCE_RE = re.compile(
    r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE,
)


def _parse_json(raw: str) -> dict:
    if not raw:
        return {}
    m = _JSON_FENCE_RE.search(raw)
    candidate = m.group(1) if m else None
    if candidate is None:
        s, e = raw.find("{"), raw.rfind("}")
        if s != -1 and e > s:
            candidate = raw[s:e + 1]
    if not candidate:
        return {}
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        cleaned = re.sub(r",(\s*[}\]])", r"\1", candidate)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            # Last resort: try the truncation-repair helper if available.
            try:
                from manga_agents.openai_client import _repair_truncated_json
                return _repair_truncated_json(candidate) or {}
            except Exception:
                return {}


# ── Public API ───────────────────────────────────────────────────────────────
async def comprehend_chapter(
    chapter_text: str,
    bible: dict | None,
    chapter_label: str = "",
    model: str | None = None,
) -> tuple[dict, dict]:
    """
    Run the comprehension pass and return (comprehension_dict, stats).

    comprehension_dict shape (when stats["enabled"] is True):
      {
        "scene_breakdown":         [...],
        "character_visual_locks":  {...},
        "reference_resolution":    [...],
        "continuity_contracts":    [...],
        "chapter_arc_summary":     "..."
      }

    stats keys:
      - enabled:              bool
      - reason_disabled:      str (when not enabled)
      - model:                str
      - provider:             "anthropic" | "openai" | "deepseek"
      - input_chars:          int
      - llm_calls:            int
      - error:                str (empty on success)
    """
    stats: dict[str, Any] = {
        "enabled":         False,
        "reason_disabled": "",
        "model":           "",
        "provider":        "",
        "input_chars":     len(chapter_text or ""),
        "llm_calls":       0,
        "error":           "",
    }

    if not chapter_text or not chapter_text.strip():
        stats["reason_disabled"] = "no_chapter_text"
        return {}, stats

    override = (os.getenv("MANGA_COMPREHENDER_LLM") or "").strip().lower()
    if override in ("0", "false", "no", "off"):
        stats["reason_disabled"] = "MANGA_COMPREHENDER_LLM=off"
        return {}, stats

    model_slug = _normalize_deepseek_model((model or _resolve_model()).strip())
    stats["model"] = model_slug

    # Route based on model prefix.
    use_anthropic = model_slug.lower().startswith("claude")
    use_deepseek  = model_slug.lower().startswith("deepseek")

    if use_anthropic:
        api_key = _resolve_anthropic_key()
        provider = "anthropic"
    elif use_deepseek:
        api_key = _resolve_deepseek_key()
        provider = "deepseek"
    else:
        api_key = _resolve_openai_key()
        provider = "openai"
    stats["provider"] = provider

    if not api_key:
        stats["reason_disabled"] = f"no_{provider}_api_key"
        return {}, stats

    bible_summary = _compact_bible(bible)
    user_content = _build_user_content(
        bible_summary=bible_summary,
        chapter_text=chapter_text,
        chapter_label=chapter_label,
        use_anthropic_caching=use_anthropic,
    )

    try:
        if use_anthropic:
            raw = await _call_anthropic(
                api_key, model_slug, _SYSTEM_PROMPT, user_content,
            )
        elif use_deepseek:
            raw = await _call_openai_compat(
                _DEEPSEEK_URL, api_key, model_slug,
                _SYSTEM_PROMPT, user_content,
            )
        else:
            raw = await _call_openai_compat(
                _OPENAI_URL, api_key, model_slug,
                _SYSTEM_PROMPT, user_content,
            )
        stats["llm_calls"] = 1
    except httpx.HTTPStatusError as e:
        body = ""
        try:
            body = (e.response.text or "")[:300]
        except Exception:
            pass
        stats["error"] = f"HTTP {e.response.status_code}: {body}"
        print(f"[chapter_comprehender] {stats['error']}", flush=True)
        return {}, stats
    except Exception as e:
        stats["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        print(f"[chapter_comprehender] {stats['error']}", flush=True)
        return {}, stats

    parsed = _parse_json(raw) or {}
    if not parsed:
        stats["error"] = "json_parse_failed"
        print(f"[chapter_comprehender] json parse failed (raw_len={len(raw)})",
              flush=True)
        return {}, stats

    # Validate minimum shape; downstream tolerates missing pieces.
    for required_key in (
        "scene_breakdown", "character_visual_locks",
        "reference_resolution", "continuity_contracts",
    ):
        parsed.setdefault(required_key, [] if required_key != "character_visual_locks" else {})

    # ── Coverage check: did the model cover the whole chapter? ───────────
    # Sonnet 4.6 tends to self-limit after ~6-8K chars of source coverage
    # regardless of output_tokens budget. We loop the continuation prompt
    # until coverage is ≥ MIN_COVERAGE_PCT or we've burned MAX_CONTINUATIONS
    # extra calls. Each continuation passes a SLIM summary of prior scenes
    # (just shells) so we don't re-pay for the full chapter input on every
    # call (Anthropic cache hits the chapter_text block anyway).
    chapter_len = len(chapter_text)
    coverage = _scene_coverage_end(parsed.get("scene_breakdown") or [])
    coverage_pct = (coverage / chapter_len * 100) if chapter_len else 0
    stats["coverage_end"] = coverage
    stats["coverage_pct"] = round(coverage_pct, 1)

    MIN_COVERAGE_PCT = 95.0
    MAX_CONTINUATIONS = 5
    continuation_attempts = 0
    no_progress_strikes = 0

    while (
        coverage_pct < MIN_COVERAGE_PCT
        and coverage < chapter_len
        and continuation_attempts < MAX_CONTINUATIONS
    ):
        continuation_attempts += 1
        print(
            f"[chapter_comprehender] continuation {continuation_attempts}/"
            f"{MAX_CONTINUATIONS}: coverage {coverage_pct:.1f}% "
            f"({coverage}/{chapter_len}) — covering "
            f"[{coverage}, {chapter_len})",
            flush=True,
        )
        prev_coverage = coverage
        try:
            cont_parsed = await _continue_comprehension(
                api_key=api_key,
                model=model_slug,
                provider=provider,
                bible_summary=bible_summary,
                chapter_text=chapter_text,
                chapter_label=chapter_label,
                use_anthropic_caching=use_anthropic,
                tail_start=coverage,
                first_pass=parsed,
            )
            stats["llm_calls"] += 1
        except Exception as e:
            print(f"[chapter_comprehender] continuation {continuation_attempts} "
                  f"failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
            break
        if not cont_parsed:
            no_progress_strikes += 1
            if no_progress_strikes >= 2:
                print("[chapter_comprehender] no progress on 2 consecutive "
                      "continuation calls — giving up", flush=True)
                break
            continue
        parsed = _merge_comprehensions(parsed, cont_parsed)
        new_coverage = _scene_coverage_end(parsed.get("scene_breakdown") or [])
        if new_coverage <= prev_coverage:
            no_progress_strikes += 1
            print(
                f"[chapter_comprehender] continuation {continuation_attempts} "
                f"made no progress (coverage stayed at {new_coverage})",
                flush=True,
            )
            if no_progress_strikes >= 2:
                print("[chapter_comprehender] no progress on 2 consecutive "
                      "continuation calls — giving up", flush=True)
                break
        else:
            no_progress_strikes = 0
        coverage = new_coverage
        coverage_pct = (coverage / chapter_len * 100) if chapter_len else 0
        stats["coverage_end"] = coverage
        stats["coverage_pct"] = round(coverage_pct, 1)
        print(
            f"[chapter_comprehender] coverage {coverage_pct:.1f}% "
            f"({coverage}/{chapter_len}) "
            f"scenes={len(parsed.get('scene_breakdown') or [])}",
            flush=True,
        )

    stats["continuation_attempts"] = continuation_attempts
    stats["enabled"] = True
    return parsed, stats


# ── Coverage helpers ─────────────────────────────────────────────────────────
def _scene_coverage_end(scenes: list[dict]) -> int:
    """Highest end-offset across all scene char_ranges."""
    best = 0
    for sc in scenes or []:
        rng = sc.get("char_range") or [0, 0]
        try:
            e = int(rng[1])
        except (TypeError, ValueError, IndexError):
            continue
        if e > best:
            best = e
    return best


def _merge_comprehensions(first: dict, second: dict) -> dict:
    """Merge two comprehension dicts: first holds the early scenes,
    second the late ones. Concatenate scene_breakdown (de-duping by
    char_range); union character_visual_locks (second overrides on
    conflict but keeps first's transformations); concatenate refs
    and contracts."""
    out = {
        "scene_breakdown":         list(first.get("scene_breakdown") or []),
        "character_visual_locks":  dict(first.get("character_visual_locks") or {}),
        "reference_resolution":    list(first.get("reference_resolution") or []),
        "continuity_contracts":    list(first.get("continuity_contracts") or []),
        "chapter_arc_summary":     (first.get("chapter_arc_summary")
                                    or second.get("chapter_arc_summary")
                                    or ""),
    }
    seen_scene_ranges = {tuple(sc.get("char_range") or [0, 0])
                         for sc in out["scene_breakdown"]}
    next_scene_id = max(
        (int(sc.get("scene_id") or 0) for sc in out["scene_breakdown"]),
        default=0,
    )
    for sc in second.get("scene_breakdown") or []:
        rng = tuple(sc.get("char_range") or [0, 0])
        if rng in seen_scene_ranges:
            continue
        seen_scene_ranges.add(rng)
        next_scene_id += 1
        sc2 = dict(sc)
        sc2["scene_id"] = next_scene_id
        out["scene_breakdown"].append(sc2)
    out["scene_breakdown"].sort(
        key=lambda s: (s.get("char_range") or [0, 0])[0],
    )
    # Re-number after sort
    for i, sc in enumerate(out["scene_breakdown"], start=1):
        sc["scene_id"] = i

    for name, lock in (second.get("character_visual_locks") or {}).items():
        if name in out["character_visual_locks"]:
            existing = out["character_visual_locks"][name]
            existing_tr = existing.get("transformations") or []
            new_tr = lock.get("transformations") or []
            seen_tr = {(t.get("form_name"), tuple(map(tuple, t.get("active_in_ranges") or [])))
                       for t in existing_tr}
            for t in new_tr:
                key = (t.get("form_name"), tuple(map(tuple, t.get("active_in_ranges") or [])))
                if key not in seen_tr:
                    existing_tr.append(t)
                    seen_tr.add(key)
            existing["transformations"] = existing_tr
        else:
            out["character_visual_locks"][name] = lock

    out["reference_resolution"].extend(second.get("reference_resolution") or [])
    out["continuity_contracts"].extend(second.get("continuity_contracts") or [])
    return out


async def _continue_comprehension(
    *,
    api_key: str,
    model: str,
    provider: str,
    bible_summary: dict,
    chapter_text: str,
    chapter_label: str,
    use_anthropic_caching: bool,
    tail_start: int,
    first_pass: dict,
) -> dict:
    """
    Call the LLM with a continuation prompt focused on the [tail_start,
    end) range, providing the first-pass output as context. Returns a
    parsed dict (possibly empty) — caller handles merging.
    """
    chapter_len = len(chapter_text)
    # Keep the first-pass summary tight so we don't re-pay for the full
    # input. We send only the scene shells + the visual locks.
    fp_summary = {
        "first_pass_scene_breakdown": [
            {
                "scene_id": sc.get("scene_id"),
                "char_range": sc.get("char_range"),
                "macro_location": sc.get("macro_location"),
            }
            for sc in (first_pass.get("scene_breakdown") or [])
        ],
        "first_pass_visual_lock_names": list(
            (first_pass.get("character_visual_locks") or {}).keys()
        ),
    }

    cont_system = (
        _SYSTEM_PROMPT
        + "\n\nCONTINUATION MODE: the first pass only covered up to char "
        f"{tail_start} of {chapter_len}. You will now produce a "
        "comprehension for the REMAINING char range only "
        f"[{tail_start}, {chapter_len}). All char_range / at_char / "
        "scope_char_range / active_in_ranges values you emit MUST be "
        f"WITHIN [{tail_start}, {chapter_len}). Use the provided "
        "first-pass scene shells + visual lock NAMES so character "
        "identity stays consistent; you do not need to re-emit visual "
        "locks for characters whose canonical appearance was already "
        "captured (only add NEW transformations or NEW characters). "
        "The first scene you emit should start at char "
        f"{tail_start} and the LAST scene you emit MUST have "
        f"char_range[1] = {chapter_len}. EMIT FULL COVERAGE.\n"
        "\n"
        "QUALITY MANDATE — applies equally to continuation scenes:\n"
        "- Each scene MUST have a CONCRETE macro_location (e.g. "
        "  'battlefield outside the house - crater and smoke', "
        "  NOT a generic 'outside').\n"
        "- Each scene MUST list characters_present (real bible names; never "
        "  null/None/empty unless the scene is a pure environment cutaway).\n"
        "- Each scene MUST have a non-default pov_default + subject_default "
        "  drawn from the actual narrative action in that char range.\n"
        "- continuity_contracts MUST be emitted for the remaining range — "
        "  especially for any NEW transformations, NEW visual states, "
        "  NEW characters introduced. Re-state long-running atmospheric "
        "  contracts (e.g. blood-rain sky, meteor presence) when they "
        "  CONTINUE into your range so downstream prompts have them.\n"
        "- reference_resolution: keep emitting deictic resolutions for "
        "  every 'lui'/'lei'/'la creatura'/'il mostro'/etc. occurring "
        f"  in chars [{tail_start}, {chapter_len}).\n"
        "- DO NOT emit placeholder scenes with present=null and generic "
        "  locations just to fill char range. If you find yourself about "
        "  to emit two consecutive scenes with identical macro_location "
        "  and null characters, MERGE them into one richer scene with "
        "  the actual narrative content from CHAPTER_TEXT[that range]."
    )

    request_text = (
        "### FIRST_PASS_SUMMARY\n"
        f"{json.dumps(fp_summary, ensure_ascii=False, indent=1)}\n\n"
        "### CHAPTER_LABEL\n"
        f"{chapter_label!r}\n\n"
        f"### TASK: emit comprehension for chars [{tail_start}, {chapter_len})\n"
        "Use the same JSON schema as the first pass. Apply the QUALITY "
        "MANDATE above to every scene. Output strict JSON inside a "
        "```json fence."
    )

    if provider == "anthropic":
        # Reuse the cached chapter_text + bible block.
        stable = (
            "### KNOWN_CHARACTERS (canonical bible)\n"
            f"{json.dumps(bible_summary, ensure_ascii=False, indent=1)}\n\n"
            "### CHAPTER_TEXT (authoritative source — char offsets count from 0)\n"
            f"{chapter_text}"
        )
        user_content = [
            {"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": request_text},
        ]
        raw = await _call_anthropic(api_key, model, cont_system, user_content)
    else:
        url = _DEEPSEEK_URL if provider == "deepseek" else _OPENAI_URL
        single = (
            "### KNOWN_CHARACTERS (canonical bible)\n"
            f"{json.dumps(bible_summary, ensure_ascii=False, indent=1)}\n\n"
            "### CHAPTER_TEXT\n"
            f"{chapter_text}\n\n"
            f"{request_text}"
        )
        raw = await _call_openai_compat(url, api_key, model, cont_system, single)

    return _parse_json(raw) or {}


# ── Lookup helpers used by the planner / contextualizer ──────────────────────
def scene_for_offset(scene_breakdown: list[dict], offset: int) -> dict | None:
    """Return the scene dict whose char_range covers `offset`, or None."""
    for sc in scene_breakdown or []:
        rng = sc.get("char_range") or [0, 0]
        try:
            s, e = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            continue
        if s <= offset < e:
            return sc
    return None


def active_transformation(
    locks: dict, character: str, offset: int,
) -> dict | None:
    """Return the alternate-form dict active for `character` at `offset`, or None."""
    char_lock = (locks or {}).get(character) or {}
    for tr in char_lock.get("transformations") or []:
        for rng in tr.get("active_in_ranges") or []:
            try:
                s, e = int(rng[0]), int(rng[1])
            except (TypeError, ValueError, IndexError):
                continue
            if s <= offset < e:
                return tr
    return None


def resolve_reference(
    reference_table: list[dict], surface: str, offset: int,
) -> str | None:
    """
    Resolve `surface` (e.g. 'la creatura') at the given char offset to its
    canonical bible name. Picks the closest preceding occurrence.
    """
    surface_l = (surface or "").strip().lower()
    if not surface_l:
        return None
    best: tuple[int, str] | None = None  # (distance, name)
    for entry in reference_table or []:
        if (entry.get("reference") or "").strip().lower() != surface_l:
            continue
        for occ in entry.get("occurrences") or []:
            try:
                at = int(occ.get("at_char") or -1)
            except (TypeError, ValueError):
                continue
            if at < 0 or at > offset:
                continue
            name = (occ.get("resolves_to") or "").strip()
            if not name:
                continue
            dist = offset - at
            if best is None or dist < best[0]:
                best = (dist, name)
    return best[1] if best else None


def applicable_continuity_contracts(
    contracts: list[dict], offset: int,
) -> list[str]:
    """All contract `rule` strings whose scope_char_range covers `offset`."""
    out: list[str] = []
    for c in contracts or []:
        rng = c.get("scope_char_range") or [0, 0]
        try:
            s, e = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            continue
        if s <= offset < e:
            rule = (c.get("rule") or "").strip()
            if rule:
                out.append(rule)
    return out
