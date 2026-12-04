"""
Pyxel Oracle — Panel Contextualizer
====================================
Single Claude Sonnet 4.6 pass that gives every planned panel an
understanding of the WHOLE chapter, not just its local clause.

Solves the failure modes the user surfaced:

  1. Sentence splits orphan their own context. Example: "there was a dark
     man in the shadows whose eyes were very bright" gets split into two
     clauses → two panels. The second panel rendered "bright spring
     city" because nothing in its local prompt told it the subject was
     the dark man from the previous clause. We mark such trailing
     fragments `merge_into_previous` so the renderer never sees them as
     standalone scenes.

  2. POV drift. Example: "the frightened character runs toward a
     friend's house" rendered as the friend walking inside the house.
     The pass labels the intended `pov_character` (the fleeing
     character) and `subject` so the prompt builder can disambiguate.

  3. Sequential narrator-only panels with truncated context windows.
     The pass marks fragmentary narrator-only panels for merge into
     their meaningful neighbour, and rewrites surviving narrator
     captions to end on a clean sentence boundary.

  4. Generic "Grounding location" pollution from old planner. When the
     pass has a strong scene-derived setting it emits a `setting`
     rewrite that overrides the legacy hardcoded grounding.

Strategy
--------
Send the FULL chapter text + character bible + spatial-ledger summary
in a cache_control=ephemeral block (cached on Anthropic side after
first hit, ~90% input savings on re-runs). Then, in batches of
PANEL_BATCH_SIZE, send the planned panels and ask Claude to return
per-panel revisions. Apply the revisions and drop merged panels.

Cost estimate: chapter 1 = ~163 panels at Sonnet 4.6 prices = ~$0.20
on first run, ~$0.04 cached. Single biggest quality lever in the
post-plan stage.

Env toggles
-----------
  MANGA_CONTEXTUALIZER_LLM       "0"/"false"/"off" → disable
                                 (default on when ANTHROPIC_API_KEY set)
  MANGA_CONTEXTUALIZER_LLM_MODEL override model slug
                                 (default "gpt-5.4")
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
# High-accuracy default. This pass decides what each image should actually
# depict, so it must be allowed to spend more reasoning than the cheap preview
# path. Override MANGA_CONTEXTUALIZER_LLM_MODEL for budget experiments.
_DEFAULT_MODEL = "gpt-5.4"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_DEEPSEEK_URL  = "https://api.deepseek.com/chat/completions"
_OPENAI_URL    = "https://api.openai.com/v1/chat/completions"


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name) or default))
    except Exception:
        return default

# Panels per single Claude call. Smaller batches = lower output token
# pressure. Each panel emits ~120-180 output tokens (more when Claude
# adds merge_reason + scene_understanding + Italian rewrites of
# setting/action/caption). 40 panels × ~180 tokens = 7200 + JSON
# scaffolding ≈ 8000 — fits inside the 16K output cap with headroom
# for Italian-character verbosity.
PANEL_BATCH_SIZE = 40

# Soft caption cap. Captions longer than this are rewritten to a
# sentence-boundary trim or merged.
CAPTION_SOFT_MAX_CHARS = _env_int("MANGA_CONTEXTUALIZER_CAPTION_SOFT_MAX_CHARS", 110)


# ── Gating ───────────────────────────────────────────────────────────────────
def llm_contextualizer_enabled(api_key: str | None = None) -> bool:
    # Use the same resolver as the actual call path so the gate accurately
    # reflects whether the key is reachable (env OR config-file fallback).
    model = _resolve_model().lower()
    if model.startswith("claude"):
        key = _resolve_anthropic_key(api_key)
    elif model.startswith("deepseek"):
        key = _resolve_deepseek_key(api_key)
    else:
        key = _resolve_openai_key(api_key)
    if not key:
        return False
    override = (os.getenv("MANGA_CONTEXTUALIZER_LLM") or "").strip().lower()
    if override in ("0", "false", "no", "off"):
        return False
    return True


def _resolve_model() -> str:
    return _normalize_deepseek_model(
        (os.getenv("MANGA_CONTEXTUALIZER_LLM_MODEL") or _DEFAULT_MODEL).strip()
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


# Back-compat alias for the old single-resolver call signature.
def _resolve_api_key(api_key: str | None = None) -> str | None:
    """Returns the key matching the configured model's provider, or None."""
    model = _resolve_model().lower()
    if model.startswith("claude"):
        return _resolve_anthropic_key(api_key)
    if model.startswith("deepseek"):
        return _resolve_deepseek_key(api_key)
    return _resolve_openai_key(api_key)


# ── Bible / clause helpers ───────────────────────────────────────────────────
def _build_bible_summary(bible: dict | None) -> str:
    if not bible:
        return "{}"
    chars = bible.get("characters") or {}
    slim: dict[str, dict] = {}
    for name, desc in chars.items():
        d = desc or {}
        slim[name] = {
            "aliases":  d.get("aliases") or [],
            "gender":   d.get("gender_presentation") or "",
            "age":      d.get("age_appearance") or "",
            "role":     d.get("role") or d.get("presence") or "",
            "outfit":   (d.get("signature_outfit") or "")[:120],
            "voice":    d.get("voice_visual_cue") or "",
        }
    return json.dumps(slim, ensure_ascii=False, indent=1)


def _build_clause_lookup(clauses: list[dict] | None) -> dict[int, dict]:
    if not clauses:
        return {}
    out: dict[int, dict] = {}
    for c in clauses:
        cid = c.get("clause_id")
        if cid is None:
            continue
        out[int(cid)] = c
    return out


def _slice_clause_text(panel: dict, clause_lookup: dict[int, dict],
                       source_text: str) -> str:
    """Reconstruct the original source-text fragment(s) this panel covers."""
    if not source_text:
        return ""
    cids = panel.get("source_clause_ids") or []
    spans: list[tuple[int, int]] = []
    for cid in cids:
        c = clause_lookup.get(int(cid))
        if not c:
            continue
        s = int(c.get("source_start") or 0)
        e = int(c.get("source_end") or s)
        if e > s:
            spans.append((s, e))
    if not spans:
        return ""
    spans.sort()
    out_parts: list[str] = []
    for s, e in spans:
        out_parts.append(source_text[s:e].strip())
    return " ".join(p for p in out_parts if p)


def _build_spatial_summary(spatial_meta: dict | None) -> str:
    """
    Render the spatial ledger as a compact per-character timeline.

    The planner's spatial_meta dict shape is:
        {
          "spatial_ledger_skipped": bool,
          "spatial_ledger_notes":   [str, ...],
          "spatial_ledger_warnings":[str, ...],
          "spatial_ledger": {
              "chapter_label":    str,
              "timelines":        {char_name: {character, segments: [...]}},
              "validation_notes": [str, ...],
          },
        }
    Older callers may pass the inner ledger dict directly. Accept both.
    """
    if not spatial_meta:
        return "(no spatial ledger available)"
    if (spatial_meta or {}).get("spatial_ledger_skipped"):
        return ("(spatial ledger skipped: "
                f"{spatial_meta.get('spatial_ledger_error', 'unknown')})")
    # Find the inner ledger payload either nested or flat.
    inner = (spatial_meta or {}).get("spatial_ledger")
    if not isinstance(inner, dict):
        inner = spatial_meta  # caller passed inner dict directly
    timelines = inner.get("timelines") or inner.get("character_timelines") or {}
    if not timelines:
        return "(spatial ledger empty)"
    out_lines: list[str] = []
    for name, tl in timelines.items():
        if not isinstance(tl, dict):
            continue
        segs = tl.get("segments") or []
        if not segs:
            continue
        compact = []
        for seg in segs[:8]:  # keep summary tight
            if not isinstance(seg, dict):
                continue
            macro = (seg.get("macro_env") or "?").strip()
            micro = (seg.get("micro_env") or "?").strip()
            try:
                s = int(seg.get("start") or 0)
                e = int(seg.get("end") or s)
            except (TypeError, ValueError):
                s, e = 0, 0
            compact.append(f"chars[{s}-{e}] {macro}/{micro}")
        if compact:
            out_lines.append(f"  {name}: " + " | ".join(compact))
    return "\n".join(out_lines) if out_lines else "(no per-character segments)"


# ── Prompt construction ──────────────────────────────────────────────────────
_SYSTEM_PROMPT = (
    "You are a manga panel CONTEXTUALIZER. You have read the whole chapter "
    "and you understand each character's location, intent, and "
    "perspective at every moment. Your job is to look at a batch of "
    "already-planned panels and decide, for each one:\n"
    "  (a) is this panel a meaningful unit of story, or is it just an "
    "orphan fragment of the previous panel's sentence? If it is a "
    "fragment that adds no new visual beat (e.g., 'whose eyes were "
    "very bright' separated from 'a dark man in the shadows'), set "
    "merge_into_previous=true.\n"
    "  (b) whose POV is this panel — the camera-character whose eyes we "
    "share — and who is the SUBJECT being depicted? When a panel says "
    "a character runs toward another person's house/refuge during a "
    "flee/refuge beat, the POV and subject are the fleeing character; "
    "do NOT depict the destination person or destination interior unless "
    "the panel is explicitly a cutaway or the fleeing character has "
    "arrived there.\n"
    "  (c) does the setting/action need to be rewritten so a downstream "
    "image model can render it without ambiguity? Use the FULL chapter "
    "context to resolve pronouns, deictics ('quel ragazzo', 'lei'), "
    "implicit subjects, and location.\n"
    "  (d) is the caption truncated mid-word, mid-sentence, or so "
    "verbose it would never fit in a manga caption box (>220 chars)? "
    "If yes, rewrite to a clean ≤220-char sentence ending on . ! ? : ; — "
    "or set caption to empty if the meaning is already conveyed by "
    "the action. Never end a caption with ... or ….\n"
    "Always return strict JSON inside a ```json fence; nothing else."
)


def _build_comprehension_summary(comprehension: dict | None) -> str:
    """Compact view of the chapter_comprehender output for the prompt."""
    if not comprehension:
        return "(no chapter comprehension available)"
    parts: list[str] = []
    scenes = comprehension.get("scene_breakdown") or []
    if scenes:
        parts.append("Scenes:")
        for sc in scenes[:30]:
            cr = sc.get("char_range") or [0, 0]
            parts.append(
                f"  scene {sc.get('scene_id','?')} "
                f"[{cr[0] if len(cr)>0 else '?'}-{cr[1] if len(cr)>1 else '?'}] "
                f"loc={sc.get('macro_location','?')!r} "
                f"present={sc.get('characters_present') or []} "
                f"pov={sc.get('pov_default','?')} "
                f"subj={sc.get('subject_default','?')}"
            )
    locks = comprehension.get("character_visual_locks") or {}
    if locks:
        parts.append("\nCharacter visual locks (canonical + transformations):")
        for name, lock in list(locks.items())[:30]:
            canon = lock.get("canonical") or {}
            tr = lock.get("transformations") or []
            tr_summary = ""
            if tr:
                tr_summary = " | transforms: " + ", ".join(
                    f"{t.get('form_name','?')}@"
                    f"{t.get('active_in_ranges') or []}"
                    for t in tr[:4]
                )
            parts.append(
                f"  {name}: hair={canon.get('hair','?')[:40]!r} "
                f"outfit={canon.get('outfit','?')[:60]!r}{tr_summary}"
            )
    contracts = comprehension.get("continuity_contracts") or []
    if contracts:
        parts.append("\nContinuity contracts:")
        for c in contracts[:15]:
            rng = c.get("scope_char_range") or [0, 0]
            parts.append(
                f"  [{rng[0] if len(rng)>0 else '?'}-{rng[1] if len(rng)>1 else '?'}] "
                f"{(c.get('rule') or '')[:140]}"
            )
    return "\n".join(parts) if parts else "(empty comprehension)"


def _build_user_content(
    bible_summary: str,
    chapter_text: str,
    spatial_summary: str,
    comprehension_summary: str,
    panels_chunk: list[dict],
) -> list[dict]:
    stable = (
        "### CHARACTER BIBLE (canonical names + aliases)\n"
        f"{bible_summary}\n\n"
        "### SPATIAL LEDGER SUMMARY (per-character location segments)\n"
        f"{spatial_summary}\n\n"
        "### CHAPTER COMPREHENSION (scenes, identity locks, contracts)\n"
        f"{comprehension_summary}\n\n"
        "### FULL CHAPTER SOURCE TEXT (authoritative context)\n"
        f"{chapter_text}"
    )

    request_panels = []
    for p in panels_chunk:
        request_panels.append({
            "panel_id": p.get("panel_id"),
            "source_clause_ids": p.get("source_clause_ids") or [],
            "source_text_excerpt": p.get("_source_excerpt", "")[:500],
            "characters_present": p.get("characters_present") or [],
            "setting": (p.get("setting") or "")[:300],
            "action":  (p.get("action") or "")[:300],
            "caption": (p.get("caption") or "")[:300],
            "dialog":  [
                {"who": d.get("character"), "text": (d.get("text") or "")[:120]}
                for d in (p.get("dialog") or [])
            ],
            "viewpoint_mode": p.get("viewpoint_mode"),
        })

    request = (
        "### PANELS TO REVIEW\n"
        f"{json.dumps(request_panels, ensure_ascii=False, indent=1)}\n\n"
        "### REQUIRED OUTPUT (strict JSON inside ```json ... ``` fence)\n"
        "{\n"
        '  "panels": [\n'
        '    {\n'
        '      "panel_id": <string, must echo input EXACTLY>,\n'
        '      "merge_into_previous": <bool>,\n'
        '      "merge_reason": <short string or "">,\n'
        '      "pov_character": <bible name or "Narrator">,\n'
        '      "subject": <bible name or "Scene">,\n'
        '      "setting":  <rewritten setting or null to keep current>,\n'
        '      "action":   <rewritten action  or null to keep current>,\n'
        '      "caption":  <rewritten caption or null to keep, '
        '                   "" to clear>,\n'
        '      "scene_understanding": <one-sentence note for the renderer>\n'
        '    }, ...\n'
        '  ]\n'
        "}\n\n"
        "MANDATORY OUTPUT RULES — read carefully:\n"
        "- You MUST emit one entry for EVERY input panel; the array length "
        "  must match the input length. No duplicates, no skips.\n"
        "- Every entry MUST include `panel_id` — copy the value verbatim "
        "  from the input. Entries without panel_id will be discarded.\n"
        "\n"
        "- AGGRESSIVE merge_into_previous policy. The planner over-splits "
        "  Italian sentences. Set merge_into_previous=true LIBERALLY when "
        "  ANY of these apply:\n"
        "    * the panel has no characters_present and no dialog and the "
        "      caption is < 80 chars; OR\n"
        "    * the panel is one of ≥ 2 sequential narrator-only panels "
        "      describing the same beat — keep the most cinematic one "
        "      and merge the rest; OR\n"
        "    * the panel's source_text_excerpt starts with a "
        "      continuation marker: relative pronouns ('che', 'cui', "
        "      'whose'), conjunctions ('e', 'ma', 'però', 'and', 'but'), "
        "      adverbs of continuation ('poi', 'quindi', 'allora', "
        "      'inoltre', 'mentre'); OR\n"
        "    * the panel describes the same action as the previous panel "
        "      from a slightly different angle (no new beat).\n"
        "  TARGET: at least 15-25% of panels in any chunk should be "
        "  marked merge_into_previous. Under-merging is a failure.\n"
        "\n"
        "- AGGRESSIVE caption rewrites. RE-EMIT the caption field "
        "  (NOT null) for every panel where:\n"
        "    * the existing caption ends with ... or …, or does NOT end "
        "      with . ! ? : ; » \" ' — truncated mid-word/sentence;\n"
        "    * the existing caption contains source-text artifacts like "
        "      multiple newlines, 'Episodio N', misplaced quote marks, "
        "      or fragment salad ('si ma mi chiamo [nome] Episodio 1 "
        "      Era una notte calma');\n"
        "    * the existing caption is empty but the source_text_excerpt "
        "      contains a quotable narrator beat — write a clean Italian "
        "      caption ≤ 220 chars from it;\n"
        "    * the existing caption is over 220 chars (manga caption box "
        "      can't fit it).\n"
        "  Use Italian narration style with proper punctuation: « » for "
        "  speech, em-dashes for asides, full stops on sentences. "
        "  Do NOT use ellipses for caption truncation; clear the caption "
        "  instead of leaving a hanging phrase.\n"
        "  Do NOT move spoken dialogue into caption text. Captions are for "
        "  narrator prose only; existing dialog[] lines must remain the only "
        "  source of speech bubbles.\n"
        "\n"
        "- AGGRESSIVE setting rewrites. Replace `setting` with a concrete "
        "  Italian image-model prompt when the existing setting is the "
        "  planner's `scene N. location=X. continuity_env=Y...` "
        "  technical-format string. Read CHAPTER_TEXT around the panel's "
        "  source_text_excerpt and write a 1-2-sentence concrete visual "
        "  description (e.g., 'Camera da letto poco illuminata. Notte. "
        "  Luci fioche provenienti da una finestra esterna') that an "
        "  image model can render.\n"
        "\n"
        "- AGGRESSIVE POV / subject disambiguation. ALWAYS emit "
        "  pov_character and subject (never both 'Narrator'/'Scene' "
        "  unless the panel is a pure environment cutaway). Use the "
        "  CHAPTER COMPREHENSION scene blocks above — each scene has a "
        "  pov_default and subject_default; copy them when in doubt.\n"
        "\n"
        "- Never invent characters not in the bible.\n"
        "- Do not include any prose outside the JSON fence."
    )

    return [
        {
            "type": "text",
            "text": stable,
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": request},
    ]


# ── Provider-routed LLM call ─────────────────────────────────────────────────
async def _call_claude(
    api_key: str,
    model: str,
    system_prompt: str,
    user_content: list[dict] | str,
    max_output_tokens: int = 8192,
) -> str:
    """
    Routes to Anthropic, DeepSeek, or OpenAI based on the `model` slug.

    user_content shape:
      - For Anthropic: list[dict] with cache_control blocks (preferred)
      - For DeepSeek/OpenAI: list[dict] is automatically flattened to a
        single string (cache_control is silently ignored)
    """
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
        "model":      model,
        "max_tokens": max_output_tokens,
        "system":     system_prompt,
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


async def _call_openai_compat_payload(
    url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_content: list[dict] | str,
    max_output_tokens: int,
) -> str:
    """OpenAI-compatible /v1/chat/completions (used by OpenAI + DeepSeek)."""
    if isinstance(user_content, list):
        # Flatten cache_control blocks to a single string.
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
            timeout_s=360,
            max_attempts=5,
            temperature=0.05,
            max_output_tokens=max_output_tokens,
            error_context="panel-contextualizer",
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
    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"] or ""


# Match a fenced JSON block. The trailing fence is OPTIONAL so that
# truncated responses (cut off mid-string at the max_tokens cap) still
# match — the repair fallback below salvages partial JSON.
_JSON_FENCE_RE = re.compile(
    r"```(?:json)?\s*(\{[\s\S]*?)(?:```|$)", re.IGNORECASE,
)


def _parse_json(raw: str) -> dict:
    """
    Extract JSON from a possibly fenced and/or truncated LLM response.

    Strategy:
      1. Look for a ```json``` (or ```...```) fenced block; if found, use
         the captured payload (which may be unterminated when the LLM
         hit its output cap).
      2. Else, find the first '{' and the matching last '}' (or end of
         string when the response was truncated).
      3. Try json.loads.
      4. On failure, try cleaning trailing commas.
      5. On STILL failure, hand off to openai_client._repair_truncated_json
         which closes unterminated strings + balances open containers.
    """
    if not raw:
        return {}
    m = _JSON_FENCE_RE.search(raw)
    candidate = m.group(1).rstrip() if m else None
    if candidate is None:
        s = raw.find("{")
        if s != -1:
            # Use last '}' if it appears, else everything to end.
            e = raw.rfind("}")
            if e > s:
                candidate = raw[s:e + 1]
            else:
                candidate = raw[s:]
    if not candidate:
        return {}
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        cleaned = re.sub(r",(\s*[}\]])", r"\1", candidate)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
    # Final fallback: tolerant truncation repair.
    try:
        from manga_agents.openai_client import _repair_truncated_json
        repaired = _repair_truncated_json(candidate)
        if isinstance(repaired, dict):
            return repaired
    except Exception:
        pass
    return {}


# ── Apply revisions ──────────────────────────────────────────────────────────
def _trim_to_sentence_boundary(s: str, soft_max: int = CAPTION_SOFT_MAX_CHARS) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"(?i)^\s*(?:episodio|episode|capitolo|chapter)\s+[\wIVXLCDM\d]+\s*[:.-]?\s*", "", s).strip()
    s = re.sub(r"(?:\.{3,}|…)+\s*$", "", s).strip()
    bad_end = {
        "e", "ed", "ma", "che", "cui", "di", "a", "ad", "da", "con",
        "per", "su", "in", "to", "of", "and", "or", "but", "that",
        "whose", "which", "while", "then", "quasi", "almost",
    }

    def _finish(candidate: str) -> str:
        candidate = re.sub(r"\s+", " ", candidate or "").strip(" ,;:-—")
        if not candidate:
            return ""
        words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", candidate.lower())
        if words and words[-1].strip("'") in bad_end:
            return ""
        if not re.search(r"[.!?:;»\"'”’)\]]$", candidate):
            candidate += "."
        if candidate and candidate[0].islower():
            candidate = candidate[0].upper() + candidate[1:]
        return candidate

    if len(s) <= soft_max:
        return _finish(s)
    # Try to cut at last sentence terminator within soft_max.
    window = s[:soft_max]
    for ch in (".", "!", "?", ":", ";"):
        i = window.rfind(ch)
        if i >= soft_max // 2:
            return _finish(window[: i + 1])
    # Fallback: last whitespace.
    sp = window.rfind(" ")
    return _finish(window[:sp]) if sp > 0 else ""


def _apply_revisions(
    panels: list[dict],
    revisions_by_id: dict[str, dict],
) -> tuple[list[dict], int, int, int]:
    """
    Returns:
      (new_panels, n_revised, n_merged, n_skipped_no_revision)
    """
    n_revised = 0
    n_merged = 0
    n_skipped = 0
    out: list[dict] = []
    pending_merge_text: list[str] = []  # carried into next surviving panel

    for p in panels:
        pid = p.get("panel_id") or ""
        rev = revisions_by_id.get(pid) or {}
        if not rev:
            n_skipped += 1
            # Still flush any pending merge into this panel's caption.
            if pending_merge_text and out:
                _merge_pending_into(out[-1], pending_merge_text)
                pending_merge_text = []
            out.append(p)
            continue

        if rev.get("merge_into_previous") and out and _safe_to_merge_panels(out[-1], p):
            # Capture the panel's source-text excerpt for caption merge.
            text_blob = " ".join([
                (p.get("caption") or "").strip(),
                p.get("_source_excerpt", "").strip(),
            ]).strip()
            if text_blob:
                pending_merge_text.append(text_blob)
            _merge_source_metadata(out[-1], p)
            n_merged += 1
            continue

        # Surviving panel: flush any prior pending-merge first.
        new_p = dict(p)
        if pending_merge_text:
            _merge_pending_into(new_p, pending_merge_text)
            pending_merge_text = []

        # Apply per-field revisions.
        revised_any = False
        for fld in ("setting", "action", "caption"):
            val = rev.get(fld, None)
            if val is None:
                continue
            new_p[fld] = _trim_to_sentence_boundary(str(val))
            revised_any = True
        # Annotate POV / subject / scene understanding for downstream prompt.
        for fld_in, fld_out in (
            ("pov_character", "pov_character_llm"),
            ("subject", "subject_llm"),
            ("scene_understanding", "scene_understanding_llm"),
        ):
            v = rev.get(fld_in)
            if v:
                new_p[fld_out] = v
                revised_any = True
        if revised_any:
            n_revised += 1

        out.append(new_p)

    # Trailing pending-merge with no surviving panel after it: append to last.
    if pending_merge_text and out:
        _merge_pending_into(out[-1], pending_merge_text)

    return out, n_revised, n_merged, n_skipped


def _safe_to_merge_panels(prev: dict, cur: dict) -> bool:
    """Reject LLM merges that would collapse distinct dialogue or scenes."""
    if prev.get("dialog") or cur.get("dialog"):
        return False
    prev_scene = prev.get("source_scene_id")
    cur_scene = cur.get("source_scene_id")
    if prev_scene is not None and cur_scene is not None and prev_scene != cur_scene:
        return False
    excerpt = f"{cur.get('_source_excerpt') or ''} {cur.get('caption') or ''}".lower()
    if re.search(r"\bepisodio\s+\w+|\bepisode\s+\w+", excerpt):
        return False
    try:
        prev_end = int(prev.get("source_end") or 0)
        cur_start = int(cur.get("source_start") or 0)
        if prev_end and cur_start and abs(cur_start - prev_end) > 360:
            return False
    except Exception:
        pass
    return True


def _merge_pending_into(target: dict, fragments: list[str]) -> None:
    if not fragments:
        return
    cur = (target.get("caption") or "").strip()
    extra = " ".join(f.strip() for f in fragments if f.strip())
    merged = (cur + " " + extra).strip() if cur else extra
    target["caption"] = _trim_to_sentence_boundary(merged)
    target["caption_merged_from"] = (target.get("caption_merged_from") or 0) + len(fragments)


def _merge_source_metadata(target: dict, merged_panel: dict) -> None:
    """Preserve source anchors when a fragment panel is merged away."""
    ids = list(target.get("source_clause_ids") or [])
    for cid in (merged_panel.get("source_clause_ids") or []):
        if cid not in ids:
            ids.append(cid)
    if ids:
        target["source_clause_ids"] = ids
    for key, chooser in (("source_start", min), ("source_end", max)):
        vals: list[int] = []
        for p in (target, merged_panel):
            try:
                vals.append(int(p.get(key)))
            except Exception:
                pass
        if vals:
            target[key] = chooser(vals)
    extra = (merged_panel.get("_source_excerpt") or "").strip()
    if extra:
        cur = (target.get("_source_excerpt") or "").strip()
        joined = f"{cur} {extra}".strip() if cur else extra
        target["_source_excerpt"] = joined[:900]


# ── Public API ───────────────────────────────────────────────────────────────
async def contextualize_panels_with_claude(
    panels: list[dict],
    bible: dict | None,
    source_text: str,
    spatial_meta: dict | None = None,
    clauses: list[dict] | None = None,
    comprehension: dict | None = None,
    anthropic_api_key: str | None = None,
    model: str | None = None,
) -> tuple[list[dict], dict]:
    """
    Returns (revised_panels, stats_dict).

    stats_dict keys:
      - enabled:              bool — whether the pass actually ran
      - reason_disabled:      str  — explanation when not enabled
      - panels_in:            int
      - panels_out:           int  — after merges
      - n_revised:            int
      - n_merged:             int
      - n_skipped:            int  — no LLM revision returned (kept as-is)
      - llm_calls:            int
      - error:                str  — last error if any (empty when OK)
    """
    stats: dict[str, Any] = {
        "enabled":         False,
        "reason_disabled": "",
        "panels_in":       len(panels or []),
        "panels_out":      len(panels or []),
        "n_revised":       0,
        "n_merged":        0,
        "n_skipped":       0,
        "llm_calls":       0,
        "error":           "",
    }

    if not panels:
        stats["reason_disabled"] = "no_panels"
        return panels, stats

    api_key = _resolve_api_key(anthropic_api_key)
    if not api_key:
        stats["reason_disabled"] = "no_anthropic_api_key"
        return panels, stats
    if not llm_contextualizer_enabled(api_key):
        stats["reason_disabled"] = "MANGA_CONTEXTUALIZER_LLM=off"
        return panels, stats

    stats["enabled"] = True
    model_slug = _normalize_deepseek_model((model or _resolve_model()).strip())

    # Build inputs.
    bible_summary = _build_bible_summary(bible)
    spatial_summary = _build_spatial_summary(spatial_meta)
    comprehension_summary = _build_comprehension_summary(comprehension)
    clause_lookup = _build_clause_lookup(clauses)

    # Annotate each panel with its source-text excerpt (in-memory only).
    panels_with_excerpts: list[dict] = []
    for p in panels:
        np = dict(p)
        np["_source_excerpt"] = _slice_clause_text(p, clause_lookup, source_text)
        panels_with_excerpts.append(np)

    # Chunk and call.
    revisions_by_id: dict[str, dict] = {}
    last_error = ""
    per_call_stats: list[dict] = []
    for chunk_start in range(0, len(panels_with_excerpts), PANEL_BATCH_SIZE):
        chunk = panels_with_excerpts[chunk_start:chunk_start + PANEL_BATCH_SIZE]
        user_content = _build_user_content(
            bible_summary=bible_summary,
            chapter_text=source_text or "",
            spatial_summary=spatial_summary,
            comprehension_summary=comprehension_summary,
            panels_chunk=chunk,
        )
        try:
            raw = await _call_claude(
                api_key=api_key,
                model=model_slug,
                system_prompt=_SYSTEM_PROMPT,
                user_content=user_content,
                max_output_tokens=16000,  # ~2x headroom over 40-panel chunks
            )
            stats["llm_calls"] += 1
        except httpx.HTTPStatusError as e:
            last_error = f"HTTP {e.response.status_code}: {(e.response.text or '')[:200]}"
            print(f"[panel_contextualizer] HTTP error chunk@{chunk_start}: {last_error}",
                  flush=True)
            continue
        except Exception as e:
            last_error = f"{type(e).__name__}: {str(e)[:200]}"
            print(f"[panel_contextualizer] error chunk@{chunk_start}: {last_error}",
                  flush=True)
            continue

        parsed = _parse_json(raw) or {}
        items = parsed.get("panels") or []
        items_with_pid = 0
        items_marking_merge = 0
        items_with_field_rewrite = 0
        for item in items:
            pid = item.get("panel_id")
            if not pid:
                continue
            items_with_pid += 1
            if item.get("merge_into_previous"):
                items_marking_merge += 1
            if any(item.get(f) is not None and item.get(f) != ""
                   for f in ("setting", "action", "caption")):
                items_with_field_rewrite += 1
            revisions_by_id[pid] = item
        per_call_stats.append({
            "chunk_start": chunk_start,
            "chunk_size": len(chunk),
            "raw_len": len(raw),
            "items_returned": len(items),
            "items_with_pid": items_with_pid,
            "items_marking_merge": items_marking_merge,
            "items_with_field_rewrite": items_with_field_rewrite,
        })
        print(
            f"[panel_contextualizer] chunk@{chunk_start} ({len(chunk)} panels): "
            f"raw={len(raw)} items={len(items)} with_pid={items_with_pid} "
            f"merge_marks={items_marking_merge} rewrites={items_with_field_rewrite}",
            flush=True,
        )

    if last_error:
        stats["error"] = last_error
    stats["per_call"] = per_call_stats

    # Apply revisions, drop merged panels.
    revised_panels, n_rev, n_merged, n_skipped = _apply_revisions(
        panels_with_excerpts, revisions_by_id,
    )
    # Strip private excerpt field before returning (planner doesn't persist it).
    cleaned: list[dict] = []
    for p in revised_panels:
        np = dict(p)
        np.pop("_source_excerpt", None)
        cleaned.append(np)

    stats["panels_out"] = len(cleaned)
    stats["n_revised"] = n_rev
    stats["n_merged"] = n_merged
    stats["n_skipped"] = n_skipped

    return cleaned, stats
