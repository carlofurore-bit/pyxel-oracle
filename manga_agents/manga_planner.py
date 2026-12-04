"""
Pyxel Oracle — MangaPlanner Agent
v4 — Enforces: verbatim dialog in source language, emotional continuity
     between panels, character transformation states.
"""

import json
import math
import os
import asyncio
import httpx
import re
import random
from collections import Counter
from typing import Any, Optional

from manga_agents.llm_router import chat_json_any
from manga_agents.lettering_payload import apply_lettering_payload_to_panels
from manga_agents.openai_client import needs_responses_api
from manga_agents.prompt_builder import _detect_hybrid_panel_focus
from manga_agents.narrative_contracts import (
    _first_character_offsets,
    apply_narrative_contracts_to_panels,
)
from manga_agents.spatial_ledger import (
    apply_ledger_to_clauses,
    apply_ledger_to_panels,
    build_spatial_ledger_llm,
    spatial_ledger_enabled,
    validate_and_repair_ledger,
)

PLANNER_MODELS = {
    "budget":   "gpt-4o-mini",
    "standard": "gpt-4o",
    "premium":  "gpt-4o",
}

# ── Panel density tuning ──────────────────────────────────────────────────────
# Base words per panel (adjusted upward when dialog/thoughts are dense)
WORDS_PER_PANEL = {
    "manga":          28,   # was 40 — more panels for dialog/thoughts
    "manhwa":         24,   # was 35
    "comic_book":     32,   # was 45
    "childrens_book": 20,   # was 25
}
MIN_PANELS_PER_CHAPTER = 12
MAX_PANELS_PER_CHAPTER = 999  # No artificial cap — scale with content

PANELS_PER_PAGE = {
    "manga":          6,
    "manhwa":         4,
    "comic_book":     6,
    "childrens_book": 3,
}

SPOKEN_DIALOG_TYPES = {"speech", "thought", "shout", "whisper"}
NON_SPEECH_QUOTE_TYPES = {"narration_label", "frontmatter_quote"}


def _extract_responses_api_text_planner(raw: dict) -> str:
    """Extract text content from a /v1/responses response (manga_planner helper)."""
    try:
        return raw["output"][0]["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        pass
    try:
        return raw["output"][0]["text"]
    except (KeyError, IndexError, TypeError):
        pass
    try:
        return raw["output_text"]
    except (KeyError, TypeError):
        pass
    raise ValueError(
        f"[manga_planner] Cannot extract text from Responses API: keys={list(raw.keys())}"
    )


async def _post_openai_chat_json_with_retry(
    *,
    openai_api_key: str,
    payload: dict,
    timeout_s: int = 90,
    max_attempts: int = 6,
    base_delay_s: float = 2.0,
    error_context: str = "",
) -> dict:
    """
    Call OpenAI with robust retry/backoff for transient failures.

    Routing policy (transparent to callers):
    - gpt-5 / o3 / o4  → /v1/responses  (these reject json_object on chat/completions)
    - all others        → /v1/chat/completions

    400 Bad Request is NON-retryable — raises ValueError immediately.
    429 / 5xx / network → retried with exponential back-off.

    Always returns a dict shaped like Chat Completions so call sites are unchanged:
      {"choices": [{"message": {"content": "<json string>"}}]}
    """
    model = str(payload.get("model") or "").strip()
    ctx_str = f" for {error_context}" if error_context else ""
    last_error: Exception | None = None

    # ── Route gpt-5 / o3 / o4 → Responses API ──────────────────────────────
    if needs_responses_api(model):
        temperature = float(payload.get("temperature") or 0.1)
        messages    = payload.get("messages") or []
        responses_payload: dict = {
            "model":       model,
            "temperature": temperature,
            "text":        {"format": {"type": "json_object"}},
            "input":       messages,
        }
        if payload.get("max_tokens"):
            responses_payload["max_output_tokens"] = payload["max_tokens"]

        url     = "https://api.openai.com/v1/responses"
        headers = {"Authorization": f"Bearer {openai_api_key}",
                   "Content-Type": "application/json"}
        for attempt in range(max_attempts):
            try:
                async with httpx.AsyncClient(timeout=timeout_s) as client:
                    resp = await client.post(url, headers=headers, json=responses_payload)
                if resp.status_code == 400:
                    try:
                        body = resp.json()
                        msg  = (body.get("error") or {}).get("message") or resp.text[:400]
                    except Exception:
                        msg  = resp.text[:400]
                    raise ValueError(
                        f"[manga_planner]{ctx_str} 400 Bad Request on /v1/responses "
                        f"(model={model}): {msg}"
                    )
                if resp.status_code in {429, 500, 502, 503, 504}:
                    raise httpx.HTTPStatusError(
                        f"transient {resp.status_code}",
                        request=resp.request, response=resp,
                    )
                resp.raise_for_status()
                raw  = resp.json()
                text = _extract_responses_api_text_planner(raw)
                # Wrap in Chat Completions shape so existing call sites are unchanged
                return {"choices": [{"message": {"content": text}}]}
            except ValueError:
                raise   # 400 — non-retryable
            except (httpx.ReadTimeout, httpx.ConnectTimeout,
                    httpx.NetworkError, httpx.HTTPStatusError) as e:
                last_error = e
                if attempt >= max_attempts - 1:
                    break
                delay_s = min(base_delay_s * (2 ** attempt), 30.0) + random.uniform(0.0, 0.9)
                print(
                    f"[manga_planner] Responses API retry {attempt + 1}/{max_attempts - 1}"
                    f"{ctx_str}: {e!s:.80} — retry in {delay_s:.1f}s"
                )
                await asyncio.sleep(delay_s)
            except Exception as e:
                last_error = e
                break
        if last_error:
            raise last_error
        raise RuntimeError(f"[manga_planner]{ctx_str} all {max_attempts} Responses API attempts failed")

    # ── Standard path → Chat Completions ───────────────────────────────────
    url     = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {openai_api_key}"}
    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 400:
                try:
                    body = resp.json()
                    msg  = (body.get("error") or {}).get("message") or resp.text[:400]
                except Exception:
                    msg  = resp.text[:400]
                raise ValueError(
                    f"[manga_planner]{ctx_str} 400 Bad Request on chat/completions "
                    f"(model={model}): {msg}"
                )
            if resp.status_code in {429, 500, 502, 503, 504}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:400]
                raise httpx.HTTPStatusError(
                    f"transient_openai_error status={resp.status_code} request_id={req_id} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp.json()
        except ValueError:
            raise   # 400 — non-retryable
        except (httpx.ReadTimeout, httpx.ConnectTimeout,
                httpx.NetworkError, httpx.HTTPStatusError) as e:
            last_error = e
            if attempt >= max_attempts - 1:
                break
            delay_s = min(base_delay_s * (2 ** attempt), 30.0) + random.uniform(0.0, 0.9)
            ctx = f" for {error_context}" if error_context else ""
            print(
                f"[manga_planner] OpenAI retry {attempt + 1}/{max_attempts - 1}{ctx}: {e!s:.80} — "
                f"Sleeping {delay_s:.1f}s"
            )
            await asyncio.sleep(delay_s)
        except Exception as e:
            last_error = e
            break
    if last_error:
        raise last_error
    raise RuntimeError("openai_chat_request_failed")



def _build_source_scene_ledger(source_text: str, bible: dict | None = None) -> list[dict]:
    """
    Deterministic, word-level scene ledger built directly from source text.
    Each sentence-like unit is tagged with:
    - source position span
    - voice class (narration/speech/thought)
    - mentioned characters (alias-aware)
    - coarse environment tags (inside/outside/rain/etc.)
    - scene_id (contiguous block with stable context)
    """
    if not source_text:
        return []
    alias_map = _build_alias_to_primary_map(bible)
    chars_meta = (bible or {}).get("characters", {}) or {}
    # Visual candidates: active/background are drawable; mentioned-only are not.
    visual_candidates = set()
    for name, meta in chars_meta.items():
        meta = meta or {}
        if meta.get("presence", "active") not in ("active", "background"):
            continue
        # Exclude noisy non-character entries (locations/concepts) from visual cast.
        has_visual_identity = bool(
            (meta.get("signature_outfit") or "").strip()
            or (meta.get("gender_presentation") or "").strip()
            or (meta.get("age_appearance") or "").strip()
            or (meta.get("hair") or "").strip()
            or (meta.get("eyes") or "").strip()
        )
        if has_visual_identity:
            visual_candidates.add(name)
    known = set(visual_candidates)
    for k, v in alias_map.items():
        if v in visual_candidates:
            known.add(v)

    env_inside = ("inside", "indoor", "room", "house", "home", "stanza", "casa", "interno", "camera", "aula")
    env_outside = ("outside", "outdoor", "street", "strada", "road", "cortile", "esterno", "piazza")
    env_weather = ("rain", "pioggia", "storm", "tempesta", "sangue", "blood rain")
    transition_markers = (
        "nel frattempo", "meanwhile", "più tardi", "later", "dopo", "the next day",
        "flashback", "tempo prima", "ritorno", "back to", "poi",
    )
    thought_markers = (
        "pensò", "pensava", "si disse", "si chiese", "riflett", "thought", "wondered", "riflettendo",
    )

    ledger: list[dict] = []
    scene_id = 1
    prev_env = ""
    unit_re = re.compile(r"[^\n.!?…]+(?:[.!?…]+|$)", flags=re.MULTILINE)
    for m in unit_re.finditer(source_text):
        raw = (m.group(0) or "").strip()
        if not raw:
            continue
        low = raw.lower()
        voice = "narration"
        if re.search(r'[\"«»“”]', raw):
            voice = "speech"
        elif any(t in low for t in thought_markers):
            voice = "thought"

        chars: list[str] = []
        for name in known:
            if not name:
                continue
            for mm in re.finditer(rf"\b{re.escape(name.lower())}\b", low):
                w0 = max(0, mm.start() - 40)
                w1 = min(len(low), mm.end() + 40)
                local = low[w0:w1]
                # Mention-only references should not become visible cast.
                mention_only = any(
                    mk in local for mk in (
                        "vittoria contro", "contro ", "ricord", "pensò a", "parlò di",
                        "menzion", "si diceva", "si racconta", "leggenda di", "storia di",
                    )
                )
                presence_cue = any(
                    pk in local for pk in (
                        "stava", "si ferm", "si volt", "sorrid", "guard", "entra", "arriv",
                        "compare", "appar", "si avvicin", "parla", "disse", "rispose", "urlò",
                    )
                )
                local_location_ref = bool(
                    re.search(
                        rf"\b(a|in|nel|nella|at|inside|outside)\s+{re.escape(name.lower())}\b",
                        local,
                    )
                )
                if mention_only and not presence_cue:
                    continue
                if local_location_ref and not presence_cue:
                    continue
                canon = alias_map.get(_name_key(name), name)
                if canon not in chars:
                    chars.append(canon)

        env_tags: list[str] = []
        if any(k in low for k in env_inside):
            env_tags.append("inside")
        if any(k in low for k in env_outside):
            env_tags.append("outside")
        if any(k in low for k in env_weather):
            env_tags.append("weather")
        env_key = "+".join(sorted(env_tags)) if env_tags else ""

        is_break = any(k in low for k in transition_markers)
        if ledger:
            if is_break:
                scene_id += 1
            elif env_key and prev_env and env_key != prev_env:
                scene_id += 1
        if env_key:
            prev_env = env_key

        ledger.append(
            {
                "scene_id": scene_id,
                "start": m.start(),
                "end": m.end(),
                "voice": voice,
                "characters": chars,
                "env_tags": env_tags,
                "text": raw[:320],
            }
        )
    return ledger




def _count_dialog_lines(text: str) -> int:
    """
    Count approximate dialog + thought lines in the source text.
    Looks for: quoted speech ("..."), thought indicators, dialog punctuation.
    """
    import re
    # Count quoted strings (speech)
    quotes = len(re.findall(r'[""«].*?[""»]', text))
    # Count thought/internal monologue indicators (multi-language)
    thought_markers = len(re.findall(
        r'\b(pensò|pensava|si disse|si chiese|rifletté|thought|wondered|'
        r'reflected|muttered|murmured|susurró|pensa|thinking)\b',
        text, re.IGNORECASE
    ))
    return quotes + thought_markers


def _normalize_dialog_text(text: str) -> str:
    """Normalize dialog text for duplicate detection."""
    t = (text or "").strip().lower()
    t = t.replace("�", "'")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"[^a-z0-9à-ú]+", " ", t)
    t = re.sub(r"\s+", " ", t)
    t = t.strip()
    return t


def _coerce_text(v) -> str:
    """Safely coerce planner fields to a flat string."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return " ".join(_coerce_text(x) for x in v if x is not None)
    if isinstance(v, dict):
        return " ".join(_coerce_text(x) for x in v.values() if x is not None)
    return str(v)


def _extract_json_object_fragment(raw: str) -> str:
    """Best-effort extraction of the outermost JSON object from noisy output."""
    if not raw:
        return raw
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        return raw[start:end + 1]
    return raw




def _infer_speaker_from_source(source_text: str, line_text: str) -> str | None:
    """
    Best-effort speaker attribution from source text.
    Looks for nearby patterns like:
    - "line", disse NAME
    - NAME disse: "line"
    """
    if not line_text or not source_text:
        return None

    # Conservative local attribution only: avoid global false matches.
    raw_line = line_text.strip()
    if not raw_line:
        return None
    probe = re.escape(raw_line[:120])
    hit = re.search(probe, source_text, flags=re.IGNORECASE)
    if not hit:
        short = raw_line[:48].strip()
        if not short:
            return None
        hit = re.search(re.escape(short), source_text, flags=re.IGNORECASE)
        if not hit:
            return None

    lo = max(0, hit.start() - 180)
    hi = min(len(source_text), hit.end() + 180)
    local = source_text[lo:hi]

    name_pat = r"([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+(?:\s+[A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)?)"
    speech_verbs = r"(?:disse|diceva|dice|rispose|rispondeva|urlò|sussurrò|mormorò|chiese|gridò|aggiunse|spiegò|bisbigliò)"
    thought_verbs = r"(?:pensò|pensava|riflett[eé]|stava riflettendo)"
    is_quote_like = bool(re.search(r'[\"«»“”]', raw_line))
    verbs = speech_verbs if is_quote_like else rf"(?:{speech_verbs}|{thought_verbs})"
    candidates = []
    patterns = [
        rf"{name_pat}\s+{verbs}",
        rf"{verbs}\s+{name_pat}",
        rf"{name_pat}\s*[,;:]\s*{verbs}",
        rf"{verbs}\s*[,;:]\s*{name_pat}",
    ]
    for p in patterns:
        for m in re.finditer(p, local, flags=re.IGNORECASE):
            groups = [g for g in m.groups() if g]
            if not groups:
                continue
            # pick group that looks like a name token.
            for g in groups:
                if re.match(r"[A-ZÀ-Ú]", g):
                    candidates.append(g.strip())
                    break

    uniq = []
    for c in candidates:
        if c not in uniq:
            uniq.append(c)
    if len(uniq) == 1:
        return uniq[0]
    return None


def _dedupe_and_fix_dialog_speakers(panels: list[dict], source_text: str) -> list[dict]:
    """
    Remove duplicate dialog lines across adjacent panels and keep the best speaker.
    This specifically targets glitchy "same line said by wrong character then repeated".
    """
    # Build a quick index of normalized line -> inferred speaker from source.
    inferred_map: dict[str, str] = {}
    for panel in panels:
        for d in (panel.get("dialog") or []):
            norm = _normalize_dialog_text(d.get("text", ""))
            if not norm:
                continue
            if norm not in inferred_map:
                inferred = _infer_speaker_from_source(source_text, d.get("text", ""))
                if inferred:
                    inferred_map[norm] = inferred

    for i in range(len(panels) - 1):
        cur = panels[i]
        nxt = panels[i + 1]
        cur_dialog = cur.get("dialog") or []
        nxt_dialog = nxt.get("dialog") or []
        if not cur_dialog or not nxt_dialog:
            continue

        # Compare every pair to catch repeated lines in consecutive panels.
        for c in list(cur_dialog):
            c_norm = _normalize_dialog_text(c.get("text", ""))
            if not c_norm:
                continue
            for n in list(nxt_dialog):
                n_norm = _normalize_dialog_text(n.get("text", ""))
                if c_norm != n_norm or not n_norm:
                    continue

                c_speaker = (c.get("character") or "").strip()
                n_speaker = (n.get("character") or "").strip()
                inferred = inferred_map.get(c_norm)

                # Decide which duplicate to keep.
                keep_next = False
                if inferred:
                    if n_speaker.lower() == inferred.lower() and c_speaker.lower() != inferred.lower():
                        keep_next = True
                    elif c_speaker.lower() == inferred.lower() and n_speaker.lower() != inferred.lower():
                        keep_next = False
                    else:
                        keep_next = True
                else:
                    # No attribution confidence: keep later mention to reduce premature wrong bubbles.
                    keep_next = True

                if keep_next:
                    if c in cur_dialog:
                        cur_dialog.remove(c)
                else:
                    if n in nxt_dialog:
                        nxt_dialog.remove(n)

        cur["dialog"] = cur_dialog
        nxt["dialog"] = nxt_dialog

    # Ensure speaking characters are listed in characters_present.
    for p in panels:
        chars = p.get("characters_present") or []
        for d in (p.get("dialog") or []):
            speaker = (d.get("character") or "").strip()
            if not speaker or speaker.lower() == "narrator":
                continue
            if speaker not in chars:
                chars.append(speaker)
        p["characters_present"] = chars

    return panels


def _reassign_dialog_speakers_from_source(panels: list[dict], source_text: str) -> list[dict]:
    """Reassign dialog speaker when source attribution is confidently detected."""
    for p in panels:
        dialogs = p.get("dialog") or []
        for d in dialogs:
            t = d.get("type", "speech")
            if t == "narration":
                continue
            current = (d.get("character") or "").strip()
            if current and current.lower() not in ("unknown", "narrator"):
                # Keep existing explicit speaker; avoid aggressive overrides.
                continue
            line = d.get("text", "")
            inferred = _infer_speaker_from_source(source_text, line)
            if inferred:
                d["character"] = inferred
        p["dialog"] = dialogs
    return panels


def _normalize_action_signature(action: str) -> str:
    a = (action or "").lower()
    a = re.sub(r"[^a-zà-ú0-9\s]", " ", a)
    a = re.sub(r"\s+", " ", a).strip()
    # remove weak temporal fillers
    a = re.sub(r"\b(mentre|poi|quindi|allora|infine|suddenly|then|after)\b", "", a)
    a = re.sub(r"\s+", " ", a).strip()
    return a


def _first_episode_body_pos(source_text: str) -> int:
    """Return the first real episode heading end, so front matter stays context."""
    if not source_text:
        return 0
    m = re.search(
        r"(?im)^\s*(?:episodio|episode)\s+\w+[^\n\r]*[\r\n]+",
        source_text,
    )
    return m.end() if m else 0


def _extract_quoted_lines(source_text: str) -> list[str]:
    """Extract quoted dialog lines from source text."""
    if not source_text:
        return []
    body_pos = _first_episode_body_pos(source_text)
    quote_re = re.compile(r"[\"“”«»]([^\"“”«»]{2,220})[\"“”«»]")
    out = []
    for m in quote_re.finditer(source_text):
        if body_pos and m.start() < body_pos:
            continue
        ln = m.group(1)
        t = ln.strip()
        if t and len(t.split()) >= 2:
            out.append(t)
    # preserve order, dedupe
    seen = set()
    uniq = []
    for l in out:
        n = _normalize_dialog_text(l)
        if n and n not in seen:
            seen.add(n)
            uniq.append(l)
    return uniq


def _source_quote_records(
    source_text: str,
    bible: dict | None = None,
) -> dict[str, list[dict]]:
    """Index real quoted source lines with source positions and best speakers."""
    if not source_text:
        return {}
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible or {}).get("characters", {}).keys())
    quote_re = re.compile(
        r'(?:["«“])([^"»”]{1,320})(?:["»”])',
        re.UNICODE,
    )
    body_pos = _first_episode_body_pos(source_text)
    out: dict[str, list[dict]] = {}
    for m in quote_re.finditer(source_text):
        raw = (m.group(1) or "").strip()
        norm = _normalize_dialog_text(raw)
        if not norm:
            continue

        local_before = source_text[max(0, m.start() - 220):m.start()].lower()
        local_after = source_text[m.end():min(len(source_text), m.end() + 140)].lower()
        near_before = source_text[max(0, m.start() - 80):m.start()].lower()
        near_after = source_text[m.end():min(len(source_text), m.end() + 80)].lower()
        speaker = _infer_speaker_from_source(source_text, raw) or ""

        # Self-identification is a high-confidence speaker clue.
        self_name = re.search(r"\b(?:mi\s+chiamo|my\s+name\s+is|i\s+am|sono)\s+([A-ZÀ-ÚA-Za-zÀ-ÖØ-öø-ÿ'-]{2,60})\b", raw, flags=re.IGNORECASE)
        if self_name:
            speaker = alias_map.get(_name_key(self_name.group(1)), self_name.group(1))
        elif (
            "voce di suo padre" in local_before
            or "voce di suo padre" in local_after
            or "richiamo dei genitori" in local_after
        ):
            speaker = "Offscreen parent"

        if speaker:
            speaker = alias_map.get(_name_key(speaker), speaker)
            if (
                known
                and speaker not in known
                and speaker.lower() != "narrator"
                and not _is_offscreen_speaker(speaker)
            ):
                speaker = ""

        typ = "frontmatter_quote" if body_pos and m.start() < body_pos else "speech"
        context = f"{local_before} {local_after}"
        near_context = f"{near_before} {near_after}"
        has_thought_cue = re.search(r"\b(pensò|penso|pensava|si disse|tra sé|tra se|riflett[eé])\b", near_context)
        has_speech_cue = re.search(
            r"\b(disse|diceva|dice|rispose|rispondeva|replicò|aggiunse|spiegò|"
            r"sussurrò|bisbigliò|mormorò|urlò|gridò|chiese|borbottò|esclamò|"
            r"parlò|said|replied|asked|whispered|shouted)\b",
            near_context,
        )
        narration_label_cue = re.search(
            r"\b(erano|era|detti|dette|chiamati|chiamate|soprannominati|"
            r"soprannominate|i soli rimasti|entrambi|both|called|nicknamed)\b",
            near_context,
        )
        if typ == "frontmatter_quote":
            pass
        elif has_thought_cue:
            typ = "thought"
        elif re.search(r"\b(sussurrò|sussurro|bisbigliò|bisbiglio|mormorò|mormoro)\b", context):
            typ = "whisper"
        elif raw.rstrip().endswith("!") or re.search(r"\b(urlò|urlo|gridò|grido|esclamò|esclamo)\b", context):
            typ = "shout"
        elif (
            not speaker
            and not has_speech_cue
            and narration_label_cue
            and len(norm.split()) <= 4
        ):
            # Quoted nicknames/descriptors inside narration are not spoken
            # dialogue. Example: due irriducibili, "Felpa rossa" e "LOL gamer".
            typ = "narration_label"

        out.setdefault(norm, []).append(
            {
                "text": raw,
                "pos": m.start(),
                "end": m.end(),
                "speaker": speaker,
                "type": typ,
            }
        )
    return out


def _find_source_fragment_pos(source_text: str, fragment: str) -> int:
    """Locate a short panel context fragment in the chapter text."""
    frag = _coerce_text(fragment).strip()
    if not source_text or len(frag) < 10:
        return -1
    frag = re.sub(r"\s+", " ", frag)
    hay = re.sub(r"\s+", " ", source_text)
    idx = hay.lower().find(frag.lower())
    if idx >= 0:
        return idx

    # Try a stable prefix after removing obvious prompt boilerplate.
    frag = re.sub(r"^render exact sentence moment:\s*", "", frag, flags=re.IGNORECASE)
    frag = frag.strip(" .,:;!?")
    if len(frag) < 16:
        return -1
    probe = frag[:90].strip(" .,:;!?")
    if len(probe) >= 16:
        idx = hay.lower().find(probe.lower())
        if idx >= 0:
            return idx
    return -1


def _panel_context_source_pos(panel: dict, source_text: str) -> int:
    """Best-effort source position for a panel after LLM rewrites/merges."""
    for key in ("source_start", "_source_start"):
        try:
            val = int(panel.get(key))
            if val >= 0:
                return val
        except Exception:
            pass

    action = _coerce_text(panel.get("action"))
    exact_moment = ""
    m = re.search(
        r"Render exact sentence moment:\s*(.+?)(?:\s+Explicit transition event:|\s+View-only beat|\s+Environment-only panel;|$)",
        action,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m:
        exact_moment = (m.group(1) or "").strip()

    candidates = [
        _coerce_text(panel.get("_source_excerpt")),
        exact_moment,
        _coerce_text(panel.get("context_slice")),
        _coerce_text(panel.get("caption")),
    ]
    for frag in sorted((c for c in candidates if c), key=len, reverse=True):
        pos = _find_source_fragment_pos(source_text, frag)
        if pos >= 0:
            return pos
    return -1


def _panel_subject_speaker(panel: dict, bible: dict | None = None) -> str:
    """Speaker fallback from panel subject/POV fields, normalized to bible."""
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible or {}).get("characters", {}).keys())
    for key in ("subject_llm", "pov_character_llm", "subject"):
        raw = _coerce_text(panel.get(key)).strip()
        if not raw or raw.lower() in ("scene", "narrator", "unknown", "none"):
            continue
        canon = alias_map.get(_name_key(raw), raw)
        if known and canon not in known:
            continue
        return canon
    return ""


def _is_offscreen_speaker(name: str) -> bool:
    return _coerce_text(name).strip().lower().startswith("offscreen ")


def _clean_dialog_against_source(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Final dialogue gate:
    - character bubbles must be real quoted source lines, not narrator prose;
    - quote speakers are corrected from source/panel subject evidence;
    - repeated identical lines across adjacent panels are removed.
    """
    if not panels or not source_text:
        return panels
    quote_map = _source_quote_records(source_text, bible)
    quote_norms = set(quote_map)
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible or {}).get("characters", {}).keys())

    def _canon(name: str) -> str:
        raw = _coerce_text(name).strip()
        if not raw:
            return ""
        if raw.lower() == "narrator":
            return "Narrator"
        return alias_map.get(_name_key(raw), raw)

    def _best_record(norm: str, panel_pos: int) -> dict | None:
        recs = quote_map.get(norm) or []
        if not recs:
            return None
        if panel_pos < 0:
            return recs[0]
        return min(recs, key=lambda r: abs(int(r.get("pos") or 0) - panel_pos))

    recent: list[tuple[int, str]] = []
    for idx, p in enumerate(panels):
        panel_pos = _panel_context_source_pos(p, source_text)
        cleaned: list[dict] = []
        for d in (p.get("dialog") or []):
            txt = _coerce_text(d.get("text")).strip()
            if not txt:
                continue
            norm = _normalize_dialog_text(txt)
            if not norm:
                continue
            typ = (d.get("type") or "speech").strip().lower()
            speaker = _canon(d.get("character") or "")

            if norm in quote_norms:
                rec = _best_record(norm, panel_pos)
                if rec and panel_pos >= 0:
                    # If a quote's source occurrence is far from this panel's
                    # local context, it leaked from another beat. Drop it here.
                    if abs(int(rec.get("pos") or 0) - panel_pos) > 1400:
                        continue
                if rec:
                    if (rec.get("type") or "").strip().lower() in NON_SPEECH_QUOTE_TYPES:
                        continue
                    txt = rec.get("text") or txt
                    typ = rec.get("type") or typ or "speech"
                    rec_speaker = _canon(rec.get("speaker") or "")
                    if rec_speaker:
                        speaker = rec_speaker
                self_name = re.search(r"\b(?:mi\s+chiamo|my\s+name\s+is|i\s+am|sono)\s+([A-Za-zÀ-ÖØ-öø-ÿ'-]{2,60})\b", txt, re.IGNORECASE)
                if self_name:
                    speaker = alias_map.get(_name_key(self_name.group(1)), self_name.group(1))
                if not speaker or speaker.lower() in ("unknown", "narrator"):
                    speaker = _panel_subject_speaker(p, bible) or speaker or "Unknown"
                if (
                    known
                    and speaker not in known
                    and speaker not in ("Narrator", "Unknown")
                    and not _is_offscreen_speaker(speaker)
                ):
                    speaker = "Unknown"
                d = dict(d)
                d["text"] = txt
                d["type"] = typ if typ in ("speech", "thought", "shout", "whisper") else "speech"
                d["character"] = speaker
            else:
                # Non-quoted character "dialogue" is almost always narrator
                # prose leaked into a bubble. Keep true narrator text as caption.
                if typ == "narration" or speaker == "Narrator":
                    prev = _coerce_text(p.get("caption")).strip()
                    if txt and txt not in prev:
                        merged = f"{prev} {txt}".strip()
                        p["caption"] = _complete_caption_phrase(
                            merged,
                            max_chars=CONTEXT_WINDOW_MAX_CHARS,
                        )
                    continue
                # Allow only very short exact-source utterances; drop long
                # third-person prose such as "the hero looked at him...".
                if len(norm.split()) > 6:
                    continue
                src_pos = _find_source_fragment_pos(source_text, txt)
                if src_pos < 0 or (panel_pos >= 0 and abs(src_pos - panel_pos) > 1400):
                    continue
                d = dict(d)
                d["character"] = speaker or _panel_subject_speaker(p, bible) or "Unknown"
                d["type"] = typ if typ in ("speech", "thought", "shout", "whisper") else "speech"

            dup = any((idx - prev_idx) <= 5 and prev_norm == norm for prev_idx, prev_norm in recent)
            if dup:
                continue
            cleaned.append(d)
            recent.append((idx, norm))
        p["dialog"] = cleaned[:MAX_BUBBLES_PER_PANEL]
        recent = [x for x in recent if (idx - x[0]) <= 5]
    return panels


def _extract_attributed_dialog_thought_units(
    source_text: str, bible: dict | None = None
) -> list[dict]:
    """
    Extract direct + indirect speech/thought units from prose using attribution verbs.
    Returns ordered units: {"character","type","text"}.
    """
    if not source_text:
        return []
    alias_map = _build_alias_to_primary_map(bible)

    speech_verbs = (
        r"(?:disse|diceva|dice|dira|rispose|rispondeva|replicò|replico|aggiunse|"
        r"spiegò|spiego|sussurrò|sussurro|urlò|urlo|gridò|grido|mormorò|mormoro|"
        r"bisbigliò|bisbiglio|chiese|chiedeva)"
    )
    thought_verbs = (
        r"(?:pensò|penso|pensava|si disse|si chiese|riflett[eé]|rifletteva|"
        r"stava riflettendo(?:\s+su)?)"
    )
    quote = r"(?:[«\"\u201c])([^«»\"\u201c\u201d]{1,320})(?:[»\"\u201d])"
    name = r"([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+(?:\s+[A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)?)"
    units: list[tuple[int, dict]] = []

    # Name said/thought: "...".
    pat_name_then_quote = re.compile(
        rf"{name}\s+({speech_verbs}|{thought_verbs})\s*[:,]?\s*{quote}",
        re.IGNORECASE | re.DOTALL,
    )
    for m in pat_name_then_quote.finditer(source_text):
        who = alias_map.get(_name_key((m.group(1) or "").strip()), (m.group(1) or "").strip())
        verb = (m.group(2) or "").lower()
        txt = (m.group(3) or "").strip()
        if not who or not txt:
            continue
        typ = "thought" if re.search(thought_verbs, verb, flags=re.IGNORECASE) else "speech"
        units.append((m.start(), {"character": who, "type": typ, "text": txt, "_source_pos": m.start()}))

    # "...", said/thought Name.
    pat_quote_then_name = re.compile(
        rf"{quote}\s*[,;:]?\s*({speech_verbs}|{thought_verbs})\s+{name}",
        re.IGNORECASE | re.DOTALL,
    )
    for m in pat_quote_then_name.finditer(source_text):
        txt = (m.group(1) or "").strip()
        verb = (m.group(2) or "").lower()
        who = alias_map.get(_name_key((m.group(3) or "").strip()), (m.group(3) or "").strip())
        if not who or not txt:
            continue
        typ = "thought" if re.search(thought_verbs, verb, flags=re.IGNORECASE) else "speech"
        units.append((m.start(), {"character": who, "type": typ, "text": txt, "_source_pos": m.start()}))

    # Indirect thought/speech (without explicit quotes).
    pat_indirect = re.compile(
        rf"{name}\s+({speech_verbs}|{thought_verbs})\s+(?:che\s+)?([^.\n\"«»“”]{{8,220}})",
        re.IGNORECASE,
    )
    for m in pat_indirect.finditer(source_text):
        who = alias_map.get(_name_key((m.group(1) or "").strip()), (m.group(1) or "").strip())
        verb = (m.group(2) or "").lower()
        txt = (m.group(3) or "").strip(" ,;:-")
        if not who or not txt:
            continue
        if txt.startswith(("\"", "«", "“")):
            continue
        typ = "thought" if re.search(thought_verbs, verb, flags=re.IGNORECASE) else "speech"
        units.append((m.start(), {"character": who, "type": typ, "text": txt, "_source_pos": m.start()}))

    units.sort(key=lambda x: x[0])
    out: list[dict] = []
    seen = set()
    for _, u in units:
        key = (u["character"], u["type"], _normalize_dialog_text(u["text"]))
        if key[2] and key not in seen:
            seen.add(key)
            out.append(u)
    return out


async def _resolve_ambiguous_dialog_with_mini(
    panels: list[dict],
    source_text: str,
    bible: dict | None,
    openai_api_key: str,
) -> dict[str, dict]:
    """
    Low-cost attribution pass using gpt-4o-mini.
    Resolves only ambiguous lines (unknown/missing speakers), returns:
      normalized_text -> {"character": str, "type": str, "confidence": float}
    """
    if not openai_api_key:
        return {}
    known_names = list((bible or {}).get("characters", {}).keys())
    if not known_names:
        return {}

    targets: list[str] = []
    seen = set()
    for p in panels:
        for d in (p.get("dialog") or []):
            ch = (d.get("character") or "").strip().lower()
            typ = (d.get("type") or "speech").lower()
            txt = (d.get("text") or "").strip()
            n = _normalize_dialog_text(txt)
            if not n:
                continue
            # Resolve only ambiguous cases.
            if ch in ("", "unknown") or (typ == "narration" and re.search(r'[\"«»“”]', txt)):
                if n not in seen:
                    seen.add(n)
                    targets.append(txt)
    if not targets:
        return {}
    targets = targets[:120]

    lines_blob = "\n".join(f"- {t}" for t in targets)
    system = (
        "You are a strict dialogue attribution engine for a novel-to-manga pipeline. "
        "Given source text and ambiguous dialog lines, identify speaker and line type. "
        "Return JSON only."
    )
    user = f"""
Known characters:
{", ".join(known_names)}

Source text:
{source_text[:65000]}

Ambiguous lines:
{lines_blob}

Return JSON object:
{{
  "mappings": [
    {{
      "text": "<exact ambiguous line>",
      "character": "<one known character name OR Narrator OR Unknown>",
      "type": "speech|thought|narration|shout|whisper",
      "confidence": 0.0
    }}
  ]
}}

Rules:
- Use only provided known character names, Narrator, or Unknown.
- If uncertain, set character=Unknown and confidence <= 0.5.
- Preserve original language.
"""
    try:
        obj = await chat_json_any(
            openai_api_key=openai_api_key,
            system=system,
            user=user,
            model="gpt-4o-mini",
            timeout_s=120,
            max_attempts=6,
            temperature=0.0,
            max_output_tokens=1400,
            error_context="mini-attribution",
        )
        out: dict[str, dict] = {}
        for m in (obj.get("mappings") or []):
            txt = (m.get("text") or "").strip()
            n = _normalize_dialog_text(txt)
            if not n:
                continue
            out[n] = {
                "character": (m.get("character") or "Unknown").strip(),
                "type": (m.get("type") or "speech").strip().lower(),
                "confidence": float(m.get("confidence") or 0.0),
            }
        return out
    except Exception as e:
        print(f"[manga_planner] mini attribution pass skipped: {e}")
        return {}


def _apply_mini_attribution_mappings(
    panels: list[dict],
    mappings: dict[str, dict],
    bible: dict | None = None,
) -> list[dict]:
    """
    Apply mini-attribution predictions conservatively:
    - only when current speaker is missing/unknown/narration-with-quote
    - confidence threshold required
    """
    if not mappings:
        return panels
    known = set((bible or {}).get("characters", {}).keys())

    for p in panels:
        for d in (p.get("dialog") or []):
            txt = (d.get("text") or "").strip()
            n = _normalize_dialog_text(txt)
            if not n or n not in mappings:
                continue
            pred = mappings[n]
            conf = float(pred.get("confidence") or 0.0)
            if conf < 0.72:
                continue
            cur = (d.get("character") or "").strip()
            cur_t = (d.get("type") or "speech").lower()
            if cur and cur.lower() not in ("unknown", "narrator") and not (cur_t == "narration" and re.search(r'[\"«»“”]', txt)):
                continue
            who = (pred.get("character") or "Unknown").strip()
            typ = (pred.get("type") or "speech").strip().lower()
            if who not in known and who not in ("Narrator", "Unknown"):
                continue
            d["character"] = who
            if typ in ("speech", "thought", "narration", "shout", "whisper"):
                d["type"] = typ
    return panels


def _resolve_remaining_unknown_speakers(
    panels: list[dict],
    source_text: str,
    mini_mappings: dict[str, dict] | None = None,
    bible: dict | None = None,
) -> list[dict]:
    """
    Final fallback for unknown speakers:
    - reuse mini mappings with a lower threshold for unknown-only lines
    - then use deterministic local heuristics (single on-screen character)
    """
    if not panels:
        return panels
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible or {}).get("characters", {}).keys())
    known.update(alias_map.values())
    mini_mappings = mini_mappings or {}
    last_known_speaker = ""

    for p in panels:
        chars = []
        for c in (p.get("characters_present") or []):
            canon = alias_map.get(_name_key(c), c)
            if canon in known and canon not in chars:
                chars.append(canon)
        for d in (p.get("dialog") or []):
            ch = (d.get("character") or "").strip()
            if ch and ch.lower() != "unknown":
                canon_existing = alias_map.get(_name_key(ch), ch)
                if canon_existing in known:
                    d["character"] = canon_existing
                    last_known_speaker = canon_existing
                continue
            txt = (d.get("text") or "").strip()
            n = _normalize_dialog_text(txt)
            if not n:
                continue

            # 1) relaxed mini model fallback for unknown lines only
            pred = mini_mappings.get(n)
            if pred:
                who = alias_map.get(_name_key((pred.get("character") or "").strip()), (pred.get("character") or "").strip())
                conf = float(pred.get("confidence") or 0.0)
                typ = (pred.get("type") or "speech").strip().lower()
                if who in known and conf >= 0.55:
                    d["character"] = who
                    last_known_speaker = who
                    if typ in ("speech", "thought", "shout", "whisper", "narration"):
                        d["type"] = typ
                    continue

            # 2) deterministic fallback (conservative): only for thought lines
            # with exactly one known character in panel.
            d_type = (d.get("type") or "").strip().lower()
            if len(chars) == 1 and d_type == "thought":
                d["character"] = chars[0]
                last_known_speaker = chars[0]
                continue

            # 3) vocative reversal: "Vai, Name" usually spoken by someone else in same panel
            m = re.match(
                r"^(?:vai|go|come|look|listen|fermati|stop)\s*,?\s*([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)",
                txt,
                flags=re.IGNORECASE,
            )
            if m and chars:
                addressed_raw = (m.group(1) or "").strip()
                addressed = alias_map.get(_name_key(addressed_raw), addressed_raw)
                speaker_candidates = [c for c in chars if c.lower() != addressed.lower()]
                if len(speaker_candidates) == 1:
                    d["character"] = speaker_candidates[0]
                    d["type"] = "speech"
                    last_known_speaker = speaker_candidates[0]
                    continue

            # 4) hard fallback (conservative): keep unresolved lines unknown rather
            # than forcing a likely-wrong character attribution.
            t = (d.get("type") or "").strip().lower()
            if t == "narration":
                d["character"] = "Narrator"
                d["type"] = "narration"
            else:
                d["character"] = "Unknown"
                d["type"] = "speech" if t not in ("thought", "speech", "shout", "whisper") else t

    return panels


def _enforce_max_dialog_per_panel(panels: list[dict]) -> list[dict]:
    """
    Hard safety net: no panel may have more than MAX_BUBBLES_PER_PANEL dialog
    entries, and captions are capped at MAX_CAPTION_CHARS. Excess dialog is
    spread to nearby panels; if needed, create a short follow-up panel so text
    is not silently dropped.
    """
    for i, p in enumerate(panels):
        cap = _coerce_text(p.get("caption")).strip()
        if cap and len(cap) > MAX_CAPTION_CHARS:
            p["caption"] = _complete_caption_phrase(cap, max_chars=CONTEXT_WINDOW_MAX_CHARS)

        ds = list(p.get("dialog") or [])
        if len(ds) <= MAX_BUBBLES_PER_PANEL:
            continue

        keep = ds[:MAX_BUBBLES_PER_PANEL]
        overflow = ds[MAX_BUBBLES_PER_PANEL:]
        p["dialog"] = keep

        for d in overflow:
            sp = (d.get("character") or "").strip()
            placed = False
            for j in range(i + 1, min(i + 10, len(panels))):
                if len(panels[j].get("dialog") or []) >= MAX_BUBBLES_PER_PANEL:
                    continue
                if _panel_has_character(panels, j, sp):
                    panels[j].setdefault("dialog", []).append(d)
                    placed = True
                    break
            if not placed:
                for j in range(i + 1, min(i + 20, len(panels))):
                    if len(panels[j].get("dialog") or []) < MAX_BUBBLES_PER_PANEL:
                        panels[j].setdefault("dialog", []).append(d)
                        placed = True
                        break
            if not placed:
                _insert_followup_dialog_panel(panels, i, d)
    return panels


def _promote_first_person_captions_to_thought_dialog(panels: list[dict]) -> list[dict]:
    """
    Captions are context blocks; if first-person text slips into captions, move it
    into thought/narration dialog so QA does not flag narrator-voice misuse.
    """
    first_person_rx = re.compile(r"\b(io|mi|mio|my|i am|devo|dobbiamo)\b", flags=re.IGNORECASE)
    for idx, p in enumerate(panels):
        cap = _coerce_text(p.get("caption")).strip()
        if not cap:
            continue
        if not first_person_rx.search(cap):
            continue
        if re.search(r'[\"«»“”]', cap):
            continue
        chars = list(p.get("characters_present") or [])
        speaker = ""
        if len(chars) == 1:
            speaker = chars[0]
        elif p.get("dialog"):
            speaker = (p["dialog"][0].get("character") or "").strip()
        if not speaker:
            speaker = "Narrator"
        cap_norm = _normalize_dialog_text(cap)
        # Avoid creating adjacent duplicate lines when caption already exists nearby.
        duplicate_nearby = False
        for j in (idx - 1, idx, idx + 1):
            if j < 0 or j >= len(panels):
                continue
            for d in (panels[j].get("dialog") or []):
                if _dialog_similarity(cap_norm, d.get("text") or "") >= 0.9:
                    duplicate_nearby = True
                    break
            if duplicate_nearby:
                break
        if duplicate_nearby:
            p["caption"] = None
            continue
        p.setdefault("dialog", []).append(
            {
                "character": speaker,
                "type": "thought" if speaker != "Narrator" else "narration",
                "text": cap,
            }
        )
        p["caption"] = None
    return panels


def _strict_backfill_missing_quotes_from_source(panels: list[dict], source_text: str) -> list[dict]:
    """
    Last-resort quote preservation: ensure every quoted source fragment appears in
    panel dialog at least once, with conservative placement near source position.
    """
    if not panels or not source_text:
        return panels
    quote_matches = list(re.finditer(r'[\"«»“”]([^\"«»“”]{1,280})[\"«»“”]', source_text))
    if not quote_matches:
        return panels
    quote_records = _source_quote_records(source_text)
    spoken_quote_norms = {
        norm
        for norm, records in quote_records.items()
        if any((r.get("type") or "").strip().lower() in SPOKEN_DIALOG_TYPES for r in records)
    }
    seen = set()
    for p in panels:
        for d in (p.get("dialog") or []):
            n = _normalize_dialog_text(d.get("text") or "")
            if n:
                seen.add(n)

    def _place_dialog_near(idx: int, payload: dict) -> None:
        span = 8
        idx = max(0, min(len(panels) - 1, idx))
        for r in range(span + 1):
            for j in (idx + r, idx - r):
                if j < 0 or j >= len(panels):
                    continue
                ds = panels[j].get("dialog") or []
                if len(ds) >= MAX_BUBBLES_PER_PANEL:
                    continue
                # Prevent duplicates in same or adjacent panels.
                near_dup = False
                for k in (j - 1, j, j + 1):
                    if k < 0 or k >= len(panels):
                        continue
                    for x in (panels[k].get("dialog") or []):
                        if _dialog_similarity(payload.get("text", ""), (x.get("text") or "")) >= 0.9:
                            near_dup = True
                            break
                    if near_dup:
                        break
                if near_dup:
                    return
                ds.append(payload)
                panels[j]["dialog"] = ds
                return
        _insert_followup_dialog_panel(panels, idx, payload)

    text_len = max(1, len(source_text))
    for m in quote_matches:
        raw = (m.group(1) or "").strip()
        n = _normalize_dialog_text(raw)
        if not n or n in seen or n not in spoken_quote_norms:
            continue
        approx_idx = int((m.start() / text_len) * max(1, len(panels) - 1))
        target_chars = list((panels[approx_idx].get("characters_present") or [])) if panels else []
        rec = (quote_records.get(n) or [{}])[0]
        rec_type = (rec.get("type") or "").strip().lower()
        rec_speaker = (rec.get("speaker") or "").strip()
        speaker = rec_speaker or (target_chars[0] if len(target_chars) == 1 else "Narrator")
        payload = {
            "character": speaker,
            "type": rec_type if rec_type in ("speech", "thought", "shout", "whisper") else ("speech" if speaker != "Narrator" else "narration"),
            "text": raw,
        }
        _place_dialog_near(approx_idx, payload)
        seen.add(n)
    # Hard guarantee: ensure any still-missing quote is appended once.
    seen_now = set()
    for p in panels:
        for d in (p.get("dialog") or []):
            dn = _normalize_dialog_text(d.get("text") or "")
            if dn:
                seen_now.add(dn)
    for m in quote_matches:
        raw = (m.group(1) or "").strip()
        n = _normalize_dialog_text(raw)
        if not n or n in seen_now or n not in spoken_quote_norms:
            continue
        rec = (quote_records.get(n) or [{}])[0]
        rec_type = (rec.get("type") or "").strip().lower()
        rec_speaker = (rec.get("speaker") or "").strip()
        payload = {
            "character": rec_speaker or "Narrator",
            "type": rec_type if rec_type in ("speech", "thought", "shout", "whisper") else ("narration" if not rec_speaker else "speech"),
            "text": raw,
        }
        _place_dialog_near(len(panels) - 1, payload)
        seen_now.add(n)
    return panels


def _sanitize_caption_integrity(panels: list[dict]) -> list[dict]:
    """
    Remove broken/incomplete captions that trigger QA cut-off detection.
    Do not convert broken narrator text into dialog; incomplete context
    windows are visually worse than a missing caption.
    """
    for p in panels:
        cap = _coerce_text(p.get("caption")).strip()
        if not cap:
            continue
        sanitized = cap.replace("�", "'").strip()
        clean = _complete_caption_phrase(sanitized, max_chars=CONTEXT_WINDOW_MAX_CHARS)
        p["caption"] = clean or ""
    return panels


def _drop_frontmatter_quote_windows(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Remove quoted epigraph/title-card fragments from captions and bubbles.

    Source quotes before the first real episode body are not scene dialogue.
    Contextualizer rewrites can accidentally pull them back into visible
    windows, so this gate runs after each late caption/context repair.
    """
    if not panels or not source_text:
        return panels
    quote_records = _source_quote_records(source_text, bible)
    frontmatter_norms = {
        norm
        for norm, records in quote_records.items()
        if any((r.get("type") or "") == "frontmatter_quote" for r in records)
    }
    if not frontmatter_norms:
        return panels

    def _has_frontmatter(text: str) -> bool:
        n = _normalize_dialog_text(text)
        return bool(n and any(q and (q in n or n in q) for q in frontmatter_norms))

    for p in panels:
        cap = _coerce_text(p.get("caption")).strip()
        if cap and _has_frontmatter(cap):
            p["caption"] = ""
            p["frontmatter_quote_removed"] = True
        ctx = _coerce_text(p.get("context_slice")).strip()
        if ctx and _has_frontmatter(ctx):
            p["context_slice"] = ""
            p["frontmatter_quote_removed"] = True
        kept = []
        for d in p.get("dialog") or []:
            txt = _coerce_text(d.get("text")).strip()
            if txt and _has_frontmatter(txt):
                p["frontmatter_quote_removed"] = True
                continue
            kept.append(d)
        p["dialog"] = kept
    return panels


def _reduce_repetitive_action_beats(panels: list[dict]) -> list[dict]:
    """
    Reduce obvious near-duplicate action beats with same characters
    (e.g., three consecutive "frightened character running" panels).
    Keep at most two similar beats in a row.
    """
    out: list[dict] = []
    recent_sig = None
    recent_chars = None
    similar_streak = 0

    for p in panels:
        action_sig = _normalize_action_signature(p.get("action", ""))
        chars_sig = tuple(sorted((p.get("characters_present") or [])))
        emotion = (p.get("emotion_dominant") or "").lower().strip()

        # coarse similarity: first ~80 chars often enough for repeats
        action_key = action_sig[:80]
        curr_sig = (action_key, emotion)

        if curr_sig == recent_sig and chars_sig == recent_chars:
            similar_streak += 1
        else:
            similar_streak = 1
            recent_sig = curr_sig
            recent_chars = chars_sig

        # keep at most 2 highly similar consecutive panels
        if similar_streak <= 2:
            out.append(p)

    # Reindex panel/page positions after compression
    ppp = PANELS_PER_PAGE.get("manga", 6)
    for idx, p in enumerate(out, start=1):
        chapter_num = p.get("panel_id", "ch01_p001")[2:4]
        if not chapter_num.isdigit():
            chapter_num = "01"
        p["panel_id"] = f"ch{int(chapter_num):02d}_p{idx:03d}"
        p["position_on_page"] = ((idx - 1) % ppp) + 1
        p["page"] = ((idx - 1) // ppp) + 1
    return out


def _apply_environment_continuity(panels: list[dict]) -> list[dict]:
    """
    Keep environment continuity across panels.
    If the planner omits environment updates, persist the last known environment.
    """
    last_env = ""
    change_markers = (
        "diventa", "trasforma", "si trasforma", "becomes", "turns into",
        "changes into", "ritorna", "torna", "reverts", "back to",
    )
    for p in panels:
        setting = (p.get("setting") or "").strip()
        action = (p.get("action") or "").strip()
        explicit_state = (p.get("environment_state") or "").strip()

        text_for_change = f"{setting} {action}".lower()
        changed = any(m in text_for_change for m in change_markers)

        if explicit_state:
            last_env = explicit_state
        elif setting:
            # Treat rich setting as environment state unless it is empty/noisy.
            last_env = setting

        if last_env and not changed:
            # Re-anchor current panel to persistent environment.
            if setting and last_env.lower() not in setting.lower():
                p["setting"] = f"{setting}. Environment continuity: {last_env}"
            elif not setting:
                p["setting"] = f"Environment continuity: {last_env}"

        # Always store state for downstream prompting.
        p["environment_state"] = last_env

    return panels


def _detect_chapter_intro_structure(source_text: str) -> dict:
    """
    Structural chapter-intro detector. Replaces the legacy
    `_extract_initial_home_setting` keyword/2500-char approach.

    Recognises a title block ("Preludio", "Prologo", "Episodio N",
    "Capitolo N", "Parte N", etc.) at the start of `source_text`,
    optionally flanked by blank lines, then determines where the first
    dramatized scene begins by looking for the first paragraph break
    (\\n\\n) followed by a deictic or named-character action verb.

    Returns a dict:
      {
        "title_block":          str,    # e.g. "Preludio"  (empty if none)
        "intro_kind":           str,    # "prologue"|"episode"|"chapter"|"section"|"none"
        "after_title_offset":   int,    # char offset just after title block
        "framing_text":         str,    # text from after-title to scene_start
        "framing_end_offset":   int,    # alias of scene_start_offset
        "scene_start_offset":   int,    # char offset where first scene begins
      }

    No location strings are hardcoded; location grounding must come from
    the current book/project.
    """
    if not source_text:
        return {
            "title_block": "", "intro_kind": "none",
            "after_title_offset": 0, "framing_text": "",
            "framing_end_offset": 0, "scene_start_offset": 0,
        }

    txt = source_text
    head = txt[:6000]

    title_pat = re.compile(
        r'^\s*(?P<title>(?:'
        r'preludio|prologo|prologue|preface|prefazione|'
        r'episodio\s+\w+|episode\s+\w+|'
        r'capitolo\s+\w+|chapter\s+\w+|'
        r'parte\s+\w+|part\s+\w+|'
        r'atto\s+\w+|act\s+\w+|'
        r'libro\s+\w+|volume\s+\w+|'
        r'sezione\s+\w+|section\s+\w+'
        r'))\s*(?:\n|$)',
        re.IGNORECASE | re.MULTILINE,
    )
    m = title_pat.match(head)
    title_block = ""
    after_title_offset = 0
    intro_kind = "none"
    if m:
        title_block = (m.group("title") or "").strip()
        after_title_offset = m.end()
        low = title_block.lower()
        if low.startswith(("preludio", "prologo", "prologue", "preface", "prefazione")):
            intro_kind = "prologue"
        elif low.startswith(("episodio", "episode")):
            intro_kind = "episode"
        elif low.startswith(("capitolo", "chapter")):
            intro_kind = "chapter"
        else:
            intro_kind = "section"

    # First scene-shift cue after the title: a paragraph break (\n\n)
    # followed by either a temporal deictic or a Capitalized-Name + verb.
    scene_pat = re.compile(
        r'\n\s*\n\s*'
        r'(?:'
        r'(?:Oggi|Quella\s+(?:mattina|sera|notte|giornata)|Improvvisamente|'
        r'Quel\s+(?:giorno|momento|pomeriggio)|'
        r'Era\s+(?:una|un|il|la)|Si\s+(?:trovava|alzò|svegliò|voltò)|'
        r'Today|That\s+(?:morning|evening|night|day))'
        r'|(?:[A-ZÀ-Ý][a-zà-ÿ]+\s+(?:si\s+\w+|stava|era|aveva|disse|guardò|corse|cammin\w+|entrò|uscì))'
        r')',
        re.UNICODE,
    )
    search_window = txt[after_title_offset:after_title_offset + 6000]
    scene_m = scene_pat.search(search_window)
    if scene_m:
        rel = scene_m.start()
        # Snap to the start of the new paragraph (just after the \n\n).
        nn = search_window.find("\n\n", 0, rel + 1)
        if nn != -1:
            scene_start_offset = after_title_offset + nn + 2
            # Skip leading whitespace/newlines on the scene paragraph.
            while (scene_start_offset < len(txt)
                   and txt[scene_start_offset] in " \t\r\n"):
                scene_start_offset += 1
        else:
            scene_start_offset = after_title_offset + rel
    else:
        scene_start_offset = after_title_offset

    framing_text = txt[after_title_offset:scene_start_offset].strip()

    return {
        "title_block": title_block,
        "intro_kind": intro_kind,
        "after_title_offset": after_title_offset,
        "framing_text": framing_text,
        "framing_end_offset": scene_start_offset,
        "scene_start_offset": scene_start_offset,
    }


# Kept as a thin wrapper for backwards-compat. Returns "" so any legacy
# caller that relied on a hardcoded opening location string now gets a no-op
# instead of polluting downstream prompts.
def _extract_initial_home_setting(source_text: str) -> str:
    return ""


def _enforce_opening_location_grounding(
    panels: list[dict],
    source_text: str,
    clauses: list[dict] | None = None,
) -> list[dict]:
    """
    Ground framing-prologue panels in the location of the first dramatized
    scene panel — derived from data, not hardcoded.

    Mechanism:
      1. Detect intro structure (title block + framing prologue + scene
         start offset) via _detect_chapter_intro_structure.
      2. If `clauses` is supplied, build a clause_id -> source_start map
         and find the first panel whose earliest source clause begins at
         or after `scene_start_offset`. That's the first true-scene panel.
         Without clauses, fall back to the legacy first-3-panels heuristic
         but only if a title block was actually detected.
      3. Use the first-scene panel's `setting` (or its dominant micro_env
         from character_environment_map) as the grounding string.
      4. Apply that grounding to every preceding (framing-prologue) panel
         that has not already crossed an explicit transition marker.

    No more hardcoded location strings, no more `min(3, len(panels))`
    cap that "ends after it starts".
    """
    if not panels:
        return panels

    intro = _detect_chapter_intro_structure(source_text)
    if intro["intro_kind"] == "none":
        return panels  # no recognisable title block -> nothing to ground

    scene_start = int(intro["scene_start_offset"] or 0)

    # ── Locate the first dramatized-scene panel ─────────────────────────
    first_scene_panel_idx: int | None = None
    if clauses:
        clause_start_by_id: dict[int, int] = {}
        for c in clauses:
            cid = c.get("clause_id")
            if cid is None:
                continue
            clause_start_by_id[int(cid)] = int(c.get("source_start") or 0)
        for i, p in enumerate(panels):
            cids = p.get("source_clause_ids") or []
            starts = [clause_start_by_id.get(int(cid), -1) for cid in cids]
            starts = [s for s in starts if s >= 0]
            if not starts:
                continue
            if min(starts) >= scene_start:
                first_scene_panel_idx = i
                break
    if first_scene_panel_idx is None:
        # Legacy fallback: assume first 3 are framing iff a title block
        # was found and there are >= 4 panels.
        if intro["intro_kind"] != "none" and len(panels) >= 4:
            first_scene_panel_idx = 3
        else:
            return panels

    if first_scene_panel_idx <= 0:
        return panels  # no framing panels precede the first scene

    # ── Derive grounding string from the first-scene panel ──────────────
    src_panel = panels[first_scene_panel_idx]
    grounding = (src_panel.get("setting") or "").strip()
    if not grounding:
        env_map = src_panel.get("character_environment_map") or {}
        for env in env_map.values():
            if isinstance(env, dict) and env.get("micro_env"):
                grounding = str(env["micro_env"]).strip()
                break
    if not grounding:
        return panels

    # ── Apply to framing-prologue panels ────────────────────────────────
    transition_markers = (
        "uscì", "esce", "fuori", "outside", "meanwhile",
        "nel frattempo", "più tardi", "later",
    )
    for i in range(first_scene_panel_idx):
        p = panels[i]
        s = (p.get("setting") or "").lower()
        a = (p.get("action") or "").lower()
        if any(m in f"{s} {a}" for m in transition_markers):
            continue
        cur = (p.get("setting") or "").strip()
        if grounding.lower() not in cur.lower():
            p["setting"] = (
                f"{cur}. Grounding location (intro framing): {grounding}"
                if cur else grounding
            )
        p["environment_state"] = grounding
        p["intro_grounded"] = True
    return panels


def _fix_narration_dialog_types(panels: list[dict]) -> list[dict]:
    """
    Ensure narration lines are typed as narration and not attributed to characters.
    """
    for p in panels:
        fixed = []
        for d in (p.get("dialog") or []):
            t = (d.get("type") or "speech").strip().lower()
            ch = (d.get("character") or "").strip()
            txt = (d.get("text") or "").strip()
            if not txt:
                continue
            if t == "narration":
                d["character"] = "Narrator"
            elif ch.lower() in {"narrator", "voce narrante"}:
                d["type"] = "narration"
                d["character"] = "Narrator"
            fixed.append(d)
        p["dialog"] = fixed
    return panels


def _first_visual_panel_index(panels: list[dict], name: str) -> int | None:
    """First panel where a character is listed or named in action/setting."""
    if not name or name.lower() == "narrator":
        return None
    for i, p in enumerate(panels):
        if name in (p.get("characters_present") or []):
            return i
        blob = f"{p.get('action', '')} {p.get('setting', '')}"
        if re.search(rf"\b{re.escape(name)}\b", blob, flags=re.IGNORECASE):
            return i
    return None


def _panel_has_character(panels: list[dict], idx: int, name: str) -> bool:
    if idx < 0 or idx >= len(panels):
        return False
    p = panels[idx]
    if name in (p.get("characters_present") or []):
        return True
    blob = f"{p.get('action', '')} {p.get('setting', '')}"
    return bool(re.search(rf"\b{re.escape(name)}\b", blob, flags=re.IGNORECASE))


def _find_panel_for_speaker_line(
    panels: list[dict], min_idx: int, speaker: str, prefer_under: int = 2
) -> int | None:
    """First panel at/after min_idx where the speaker is on-screen and bubble budget allows."""
    fi = _first_visual_panel_index(panels, speaker)
    start = max(min_idx, fi if fi is not None else min_idx)
    for j in range(start, len(panels)):
        if not _panel_has_character(panels, j, speaker):
            continue
        if len(panels[j].get("dialog") or []) < prefer_under:
            return j
    for j in range(start, len(panels)):
        if _panel_has_character(panels, j, speaker):
            return j
    return None


def _relocate_early_speaker_dialog(panels: list[dict]) -> list[dict]:
    """
    Move speech/thought that was attached to a panel before that character
    is visually present (fixes wrong-order beats and mis-attributed lines).
    Respects the per-panel bubble cap so lines don't pile onto one panel.
    """
    moves: list[tuple[int, dict]] = []
    remove_idx: dict[int, list[int]] = {}
    added_count: dict[int, int] = {}

    for i, p in enumerate(panels):
        for di, d in enumerate(p.get("dialog") or []):
            typ = (d.get("type") or "speech").lower()
            sp = (d.get("character") or "").strip()
            if not sp or sp.lower() == "narrator" or typ == "narration":
                continue
            fi = _first_visual_panel_index(panels, sp)
            if fi is None or i >= fi:
                continue
            tgt = _find_panel_for_speaker_line(panels, fi, sp, prefer_under=MAX_BUBBLES_PER_PANEL)
            if tgt is None or tgt == i:
                continue
            existing = len(panels[tgt].get("dialog") or []) + added_count.get(tgt, 0)
            if existing >= MAX_BUBBLES_PER_PANEL:
                for j in range(fi, len(panels)):
                    if not _panel_has_character(panels, j, sp):
                        continue
                    ec = len(panels[j].get("dialog") or []) + added_count.get(j, 0)
                    if ec < MAX_BUBBLES_PER_PANEL:
                        tgt = j
                        break
                else:
                    continue
                existing = len(panels[tgt].get("dialog") or []) + added_count.get(tgt, 0)
                if existing >= MAX_BUBBLES_PER_PANEL:
                    continue
            remove_idx.setdefault(i, []).append(di)
            moves.append((tgt, dict(d)))
            added_count[tgt] = added_count.get(tgt, 0) + 1

    for pi, dis in remove_idx.items():
        for di in sorted(dis, reverse=True):
            del panels[pi]["dialog"][di]
    for tgt, d in moves:
        panels[tgt].setdefault("dialog", []).append(d)
    return panels


def _looks_like_speech(text: str) -> bool:
    """Detect text that's actually spoken dialog mis-typed as narration."""
    t = text.strip()
    if re.search(r'[«»"""\u201c\u201d]', t):
        return True
    if re.match(r'^[A-ZÀ-Ú]', t) and t.endswith("!"):
        return True
    first_person = re.search(
        r"\b(mi chiamo|io sono|devo|dobbiamo|andiamo|vieni|vai|fammi|dimmi)\b",
        t, re.IGNORECASE,
    )
    if first_person:
        return True
    return False


def _merge_narration_dialog_into_caption(panels: list[dict]) -> list[dict]:
    """
    Move genuine narrator prose from dialog[] into caption.
    Leave mis-typed speech (quotes, exclamation, first-person) as dialog.
    """
    for p in panels:
        ds = p.get("dialog") or []
        narr = [d for d in ds if (d.get("type") or "").lower() == "narration"]
        if not narr:
            continue
        rest = [d for d in ds if d not in narr]
        caption_parts: list[str] = []
        for d in narr:
            txt = (d.get("text") or "").strip()
            if not txt:
                continue
            if _looks_like_speech(txt):
                d["type"] = "speech"
                ch = (d.get("character") or "").strip()
                if not ch or ch.lower() == "narrator":
                    d["character"] = "unknown"
                rest.append(d)
            else:
                caption_parts.append(txt)
        if caption_parts:
            block = " ".join(caption_parts)
            block = _complete_caption_phrase(block, max_chars=CONTEXT_WINDOW_MAX_CHARS)
            if block:
                prev = _complete_caption_phrase(_coerce_text(p.get("caption")).strip(), max_chars=CONTEXT_WINDOW_MAX_CHARS)
                p["caption"] = f"{block} — {prev}".strip(" —") if prev else block
        p["dialog"] = rest
    return panels


def _extract_quoted_speech_from_captions(panels: list[dict], source_text: str) -> list[dict]:
    """
    Captions must not contain spoken lines. Pull «…» / "…" segments into dialog
    when we can infer the speaker from the book.
    """
    quote_re = re.compile(
        r'(?:[«"]|\u201c)([^\n»"\u201d]{2,280}?)(?:[»"]|\u201d)',
        re.UNICODE,
    )
    quote_records = _source_quote_records(source_text)

    for p in panels:
        cap = _coerce_text(p.get("caption")).strip()
        if not cap or not quote_re.search(cap):
            continue
        extracted: list[dict] = []
        for m in quote_re.finditer(cap):
            qt = m.group(1).strip()
            if len(qt.split()) < 1:
                continue
            qnorm = _normalize_dialog_text(qt)
            recs = quote_records.get(qnorm) or []
            if recs and not any((r.get("type") or "").lower() in SPOKEN_DIALOG_TYPES for r in recs):
                continue
            inferred = (recs[0].get("speaker") if recs else "") or _infer_speaker_from_source(source_text, qt)
            if not inferred:
                continue
            rtype = (recs[0].get("type") if recs else "") or "speech"
            extracted.append({"character": inferred, "type": rtype if rtype in SPOKEN_DIALOG_TYPES else "speech", "text": qt})
        if not extracted:
            continue
        cap_clean = quote_re.sub("", cap)
        cap_clean = re.sub(r"\s+", " ", cap_clean).strip(" ,.;—-")
        p["caption"] = cap_clean if len(cap_clean) > 8 else None
        existing_count = len(p.get("dialog") or [])
        room = max(0, MAX_BUBBLES_PER_PANEL - existing_count)
        p.setdefault("dialog", []).extend(extracted[:room])
    return panels


def _recover_quote_like_dialog_from_panel_text(
    panels: list[dict],
    source_text: str,
) -> list[dict]:
    """
    Recover spoken lines that contextualization flattened into caption/context.
    We match quote-like fragments back to real chapter quotes, inject them as
    Unknown speech, and let later attribution passes resolve the speaker.
    """
    quote_records = _source_quote_records(source_text)
    source_quotes = [
        rec.get("text") or ""
        for records in quote_records.values()
        for rec in records
        if (rec.get("type") or "").strip().lower() in SPOKEN_DIALOG_TYPES
    ]
    if not source_quotes:
        return panels
    source_quote_pairs = [
        (_normalize_dialog_text(q), q)
        for q in source_quotes
        if _normalize_dialog_text(q)
    ]
    full_quote_re = re.compile(r'(?:[«"]|\u201c)([^\n»"\u201d]{2,280}?)(?:[»"]|\u201d)', re.UNICODE)

    def _prefix_candidates(*texts: str) -> list[str]:
        out: list[str] = []
        for text in texts:
            raw = _coerce_text(text).strip()
            if not raw:
                continue
            for m in full_quote_re.finditer(raw):
                norm = _normalize_dialog_text((m.group(1) or "").strip())
                if norm and norm not in out:
                    out.append(norm)
            stripped = raw.lstrip()
            if stripped[:1] in ('"', '«', '“'):
                prefix = stripped[1:].splitlines()[0].strip()
                if prefix:
                    norm = _normalize_dialog_text(prefix[:120])
                    if norm and norm not in out:
                        out.append(norm)
        return out

    for p in panels:
        prefixes = _prefix_candidates(
            p.get("caption") or "",
            p.get("context_slice") or "",
        )
        if not prefixes:
            continue

        matched_quote = ""
        for prefix in prefixes:
            for norm_quote, raw_quote in source_quote_pairs:
                if norm_quote.startswith(prefix) or prefix.startswith(norm_quote):
                    matched_quote = raw_quote
                    break
            if matched_quote:
                break
        if not matched_quote:
            continue

        subject_hint = _coerce_text(p.get("subject_llm")).strip()
        action_blob = f"{_coerce_text(p.get('action'))} {_coerce_text(p.get('setting'))}".lower()
        speech_hint = any(
            kw in action_blob for kw in (
                " dice", " disse", " parla", " parl", " sussurr", " url",
                " mormor", " rispond", " asks", " says", " tells",
                " whispers", " shouted", " spoke",
            )
        )
        hinted_speaker = subject_hint if subject_hint and subject_hint.lower() not in ("scene", "narrator", "unknown") and speech_hint else "Unknown"

        target_norm = _normalize_dialog_text(matched_quote)
        existing_dialog = list(p.get("dialog") or [])
        keep_dialog: list[dict] = []
        already_present = False
        for d in existing_dialog:
            norm = _normalize_dialog_text(d.get("text", ""))
            if norm == target_norm:
                already_present = True
                sp = (d.get("character") or "").strip().lower()
                typ = (d.get("type") or "").strip().lower()
                if sp in ("narrator", "unknown", "") or typ == "narration":
                    keep_dialog.append({"character": hinted_speaker, "type": "speech", "text": matched_quote})
                else:
                    keep_dialog.append(d)
                continue
            if prefixes and (d.get("character") or "").strip().lower() in ("unknown", "narrator"):
                continue
            keep_dialog.append(d)
        if not already_present:
            keep_dialog.append({"character": hinted_speaker, "type": "speech", "text": matched_quote})
        p["dialog"] = keep_dialog

        cap = _coerce_text(p.get("caption")).strip()
        if cap:
            for _, raw_quote in source_quote_pairs:
                if raw_quote != matched_quote:
                    continue
                cap = cap.replace(f"«{raw_quote}»", "")
                cap = cap.replace(f'"{raw_quote}"', "")
                cap = cap.replace(f"“{raw_quote}”", "")
            cap = re.sub(r"\s+", " ", cap).strip(" ,.;—-")
            p["caption"] = cap if len(cap) >= 6 else None

    return panels


def _strip_dialog_text_from_caption_context(panels: list[dict]) -> list[dict]:
    """
    Once a spoken line is recovered into dialog, strip the same quote back out
    of caption/context so we don't cover the panel twice with identical text.
    """
    for p in panels:
        speech_lines = [
            _coerce_text(d.get("text")).strip()
            for d in (p.get("dialog") or [])
            if _coerce_text(d.get("text")).strip()
            and (d.get("type") or "speech").lower() != "narration"
        ]
        if not speech_lines:
            continue
        for field in ("caption", "context_slice"):
            txt = _coerce_text(p.get(field)).strip()
            if not txt:
                continue
            cleaned = txt
            for line in speech_lines:
                for variant in (
                    line,
                    f"«{line}»",
                    f'"{line}"',
                    f"“{line}”",
                ):
                    cleaned = cleaned.replace(variant, "")
            cleaned = re.sub(r'[«»"“”]+', "", cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:!?\u2014-")
            norm_clean = _normalize_dialog_text(cleaned)
            if norm_clean and any(_normalize_dialog_text(line) == norm_clean for line in speech_lines):
                cleaned = ""
            p[field] = cleaned if cleaned else ""
    return panels


def _redistribute_dialog_from_empty_character_panels(panels: list[dict]) -> list[dict]:
    """
    Establishing shots (no characters_present) should have no speech bubbles.
    Move character lines to the first on-screen panel (respecting bubble cap).
    Short narrator prose goes to caption (capped); spoken-looking text is dropped
    rather than dumped into captions.
    """
    added_count: dict[int, int] = {}
    for i, p in enumerate(panels):
        present = p.get("characters_present") or []
        if present:
            continue
        ds = list(p.get("dialog") or [])
        if not ds:
            continue
        kept: list[dict] = []
        cap_bits: list[str] = []
        for d in ds:
            typ = (d.get("type") or "speech").lower()
            sp = (d.get("character") or "").strip()
            txt = (d.get("text") or "").strip()
            if not txt:
                continue
            if sp.lower() in ("narrator", "") and typ == "narration" and not _looks_like_speech(txt):
                cap_bits.append(txt)
                continue
            if _looks_like_speech(txt):
                d["type"] = "speech"
                if not sp or sp.lower() == "narrator":
                    d["character"] = "unknown"
            tgt = _find_panel_for_speaker_line(panels, i, sp, prefer_under=MAX_BUBBLES_PER_PANEL)
            if tgt is None:
                tgt = _first_visual_panel_index(panels, sp)
            if tgt is None or tgt == i:
                continue
            ec = len(panels[tgt].get("dialog") or []) + added_count.get(tgt, 0)
            if ec >= MAX_BUBBLES_PER_PANEL:
                continue
            panels[tgt].setdefault("dialog", []).append(dict(d))
            added_count[tgt] = added_count.get(tgt, 0) + 1
        p["dialog"] = kept
        if cap_bits:
            block = " ".join(cap_bits)
            block = _complete_caption_phrase(block, max_chars=CONTEXT_WINDOW_MAX_CHARS)
            if block:
                prev = _complete_caption_phrase(_coerce_text(p.get("caption")).strip(), max_chars=CONTEXT_WINDOW_MAX_CHARS)
                p["caption"] = f"{block} — {prev}".strip(" —") if prev else block
    return panels


def _ensure_speakers_in_characters_present(panels: list[dict]) -> list[dict]:
    """After relocating bubbles, keep characters_present aligned with dialog speakers."""
    for p in panels:
        chars = list(p.get("characters_present") or [])
        for d in p.get("dialog") or []:
            sp = (d.get("character") or "").strip()
            if (
                sp
                and sp.lower() not in ("narrator", "unknown")
                and not _is_offscreen_speaker(sp)
                and sp not in chars
            ):
                chars.append(sp)
        p["characters_present"] = chars
    return panels


def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9à-ú]+", "", (name or "").strip().lower())


def _build_alias_to_primary_map(bible: dict | None) -> dict[str, str]:
    """Map every known alias/name key to the canonical bible character name."""
    out: dict[str, str] = {}
    if not bible:
        return out
    chars = bible.get("characters", {}) or {}
    for primary, desc in chars.items():
        pkey = _name_key(primary)
        if pkey:
            out[pkey] = primary
        for alias in (desc.get("aliases", []) or []):
            akey = _name_key(alias)
            if akey:
                out[akey] = primary
    return out


_AMBIGUOUS_CHARACTER_SURFACE_WORDS = {
    # Articles and generic roles: title-like names may be real characters,
    # but lowercase occurrences are often ordinary prose.
    "il", "lo", "la", "i", "gli", "le", "l", "the",
    "uomo", "donna", "ragazzo", "ragazza", "persona", "figura",
    "creatura", "mostro", "bestia", "entità", "entity", "monster",
    # Clothes / colors / props that can also become nicknames.
    "felpa", "hoodie", "maglione", "sweater", "camicia", "shirt",
    "cappello", "cap", "giacca", "jacket", "rosso", "rossa", "red",
    "nero", "nera", "black", "blu", "blue", "bianco", "bianca",
    "white", "verde", "green", "lavatrice", "washing", "machine",
    "clio", "ferrari", "alfa", "romeo",
}


def _requires_case_sensitive_character_mention(surface: str) -> bool:
    """
    True for character names that can also be ordinary descriptions/objects.

    Examples:
      - a title-case clothing nickname should not match lowercase clothing prose unless quoted.
      - a title-case object nickname should not match a generic lowercase object mention.
    """
    txt = _coerce_text(surface).strip()
    if not txt:
        return False
    low = txt.lower().replace("’", "'")
    words = [w for w in re.split(r"[^a-zà-ú0-9']+", low) if w]
    if not words:
        return False
    if words[0] in {"il", "lo", "la", "l", "the"}:
        return True
    if len(words) >= 2 and any(w in _AMBIGUOUS_CHARACTER_SURFACE_WORDS for w in words):
        return True
    return False


def _build_visual_alias_entries(
    bible: dict | None,
) -> list[tuple[re.Pattern[str], str]]:
    """
    Build regex patterns for likely story characters only. This excludes noisy
    location/object entries that can still live in old bibles.
    """
    if not bible:
        return []
    chars = (bible.get("characters") or {})
    entries: list[tuple[re.Pattern[str], str]] = []
    seen_alias_keys: set[tuple[str, str]] = set()
    for primary, desc in chars.items():
        meta = desc or {}
        visual_score = 0
        for key in (
            "hair", "eyes", "skin", "signature_outfit",
            "distinctive_features", "gender_presentation", "build",
        ):
            val = _coerce_text(meta.get(key)).strip().lower()
            if val and val not in ("unspecified", "none", "null", "n/a"):
                visual_score += 1
        if visual_score <= 0:
            continue
        aliases = [primary] + list(meta.get("aliases") or [])
        for alias in aliases:
            alias_txt = _coerce_text(alias).strip()
            if not alias_txt:
                continue
            if primary.lower() == "la lavatrice" and alias_txt.lower() == "lavatrice":
                continue
            pair = (_name_key(alias_txt), primary)
            if pair in seen_alias_keys:
                continue
            seen_alias_keys.add(pair)
            flags = 0 if _requires_case_sensitive_character_mention(alias_txt) else re.IGNORECASE
            pat = re.compile(
                rf"(?<![A-Za-zÀ-ú0-9]){re.escape(alias_txt)}(?![A-Za-zÀ-ú0-9])",
                flags,
            )
            entries.append((pat, primary))
    return entries


def _recover_characters_present_from_metadata(
    panels: list[dict],
    bible: dict | None = None,
) -> list[dict]:
    """
    Recover on-screen cast when contextualizer rewrites accidentally strip
    `characters_present`. Uses high-signal metadata only and avoids noisy
    non-character bible entries.
    """
    alias_map = _build_alias_to_primary_map(bible)
    visual_entries = _build_visual_alias_entries(bible)
    known = set((bible or {}).get("characters", {}).keys())
    ignored = {"", "narrator", "scene", "unknown", "none"}

    def _canon(name: str) -> str:
        raw = _coerce_text(name).strip()
        if not raw:
            return ""
        return alias_map.get(_name_key(raw), raw)

    for p in panels:
        recovered: list[str] = []

        def _push(name: str) -> None:
            canon = _canon(name)
            if not canon:
                return
            if canon.lower() in ignored:
                return
            if known and canon not in known:
                return
            if canon not in recovered:
                recovered.append(canon)

        for name in (p.get("characters_present") or []):
            _push(str(name))

        for mapping_name in (
            list((p.get("character_states") or {}).keys())
            + list((p.get("outfit_override") or {}).keys())
            + list((p.get("characters_present_enriched_from") or {}).keys())
        ):
            _push(str(mapping_name))

        for d in (p.get("dialog") or []):
            _push(str(d.get("character") or ""))

        for field in ("subject_llm", "pov_character_llm"):
            _push(str(p.get(field) or ""))

        if not bool(p.get("offscreen_environment_panel")):
            for name in (p.get("character_environment_map") or {}).keys():
                _push(str(name))

        blob = " ".join(
            _coerce_text(p.get(k))
            for k in ("scene_understanding_llm", "setting", "action")
        )
        for pat, canonical in visual_entries:
            if pat.search(blob):
                _push(canonical)

        p["characters_present"] = recovered

    return panels


def _normalize_character_names_to_bible(panels: list[dict], bible: dict | None) -> list[dict]:
    """
    Normalize planner output names (aliases/nicknames) to canonical bible names.
    This prevents appearance drift caused by unknown/non-canonical character labels.
    """
    alias_map = _build_alias_to_primary_map(bible)
    if not alias_map:
        return panels

    for p in panels:
        norm_chars: list[str] = []
        for c in (p.get("characters_present") or []):
            canon = alias_map.get(_name_key(c), c)
            if canon not in norm_chars:
                norm_chars.append(canon)
        p["characters_present"] = norm_chars

        # Normalize dialog speakers.
        ds = p.get("dialog") or []
        for d in ds:
            sp = (d.get("character") or "").strip()
            if not sp:
                continue
            d["character"] = alias_map.get(_name_key(sp), sp)
        p["dialog"] = ds

        # Normalize dict keys that depend on character names.
        states = p.get("character_states") or {}
        if isinstance(states, dict):
            norm_states: dict[str, str] = {}
            for k, v in states.items():
                norm_states[alias_map.get(_name_key(str(k)), str(k))] = v
            p["character_states"] = norm_states

        outfits = p.get("outfit_override") or {}
        if isinstance(outfits, dict):
            norm_outfits: dict[str, str] = {}
            for k, v in outfits.items():
                norm_outfits[alias_map.get(_name_key(str(k)), str(k))] = v
            p["outfit_override"] = norm_outfits

    return panels


def _enforce_bible_character_whitelist(panels: list[dict], bible: dict | None = None) -> list[dict]:
    """
    Remove non-character noise tokens from character slots and keep only bible
    characters (plus Narrator/Unknown for dialog roles).
    """
    if not bible:
        return panels
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible.get("characters", {}) or {}).keys())
    stop_tokens = {
        "tra", "con", "non", "poi", "ma", "e", "ed", "the", "and", "or",
        "uno", "una", "un", "il", "lo", "la", "i", "gli", "le", "di", "da",
    }

    for p in panels:
        chars = []
        for c in (p.get("characters_present") or []):
            raw = (c or "").strip()
            if not raw:
                continue
            mapped = alias_map.get(_name_key(raw), raw)
            key = _name_key(mapped)
            if key in stop_tokens:
                continue
            if mapped in known:
                chars.append(mapped)
        p["characters_present"] = list(dict.fromkeys(chars))

        ds = []
        for d in (p.get("dialog") or []):
            sp = (d.get("character") or "").strip()
            if not sp:
                ds.append(d)
                continue
            low = sp.lower()
            if low in ("narrator", "unknown"):
                ds.append(d)
                continue
            mapped = alias_map.get(_name_key(sp), sp)
            if mapped in known:
                d["character"] = mapped
                ds.append(d)
        p["dialog"] = ds
    return panels


def _enforce_dialog_speaker_scene_presence(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Generic cast/speaker consistency pass:
    - if a panel contains spoken/thought dialog, ensure the speaker is on-screen
    - for vocative lines like "Go, Name" / "Vai, Nome", keep addressed character
      on-screen in that same panel when possible
    """
    alias_map = _build_alias_to_primary_map(bible)
    known_names = set((bible or {}).get("characters", {}).keys())
    vocative_re = re.compile(
        r"^(?:vai|go|come|look|listen|fermati|stop)\s*,?\s*([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)",
        re.IGNORECASE,
    )

    for p in panels:
        chars = list(p.get("characters_present") or [])
        ds = p.get("dialog") or []
        for d in ds:
            sp = (d.get("character") or "").strip()
            if not sp or sp.lower() in ("narrator", "unknown"):
                continue
            if _is_offscreen_speaker(sp):
                continue
            sp = alias_map.get(_name_key(sp), sp)
            d["character"] = sp
            if sp not in chars:
                chars.append(sp)

            txt = (d.get("text") or "").strip()
            m = vocative_re.match(txt)
            if not m:
                continue
            addressed_raw = (m.group(1) or "").strip()
            addressed = alias_map.get(_name_key(addressed_raw), addressed_raw)
            # Only inject if it's a known character from bible (avoid random nouns).
            if known_names and addressed not in known_names:
                continue
            if addressed and addressed not in chars:
                chars.append(addressed)
        p["characters_present"] = chars
    return panels


def _insert_followup_dialog_panel(panels: list[dict], source_idx: int, dialog_entry: dict):
    """
    Insert a compact follow-up panel for overflow dialog so important lines are
    preserved instead of dropped.
    """
    if source_idx < 0 or source_idx >= len(panels):
        return
    src = panels[source_idx]
    sp = (dialog_entry.get("character") or "").strip()
    chars = list(src.get("characters_present") or [])
    if sp and sp.lower() not in ("narrator", "unknown") and sp not in chars:
        chars.append(sp)
    follow = {
        "panel_id": src.get("panel_id", ""),
        "page": src.get("page", 1),
        "position_on_page": src.get("position_on_page", 1),
        "layout_importance": "small",
        "shot_type": "CU",
        "characters_present": chars,
        "character_states": dict(src.get("character_states") or {}),
        "outfit_override": dict(src.get("outfit_override") or {}),
        "setting": src.get("setting", ""),
        "environment_state": src.get("environment_state", ""),
        "action": f"Reaction continuation: {sp} continues speaking.",
        "emotion_dominant": src.get("emotion_dominant", "tense"),
        "emotion_transition": "continuation",
        "camera_notes": "tight reaction continuation panel",
        "dialog": [dict(dialog_entry)],
        "sfx": [],
        "caption": None,
    }
    panels.insert(min(source_idx + 1, len(panels)), follow)


def _looks_like_scene_break(panel: dict) -> bool:
    blob = f"{panel.get('setting','')} {panel.get('action','')} {panel.get('caption','')}".lower()
    markers = (
        "nel frattempo", "meanwhile", "più tardi", "later", "dopo", "the next day",
        "episodio", "chapter", "capitolo", "flashback", "tempo prima",
    )
    return any(m in blob for m in markers)


def _enforce_scene_character_focus(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Remove unrelated characters from introspective/thought panels.
    This prevents random fighters/background people from appearing during
    a focused thinking beat unless explicitly referenced in the panel text.
    """
    alias_map = _build_alias_to_primary_map(bible)
    known_names = set((bible or {}).get("characters", {}).keys())
    known_names.update(alias_map.values())
    known_names = {n for n in known_names if n}

    for p in panels:
        chars = list(p.get("characters_present") or [])
        if len(chars) <= 1:
            continue

        ds = p.get("dialog") or []
        thought_speakers = {
            (d.get("character") or "").strip()
            for d in ds
            if (d.get("type") or "").lower() == "thought" and (d.get("character") or "").strip()
        }
        spoken_speakers = {
            (d.get("character") or "").strip()
            for d in ds
            if (d.get("type") or "").lower() in ("speech", "shout", "whisper")
            and (d.get("character") or "").strip()
            and (d.get("character") or "").strip().lower() not in ("narrator", "unknown")
        }

        blob = f"{p.get('setting','')} {p.get('action','')} {p.get('caption','')}".lower()
        explicit_mentions: set[str] = set()
        for n in known_names:
            if re.search(rf"\b{re.escape(n.lower())}\b", blob):
                explicit_mentions.add(n)

        # Strict focus only when panel is mostly introspective.
        is_thought_focus = bool(thought_speakers) and not bool(spoken_speakers)
        if not is_thought_focus:
            continue

        keep = set()
        for n in thought_speakers | explicit_mentions:
            keep.add(alias_map.get(_name_key(n), n))

        if not keep:
            keep = {alias_map.get(_name_key(n), n) for n in thought_speakers if n}

        if keep:
            filtered = [c for c in chars if alias_map.get(_name_key(c), c) in keep]
            if filtered:
                p["characters_present"] = filtered

    return panels


def _enforce_hybrid_subject_focus(
    panels: list[dict],
    bible: dict | None = None,
) -> list[dict]:
    """
    On hybrid reveal beats, keep only the transformed subject and any explicit
    observer. This reduces crowding and stops observer characters from being
    transformed by later prompt cleanup.
    """
    if not panels:
        return panels
    alias_map = _build_alias_to_primary_map(bible)

    def _canon(name: str) -> str:
        raw = _coerce_text(name).strip()
        if not raw:
            return ""
        return alias_map.get(_name_key(raw), raw)

    for p in panels:
        focus = _detect_hybrid_panel_focus(p, bible or {})
        if not focus.get("is_hybrid"):
            continue
        target = _canon(str(focus.get("target") or ""))
        if not target:
            continue

        original_chars = list(p.get("characters_present") or [])
        keep: list[str] = [target]
        if not bool(focus.get("focus_only")):
            for observer in focus.get("observers") or []:
                canon_observer = _canon(str(observer or ""))
                if (
                    canon_observer
                    and canon_observer in original_chars
                    and canon_observer not in keep
                ):
                    keep.append(canon_observer)
        if not keep:
            keep = [target]
        p["characters_present"] = keep

        keep_set = set(keep)
        states = dict(p.get("character_states") or {})
        if target not in states:
            states[target] = "transformed"
        p["character_states"] = {
            name: value
            for name, value in states.items()
            if _canon(name) in keep_set
        }

        for field in ("outfit_override", "character_environment_map", "characters_present_enriched_from"):
            mapping = p.get(field)
            if isinstance(mapping, dict):
                p[field] = {
                    name: value
                    for name, value in mapping.items()
                    if _canon(name) in keep_set
                }

        focus_note = f"hybrid focus lock: {target} dominates frame as one fused organism"
        existing_notes = _coerce_text(p.get("camera_notes")).strip()
        if focus_note.lower() not in existing_notes.lower():
            p["camera_notes"] = (
                f"{existing_notes} | {focus_note}" if existing_notes else focus_note
            )

    return panels


def _enforce_story_staging_guards(
    panels: list[dict],
    bible: dict | None = None,
) -> list[dict]:
    """
    Prevent common staging collapses:
    - nemesis/shadow reveals become solo menace panels, not friendly lineups;
    - offscreen parent calls through a door stay door/voice beats, not phone calls.
    """
    if not panels:
        return panels
    known = set((bible or {}).get("characters", {}).keys())
    alias_map = _build_alias_to_primary_map(bible) if bible else {}
    aliases_by_char: dict[str, list[str]] = {}
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        aliases_by_char.setdefault(primary, []).append(primary)
        for alias in (meta or {}).get("aliases") or []:
            if str(alias or "").strip():
                aliases_by_char.setdefault(primary, []).append(str(alias))

    def _mentioned_char_order(text: str, candidates: list[str]) -> list[str]:
        found: list[tuple[int, str]] = []
        folded = text.lower()
        for ch in candidates:
            surfaces = aliases_by_char.get(ch) or [ch]
            best = -1
            for surface in surfaces:
                if not surface:
                    continue
                m = re.search(rf"(?<!\w){re.escape(surface.lower())}(?!\w)", folded)
                if m and (best < 0 or m.start() < best):
                    best = m.start()
            if best >= 0:
                found.append((best, ch))
        return [ch for _pos, ch in sorted(found)]

    def _destination_chars(text: str, candidates: list[str]) -> set[str]:
        folded = text.lower()
        destinations: set[str] = set()
        for ch in candidates:
            for surface in aliases_by_char.get(ch) or [ch]:
                surf = re.escape(surface.lower())
                if re.search(rf"\b(?:verso|toward|towards|da|a|alla|al|casa\s+di)\s+(?:il|lo|la|l'|un|una|the)?\s*(?:\w+\s+){{0,3}}{surf}\b", folded):
                    destinations.add(ch)
                    break
        return destinations

    for p in panels:
        blob = " ".join(
            _coerce_text(p.get(k))
            for k in ("setting", "action", "caption", "context_slice", "scene_understanding_llm")
        )
        low = blob.lower()
        chars = list(p.get("characters_present") or [])

        is_shadow_reveal = (
            chars
            and any(k in low for k in ("tra le ombre", "in the shadows", "figura", "figure", "materializz", "appar", "emerged"))
            and any(k in low for k in ("nemesis", "enemy", "nemico", "avversario", "minaccia", "threat", "sinistro", "malizia", "shadow"))
        )
        if is_shadow_reveal:
            order = _mentioned_char_order(blob, chars)
            subject = order[-1] if order else chars[-1]
            if known and subject not in known:
                subject = chars[-1]
            p["characters_present"] = [subject]
            p["subject_llm"] = subject
            p["pov_character_llm"] = "Narrator"
            p["shot_type"] = "MS"
            p["layout_importance"] = "wide"
            p["setting"] = "Shadowed reveal location from the source scene; deep darkness, smoke or backlight if present in source."
            p["action"] = (
                f"{subject} appears alone from the shadows as a clear threat, partly silhouetted. "
                "Other named characters are offscreen unless the source explicitly places them in this reveal shot."
            )
            p["scene_understanding_llm"] = (
                "Nemesis/shadow reveal: isolate the threat in darkness, not shoulder-to-shoulder with allies."
            )
            note = "solo nemesis reveal; no side-by-side lineup; heroes offscreen"
            existing = _coerce_text(p.get("camera_notes")).strip()
            p["camera_notes"] = f"{existing} | {note}".strip(" |") if existing else note
            for field in ("character_environment_map", "outfit_override", "character_states"):
                mapping = p.get(field)
                if isinstance(mapping, dict):
                    p[field] = {k: v for k, v in mapping.items() if k == subject}

        is_parent_door_call = any(k in low for k in ("bussare", "porta chiusa", "voce di suo padre", "richiamo dei genitori"))
        if is_parent_door_call:
            has_fire_warning = any(
                "fuori c" in _coerce_text(d.get("text")).lower()
                or "dobbiamo uscire" in _coerce_text(d.get("text")).lower()
                for d in (p.get("dialog") or [])
            )
            if has_fire_warning:
                p["characters_present"] = []
                p["subject_llm"] = "Scene"
                p["pov_character_llm"] = "Narrator"
                p["shot_type"] = "CU"
                p["layout_importance"] = "normal"
                p["setting"] = "Interior room near a closed door. Close-up of the door or door crack toward the corridor."
                p["action"] = (
                    "Close-up della porta chiusa o appena socchiusa mentre i genitori parlano da fuori campo; "
                    "luce calda del corridoio nella fessura, nessun telefono visibile, nessun fumetto disegnato nell'immagine."
                )
                p["scene_understanding_llm"] = "La voce dei genitori arriva da dietro la porta, offscreen."
                for d in (p.get("dialog") or []):
                    if "fuori c" in _coerce_text(d.get("text")).lower() or "dobbiamo uscire" in _coerce_text(d.get("text")).lower():
                        d["character"] = "Offscreen parent"
                        d["type"] = "shout"
            else:
                p["setting"] = "Interior room near a closed door. Door closed toward the corridor."
                p["action"] = (
                    "The visible room occupants interrupt what they are doing and look toward the closed door after a firm knock; "
                    "la voce del padre arriva da fuori campo, nessun telefono visibile, nessun fumetto disegnato nell'immagine."
                )
                p["scene_understanding_llm"] = "A parent voice arrives from behind the closed door, offscreen."
            note = "door/voice staging; no phone call; offscreen parent behind door"
            existing = _coerce_text(p.get("camera_notes")).strip()
            if note.lower() not in existing.lower():
                p["camera_notes"] = f"{existing} | {note}".strip(" |") if existing else note

        destination_chars = _destination_chars(blob, chars)
        is_refuge_run = (
            len(chars) >= 2
            and destination_chars
            and any(k in low for k in (
                "rifugio", "flee", "flees", "fuga", "corre", "correndo",
                "scappa", "si voltò", "si volto", "running away",
            ))
            and any(k in low for k in (
                "verso ", "toward ", "towards ", "casa di ", "'s house", "refuge", "rifugio",
            ))
        )
        if is_refuge_run:
            runners = [ch for ch in chars if ch not in destination_chars]
            runner = (_mentioned_char_order(blob, runners) or runners or chars[:1])[0]
            p["characters_present"] = [runner]
            p["subject_llm"] = runner
            p["pov_character_llm"] = runner
            p["shot_type"] = "DUTCH"
            p["setting"] = "Route toward the refuge/destination named in the source; keep source lighting and weather."
            p["action"] = (
                f"{runner} flees toward the named refuge/destination, not away from it. "
                "Show a diagonal running pose, frightened body language if the source implies fear, "
                "and the destination ahead/offscreen unless the source explicitly says it has been reached."
            )
            p["scene_understanding_llm"] = (
                "Refuge run: the runner is the active subject; destination characters stay offscreen until arrival."
            )
            note = "refuge destination lock: runner moves toward destination; destination character offscreen until reached"
            existing = _coerce_text(p.get("camera_notes")).strip()
            p["camera_notes"] = f"{existing} | {note}".strip(" |") if existing else note
            for field in ("character_environment_map", "outfit_override", "character_states"):
                mapping = p.get(field)
                if isinstance(mapping, dict):
                    p[field] = {k: v for k, v in mapping.items() if k == runner}

    return panels


def _promote_action_named_speakers(
    panels: list[dict],
    bible: dict | None = None,
) -> list[dict]:
    """
    If the panel action explicitly says a named character is speaking, do not
    leave the corresponding dialog line attached to Narrator/Unknown.
    """
    if not panels or not bible:
        return panels
    alias_map = _build_alias_to_primary_map(bible)
    chars = (bible.get("characters") or {}) if isinstance(bible, dict) else {}
    variants: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for canon, meta in chars.items():
        aliases = [canon] + list((meta or {}).get("aliases") or [])
        for alias in aliases:
            surface = _coerce_text(alias).strip()
            if not surface:
                continue
            pair = (_name_key(surface), canon)
            if pair in seen:
                continue
            seen.add(pair)
            variants.append((surface, canon))

    verb_map = {
        "speech": r"(?:dice|disse|risponde|rispose|urla|urlò|sussurra|sussurrò|mormora|mormorò|chiede|chiese|grida|gridò|esclama|esclamò|said|says|replied|asks|asked|shouts|shouted|whispers|whispered|muttered)",
        "thought": r"(?:pensa|pensò|thought|wonders|wondered)",
    }

    for p in panels:
        ds = p.get("dialog") or []
        if len(ds) != 1:
            continue
        d = ds[0]
        speaker = _coerce_text(d.get("character")).strip().lower()
        typ = _coerce_text(d.get("type")).strip().lower()
        if speaker not in {"", "narrator", "unknown"} and typ not in {"narration", ""}:
            continue
        action = _coerce_text(p.get("action")).strip()
        if not action:
            continue
        action_low = action.lower()

        matched_name = ""
        matched_type = ""
        for surface, canon in variants:
            esc = re.escape(surface.lower())
            if re.search(rf"(?<![\w-]){esc}(?![\w-])[^.!?\n]{{0,40}}{verb_map['speech']}", action_low):
                matched_name = canon
                matched_type = "speech"
                break
            if re.search(rf"(?<![\w-]){esc}(?![\w-])[^.!?\n]{{0,40}}{verb_map['thought']}", action_low):
                matched_name = canon
                matched_type = "thought"
                break
        if not matched_name:
            continue

        d["character"] = alias_map.get(_name_key(matched_name), matched_name)
        d["type"] = matched_type

    return panels


def _panel_source_anchor_position(panel: dict, source_text: str) -> int | None:
    """Estimate where a panel belongs in source text."""
    if not source_text:
        return None
    src_low = source_text.lower()
    candidates: list[str] = []
    for d in (panel.get("dialog") or []):
        t = (d.get("text") or "").strip()
        if t:
            candidates.append(t)
    cap = str(panel.get("caption") or "").strip()
    if cap:
        candidates.append(cap)
    act = str(panel.get("action") or "").strip()
    if act:
        candidates.append(act)
    for raw in candidates:
        t = re.sub(r"\s+", " ", raw).strip()
        if len(t) < 6:
            continue
        i = src_low.find(t.lower())
        if i >= 0:
            return i
        prefix = re.sub(r"[^\wà-úÀ-Ú ]+", "", t.lower()).strip()[:48]
        if len(prefix) >= 10:
            j = src_low.find(prefix)
            if j >= 0:
                return j
    return None


def _enforce_word_level_scene_alignment(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Align each panel to source-derived word-level scene ledger.
    Prevent cast leakage and pre-appearance character insertions.
    """
    if not panels or not source_text:
        return panels
    ledger = _build_source_scene_ledger(source_text, bible)
    if not ledger:
        return panels
    alias_map = _build_alias_to_primary_map(bible)

    first_pos: dict[str, int] = {}
    for row in ledger:
        for ch in (row.get("characters") or []):
            first_pos.setdefault(ch, int(row.get("start") or 0))

    def _row_for_pos(pos: int) -> dict:
        best = ledger[0]
        best_d = 10**12
        for r in ledger:
            s = int(r.get("start") or 0)
            e = int(r.get("end") or s)
            if s <= pos <= e:
                return r
            d = min(abs(pos - s), abs(pos - e))
            if d < best_d:
                best_d = d
                best = r
        return best

    for i, p in enumerate(panels):
        anchor = _panel_source_anchor_position(p, source_text)
        if anchor is None:
            anchor = int((i / max(1, len(panels) - 1)) * max(1, len(source_text) - 1))
        row = _row_for_pos(anchor)
        scene_id = int(row.get("scene_id") or 0)
        scene_rows = [r for r in ledger if int(r.get("scene_id") or 0) == scene_id]
        allowed_scene = set()
        for r in scene_rows:
            allowed_scene.update(r.get("characters") or [])
        allowed_row = set(row.get("characters") or [])

        ds = list(p.get("dialog") or [])
        speakers = set()
        for d in ds:
            sp = (d.get("character") or "").strip()
            if not sp or sp.lower() in ("narrator", "unknown"):
                continue
            canon = alias_map.get(_name_key(sp), sp)
            d["character"] = canon
            speakers.add(canon)
        p["dialog"] = ds

        chars = []
        for c in (p.get("characters_present") or []):
            canon = alias_map.get(_name_key(c), c)
            if canon not in chars:
                chars.append(canon)

        chars = [c for c in chars if c in speakers or c not in first_pos or anchor >= first_pos.get(c, 0)]
        # Sentence-level strict cast rule:
        # if anchored sentence has no character mention and no speaker, panel must be environment-only.
        if not allowed_row and not speakers:
            chars = []
        else:
            strict_allowed = allowed_row or allowed_scene
            if strict_allowed:
                keep = [c for c in chars if c in strict_allowed or c in speakers]
                if keep:
                    chars = keep
                elif speakers:
                    chars = [c for c in chars if c in speakers] or list(speakers)
                else:
                    chars = []
            elif speakers:
                chars = [c for c in chars if c in speakers] or list(speakers)
            else:
                chars = []
        p["characters_present"] = chars

        env_tags = set(row.get("env_tags") or [])
        if "inside" in env_tags and "outside" not in env_tags:
            p["environment_state"] = "inside"
        elif "outside" in env_tags and "inside" not in env_tags:
            p["environment_state"] = "outside"
    return panels


def _enforce_adjacent_prop_outfit_consistency(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Keep adjacent same-moment panels consistent:
    - avoid accidental outfit flips in consecutive near-identical beats
    - keep handoff props stable across adjacent same-moment panels
    """
    prop_terms = [
        "lettera", "letter", "busta", "envelope", "gift box", "box",
        "scatola", "package", "pacco", "book", "libro", "note", "nota",
        "scroll", "pergamena", "key", "chiave",
    ]
    handoff_verbs = (
        "porse", "consegn", "pass", "diede", "dà", "gave", "give", "hand", "offr",
    )

    def extract_prop_term(txt: str) -> str | None:
        t = txt.lower()
        for term in prop_terms:
            if term in t:
                return term
        return None

    def has_handoff(txt: str) -> bool:
        t = txt.lower()
        return any(v in t for v in handoff_verbs)

    def replace_prop_term(txt: str, old_term: str, new_term: str) -> str:
        if not txt or old_term == new_term:
            return txt
        return re.sub(re.escape(old_term), new_term, txt, flags=re.IGNORECASE)

    last_outfit: dict[str, str] = {}
    for i, p in enumerate(panels):
        for ch, outf in (p.get("outfit_override") or {}).items():
            if outf:
                last_outfit[ch] = outf

        if i == 0:
            continue
        prev = panels[i - 1]

        prev_chars = set(prev.get("characters_present") or [])
        curr_chars = set(p.get("characters_present") or [])
        if not prev_chars or not curr_chars:
            continue

        jacc = len(prev_chars & curr_chars) / max(1, len(prev_chars | curr_chars))
        if jacc < 0.5:
            continue
        if _looks_like_scene_break(prev) or _looks_like_scene_break(p):
            continue

        # Prop continuity in adjacent same-moment beats.
        prev_blob = f"{prev.get('action','')} {prev.get('caption','')} {' '.join((d.get('text') or '') for d in (prev.get('dialog') or []))}"
        curr_blob = f"{p.get('action','')} {p.get('caption','')} {' '.join((d.get('text') or '') for d in (p.get('dialog') or []))}"
        if has_handoff(prev_blob) and has_handoff(curr_blob):
            prev_prop = extract_prop_term(prev_blob)
            curr_prop = extract_prop_term(curr_blob)
            if prev_prop and curr_prop and prev_prop != curr_prop:
                p["action"] = replace_prop_term(p.get("action", ""), curr_prop, prev_prop)
                if p.get("caption"):
                    p["caption"] = replace_prop_term(p.get("caption", ""), curr_prop, prev_prop)
                for d in (p.get("dialog") or []):
                    d["text"] = replace_prop_term(d.get("text", ""), curr_prop, prev_prop)

        # Outfit continuity in adjacent same-moment beats, unless explicit change.
        change_markers = ("si cambia", "cambia outfit", "si veste", "indossa", "change outfit")
        curr_text = f"{p.get('action','')} {p.get('setting','')}".lower()
        explicit_change = any(m in curr_text for m in change_markers)
        if explicit_change:
            continue
        curr_over = p.get("outfit_override") or {}
        for ch in (prev_chars & curr_chars):
            if ch in curr_over and curr_over.get(ch):
                last_outfit[ch] = curr_over[ch]
                continue
            if ch in last_outfit:
                curr_over[ch] = last_outfit[ch]
        p["outfit_override"] = curr_over

    return panels


def _enforce_first_named_appearance_order(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Generic intro-order guard:
    if a known character name appears in a quoted line, ensure that character
    is visually present no later than the first panel carrying that line.
    """
    if not panels or not source_text or not bible:
        return panels
    chars = bible.get("characters", {}) or {}
    if not chars:
        return panels

    alias_map = _build_alias_to_primary_map(bible)
    known = set(chars.keys())
    first_mention_line: dict[str, str] = {}
    for q in _extract_quoted_lines(source_text):
        ql = q.lower()
        for name in known:
            if name in first_mention_line:
                continue
            tokens = [name] + list((chars.get(name, {}) or {}).get("aliases", []) or [])
            if any(re.search(rf"\b{re.escape((t or '').lower())}\b", ql) for t in tokens if t):
                first_mention_line[name] = q

    if not first_mention_line:
        return panels

    for name, line in first_mention_line.items():
        nline = _normalize_dialog_text(line)
        line_panel_idx = None
        for i, p in enumerate(panels):
            for d in (p.get("dialog") or []):
                if _normalize_dialog_text(d.get("text", "")) == nline:
                    line_panel_idx = i
                    break
            if line_panel_idx is not None:
                break
        if line_panel_idx is None:
            continue
        fv = _first_visual_panel_index(panels, name)
        if fv is None or fv > line_panel_idx:
            p = panels[line_panel_idx]
            cp = alias_map.get(_name_key(name), name)
            chars_here = list(p.get("characters_present") or [])
            if cp not in chars_here:
                chars_here.append(cp)
            p["characters_present"] = chars_here
            act = (p.get("action") or "").strip()
            p["action"] = f"{act}. {cp} is now visibly present in this beat.".strip(". ")
    return panels


def _surface_is_quoted(source_text: str, start: int, end: int) -> bool:
    before = source_text[max(0, start - 3):start]
    after = source_text[end:min(len(source_text), end + 3)]
    return bool(
        any(q in before for q in ('"', "“", "«"))
        and any(q in after for q in ('"', "”", "»"))
    )


def _surface_hit_is_unambiguous(
    surface: str,
    matched: str,
    source_text: str,
    start: int,
    end: int,
) -> bool:
    if not surface:
        return False
    if not _requires_case_sensitive_character_mention(surface):
        return True
    # Ambiguous nickname/object names must be capitalized, exact-cased, or quoted.
    # This keeps lowercase "la lavatrice" and descriptive "felpa rossa" from
    # becoming character appearances, while quoted nicknames still work.
    if matched == surface:
        return True
    if matched[:1].isupper():
        return True
    return _surface_is_quoted(source_text, start, end)


_GENERIC_INTRO_RE = re.compile(
    r"\b(?:apparve|appariva|emerse|emergeva|si\s+materializz[òo]|si\s+rivel[òo]|"
    r"rivelando|comparve|compariva|intravide|vide|al\s+centro\s+apparve)?"
    r"[^.\n]{0,90}\b(?:creatura\s+chimera|chimera|creatura|figura|"
    r"ragazzo(?:\s+coperto)?|ragazza|uomo|donna|essere)\b",
    re.IGNORECASE,
)


def _nearby_generic_intro_offset(source_text: str, explicit_offset: int) -> int | None:
    if explicit_offset < 0:
        return None
    lo = max(0, explicit_offset - 700)
    window = source_text[lo:explicit_offset]
    matches = list(_GENERIC_INTRO_RE.finditer(window))
    if not matches:
        return None
    # Use the earliest reveal in the nearby paragraph/window so the first
    # visual reveal can happen before the later proper-name confirmation.
    return lo + matches[0].start()


def _character_surfaces(name: str, meta: dict | None) -> list[str]:
    out: list[str] = []
    for s in [name] + list((meta or {}).get("aliases") or []):
        txt = _coerce_text(s).strip()
        if txt and txt not in out:
            out.append(txt)
    return out


def _first_unambiguous_character_offsets(
    source_text: str,
    bible: dict | None,
) -> dict[str, int]:
    chars = (bible or {}).get("characters") or {}
    out: dict[str, int] = {}
    for name, meta in chars.items():
        first: int | None = None
        for surface in _character_surfaces(name, meta):
            if len(surface.strip()) < 2:
                continue
            pat = re.compile(
                rf"(?<![A-Za-zÀ-ú0-9]){re.escape(surface)}(?![A-Za-zÀ-ú0-9])",
                re.IGNORECASE,
            )
            for m in pat.finditer(source_text):
                if not _surface_hit_is_unambiguous(surface, m.group(0), source_text, m.start(), m.end()):
                    continue
                first = m.start() if first is None else min(first, m.start())
                break
        if first is None:
            continue
        generic = _nearby_generic_intro_offset(source_text, first)
        if generic is not None and generic < first:
            first = generic
        out[name] = first
    return out


def _panel_source_span(panel: dict, source_text: str) -> tuple[int, int]:
    start = _panel_context_source_pos(panel, source_text)
    if start < 0:
        return -1, -1
    try:
        end = int(panel.get("source_end") or panel.get("_source_end") or -1)
    except Exception:
        end = -1
    if end <= start:
        excerpt = _coerce_text(panel.get("_source_excerpt") or panel.get("context_slice"))
        end = start + max(80, min(len(excerpt), 600))
    return start, min(len(source_text), max(start, end))


def _scrub_removed_character_text(text: str, surfaces: list[str]) -> str:
    out = _coerce_text(text)
    for surface in sorted(surfaces, key=len, reverse=True):
        if not surface:
            continue
        out = re.sub(
            rf"(?<![A-Za-zÀ-ú0-9]){re.escape(surface)}(?![A-Za-zÀ-ú0-9])",
            "",
            out,
            flags=re.IGNORECASE,
        )
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    return out.strip(" ,;:")


def _drop_removed_character_segments(text: str, surfaces: list[str]) -> str:
    """
    Remove short action/camera clauses that explicitly instruct a future
    character to appear, instead of leaving fragments like "also appears".
    """
    out = _coerce_text(text)
    for surface in sorted(surfaces, key=len, reverse=True):
        if not surface:
            continue
        pat = re.compile(
            rf"(^|[.;!?]\s*|;\s*)[^.;!?;]{{0,220}}"
            rf"(?<![A-Za-zÀ-ú0-9]){re.escape(surface)}(?![A-Za-zÀ-ú0-9])"
            rf"[^.;!?;]{{0,220}}([.;!?;]|$)",
            re.IGNORECASE,
        )
        out = pat.sub(lambda m: m.group(1) or " ", out)
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r";\s*([.;!?]|$)", r"\1", out)
    return out.strip(" ,;:")


def _enforce_character_intro_gates(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Prevent future characters from leaking into earlier panels.

    This is intentionally generic: a character sheet may exist for the whole
    book, but a panel can only use that sheet after the chapter text has
    introduced that character/form. Ambiguous surface forms that are also
    objects/clothes only count when quoted or capitalized.
    """
    if not panels or not source_text or not bible:
        return panels
    chars = (bible.get("characters") or {})
    if not chars:
        return panels
    alias_map = _build_alias_to_primary_map(bible)
    intro_offsets = _first_unambiguous_character_offsets(source_text, bible)
    if not intro_offsets:
        return panels

    def canon(name: str) -> str:
        raw = _coerce_text(name).strip()
        return alias_map.get(_name_key(raw), raw)

    def intro_grace_chars(ch: str) -> int:
        meta = chars.get(ch) or {}
        surfaces = _character_surfaces(ch, meta)
        if any(_requires_case_sensitive_character_mention(s) for s in surfaces):
            return 0
        return 80

    for p in panels:
        start, _end = _panel_source_span(p, source_text)
        if start < 0:
            continue
        removed: list[str] = []
        keep_chars: list[str] = []
        for raw in (p.get("characters_present") or []):
            ch = canon(raw)
            intro = intro_offsets.get(ch)
            if intro is not None and start < intro - intro_grace_chars(ch):
                removed.append(ch)
                continue
            if ch and ch not in keep_chars:
                keep_chars.append(ch)
        if not removed:
            p["characters_present"] = keep_chars
            continue

        p["characters_present"] = keep_chars
        removed_set = set(removed)
        for key in ("character_states", "outfit_override", "characters_present_enriched_from", "character_environment_map"):
            val = p.get(key)
            if isinstance(val, dict):
                p[key] = {k: v for k, v in val.items() if canon(k) not in removed_set}
        for field in ("subject_llm", "pov_character_llm"):
            if canon(p.get(field) or "") in removed_set:
                p[field] = keep_chars[0] if keep_chars else "Scene"
        p["dialog"] = [
            d for d in (p.get("dialog") or [])
            if canon((d or {}).get("character") or "") not in removed_set
        ]
        surfaces: list[str] = []
        for ch in removed:
            surfaces.extend(_character_surfaces(ch, chars.get(ch) or {}))
        for field in ("setting", "action", "camera_notes", "character_visual_locks_text"):
            if p.get(field):
                cleaned = _drop_removed_character_segments(_coerce_text(p.get(field)), surfaces)
                p[field] = _scrub_removed_character_text(cleaned, surfaces)
        p["cast_timing_lock"] = (
            "Only draw the listed characters_present for this source beat; "
            "do not add future characters or extra background students."
        )
        if p.get("action"):
            p["action"] = (
                _coerce_text(p.get("action")).rstrip(". ")
                + ". Cast timing lock: draw only the listed visible cast."
            )
    return panels


def _enforce_combat_exchange_pattern(panels: list[dict]) -> list[dict]:
    """
    Shape contiguous fight sequences into readable back-and-forth exchanges,
    avoiding side-by-side static poses.
    """
    fight_kw = (
        "fight", "combat", "battle", "punch", "kick", "strike", "blast", "energy",
        "attacc", "pugno", "calcio", "colp", "schiv", "par", "onda", "battaglia",
    )

    def is_fight_panel(p: dict) -> bool:
        txt = f"{p.get('action','')} {p.get('setting','')} {' '.join((d.get('text') or '') for d in (p.get('dialog') or []))}".lower()
        return any(k in txt for k in fight_kw) and len(p.get("characters_present") or []) >= 2

    i = 0
    while i < len(panels):
        if not is_fight_panel(panels[i]):
            i += 1
            continue
        j = i
        while j < len(panels) and is_fight_panel(panels[j]):
            j += 1
        block = panels[i:j]
        if len(block) >= 4:
            a = (block[0].get("characters_present") or ["FighterA", "FighterB"])[0]
            b_list = [c for c in (block[0].get("characters_present") or []) if c != a]
            b = b_list[0] if b_list else "FighterB"
            templates = [
                (f"{a} throws a straight punch toward camera perspective at {b}; fist in foreground, eyes locked on {b}.", "POV", "attacker punch to screen"),
                (f"{b} dodges {a}'s incoming punch with the fist still visible in-frame and immediately leaps upward.", "OTS", "dodge with visible near-miss and leap"),
                (f"{b} descends from the leap and throws a counter-punch at {a}, aggressive eye contact maintained.", "MS", "air-to-ground counterattack"),
                (f"{a} dodges left as {b}'s punch cuts through the space where {a}'s head was a split second before.", "MCU", "left-side dodge with punch crossing frame"),
                (f"{a} plants both feet and charges an energy wave while tracking {b}'s movement.", "MCU", "charging attack build-up"),
                (f"{a} launches the energy wave directly at {b}; impact trajectory dominates the panel.", "LS", "attack release and trajectory"),
            ]
            for k, p in enumerate(block):
                t = templates[k % len(templates)]
                p["action"] = t[0]
                p["shot_type"] = t[1]
                prev_notes = (p.get("camera_notes") or "").strip()
                p["camera_notes"] = f"{t[2]}; no friendly side-by-side pose.".strip("; ") + (f" | {prev_notes}" if prev_notes else "")
        i = j
    return panels


def _enforce_chimera_first_description_sequence(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    If source text introduces a known character as a chimera, enforce a first
    reveal sequence anchored at the matching narrative beat:
    body scan from bottom to top, then full-body reveal.
    """
    if not panels or not source_text or not bible:
        return panels
    src = source_text.lower()
    if "chimera" not in src:
        return panels
    if any("chimera reveal sequence" in (p.get("camera_notes") or "").lower() for p in panels):
        return panels

    alias_map = _build_alias_to_primary_map(bible)
    known = list((bible.get("characters", {}) or {}).keys())
    if not known:
        return panels

    target = None
    generic_role_keys = {"chimera", "creatura", "creature", "monster", "bestia", "entity", "demon"}
    chim_positions = [m.start() for m in re.finditer(r"\bchimera\b", src)]
    best = None
    for name in known:
        nk = _name_key(name)
        if nk in generic_role_keys:
            continue
        n = name.lower()
        positions = [m.start() for m in re.finditer(rf"\b{re.escape(n)}\b", src)]
        if not positions:
            continue
        if not chim_positions:
            continue
        dist = min(abs(cp - np) for cp in chim_positions for np in positions)
        if dist <= 140 and (best is None or dist < best[0]):
            best = (dist, name)
    if best:
        target = best[1]
    if not target:
        vocative_re = re.compile(
            r"(?:vai|go|come|look|listen|fermati|stop)\s*,?\s*([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)",
            re.IGNORECASE,
        )
        for m in vocative_re.finditer(source_text):
            cand = (m.group(1) or "").strip()
            if cand in known and _name_key(cand) not in generic_role_keys:
                target = cand
                break
    if not target:
        return panels
    target = alias_map.get(_name_key(target), target)

    first_idx = _first_visual_panel_index(panels, target)
    mention_idx = None
    for i, p in enumerate(panels):
        blob = (
            f"{p.get('action','')} {p.get('setting','')} {p.get('caption','')} "
            + " ".join((d.get("text") or "") for d in (p.get("dialog") or []))
        ).lower()
        if target.lower() in blob or "chimera" in blob:
            mention_idx = i
            break
    chim_pos = src.find("chimera")
    source_mapped_idx = None
    if chim_pos >= 0 and len(panels) > 1:
        frac = chim_pos / max(1, len(src))
        source_mapped_idx = max(0, min(len(panels) - 1, int(round(frac * (len(panels) - 1)))))

    # Anchor primarily to source text progression mapping.
    if source_mapped_idx is not None:
        start_idx = source_mapped_idx
    elif mention_idx is not None:
        start_idx = mention_idx
    elif first_idx is not None:
        start_idx = first_idx
    else:
        return panels

    anchor = panels[max(0, start_idx - 1)]
    observer_candidates = list(anchor.get("characters_present") or [])
    observer = observer_candidates[0] if observer_candidates else None
    setting = anchor.get("setting") or "rain-soaked exterior, tense atmosphere"
    env = anchor.get("environment_state") or setting

    reveal_steps = [
        ("ECU", f"chimera reveal sequence: low angle on {target}'s feet and legs, unnatural textures and wet detail, stepping into frame."),
        ("CU", f"chimera reveal sequence: upward frame on {target}'s torso and arms, hybrid anatomical traits becoming clear."),
        ("MCU", f"chimera reveal sequence: frame climbs to neck and jawline of {target}, non-human details contrasted with human form."),
        ("CU", f"chimera reveal sequence: full facial reveal of {target}, eyes and expression locked."),
        ("MLS", f"chimera reveal sequence: full-body portrait of {target}, entire figure clearly visible from head to toe."),
    ]

    for k, (shot, action) in enumerate(reveal_steps):
        idx = start_idx + k
        chars_here = [target]
        if observer and k in (0, 3):
            chars_here = [observer, target]
        if idx < len(panels):
            p = panels[idx]
            p["shot_type"] = shot
            p["action"] = action
            p["setting"] = p.get("setting") or setting
            p["environment_state"] = p.get("environment_state") or env
            p["characters_present"] = list(dict.fromkeys(chars_here))
            p["camera_notes"] = (
                (p.get("camera_notes") or "")
                + " | chimera reveal sequence bottom-to-top + full body; subject occupies most of panel area"
            ).strip(" |")
        else:
            prev = panels[max(0, idx - 1)]
            panels.insert(
                idx,
                {
                    "panel_id": prev.get("panel_id", ""),
                    "page": prev.get("page", 1),
                    "position_on_page": prev.get("position_on_page", 1),
                    "layout_importance": "small",
                    "shot_type": shot,
                    "characters_present": list(dict.fromkeys(chars_here)),
                    "character_states": dict(prev.get("character_states") or {}),
                    "outfit_override": dict(prev.get("outfit_override") or {}),
                    "setting": setting,
                    "environment_state": env,
                    "action": action,
                    "emotion_dominant": prev.get("emotion_dominant", "tense"),
                    "emotion_transition": "reveal escalation",
                    "camera_notes": "chimera reveal sequence bottom-to-top + full body; subject occupies most of panel area",
                    "dialog": [],
                    "sfx": [],
                    "caption": None,
                },
            )
    return panels


def _resolve_generic_identity_to_named_character(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    If a scene uses a generic creature/role label (e.g. "chimera") and later
    vocatively addresses a named character (e.g. "Go, Name"), map the
    generic label to the named identity in nearby panels.
    """
    if not panels or not bible:
        return panels
    known = set((bible.get("characters", {}) or {}).keys())
    generic_keys = {"chimera", "creatura", "creature", "monster", "bestia", "entity", "demon"}
    vocative_re = re.compile(
        r"^(?:vai|go|come|look|listen|fermati|stop)\s*,?\s*([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)",
        re.IGNORECASE,
    )

    for i, p in enumerate(panels):
        for d in (p.get("dialog") or []):
            m = vocative_re.match((d.get("text") or "").strip())
            if not m:
                continue
            target = (m.group(1) or "").strip()
            if target not in known:
                continue

            # look backward for a generic-labeled active character in the same scene
            for j in range(max(0, i - 8), i + 1):
                chars = list(panels[j].get("characters_present") or [])
                changed = False
                for idx, c in enumerate(chars):
                    if _name_key(c) in generic_keys:
                        chars[idx] = target
                        changed = True
                if changed:
                    panels[j]["characters_present"] = list(dict.fromkeys(chars))
                for dd in (panels[j].get("dialog") or []):
                    ch = (dd.get("character") or "").strip()
                    if _name_key(ch) in generic_keys:
                        dd["character"] = target
    return panels


def _split_multi_action_panels(panels: list[dict]) -> list[dict]:
    """
    Convert compound action text into multiple moment-panels so most actions are
    represented visually (walk out, look, punch, dodge, leap, charge, launch).
    """
    if not panels:
        return panels
    out: list[dict] = []
    max_inserts = max(6, min(80, len(panels) // 2))
    inserts = 0
    beat_verbs = (
        "look", "looks", "watch", "gaze", "stare",
        "walk", "steps", "opens", "open", "exit", "leaves", "door",
        "punch", "kick", "dodge", "block", "leap", "jump", "charge", "launch",
        "guarda", "fissa", "cammina", "esce", "porta", "pugno", "calcio",
        "schiva", "para", "salta", "balza", "carica", "lancia",
    )

    def split_clauses(action: str) -> list[str]:
        if not action:
            return []
        clauses = re.split(r"\s*(?:,|\band then\b|\bthen\b|\band\b|\be poi\b|\bpoi\b|\bquindi\b|\be\b)\s*", action, flags=re.IGNORECASE)
        cleaned = [c.strip(" .;:") for c in clauses if c and len(c.strip()) > 10]
        return cleaned

    for p in panels:
        action = (p.get("action") or "").strip()
        clauses = split_clauses(action)
        hits = [c for c in clauses if any(v in c.lower() for v in beat_verbs)]
        if len(hits) < 2 or inserts >= max_inserts:
            out.append(p)
            continue

        primary = dict(p)
        primary["action"] = hits[0]
        out.append(primary)

        for extra in hits[1:3]:
            if inserts >= max_inserts:
                break
            q = dict(p)
            q["layout_importance"] = "small"
            q["shot_type"] = "MS" if "punch" in extra.lower() or "dodge" in extra.lower() else "CU"
            q["action"] = extra
            q["camera_notes"] = ((q.get("camera_notes") or "") + " | split from multi-action beat").strip(" |")
            q["dialog"] = []
            q["caption"] = None
            out.append(q)
            inserts += 1
    return out


def _enforce_observation_cutaway_panels(panels: list[dict]) -> list[dict]:
    """
    Ensure observation beats are visualized as dedicated panels:
    1) observer action
    2) observed subject/environment cutaway
    3) optional reaction/speaking close-up when dialog exists.
    """
    if not panels:
        return panels

    out: list[dict] = []
    look_patterns = [
        r"\b(?:sees|looks at|looks toward|notices|watches)\b\s+([^,.;\n]{3,90})",
        r"\b(?:vede|guarda|osserva|nota|fissa)\b\s+([^,.;\n]{3,90})",
        r"\b(?:looks upward|looks up|guarda in alto|alza lo sguardo)\b",
    ]

    def extract_target(action: str) -> str | None:
        a = (action or "").strip()
        if not a:
            return None
        al = a.lower()
        if re.search(look_patterns[2], al):
            return "the ceiling and upper environment details"
        for p in look_patterns[:2]:
            m = re.search(p, al, flags=re.IGNORECASE)
            if m:
                t = (m.group(1) or "").strip(" .,:;")
                # Trim trailing conjunctions that usually start next beat.
                t = re.split(r"\b(?:and|then|e|poi|quindi)\b", t, maxsplit=1, flags=re.IGNORECASE)[0].strip(" .,:;")
                if len(t) >= 3:
                    return t
        return None

    max_inserts = max(6, min(70, len(panels) // 2))
    inserts = 0

    for p in panels:
        out.append(p)
        if inserts >= max_inserts:
            continue
        action = (p.get("action") or "")
        target = extract_target(action)
        if not target:
            continue

        chars = list(p.get("characters_present") or [])
        observer = chars[0] if chars else None

        # 2) observed subject cutaway panel
        cut = dict(p)
        cut["layout_importance"] = "small"
        cut["shot_type"] = "POV"
        cut["characters_present"] = []
        cut["dialog"] = []
        cut["caption"] = None
        cut["action"] = f"POV cutaway: clear view of {target}, framed as what {observer or 'the observer'} is seeing right now."
        cut["camera_notes"] = (
            (cut.get("camera_notes") or "")
            + " | observation cutaway panel; observed subject fills most of panel area"
        ).strip(" |")
        out.append(cut)
        inserts += 1

        # 3) reaction/speaking close-up when the source panel had dialog
        if p.get("dialog"):
            react = dict(p)
            react["layout_importance"] = "small"
            react["shot_type"] = "CU"
            react["characters_present"] = [observer] if observer else chars
            react["action"] = f"Close-up reaction of {observer or 'the speaker'} after seeing {target}; mouth/expression readable."
            react["camera_notes"] = (
                (react.get("camera_notes") or "")
                + " | reaction close-up after observation beat"
            ).strip(" |")
            out.append(react)
            inserts += 1
            if inserts >= max_inserts:
                break
    return out


def _enforce_interior_exterior_pov_coherence(panels: list[dict]) -> list[dict]:
    """
    Before a character explicitly exits, a panel that shows them observing the
    outside through a window must keep them inside. Once an exit beat occurs,
    later outside panels remain outside. This pass is evidence-based and must
    not infer story-specific windows from character names or chapter position.
    """
    if not panels:
        return panels
    window_kw = (
        "window", "finestra", "vetro", "glass", "oltre il vetro",
        "through the window", "through window", "through glass",
        "window_area",
    )
    observe_kw = (
        "look out", "looking out", "looked out", "looks out",
        "guarda fuori", "guardò fuori", "guardo fuori", "guardava fuori",
        "vede fuori", "osserva fuori", "osservò fuori", "scruta fuori",
        "sguardo oltre", "oltre il vetro", "through the window",
        "through window", "through glass",
    )
    outside_kw = (
        "outside", "outdoor", "street", "cortile", "strada", "esterno",
        "fuori", "battlefield", "campo di battaglia", "battaglia",
        "landscape", "paesaggio", "incendio", "fiamme", "flames",
        "cielo", "sky", "sangue", "blood",
    )
    exit_regex = re.compile(
        r"(?i)\b("
        r"goes outside|went outside|steps outside|exits|leaves the house|"
        r"usc(?:ì|i|ire|endo|ito|ita|irono|irono|e|ono)|"
        r"esce|escono|attraversa la soglia|crosses the threshold"
        r")\b"
    )

    def _flat_panel_text(p: dict, include_evidence: bool = True) -> str:
        fields = [
            p.get("action"),
            p.get("setting"),
            p.get("caption"),
            p.get("context_slice"),
            p.get("_source_excerpt"),
            p.get("movement_intent"),
            p.get("object_anchor"),
            p.get("viewpoint_mode"),
            p.get("transition_event"),
            p.get("environment_transition_reason"),
        ]
        if include_evidence:
            fields.append(p.get("environment_evidence_window"))
        return " ".join(_coerce_text(x).lower() for x in fields)

    def _is_exit_panel(p: dict) -> bool:
        blob = _flat_panel_text(p)
        transition = _coerce_text(p.get("transition_event") or p.get("environment_transition_reason")).lower()
        return (
            "exit_to_outside" in transition
            or "relocate" in _coerce_text(p.get("movement_intent")).lower() and any(k in blob for k in outside_kw)
            or bool(exit_regex.search(blob))
        )

    def _is_current_window_observe(p: dict) -> bool:
        # Ignore environment_evidence_window: it is a technical local-context
        # radius and can contain unrelated nearby "window" text.
        blob = _flat_panel_text(p, include_evidence=False)
        return (
            any(k in blob for k in window_kw)
            and (
                bool(p.get("view_only_event"))
                or "window_area" in blob
                or any(k in blob for k in observe_kw)
            )
        )

    first_exit_idx: dict[str, int] = {}
    for i, p in enumerate(panels):
        if not _is_exit_panel(p):
            continue
        for ch in (p.get("characters_present") or []):
            first_exit_idx.setdefault(ch, i)

    for i, p in enumerate(panels):
        chars = list(p.get("characters_present") or [])
        if not chars:
            p.pop("window_view_lock", None)
            continue
        current_window_observe = _is_current_window_observe(p)
        if not current_window_observe:
            p.pop("window_view_lock", None)
            continue

        converted = [
            ch for ch in chars
            if i < first_exit_idx.get(ch, 10**9)
        ]
        if converted:
            observers = ", ".join(converted)
            original_setting = _coerce_text(p.get("setting")).strip()
            p["characters_present"] = chars
            p["shot_type"] = "OTS" if len(converted) == 1 else "MS"
            p["setting"] = (
                "Interior bedroom/window vantage: indoor foreground with a visible window frame/glass, "
                f"outside landscape visible beyond the window. Original outside context: {original_setting}"
            ).strip()
            p["action"] = (
                f"Window-view lock: {observers} remains inside at the window, looking out through "
                f"the glass/window frame at the exterior scene. Make it unmistakable that {observers} "
                "is indoors, not standing outside."
            )
            notes = _coerce_text(p.get("camera_notes"))
            p["camera_notes"] = (
                notes
                + " | interior-to-exterior window coherence lock: interior foreground, visible frame/glass, exterior beyond"
            ).strip(" |")
            p["view_only_event"] = True
            p["window_view_lock"] = True
        else:
            p.pop("window_view_lock", None)
    return panels


def _enforce_fight_faceoff_constraints(panels: list[dict]) -> list[dict]:
    """
    In combat panels with 2+ fighters, force mutual faceoff orientation and
    reject neutral front-facing side-by-side poses.
    """
    if not panels:
        return panels
    fight_kw = (
        "fight", "combat", "battle", "punch", "kick", "duel",
        "battaglia", "pugno", "calcio", "scontro", "parry", "schiva",
        "dodge", "counter", "strike", "blast", "energy wave", "onda",
    )
    for p in panels:
        chars = list(p.get("characters_present") or [])
        if len(chars) < 2:
            continue
        blob = f"{_coerce_text(p.get('action')).lower()} {_coerce_text(p.get('setting')).lower()}"
        if not any(k in blob for k in fight_kw):
            continue
        p["shot_type"] = p.get("shot_type") or "OTS"
        p["action"] = (
            _coerce_text(p.get("action")).rstrip(". ")
            + ". COMBAT ORIENTATION LOCK: face each other, locked gaze, mutual gaze, explicit faceoff. "
            + "Do NOT place them side-by-side looking forward."
        ).strip()
        notes = _coerce_text(p.get("camera_notes"))
        p["camera_notes"] = (
            notes
            + " | combat faceoff lock: face each other, locked gaze, mutual gaze, no front-facing pair pose, prefer OTS/profile framing"
        ).strip(" |")
    return panels


def _enforce_environment_transition_guard(panels: list[dict]) -> list[dict]:
    """
    Prevent abrupt inside/outside jumps without an explicit transition beat.
    If a jump is detected, convert the second panel to a POV/cutaway or inject
    a transition cue in action text.
    """
    if not panels:
        return panels
    inside_kw = ("inside", "indoor", "room", "house", "home", "stanza", "casa", "interno")
    outside_kw = ("outside", "outdoor", "street", "cortile", "strada", "esterno")
    transition_kw = (
        "door", "window", "finestra", "porta", "exits", "esce",
        "steps outside", "goes outside", "re-entry", "rientra",
        "transition", "doorway",
    )

    for i in range(1, len(panels)):
        prev = f"{_coerce_text(panels[i-1].get('setting')).lower()} {_coerce_text(panels[i-1].get('action')).lower()}"
        cur = f"{_coerce_text(panels[i].get('setting')).lower()} {_coerce_text(panels[i].get('action')).lower()}"
        prev_out = any(k in prev for k in outside_kw)
        cur_out = any(k in cur for k in outside_kw)
        prev_inside = any(k in prev for k in inside_kw) and not prev_out
        cur_inside = any(k in cur for k in inside_kw) and not cur_out
        if not ((prev_inside and cur_out) or (prev_out and cur_inside)):
            continue
        if any(k in cur for k in transition_kw) or any(k in prev for k in transition_kw):
            continue
        # If jump to outside but no transition marker, enforce POV from previous location.
        if prev_inside and cur_out:
            chars = list(panels[i].get("characters_present") or [])
            if chars:
                panels[i]["characters_present"] = []
            panels[i]["shot_type"] = "Transition"
            panels[i]["setting"] = "Doorway transition view"
            panels[i]["action"] = "Door transition beat: door opens and the exterior is revealed before any exit."
            notes = _coerce_text(panels[i].get("camera_notes"))
            panels[i]["camera_notes"] = (notes + " | transition guard applied (inside->outside)").strip(" |")
        elif prev_out and cur_inside:
            panels[i]["action"] = (
                _coerce_text(panels[i].get("action")).rstrip(". ")
                + ". Door transition beat: re-entry to interior is shown before interior action."
            ).strip()
        # If a panel mixes both interior and exterior cues, force an explicit transition marker.
        mixed_blob = f"{_coerce_text(panels[i].get('setting')).lower()} {_coerce_text(panels[i].get('action')).lower()}"
        has_out = any(k in mixed_blob for k in outside_kw)
        has_inside = any(k in mixed_blob for k in inside_kw) and not has_out
        if has_inside and has_out and not any(k in mixed_blob for k in transition_kw):
            panels[i]["action"] = (_coerce_text(panels[i].get("action")).rstrip(". ") + ". Door transition shown clearly.").strip()
    return panels


def _dialog_similarity(a: str, b: str) -> float:
    na = _normalize_dialog_text(a)
    nb = _normalize_dialog_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta = set(na.split())
    tb = set(nb.split())
    if not ta or not tb:
        return 0.0
    j = len(ta & tb) / max(1, len(ta | tb))
    if (na in nb or nb in na) and min(len(na.split()), len(nb.split())) >= 6:
        j = max(j, 0.85)
    return j


def _dedupe_repeated_dialog_across_nearby_panels(panels: list[dict], window: int = 4) -> list[dict]:
    """
    Remove accidental repeated identical lines across nearby consecutive panels.
    Keeps the earliest occurrence unless line is explicit continuation (...).
    """
    if not panels:
        return panels
    seen_recent: list[tuple[int, str, str]] = []
    for i, p in enumerate(panels):
        cleaned = []
        for d in (p.get("dialog") or []):
            sp = (d.get("character") or "").strip().lower()
            txt = (d.get("text") or "").strip()
            norm = _normalize_dialog_text(txt)
            if not norm:
                continue
            tok_count = len(norm.split())
            dup = any(
                sp == s
                and (i - idx) <= window
                and (
                    (tok_count <= 2 and norm == t)
                    or (tok_count > 2 and _dialog_similarity(norm, t) >= 0.84)
                )
                for idx, s, t in seen_recent
            )
            if dup:
                continue
            cleaned.append(d)
            seen_recent.append((i, sp, norm))
        p["dialog"] = cleaned
        seen_recent = [x for x in seen_recent if (i - x[0]) <= window]
    return panels


def _enforce_age_timeline_consistency(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    Lock child->adult age continuity when source indicates both phases.
    Example target behavior: first appearance as 8 years old, later as 22.
    """
    if not panels or not source_text or not bible:
        return panels
    chars = list((bible.get("characters", {}) or {}).keys())
    if not chars:
        return panels
    src = source_text.lower()
    transition_markers = ("anni dopo", "years later", "piu tardi", "later", "adesso", "ora", "grown", "adult")

    def ages_for_name(name: str) -> list[int]:
        ages: list[int] = []
        for m in re.finditer(re.escape(name.lower()), src):
            w0 = max(0, m.start() - 120)
            w1 = min(len(src), m.end() + 120)
            window = src[w0:w1]
            for a in re.findall(r"\b(\d{1,2})\s*(?:anni|years?)\b", window):
                try:
                    ages.append(int(a))
                except Exception:
                    pass
        return ages

    transition_idx = None
    for i, p in enumerate(panels):
        blob = f"{p.get('setting','')} {p.get('action','')} {p.get('caption','')}".lower()
        if any(t in blob for t in transition_markers):
            transition_idx = i
            break

    for name in chars:
        ages = ages_for_name(name)
        if not ages:
            continue
        child = min(ages)
        adult = max(ages)
        if child >= 13 or adult <= 17:
            continue
        fi = _first_visual_panel_index(panels, name)
        if fi is None:
            continue
        child_state = f"age_{child}"
        adult_state = f"age_{adult}"

        p0 = panels[fi]
        states0 = p0.get("character_states") or {}
        states0[name] = child_state
        p0["character_states"] = states0
        if str(child) not in (p0.get("action") or ""):
            p0["action"] = ((p0.get("action") or "").rstrip(". ") + f". {name} appears as {child}-year-old child.").strip()

        split = transition_idx if transition_idx is not None and transition_idx > fi else fi + 1
        for i in range(split, len(panels)):
            if not _panel_has_character(panels, i, name):
                continue
            st = panels[i].get("character_states") or {}
            st[name] = adult_state
            panels[i]["character_states"] = st
            if i == split and str(adult) not in (panels[i].get("action") or ""):
                panels[i]["action"] = ((panels[i].get("action") or "").rstrip(". ") + f". {name} now appears as {adult}-year-old adult.").strip()
    return panels


MAX_BUBBLES_PER_PANEL = 2
MAX_CAPTION_CHARS = 180


def _inject_missing_quoted_dialog(panels: list[dict], source_text: str) -> list[dict]:
    """
    Add missing quoted lines from source text into panels when absent.
    Very conservative: only inject when the speaker is confidently known
    AND the target panel has room (< MAX_BUBBLES_PER_PANEL).
    Never dump unattributed lines as caption text.
    """
    quoted = _extract_quoted_lines(source_text)
    if not quoted:
        return panels

    existing = set()
    for p in panels:
        for d in (p.get("dialog") or []):
            existing.add(_normalize_dialog_text(d.get("text", "")))

    missing = [q for q in quoted if _normalize_dialog_text(q) not in existing]
    if not missing:
        return panels

    missing = missing[:120]
    vocative_re = re.compile(
        r"^(?:vai|go|come|look|listen|fermati|stop)\s*,?\s*([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)",
        re.IGNORECASE,
    )
    injected_per_panel: dict[int, int] = {}
    for line in missing:
        speaker = _infer_speaker_from_source(source_text, line) or "Unknown"

        # Estimate source order position to keep chronology.
        pos = source_text.lower().find((line or "").strip().lower()[:60])
        mapped_idx = None
        if pos >= 0 and panels:
            mapped_idx = max(0, min(len(panels) - 1, int(round((pos / max(1, len(source_text))) * (len(panels) - 1)))))

        target_idx = None
        best_count = 99
        if speaker.lower() != "unknown":
            fi = _first_visual_panel_index(panels, speaker)
            start = fi if fi is not None else (mapped_idx if mapped_idx is not None else 0)
            scan = range(start, len(panels))
            for i in scan:
                if not _panel_has_character(panels, i, speaker):
                    continue
                c = len(panels[i].get("dialog") or []) + injected_per_panel.get(i, 0)
                if c >= MAX_BUBBLES_PER_PANEL:
                    continue
                if c < best_count:
                    best_count = c
                    target_idx = i
                    if c == 0:
                        break
        else:
            if mapped_idx is not None:
                # Prefer nearby panel with room.
                for delta in range(0, 8):
                    for j in (mapped_idx + delta, mapped_idx - delta):
                        if j < 0 or j >= len(panels):
                            continue
                        c = len(panels[j].get("dialog") or []) + injected_per_panel.get(j, 0)
                        if c < MAX_BUBBLES_PER_PANEL:
                            target_idx = j
                            break
                    if target_idx is not None:
                        break
        if target_idx is None:
            continue

        panels[target_idx].setdefault("dialog", []).append(
            {
                "character": speaker,
                "type": "speech" if speaker.lower() != "unknown" else "narration",
                "text": line,
            }
        )
        # If this line addresses someone by name, keep that character on-screen too.
        m = vocative_re.match(line.strip())
        if m and speaker.lower() not in ("unknown", "narrator"):
            addressed = (m.group(1) or "").strip()
            chars = panels[target_idx].get("characters_present") or []
            if addressed and addressed not in chars:
                chars.append(addressed)
                panels[target_idx]["characters_present"] = chars
        injected_per_panel[target_idx] = injected_per_panel.get(target_idx, 0) + 1
    return panels


def _inject_missing_attributed_dialog_and_thought(
    panels: list[dict], source_text: str, bible: dict | None = None
) -> list[dict]:
    """
    Enforce presence of attributed direct/indirect speech & thought from source:
    - Name disse/rispose "...", "..." disse Name
    - Name pensò/si disse/stava riflettendo ...
    """
    units = _extract_attributed_dialog_thought_units(source_text, bible)
    if not units:
        return panels

    existing = set()
    for p in panels:
        for d in (p.get("dialog") or []):
            existing.add(
                (
                    (d.get("character") or "").strip().lower(),
                    (d.get("type") or "speech").strip().lower(),
                    _normalize_dialog_text(d.get("text", "")),
                )
            )

    max_units = min(400, max(80, len(panels) * 4))
    followups_added = 0
    max_followups = min(160, max(20, len(panels)))
    known_names = set((bible or {}).get("characters", {}).keys())
    for u in units[:max_units]:
        if known_names and u.get("character") not in known_names:
            continue
        # Skip noisy over-captures that include nested quote punctuation.
        if any(q in (u.get("text") or "") for q in ['"', "«", "»", "“", "”"]):
            continue
        key = (u["character"].lower(), u["type"].lower(), _normalize_dialog_text(u["text"]))
        if not key[2] or key in existing:
            continue

        sp = u["character"]
        src_pos = int(u.get("_source_pos") or -1)
        mapped_idx = None
        if src_pos >= 0 and panels:
            mapped_idx = max(0, min(len(panels) - 1, int(round((src_pos / max(1, len(source_text))) * (len(panels) - 1)))))
        fi = _first_visual_panel_index(panels, sp)
        start_idx = fi if fi is not None else 0
        if mapped_idx is not None:
            start_idx = max(start_idx, mapped_idx)
        tgt = _find_panel_for_speaker_line(panels, start_idx, sp, prefer_under=MAX_BUBBLES_PER_PANEL)
        if tgt is None:
            # Preserve content anyway with a compact continuation panel.
            if panels and followups_added < max_followups:
                _insert_followup_dialog_panel(panels, len(panels) - 1, u)
                followups_added += 1
            continue
        panels[tgt].setdefault("dialog", []).append(dict(u))
        existing.add(key)
    return panels


def _enforce_dialog_chronology_by_source_position(
    panels: list[dict],
    source_text: str,
) -> list[dict]:
    """
    Prevent anticipated lines: if a dialog line appears much earlier than its
    source-text position, move it later near the mapped panel index.
    """
    if not panels or not source_text:
        return panels

    def source_pos_for_line(text: str) -> int | None:
        t = (text or "").strip().lower()
        if not t:
            return None
        probe = t[:90]
        pos = source_text.lower().find(probe)
        if pos >= 0:
            return pos
        probe2 = _normalize_dialog_text(t)[:70]
        if not probe2:
            return None
        return source_text.lower().find(probe2) if source_text.lower().find(probe2) >= 0 else None

    moves: list[tuple[int, dict]] = []
    removals: dict[int, list[int]] = {}
    added_count: dict[int, int] = {}
    n = len(panels)

    for i, p in enumerate(panels):
        for di, d in enumerate(p.get("dialog") or []):
            txt = (d.get("text") or "").strip()
            sp = (d.get("character") or "").strip()
            if not txt or not sp or sp.lower() in ("unknown", "narrator"):
                continue
            pos = source_pos_for_line(txt)
            if pos is None:
                continue
            mapped_idx = max(0, min(n - 1, int(round((pos / max(1, len(source_text))) * (n - 1)))))
            # only relocate when clearly anticipated
            if i >= mapped_idx - 2:
                continue
            tgt = _find_panel_for_speaker_line(panels, mapped_idx, sp, prefer_under=MAX_BUBBLES_PER_PANEL)
            if tgt is None or tgt <= i:
                continue
            ec = len(panels[tgt].get("dialog") or []) + added_count.get(tgt, 0)
            if ec >= MAX_BUBBLES_PER_PANEL:
                continue
            removals.setdefault(i, []).append(di)
            moves.append((tgt, dict(d)))
            added_count[tgt] = added_count.get(tgt, 0) + 1

    for pi, dis in removals.items():
        for di in sorted(dis, reverse=True):
            del panels[pi]["dialog"][di]
    for tgt, d in moves:
        panels[tgt].setdefault("dialog", []).append(d)
    return panels


def _lock_signature_outfits_for_continuity(panels: list[dict], bible: dict | None = None) -> list[dict]:
    """
    Enforce stable outfit defaults from bible on every panel for every visible character.
    Only skips locking when the panel text plausibly describes an explicit clothing change
    (narrow markers + garment vocabulary) so bible remains the single source of truth.
    """
    if not panels or not bible:
        return panels
    chars = (bible.get("characters") or {})
    if not chars:
        return panels
    alias_map = _build_alias_to_primary_map(bible)
    change_markers = (
        "cambia outfit", "change outfit", "changed clothes", "si cambia d'abito",
        "si veste", "si cambia", "indossa una", "indossa un", "puts on a", "puts on an",
        "wears a", "wears an", "mette la", "mette il", "mette un", "mette una",
        "toglie la", "toglie il", "takes off the", "takes off her", "takes off his",
    )
    garment_hints = (
        "maglione", "sweater", "pullover", "felpa", "hoodie", "camicia", "shirt",
        "vestito", "dress", "abito", "giacca", "jacket", "pantal", "jeans",
        "gonna", "skirt", "cappotto", "coat", "uniforme", "uniform", "pigiama",
    )
    for p in panels:
        txt = f"{p.get('action','')} {p.get('setting','')}".lower()
        marker_hit = any(m in txt for m in change_markers)
        garment_hit = any(g in txt for g in garment_hints)
        explicit_change = marker_hit and garment_hit
        if explicit_change:
            continue
        over = dict(p.get("outfit_override") or {})
        for ch in (p.get("characters_present") or []):
            canon = alias_map.get(_name_key(str(ch)), str(ch))
            base = (chars.get(canon, {}) or {}).get("signature_outfit", "")
            if not base:
                continue
            over[canon] = base
            if canon != ch:
                over[str(ch)] = base
        p["outfit_override"] = over
        p["outfit_lock_source"] = "bible_signature"
    return panels


def _apply_flashback_context(panels: list[dict]) -> list[dict]:
    """
    Detect flashback segments and enforce location/context shifts with return.
    """
    flash_markers = ("flashback", "ricordo", "due anni fa", "tempo fa")
    school_markers = ("aula", "politecnico", "prof", "professore", "lezione", "esame")
    in_flash = False
    prev_present_env = ""

    for i, p in enumerate(panels):
        setting = (p.get("setting") or "")
        action = (p.get("action") or "")
        text = f"{setting} {action}".lower()

        enters_flash = any(m in text for m in flash_markers)
        if enters_flash and not in_flash:
            in_flash = True
            prev_present_env = p.get("environment_state", prev_present_env)
            p["caption"] = p.get("caption") or "Tempo prima."

        if in_flash:
            # Force flashback environment context
            if any(m in text for m in school_markers):
                school_env = "flashback: interno scuola/politecnico, aula universitaria"
                p["environment_state"] = school_env
                if school_env.lower() not in (p.get("setting", "").lower()):
                    p["setting"] = f"{p.get('setting','')}. {school_env}".strip(". ")
            else:
                p["environment_state"] = p.get("environment_state") or "flashback environment"

            # If we detect present-time combat markers, close flashback.
            if any(m in text for m in ("battaglia", "battlefield", "campo di battaglia")) and not enters_flash:
                in_flash = False
                if i < len(panels):
                    p["caption"] = p.get("caption") or "Ritorno al presente."
                    if prev_present_env:
                        p["environment_state"] = prev_present_env
    return panels


def estimate_panels_for_chapter(word_count: int, style: str, text: str = "") -> int:
    """
    Calculate target panel count. Accounts for dialog/thought density:
    dialog-heavy chapters get more panels so bubbles don't crowd faces.
    """
    wpp = WORDS_PER_PANEL.get(style, 40)
    base_panels = math.ceil(word_count / wpp)

    # Dialog density boost: each dialog/thought line needs ~0.7 panels
    # (some lines share panels, but many need their own for readability)
    if text:
        dialog_lines = _count_dialog_lines(text)
        dialog_panels = math.ceil(dialog_lines * 0.9)
        # Use whichever is higher: word-based or dialog-based estimate
        base_panels = max(base_panels, dialog_panels)

    return max(MIN_PANELS_PER_CHAPTER, min(base_panels, MAX_PANELS_PER_CHAPTER))


def estimate_pages_for_chapter(word_count: int, style: str, text: str = "") -> int:
    panels = estimate_panels_for_chapter(word_count, style, text)
    ppp    = PANELS_PER_PAGE.get(style, 6)
    return math.ceil(panels / ppp)


# ── Sentence-first deterministic pipeline ────────────────────────────────────

def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name) or default))
    except Exception:
        return default


CONTEXT_WINDOW_MAX_CHARS = _env_int("MANGA_CAPTION_MAX_CHARS", 110)

_CAPTION_TRAILING_CONNECTORS = {
    "a", "ad", "al", "allo", "alla", "ai", "agli", "alle",
    "da", "dal", "dallo", "dalla", "dai", "dagli", "dalle",
    "di", "del", "dello", "della", "dei", "degli", "delle",
    "e", "ed", "o", "od", "ma", "che", "cui", "con", "per",
    "su", "sul", "sullo", "sulla", "tra", "fra", "in", "nel",
    "nello", "nella", "nei", "negli", "nelle", "il", "lo", "la",
    "i", "gli", "le", "un", "uno", "una",
    "to", "of", "and", "or", "but", "because", "with", "for",
    "from", "at", "by", "as", "that", "who", "whose", "which",
    "when", "while", "then", "into", "onto", "in", "on",
    "quasi", "almost",
}

_CAPTION_DANGLING_FINAL_VERBS = {
    "lancia", "lancio", "lanciò", "lanciava", "lanciare",
    "getta", "getto", "gettò", "gettava",
    "inizia", "inizio", "iniziò", "iniziava",
    "comincia", "comincio", "cominciò", "cominciava",
    "prova", "provo", "provò", "tentò", "tento", "tenta",
    "cerca", "cerco", "cercò", "decise", "decide",
}

_CAPTION_LEADING_CONTINUATIONS = {
    "e", "ed", "ma", "pero", "però", "quindi", "allora", "mentre",
    "che", "cui", "and", "but", "whose", "which", "that", "while",
    "then",
}


def _caption_words(text: str) -> list[str]:
    return [w.lower().strip("'") for w in re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text or "")]


def _caption_has_terminal(text: str) -> bool:
    core = re.sub(r"[»\"'”’)\]\s]+$", "", text or "").strip()
    return bool(core and re.search(r"[.!?:;]$", core))


def _caption_ends_in_connector(text: str) -> bool:
    core = re.sub(r"(?:\.{3,}|…)+\s*$", "", text or "").strip()
    core = re.sub(r"[.!?:;,»\"'”’)\]\s-]+$", "", core).strip()
    words = _caption_words(core)
    if not words:
        return False
    if words[-1] in _CAPTION_TRAILING_CONNECTORS:
        return True
    return bool(
        len(words) >= 2
        and words[-2] in {"e", "ed", "and", "then"}
        and words[-1] in _CAPTION_DANGLING_FINAL_VERBS
    )


def _caption_starts_as_continuation(text: str) -> bool:
    words = _caption_words(text)
    return bool(words and words[0] in _CAPTION_LEADING_CONTINUATIONS)


def _normalize_caption_candidate(text: str) -> str:
    t = _coerce_text(text)
    t = t.replace("�", "'")
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"(?i)^\s*(?:episodio|episode|capitolo|chapter)\s+[\wIVXLCDM\d]+\s*[:.-]?\s*", "", t).strip()
    t = re.sub(r"(?:\.{3,}|…)+\s*$", "", t).strip()
    t = t.strip(" \t\r\n,;:-—")
    return t


def _complete_caption_phrase(
    text: str,
    max_chars: int = CONTEXT_WINDOW_MAX_CHARS,
    require_verb: bool = False,
) -> str:
    """
    Return a short, complete narrator/context phrase or "".

    The renderer must never receive captions ending in ellipses or dangling
    connectors such as "decise di" / "si fermò per".
    """
    t = _normalize_caption_candidate(text)
    if not t:
        return ""

    if len(t) > max_chars:
        window = t[:max_chars]
        cut_at = -1
        for m in re.finditer(r"[.!?:;]", window):
            if m.end() >= max(18, max_chars // 3):
                cut_at = m.end()
        if cut_at < 0:
            for m in re.finditer(r"[,—-]", window):
                if m.start() >= max(18, max_chars // 3):
                    cut_at = m.start()
        if cut_at < 0:
            return ""
        t = _normalize_caption_candidate(window[:cut_at])
        if not t:
            return ""

    if _caption_starts_as_continuation(t):
        return ""
    if _caption_ends_in_connector(t):
        return ""
    if require_verb and not _context_contains_probable_verb(t):
        return ""
    if len(_caption_words(t)) < 3:
        return ""
    if not _caption_has_terminal(t):
        t = t.rstrip(" ,;:-—") + "."
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    return t


def _context_contains_probable_verb(text: str) -> bool:
    """Fallback multilingual-ish verb detector used when LLM metadata is unavailable."""
    t = (text or "").lower()
    if not t:
        return False
    aux = {
        "is", "are", "was", "were", "be", "been", "being", "has", "have", "had", "do", "does", "did",
        "è", "era", "erano", "sono", "sei", "siamo", "siete", "stava", "stavano",
        "ha", "hanno", "aveva", "avevano", "fa", "fanno", "fu", "fui",
    }
    toks = re.findall(r"[a-zà-ú']{2,}", t)
    if any(tok in aux for tok in toks):
        return True
    for tok in re.findall(r"[a-zà-ú']{3,}", t):
        if re.search(r"(are|ere|ire|ato|uta|uto|iti|ite|ando|endo|ava|avano|eva|evano|iva|ivano|isce|iscono|ed|ing|ò)$", tok):
            return True
    return False


def _local_context_slice_for_caption(text: str) -> str:
    """
    Build a context-window candidate:
    - prefer a short complete sentence/phrase
    - among comma prefixes, pick the first complete prefix with a verb
    - never return ellipses or dangling connector fragments
    """
    t = _coerce_text(text).strip()
    if not t:
        return ""
    t = re.sub(r"\s+", " ", t)
    for m in re.finditer(r"[^.!?:;]+[.!?:;]+", t):
        cand = _complete_caption_phrase(m.group(0), require_verb=True)
        if cand:
            return cand
    first_clause = re.split(r"[.!?:;]", t, maxsplit=1)[0].strip() or t
    parts = [p.strip() for p in first_clause.split(",") if p.strip()]
    if len(parts) <= 1:
        return _complete_caption_phrase(first_clause, require_verb=True)
    acc = ""
    for p in parts:
        acc = p if not acc else f"{acc}, {p}"
        cand = _complete_caption_phrase(acc, require_verb=True)
        if cand:
            return cand
    return _complete_caption_phrase(first_clause, require_verb=True)


def _extract_exact_context_slice(
    source_text: str,
    start: int,
    end: int,
    preferred_slice: str = "",
) -> str:
    """
    Build context text from an exact source substring region, never token synthesis.
    Prefers preferred_slice only if it exists verbatim inside the source span.
    """
    span = (source_text[max(0, start):max(0, end)] or "").strip()
    if not span:
        return ""
    pref = _coerce_text(preferred_slice).strip()
    if pref and pref in span:
        clean_pref = _complete_caption_phrase(pref, require_verb=True)
        if clean_pref:
            return clean_pref
    # Keep punctuation-bounded context from exact span.
    local = re.split(r"[.!?:;]", span, maxsplit=1)[0].strip() or span
    parts = [p.strip() for p in local.split(",") if p.strip()]
    if len(parts) <= 1:
        return _complete_caption_phrase(local, require_verb=True)
    acc = ""
    for p in parts:
        acc = p if not acc else f"{acc}, {p}"
        cand = _complete_caption_phrase(acc, require_verb=True)
        if cand:
            return cand
    return _complete_caption_phrase(local, require_verb=True)


def _detect_transition_event_local(text: str) -> str:
    low = (text or "").lower()
    # Use word-boundary checks for tokens like "entra"/"entrò" because
    # bare substring matching fires on common words such as "concentra",
    # "entrambi", "centrale" — and that produced spurious "enter" events
    # that flipped already-outside characters back inside.
    def _has_word(tokens: tuple[str, ...]) -> bool:
        for t in tokens:
            if " " in t:
                if t in low:
                    return True
            elif re.search(rf"(?<!\w){re.escape(t)}(?!\w)", low):
                return True
        return False

    exit_verbs_strong = ("aprì la porta", "apri la porta", "opened the door")
    exit_to_outside_targets = ("uscì", "usci", "esce", "outside", "out")
    enter_verbs_strong = ("entrò", "entro", "entra", "entered", "rientrò", "rientro")
    enter_targets = ("stanza", "camera", "room", "house", "home", "casa", "appartamento", "apartment")
    exit_verbs_any = ("uscì", "usci", "uscire", "esce", "left the room", "left the house",
                       "went out", "went outside", "exited",
                       # Italian "ran outside / ran away" — strong exit cue
                       "corse fuori", "correre fuori", "corre fuori",
                       "corsero fuori", "scappò fuori", "scapparono fuori")
    # Outdoor-arrival verbs paired with an outdoor destination noun.
    # "raggiunse(ro) la scena" / "arrivò sul posto" / "raggiunse il campo
    # di battaglia" all describe a character physically arriving at an
    # outdoor location and should fire exit_to_outside.
    arrive_verbs = (
        "raggiunse", "raggiunsero", "raggiunge", "raggiungo",
        "arrivò", "arrivo", "arrivarono", "arriva", "arrivano",
        "giunse", "giunsero", "giunge",
        "reached", "arrived", "joined",
    )
    outdoor_destinations = (
        "scena", "posto", "luogo", "battaglia", "campo di battaglia",
        "campo", "battlefield", "scene", "spot", "place",
        "strada", "street", "piazza", "parcheggio", "parking",
    )

    if _has_word(exit_verbs_strong) and _has_word(exit_to_outside_targets):
        return "exit_to_outside"
    if _has_word(enter_verbs_strong) and _has_word(enter_targets):
        return "enter_inside"
    if _has_word(exit_verbs_any):
        return "exit_to_outside"
    if _has_word(arrive_verbs) and _has_word(outdoor_destinations):
        return "exit_to_outside"
    # Restrict bare "enter" to actual entry verbs — drop the loose "inside"
    # trigger which fires whenever the narrator merely mentions the word.
    if _has_word(enter_verbs_strong):
        return "enter"
    return ""


def _detect_view_only_event_local(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in ("finestra", "window", "guardò fuori", "looked outside", "oltre il vetro"))


def _classify_movement_intent_local(text: str) -> tuple[str, float]:
    """
    Classify whether clause implies physical relocation or observation.
    Returns (intent, confidence) where intent in {relocate, observe, neutral}.
    """
    low = (text or "").lower()

    # ── Suppression: character explicitly ignores/refuses movement ───────────
    # If the clause contains a clear "ignoring" signal (e.g. "ignorando il
    # richiamo") but NO strong physical exit verb (e.g. "uscì", "aprì la
    # porta"), treat the clause as neutral with high confidence so that
    # LLM-assigned 'relocate' intent from dialogue verbs ("Dobbiamo uscire!")
    # is overridden.  This prevents false exits from dialogue-only scenes.
    _ignore_markers = (
        "ignoran",   # ignorando, ignorante, ignora
        "ignorò",    # ignorò (past)
        "ignorava",  # was ignoring
        "non si mosse",  # did not move
    )
    _strong_physical_exit = (
        "uscì", "usci ", "aprì la porta", "apri la porta",
        "went out", "went outside", "left the room", "exited",
    )
    if any(m in low for m in _ignore_markers):
        if not any(sp in low for sp in _strong_physical_exit):
            # Ignore signal + no physical exit → neutral, override LLM relocate
            return "neutral", 0.78

    observe_markers = (
        "guard", "sguardo", "fiss", "osserv", "oltre il vetro", "through the window", "look",
        "notò", "nota", "watch", "vede fuori", "vede", "si fermò", "si fermo", "si ferm",
    )
    relocate_markers = (
        "uscì", "usci", "esce", "entrò", "entro", "entra", "si alzò", "si alzo",
        "aprì la porta", "apri la porta", "opened the door", "left", "went out", "went outside",
        "passando accanto", "si avvicinò", "si avvicino",
        # Italian: ran outside / scampered out
        "corse fuori", "corre fuori", "corsero fuori",
        "scappò fuori", "scapparono fuori",
        # Italian arrival verbs — chararacter physically reaches a place
        "raggiunse", "raggiunsero", "raggiunge",
        "arrivò", "arrivo", "arrivarono", "arriva", "arrivano",
        "giunse", "giunsero", "giunge",
        # English equivalents
        "reached", "arrived", "joined", "ran outside", "ran out",
    )
    if any(m in low for m in observe_markers):
        if any(m in low for m in relocate_markers):
            return "relocate", 0.62
        return "observe", 0.84
    if any(m in low for m in relocate_markers):
        return "relocate", 0.80
    return "neutral", 0.55


def _detect_object_anchor_local(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("lavatrice", "washing machine")):
        return "washing_machine_area"
    if any(k in low for k in ("finestra", "window")):
        return "window_area"
    if any(k in low for k in ("porta", "door")):
        return "doorway"
    return ""


def _macro_from_location_hint(location_hint: str) -> str:
    loc = (location_hint or "").strip().lower()
    if not loc:
        return ""
    if loc in {"bedroom", "house_room", "house_interior", "school_interior"}:
        return "inside"
    if loc in {"city_exterior"}:
        return "outside"
    return ""


def _macro_from_object_anchor(anchor: str) -> str:
    a = (anchor or "").strip().lower()
    if a in {"washing_machine_area", "window_area", "doorway"}:
        return "inside"
    return ""


# Micro-environment values that are unambiguously inside/outside.
_INSIDE_MICROS: frozenset[str] = frozenset(
    {"bedroom", "house_room", "house_interior", "school_interior",
     "room", "corridor", "kitchen", "living_room", "bathroom", "staircase"}
)
_OUTSIDE_MICROS: frozenset[str] = frozenset(
    {"city_exterior", "street", "park", "field", "outdoor", "parking",
     "garden", "rooftop", "alley", "courtyard"}
)
# Object / anchor micros that are physically inside a building.
_INDOOR_ANCHOR_MICROS: frozenset[str] = frozenset(
    {"washing_machine_area", "window_area", "doorway"}
)


def _clamp_micro_to_macro(macro: str, micro: str) -> str:
    """
    Return a micro value consistent with macro.
    If macro=inside but micro is an outdoor location, fall back to house_room.
    If macro=outside but micro is an indoor location, fall back to city_exterior.
    If macro is empty or micro is not in a known conflict set, return micro unchanged.
    """
    m = macro.strip().lower()
    mi = micro.strip().lower()
    if m == "inside" and mi in _OUTSIDE_MICROS:
        return "house_room"
    if m == "outside" and (mi in _INSIDE_MICROS or mi in _INDOOR_ANCHOR_MICROS):
        return "city_exterior"
    return micro


# Raw-text cues that strongly indicate OUTDOOR setting for a clause (Italian
# and English). Used only for seeding a character's first appearance when
# the clause-level macro may have been suppressed by adjacent-context
# smoothing but the raw sentence is clearly outdoors.
_PRISTINE_OUTDOOR_CUES: tuple[str, ...] = (
    " cielo", " sky", " dall'alto", " from above", " a mezz'aria",
    " mid-air", " mezz' aria", " atterr", " landed", " landing",
    " volò", " flew", " planò", " glided",
    " in strada", " per strada", " sulla strada", " on the street",
    " fuori di", " all'aperto", " in the open", " outdoors",
    " nel parcheggio", " parking lot", " battaglia", " battlefield",
    " si stava rivelando", " discese", " descended",
    " sospeso", " floating", " hovering",
)
# School / classroom cues — map to micro=school_interior so lecture
# cutaways and similar scenes are tagged correctly rather
# than landing in the generic house_room bucket.
_PRISTINE_SCHOOL_CUES: tuple[str, ...] = (
    " in aula", " all'aula", " nell'aula", " from the lectern",
    " in classroom", " sulla cattedra", " dietro la cattedra",
    " at the podium", " al politecnico", " al campus",
    " in classe", " on campus",
)
_PRISTINE_INDOOR_CUES: tuple[str, ...] = (
    " in ufficio", " in the office", " seduto alla scrivania",
    " at the desk", " in salotto", " in the living room",
    " in cucina", " in the kitchen", " in camera", " in bedroom",
)


def _infer_clause_seed_env(clause: dict) -> tuple[str, str]:
    """
    Best-effort (macro, micro) for seeding a character's FIRST appearance.

    Priority:
      1. location_hint if it maps to a known outdoor/indoor micro
      2. clause.macro_env + clause.micro_env if non-empty
      3. raw clause text cues (sky, street, classroom, ...)

    Returns ("", "") when no reliable signal can be derived; callers then
    leave the character at their default seeded env.
    """
    loc_low = (clause.get("location_hint") or "").strip().lower()
    if loc_low in _OUTSIDE_MICROS:
        return "outside", loc_low
    if loc_low in _INSIDE_MICROS or loc_low in _INDOOR_ANCHOR_MICROS:
        return "inside", loc_low

    m = (clause.get("macro_env") or "").strip().lower()
    if m in {"inside", "outside"}:
        mi = (clause.get("micro_env") or "").strip().lower()
        return m, mi

    txt = (clause.get("clause_text") or "").lower()
    # Pad so leading-cue matches (e.g. " cielo") work at the start of text.
    _txt = " " + txt
    if any(k in _txt for k in _PRISTINE_OUTDOOR_CUES):
        return "outside", "city_exterior"
    if any(k in _txt for k in _PRISTINE_SCHOOL_CUES):
        return "inside", "school_interior"
    if any(k in _txt for k in _PRISTINE_INDOOR_CUES):
        return "inside", "house_room"
    return "", ""


def _is_pristine_char_state(chs: dict) -> bool:
    """
    True iff a character has never been placed by the planner (never been
    target of a transition, never been the subject-of-record on a clause).
    The check on state_source_clause_id captures the initial seed state
    produced by _init_state() before any clause has touched the character.
    """
    return (
        int(chs.get("state_source_clause_id") or 0) == 0
        and int(chs.get("last_transition_clause_id") or 0) == 0
    )


def _has_remote_exception(text: str) -> bool:
    low = (text or "").lower()
    markers = (
        "telefono", "telefon", "phone", "call", "videochiam", "videocall",
        "ricord", "flashback", "memory", "immagin", "vision", "halluc",
        "pens", "thought", "dream", "sogno",
    )
    return any(m in low for m in markers)


def _is_interaction_clause(text: str, characters: list[str]) -> bool:
    if len(characters or []) < 2:
        return False
    low = (text or "").lower()
    interaction_markers = (
        "guard", "sguardo", "fiss", "si volt", "verso", "parl", "disse", "rispose",
        "look", "stare", "face", "toward", "towards", "said", "replied", "asked",
    )
    return any(m in low for m in interaction_markers)


def _is_object_like_entity_name(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return True
    if low == "la lavatrice":
        return False
    object_terms = (
        "lavatrice", "washing machine", "clio", "alfa romeo", "melegnano",
        "city", "città", "strada", "street", "casa", "house", "door", "porta",
    )
    return any(t in low for t in object_terms)


def _pick_primary_view_character(bible: dict | None = None) -> str:
    """
    Pick a generic viewpoint character from bible order.
    Avoid object/location-like entries.
    """
    chars = (bible or {}).get("characters", {}) or {}
    for name, meta in chars.items():
        meta = meta or {}
        if _is_object_like_entity_name(name):
            continue
        if meta.get("presence", "active") not in ("active", "background"):
            continue
        return name
    return ""


def apply_local_continuity_window_to_clauses(
    clauses: list[dict],
    window_radius: int = 2,
) -> list[dict]:
    """
    Use nearby clauses as evidence to stabilize macro/micro environment.
    Prevents one-off flips when a clause is a view-only beat.
    """
    if not clauses:
        return clauses
    out = [dict(c) for c in clauses]
    for i, c in enumerate(out):
        current = dict(c)
        if current.get("ledger_locked"):
            out[i] = current
            continue
        cur_macro = (current.get("macro_env") or "").strip().lower()
        cur_micro = (current.get("micro_env") or "").strip().lower()
        transition = (current.get("transition_event") or "").strip()
        view_only = bool(current.get("view_only_event"))
        anchor = _coerce_text(current.get("object_anchor")).strip().lower()

        lo = max(0, i - window_radius)
        hi = min(len(out), i + window_radius + 1)
        prev_ids = [int(out[j].get("clause_id") or 0) for j in range(lo, i)]
        next_ids = [int(out[j].get("clause_id") or 0) for j in range(i + 1, hi)]

        neighbor_macros: list[str] = []
        neighbor_micros: list[str] = []
        for j in range(lo, hi):
            if j == i:
                continue
            n = out[j]
            if int(n.get("scene_id") or 0) != int(current.get("scene_id") or 0):
                continue
            if (n.get("transition_event") or "").strip():
                continue
            nm = (n.get("macro_env") or _macro_from_location_hint(n.get("location_hint") or "")).strip().lower()
            ni = (n.get("micro_env") or n.get("location_hint") or "").strip().lower()
            if nm:
                neighbor_macros.append(nm)
            if ni:
                neighbor_micros.append(ni)

        majority_macro = Counter(neighbor_macros).most_common(1)[0][0] if neighbor_macros else ""
        majority_micro = Counter(neighbor_micros).most_common(1)[0][0] if neighbor_micros else ""

        flip_suppressed = False
        reason = "original"
        anchor_macro = _macro_from_object_anchor(anchor)
        if anchor_macro and not transition:
            cur_macro = anchor_macro
            if not cur_micro:
                cur_micro = anchor
            reason = "object_anchor_macro"
        elif view_only and not transition and majority_macro and cur_macro and cur_macro != majority_macro:
            cur_macro = majority_macro
            if not cur_micro and majority_micro:
                cur_micro = majority_micro
            flip_suppressed = True
            reason = "view_only_window_suppression"
        elif not transition and not cur_macro and majority_macro:
            cur_macro = majority_macro
            reason = "window_majority_fill"
        elif not transition and cur_macro and majority_macro and cur_macro != majority_macro and neighbor_macros.count(cur_macro) <= 1:
            cur_macro = majority_macro
            flip_suppressed = True
            reason = "one_off_flip_suppressed"

        if not cur_micro and majority_micro and (
            _coerce_text(current.get("object_anchor")).strip()
            or _coerce_text(current.get("location_hint")).strip()
            or bool(current.get("view_only_event"))
        ):
            cur_micro = majority_micro
        if not cur_macro:
            cur_macro = _macro_from_location_hint(current.get("location_hint") or "")
        if not cur_micro:
            cur_micro = (current.get("location_hint") or "").strip().lower()
        # Use the canonical frozensets so the clause-level and state-level
        # normalization stay in sync with _clamp_micro_to_macro.
        cur_micro = _clamp_micro_to_macro(cur_macro, cur_micro)

        current["macro_env"] = cur_macro
        current["micro_env"] = cur_micro
        current["continuity_window"] = {
            "prev_clause_ids": [x for x in prev_ids if x > 0],
            "next_clause_ids": [x for x in next_ids if x > 0],
            "majority_macro": majority_macro,
            "majority_micro": majority_micro,
            "flip_suppressed": flip_suppressed,
            "reason": reason,
        }
        current["adjacent_context_flip_suppressed"] = bool(flip_suppressed)
        out[i] = current
    return out


def enforce_interaction_colocation_on_clauses(clauses: list[dict]) -> list[dict]:
    """
    If characters directly interact (talk/look), align them to same environment
    unless explicit remote exception markers are present.
    """
    if not clauses:
        return clauses
    out = [dict(c) for c in clauses]
    tracked: dict[str, dict[str, str]] = {}
    for i, c in enumerate(out):
        if c.get("ledger_locked"):
            lp = c.get("ledger_character_placements") or {}
            for ch, pl in lp.items():
                if isinstance(pl, dict):
                    tracked[ch] = {
                        "macro_env": (pl.get("macro_env") or "").strip().lower(),
                        "micro_env": (pl.get("micro_env") or "").strip().lower(),
                    }
            c["interaction_colocation_applied"] = False
            c["interaction_colocation_reason"] = "ledger_locked_skip"
            out[i] = c
            continue
        chars = [x for x in (c.get("characters") or []) if _coerce_text(x).strip()]
        txt = _coerce_text(c.get("clause_text")).strip()
        macro = (c.get("macro_env") or _macro_from_location_hint(c.get("location_hint") or "")).strip().lower()
        micro = (c.get("micro_env") or c.get("location_hint") or "").strip().lower()

        interaction = _is_interaction_clause(txt, chars)
        remote = _has_remote_exception(txt)
        colocation_applied = False
        colocation_reason = ""
        if interaction and not remote:
            anchor_macro = ""
            anchor_micro = ""
            for ch in chars:
                tr = tracked.get(ch) or {}
                if not anchor_macro and (tr.get("macro_env") or "").strip():
                    anchor_macro = (tr.get("macro_env") or "").strip().lower()
                if not anchor_micro and (tr.get("micro_env") or "").strip():
                    anchor_micro = (tr.get("micro_env") or "").strip().lower()
            if not anchor_macro:
                anchor_macro = macro
            if not anchor_micro:
                anchor_micro = micro or (c.get("location_hint") or "").strip().lower()
            if anchor_macro:
                macro = anchor_macro
            if anchor_micro:
                micro = anchor_micro
            for ch in chars:
                tracked[ch] = {"macro_env": macro, "micro_env": micro}
            colocation_applied = True
            colocation_reason = "interaction_same_environment"

        if not colocation_applied:
            for ch in chars:
                tr = tracked.setdefault(ch, {})
                if macro:
                    tr["macro_env"] = macro
                if micro:
                    tr["micro_env"] = micro

        c["macro_env"] = macro
        c["micro_env"] = micro
        c["interaction_colocation_applied"] = bool(colocation_applied)
        c["interaction_remote_exception"] = bool(interaction and remote)
        c["interaction_colocation_reason"] = colocation_reason
        out[i] = c
    return out


def apply_movement_intent_transition_gate(clauses: list[dict]) -> list[dict]:
    """
    Accept relocation only when movement intent and transition cues agree.
    Otherwise force view-only/no-relocation semantics.
    """
    if not clauses:
        return clauses
    out = [dict(c) for c in clauses]
    for i, c in enumerate(out):
        mv = (_coerce_text(c.get("movement_intent")) or "neutral").strip().lower()
        conf = float(c.get("movement_intent_confidence") or 0.0)
        transition = _coerce_text(c.get("transition_event")).strip()
        view_only = bool(c.get("view_only_event"))
        txt = _coerce_text(c.get("clause_text")).strip()
        local_mv, local_conf = _classify_movement_intent_local(txt)

        # Prefer stronger signal between llm/local.
        if not c.get("ledger_locked"):
            if local_conf > conf:
                mv = local_mv
                conf = local_conf
                c["movement_intent_source"] = "local_override"
                c["movement_intent_confidence"] = conf
                c["movement_intent"] = mv

        transition_allowed = bool(transition) and mv == "relocate" and conf >= 0.62
        movement_conflict = bool(transition) and mv != "relocate"
        if not transition_allowed:
            # If syntax says observe/neutral, do not relocate.
            if view_only or mv in {"observe", "neutral"}:
                c["transition_event"] = ""
                c["view_only_event"] = True
                c["transition_gate_decision"] = "rejected_relocation"
            else:
                c["transition_gate_decision"] = "no_transition"
        else:
            c["transition_gate_decision"] = "accepted_relocation"

        c["movement_intent_conflict"] = movement_conflict
        out[i] = c
    return out


def link_question_characters_with_adjacent_context(
    clauses: list[dict],
    bible: dict | None = None,
    adjacent_chapter_texts: list[str] | None = None,
) -> list[dict]:
    """
    Attach metadata links for unnamed/question characters.
    This does not insert character presence before first named appearance.
    """
    if not clauses:
        return clauses
    out = [dict(c) for c in clauses]
    chars_meta = (bible or {}).get("characters", {}) or {}
    alias_map = _build_alias_to_primary_map(bible)
    def _canon(n: str) -> str:
        return alias_map.get(_name_key(n), n)
    known_names = sorted(chars_meta.keys())
    if not known_names:
        return out

    placeholder_re = re.compile(r"\b(figura|ragazzo|ragazza|uomo|donna|creatura|man|woman|boy|girl|figure|presence)\b", re.IGNORECASE)
    adjacent_blob = " ".join([_coerce_text(x) for x in (adjacent_chapter_texts or [])]).lower()
    present_in_current = {_canon(c) for row in out for c in (row.get("characters") or []) if _canon(c) in known_names}
    candidate_names = []
    seen_canon = set()
    for n in known_names:
        cn = _canon(n)
        if cn in seen_canon:
            continue
        seen_canon.add(cn)
        if cn in present_in_current:
            continue
        if _is_object_like_entity_name(cn):
            continue
        candidate_names.append(cn)

    freq: dict[str, int] = {}
    for nm in candidate_names:
        nml = nm.lower()
        freq[nm] = len(re.findall(rf"(?<!\w){re.escape(nml)}(?!\w)", adjacent_blob))

    def _gender_bucket(txt: str) -> str:
        low = (txt or "").lower()
        if any(x in low for x in ("ragazza", "donna", "woman", "girl")):
            return "female"
        if any(x in low for x in ("ragazzo", "uomo", "man", "boy")):
            return "male"
        return ""

    def _gender_match(name: str, bucket: str) -> bool:
        if not bucket:
            return True
        g = _coerce_text((chars_meta.get(name) or {}).get("gender_presentation")).lower()
        if bucket == "female":
            return any(x in g for x in ("female", "femmin"))
        if bucket == "male":
            return any(x in g for x in ("male", "masch"))
        return True

    for i, c in enumerate(out):
        txt = _coerce_text(c.get("clause_text")).strip()
        if not txt:
            continue
        if (c.get("characters") or []):
            continue
        if not placeholder_re.search(txt):
            continue

        link_name = ""
        confidence = 0.0
        bucket = _gender_bucket(txt)
        for j in range(i + 1, min(len(out), i + 10)):
            nxt_chars = [x for x in (out[j].get("characters") or []) if x in known_names]
            if len(nxt_chars) == 1:
                cand = _canon(nxt_chars[0])
                if cand in present_in_current:
                    continue
                if not _gender_match(cand, bucket):
                    continue
                link_name = cand
                confidence = 0.71
                break
        if not link_name and adjacent_blob:
            ranked = sorted(candidate_names, key=lambda n: freq.get(n, 0), reverse=True)
            for nm in ranked:
                if freq.get(nm, 0) <= 0:
                    continue
                if not _gender_match(nm, bucket):
                    continue
                link_name = nm
                confidence = 0.68
                break

        if link_name:
            c["question_identity_link"] = {
                "linked_character": link_name,
                "confidence": confidence,
                "source": "adjacent_context",
            }
            c["question_identity_link_applied"] = True
        else:
            c["question_identity_link_applied"] = False
        out[i] = c
    return out


def _split_sentence_units_local(source_text: str) -> tuple[list[dict], dict]:
    """Local punctuation/newline splitter with short-segment merge heuristics."""
    if not source_text:
        return [], {"forced_newline_splits": 0, "short_merges": 0, "units": 0}
    quote_marks = set('"\u00ab\u00bb\u201c\u201d')
    sentence_enders = set(".!?;")
    in_quote = False
    start = 0
    parts: list[tuple[str, int, int, bool]] = []

    def _newline_after(idx: int) -> bool:
        j = idx + 1
        while j < len(source_text) and source_text[j] in (" ", "\t", "\r", "\n"):
            if source_text[j] == "\n":
                return True
            j += 1
        return False

    for i, ch in enumerate(source_text):
        if ch in quote_marks:
            in_quote = not in_quote
        if ch in sentence_enders and not in_quote:
            end = i + 1
            raw = source_text[start:end]
            if raw.strip():
                parts.append((raw.strip(), start, end, _newline_after(i)))
            start = end
    if start < len(source_text):
        raw = source_text[start:]
        if raw.strip():
            parts.append((raw.strip(), start, len(source_text), False))
    if not parts:
        return [], {"forced_newline_splits": 0, "short_merges": 0, "units": 0}

    merged: list[list] = [[parts[0][0], parts[0][1], parts[0][2]]]
    forced_newline_splits = 0
    short_merges = 0
    for i in range(1, len(parts)):
        seg_txt, seg_start, seg_end, _ = parts[i]
        prev_force_split = parts[i - 1][3]
        if prev_force_split:
            forced_newline_splits += 1
            merged.append([seg_txt, seg_start, seg_end])
            continue
        if len(seg_txt.strip()) <= 25:
            short_merges += 1
            merged[-1][0] = f"{merged[-1][0]} {seg_txt}".strip()
            merged[-1][2] = seg_end
        else:
            merged.append([seg_txt, seg_start, seg_end])

    out = [
        {"unit_id": i + 1, "text": m[0], "start": m[1], "end": m[2]}
        for i, m in enumerate(merged)
        if _coerce_text(m[0]).strip()
    ]
    return out, {
        "forced_newline_splits": forced_newline_splits,
        "short_merges": short_merges,
        "units": len(out),
    }


async def consolidate_sentence_units_with_llm(
    source_text: str,
    openai_api_key: str,
    model: str = "gpt-4o-mini",
) -> tuple[list[dict], dict]:
    """
    LLM pass for sentence-unit consolidation.
    Keeps inverted direct speech + trailing attribution in one unit.
    """
    units, stats = _split_sentence_units_local(source_text)
    stats = dict(stats)
    stats["llm_merges"] = 0
    stats["source"] = "local"
    if not units or not openai_api_key:
        return units, stats

    try:
        # Only ask LLM on units likely to need consolidation to keep planning fast.
        candidate_ids = set()
        speech_tail_markers = (
            "disse", "rispose", "urlò", "sussurrò", "mormorò", "chiese",
            "said", "replied", "shouted", "whispered", "muttered", "asked", "screamed",
        )
        for i, u in enumerate(units):
            txt = (u.get("text") or "").lower()
            prev = (units[i - 1].get("text") or "").lower() if i > 0 else ""
            if re.search(r'[\"«»“”]', txt) or re.search(r'[\"«»“”]', prev):
                candidate_ids.add(int(u["unit_id"]))
                continue
            if any(m in txt for m in speech_tail_markers):
                candidate_ids.add(int(u["unit_id"]))
                continue

        if not candidate_ids:
            return units, stats

        candidate_units = [u for u in units if int(u.get("unit_id") or 0) in candidate_ids]
        candidate_units = candidate_units[:140]

        batch_size = 28
        decisions: dict[int, dict] = {}
        for b in range(0, len(candidate_units), batch_size):
            chunk = candidate_units[b:b + batch_size]
            payload = []
            for i, u in enumerate(chunk):
                uid = int(u.get("unit_id") or 0)
                global_idx = max(0, uid - 1)
                prev_text = units[global_idx - 1]["text"] if global_idx > 0 else ""
                payload.append(
                    {
                        "unit_id": u["unit_id"],
                        "prev_text": prev_text,
                        "text": u["text"],
                    }
                )
            system = (
                "You decide if a sentence unit should merge with previous for comic panel prompting. "
                "Merge when current text is contextual attribution/completion of previous (especially inverted direct speech like "
                "\"quote\" + 'X screamed/said'). Keep semantically complete beats together. "
                "Return JSON object {\"items\":[...]} where each item has: unit_id, merge_with_previous (bool), normalized_text, confidence."
            )
            user = json.dumps({"units": payload}, ensure_ascii=False)
            parsed = await chat_json_any(
                openai_api_key=openai_api_key,
                system=system,
                user=user,
                model=model,
                timeout_s=90,
                max_attempts=6,
                temperature=0.0,
                max_output_tokens=2200,
                error_context="sentence-unit-consolidation",
            )
            for item in (parsed.get("items") or []):
                uid = item.get("unit_id")
                if str(uid).isdigit():
                    decisions[int(uid)] = item

        consolidated: list[dict] = []
        for u in units:
            uid = int(u["unit_id"])
            d = decisions.get(uid) or {}
            txt = _coerce_text(d.get("normalized_text")).strip() or u["text"]
            conf = float(d.get("confidence") or 0.0)
            do_merge = bool(d.get("merge_with_previous")) and conf >= 0.72 and bool(consolidated)
            if do_merge:
                stats["llm_merges"] += 1
                consolidated[-1]["text"] = f"{consolidated[-1]['text']} {txt}".strip()
                consolidated[-1]["end"] = u["end"]
            else:
                consolidated.append({"unit_id": len(consolidated) + 1, "text": txt, "start": u["start"], "end": u["end"]})
        stats["source"] = "llm"
        stats["units"] = len(consolidated)
        return consolidated, stats
    except Exception:
        return units, stats

def parse_text_to_clauses(
    source_text: str,
    bible: dict | None = None,
    sentence_units: list[dict] | None = None,
) -> list[dict]:
    """
    Deterministically parse source text into clause-level planning units.
    Each unit captures subject/verb/object approximations, voice, cast, env tags
    and source position spans.
    """
    if not source_text:
        return []
    alias_map = _build_alias_to_primary_map(bible)
    chars_meta = (bible or {}).get("characters", {}) or {}
    known_names = []
    for name, meta in chars_meta.items():
        meta = meta or {}
        presence = meta.get("presence", "active")
        if presence not in ("active", "background"):
            # Allow "mentioned" characters ONLY if their name (or one of
            # their aliases) actually appears as a word in the current
            # chapter's source text. This catches bible-builder
            # misclassifications of named speakers in cutaway scenes
            # (whose dialog in cutaway scenes made them get tagged
            # "mentioned" even though they clearly speak/act).
            surfaces = [name] + list(meta.get("aliases", []) or [])
            appears = False
            for s in surfaces:
                ss = (s or "").strip()
                if not ss:
                    continue
                try:
                    if re.search(rf"(?<!\w){re.escape(ss)}(?!\w)",
                                 source_text, re.IGNORECASE):
                        appears = True
                        break
                except re.error:
                    continue
            if not appears:
                continue
        has_visual_identity = bool(
            (meta.get("signature_outfit") or "").strip()
            or (meta.get("gender_presentation") or "").strip()
            or (meta.get("age_appearance") or "").strip()
            or (meta.get("hair") or "").strip()
            or (meta.get("eyes") or "").strip()
        )
        if has_visual_identity:
            known_names.append(name)
    name_variants: list[tuple[str, str]] = []
    for primary in known_names:
        meta = chars_meta.get(primary, {}) or {}
        surfaces = [primary] + list(meta.get("aliases", []) or [])
        for s in surfaces:
            ss = (s or "").strip()
            if not ss:
                continue
            name_variants.append((ss.lower(), primary))
    name_variants.sort(key=lambda x: len(x[0]), reverse=True)
    transition_markers = (
        "nel frattempo", "meanwhile", "più tardi", "later", "dopo", "the next day",
        "flashback", "tempo prima", "ritorno", "back to",
    )
    thought_markers = ("pensò", "pensava", "si disse", "si chiese", "thought", "wondered", "riflett")
    speech_verbs = ("disse", "rispose", "urlò", "sussurrò", "said", "replied", "shouted", "whispered")
    env_inside = ("stanza", "camera", "interno", "inside", "room", "house", "home", "aula")
    env_outside = ("fuori", "esterno", "outside", "street", "strada", "cortile", "city")
    env_weather = ("pioggia", "rain", "tempesta", "storm", "incendio", "fiamme", "fire")
    clause_splitter = re.compile(r"\s*:\s+")
    verb_hint_re = re.compile(
        r"\b(?:"
        r"è|era|erano|sono|sei|siamo|siete|stato|stata|stava|stavano|"
        r"ha|hanno|aveva|avevano|fa|fanno|fu|fui|"
        r"is|are|was|were|be|been|being|has|have|had|do|does|did|"
        r"can|could|will|would|shall|should|must|may|might"
        r")\b|"
        r"\b[a-zà-ú]{3,}(?:"
        r"are|ere|ire|ato|uta|uto|iti|ite|ando|endo|"
        r"ava|avano|eva|evano|iva|ivano|"
        r"isce|iscono|ed|ing"
        r")\b",
        flags=re.IGNORECASE,
    )

    def _has_verb(txt: str) -> bool:
        return bool(verb_hint_re.search((txt or "").lower()))

    NON_VERB_STOPWORDS = {
        "a", "ad", "al", "alla", "alle", "allo", "ai", "agli",
        "da", "dal", "dalla", "dalle", "dallo", "dei", "degli", "delle",
        "di", "del", "della", "dello", "dei", "degli", "delle",
        "in", "nel", "nella", "nelle", "nello", "nei", "negli",
        "con", "su", "per", "tra", "fra",
        "e", "ed", "o", "oppure", "ma", "che", "se", "come", "mentre", "poi", "quindi", "pero", "però",
        "the", "a", "an", "and", "or", "but", "to", "of", "for", "with", "in", "on", "at",
    }

    def _extract_verb_token(txt: str) -> str:
        low = (txt or "").lower()
        # Prefer finite/aux verbs first.
        for tok in re.findall(r"[a-zà-ú']{2,}", low):
            if tok in NON_VERB_STOPWORDS:
                continue
            if tok in {
                "è", "era", "erano", "sono", "sei", "siamo", "siete", "stava", "stavano",
                "ha", "hanno", "aveva", "avevano", "fa", "fanno", "fu", "fui",
                "is", "are", "was", "were", "be", "been", "being", "has", "have", "had", "do", "does", "did",
                "can", "could", "will", "would", "shall", "should", "must", "may", "might",
            }:
                return tok
        # Then lexical verb-like endings.
        for tok in re.findall(r"[a-zà-ú']{3,}", low):
            if tok in NON_VERB_STOPWORDS:
                continue
            if re.search(
                r"(are|ere|ire|ato|uta|uto|iti|ite|ando|endo|ava|avano|eva|evano|iva|ivano|isce|iscono|ed|ing|ò)$",
                tok,
            ):
                return tok
        return ""
    def _iter_sentences_with_spans(txt: str):
        """
        Punctuation-aware sentence splitter with aesthetic merge rules:
        - split candidates at . ! ? ; (outside quotes)
        - if punctuation is followed by a newline, force a split
        - otherwise merge short trailing segment (<=25 chars) into previous
        """
        quote_marks = set('"\u00ab\u00bb\u201c\u201d')
        sentence_enders = set(".!?;")
        in_quote = False
        start = 0
        parts: list[tuple[str, int, int, bool]] = []

        def _newline_after(idx: int) -> bool:
            j = idx + 1
            while j < len(txt) and txt[j] in (" ", "\t", "\r", "\n"):
                if txt[j] == "\n":
                    return True
                j += 1
            return False

        for i, ch in enumerate(txt):
            if ch in quote_marks:
                in_quote = not in_quote
            if ch in sentence_enders and not in_quote:
                end = i + 1
                raw = txt[start:end]
                if raw.strip():
                    parts.append((raw.strip(), start, end, _newline_after(i)))
                start = end

        if start < len(txt):
            raw = txt[start:]
            if raw.strip():
                parts.append((raw.strip(), start, len(txt), False))

        if not parts:
            return

        merged: list[list] = [[parts[0][0], parts[0][1], parts[0][2]]]
        for i in range(1, len(parts)):
            seg_txt, seg_start, seg_end, _ = parts[i]
            prev_force_split = parts[i - 1][3]
            if prev_force_split:
                merged.append([seg_txt, seg_start, seg_end])
                continue
            if len(seg_txt.strip()) <= 25:
                merged[-1][0] = f"{merged[-1][0]} {seg_txt}".strip()
                merged[-1][2] = seg_end
            else:
                merged.append([seg_txt, seg_start, seg_end])

        for text_out, start_out, end_out in merged:
            yield text_out, start_out, end_out

    def _extract_chars(txt: str) -> list[str]:
        out: list[str] = []
        low = txt.lower()
        for surface, canon_name in name_variants:
            # Generic-noun guard: when a character's surface form is also a
            # common noun (for example object/place nicknames — see
            # _is_object_like_entity_name), a lowercase substring match in
            # `low` will fire on every washing-machine / house / door
            # mention and falsely place that character in panels where they
            # do not appear. Require the ORIGINAL (cased) text to contain
            # the surface with at least one capital letter so that the
            # generic noun does NOT collide with the proper-noun character.
            requires_cased = (
                _is_object_like_entity_name(surface)
                or surface.split()[:1] in (["la"], ["il"], ["lo"], ["le"],
                                            ["un"], ["una"], ["uno"])
            )
            found = False
            for mm in re.finditer(rf"(?<!\w){re.escape(surface)}(?!\w)", low):
                if requires_cased:
                    seg = txt[mm.start():mm.end()]
                    if not any(ch.isupper() for ch in seg):
                        continue
                w0 = max(0, mm.start() - 40)
                w1 = min(len(low), mm.end() + 40)
                local = low[w0:w1]
                mention_only = any(
                    mk in local for mk in (
                        "vittoria contro", "contro ", "ricord", "pensò a", "parlò di",
                        "menzion", "si diceva", "si racconta", "leggenda di", "storia di",
                    )
                )
                # Simile / metaphor guard: "come Goku", "like Goku",
                # "stile Vegeta" — the named figure is invoked rhetorically,
                # not present in scene. Without this guard a single
                # comparison promotes the icon into the cast for that panel.
                simile_only = any(
                    sk in local[: (mm.start() - w0)]
                    for sk in (
                        "come ", "quello tra ", "quello di ", "alla maniera di ",
                        "stile ", "alla goku", "alla vegeta",
                        "like ", " as ", "such as ", "in the style of ",
                    )
                )
                presence_cue = any(
                    pk in local for pk in (
                        "stava", "si ferm", "si volt", "sorrid", "guard", "entra", "arriv",
                        "compare", "appar", "si avvicin", "parla", "disse", "rispose", "urlò",
                    )
                )
                if mention_only and not presence_cue:
                    continue
                if simile_only and not presence_cue:
                    continue
                found = True
                break
            if found:
                canon = alias_map.get(_name_key(canon_name), canon_name)
                if canon not in out:
                    out.append(canon)
        return out

    def _detect_env(txt: str) -> list[str]:
        low = txt.lower()
        tags: list[str] = []
        if any(k in low for k in env_inside):
            tags.append("inside")
        if any(k in low for k in env_outside):
            tags.append("outside")
        if any(k in low for k in env_weather):
            tags.append("weather")
        return tags

    def _detect_location(txt: str) -> str:
        low = txt.lower()
        if any(k in low for k in ("camera da letto", "bedroom", "letto")):
            return "bedroom"
        if any(k in low for k in ("stanza", "camera", "room", "soggiorno")):
            return "house_room"
        if any(k in low for k in ("casa", "appartamento", "house", "home")):
            return "house_interior"
        if any(k in low for k in ("scuola", "classe", "aula", "school", "classroom", "university")):
            return "school_interior"
        if any(k in low for k in ("strada", "street", "city", "città", "piazza", "outside", "fuori")):
            return "city_exterior"
        return ""

    def _infer_quote_speaker(sentence: str, seg: str, chars: list[str]) -> str:
        s_low = sentence.lower()
        if not re.search(r'[\"«»""]', sentence):
            return ""
        m_self = re.search(r"\bmi chiamo\s+([A-ZÀ-Ú][a-zà-úA-ZÀ-Ú'\-]+)", sentence)
        if m_self:
            nm = (m_self.group(1) or "").strip()
            canon = alias_map.get(_name_key(nm), nm)
            return canon
        # ── "la voce di X" / "voce di suo padre" pattern ────────────────────
        # Extracts unnamed speakers (padre, madre, nonno, etc.) from attribution
        m_voice = re.search(
            r"\bla voce di (?:suo\s+|sua\s+)?([a-zA-ZÀ-Ú]{3,})", s_low
        )
        if m_voice:
            role = m_voice.group(1).strip()
            canon = alias_map.get(_name_key(role), None)
            if canon and canon in known_names:
                return canon
            return role.capitalize()   # → "Padre", "Madre", "Nonno" …
        # ── Main speech-verb adjacency scan ─────────────────────────────────
        verb_join = (
            r"(?:disse|diceva|dice|rispose|urlò|sussurrò|mormorò|chiese|gridò|"
            r"aggiunse|spiegò|bisbigliò|borbottò|esclamò|sibilò|sbottò|mugugnò|"
            r"tuonò|replicò|ansimò|gemette|ridacchiò|"
            r"said|replied|asked|whispered|shouted|muttered|pensò|thought|wondered)"
        )
        for surface, canon in name_variants:
            esc = re.escape(surface)
            pat1 = rf"(?<!\w){esc}(?!\w)\s*(?:,)?\s*{verb_join}"
            pat2 = rf"{verb_join}\s*(?:,)?\s*(?<!\w){esc}(?!\w)"
            if re.search(pat1, s_low) or re.search(pat2, s_low):
                return canon
        # ── Vocative guard: "Name!" at start means the name is CALLED,
        #    not speaking — only return chars[0] if they are not the vocative ──
        vocative_names: set[str] = set()
        for m in re.finditer(r'[\"«»""]([A-ZÀ-Ú][a-zA-ZÀ-Ú]{1,})[!\"«»""]', sentence):
            nm = alias_map.get(_name_key(m.group(1)), m.group(1))
            vocative_names.add(nm)
        non_vocative_chars = [c for c in chars if c not in vocative_names]
        if len(non_vocative_chars) == 1:
            return non_vocative_chars[0]
        if len(chars) == 1 and chars[0] not in vocative_names:
            return chars[0]
        return ""

    def _infer_explicit_speaker_in_text(txt: str) -> str:
        low = (txt or "").lower()
        verb_join = r"(?:disse|diceva|dice|rispose|urlò|sussurrò|mormorò|chiese|gridò|aggiunse|spiegò|bisbigliò|said|replied|asked|whispered|shouted|muttered|pensò|thought|wondered)"
        for surface, canon in name_variants:
            esc = re.escape(surface)
            if re.search(rf"(?<!\w){esc}(?!\w)\s*(?:,)?\s*{verb_join}", low):
                return canon
            if re.search(rf"{verb_join}\s*(?:,)?\s*(?<!\w){esc}(?!\w)", low):
                return canon
        return ""

    def _infer_speaker_near_span(start_pos: int, end_pos: int) -> str:
        lo = max(0, start_pos - 450)   # widened from 260
        hi = min(len(source_text), end_pos + 450)
        local = source_text[lo:hi]
        low = local.lower()
        verb_join = (
            r"(?:disse|diceva|dice|rispose|urlò|sussurrò|mormorò|chiese|gridò|"
            r"aggiunse|spiegò|bisbigliò|borbottò|esclamò|sibilò|sbottò|"
            r"tuonò|replicò|mugugnò|pensò|"
            r"said|replied|asked|whispered|shouted|muttered|thought|wondered)"
        )
        best: tuple[int, str] | None = None
        # Pass 1: require adjacent name + speech verb (strong signal)
        for surface, canon in name_variants:
            esc = re.escape(surface)
            for m in re.finditer(rf"(?<!\w){esc}(?!\w)\s*(?:,)?\s*{verb_join}", low):
                d = abs((lo + m.start()) - start_pos)
                if best is None or d < best[0]:
                    best = (d, canon)
            for m in re.finditer(rf"{verb_join}\s*(?:,)?\s*(?<!\w){esc}(?!\w)", low):
                d = abs((lo + m.start()) - start_pos)
                if best is None or d < best[0]:
                    best = (d, canon)
        if best:
            return best[1]
        # Pass 2: any known character name appearing in the window that is NOT
        #          a vocative or an object-position mention.
        # Only check for vocatives in the CURRENT quote sentence (±120 chars),
        # not the full window — avoids a nearby vocative wrongly blocking
        # the true speaker here.
        vocative_pat = re.compile(r'[\"«»""]([A-ZÀ-Ú][a-zA-ZÀ-Ú]{1,})[!\"]')
        local_sentence_window = low[
            max(0, start_pos - lo - 60): min(len(low), start_pos - lo + 120)
        ]
        vocative_names: set[str] = {
            alias_map.get(_name_key(m.group(1)), m.group(1)).lower()
            for m in vocative_pat.finditer(local_sentence_window)
        }
        # Also exclude names that appear immediately after object-position verbs
        # in the ±120 chars around the quote ("toward Name", "ignoring Name", etc.)
        _OBJ_VERBS_SPAN = (
            r"(?:verso|ignorando|guardando|chiamando|salutando|fissando|"
            r"accanto a|dietro a|con|per|su)"
        )
        object_names_span: set[str] = set()
        local_near = low[max(0, start_pos - lo - 120): min(len(low), start_pos - lo + 60)]
        for surface, canon in name_variants:
            if re.search(rf"{_OBJ_VERBS_SPAN}\s+{re.escape(surface)}(?!\w)", local_near):
                object_names_span.add(surface.lower())
        # Find the nearest SUBJECT-position mention of a known name
        # Prefer names that appear at the start of a sentence (after ". " or ".\n")
        subject_candidates: list[tuple[int, str]] = []
        object_candidates: list[tuple[int, str]] = []
        for surface, canon in name_variants:
            if surface.lower() in vocative_names or surface.lower() in object_names_span:
                continue
            for m in re.finditer(rf"(?<!\w){re.escape(surface)}(?!\w)", low):
                d = abs((lo + m.start()) - start_pos)
                # Check if this mention is at start of sentence (subject hint)
                pre = low[max(0, m.start() - 3): m.start()]
                is_subject = bool(re.search(r'[.!?\n]\s*$', pre) or m.start() == 0)
                if is_subject:
                    subject_candidates.append((d, canon))
                else:
                    object_candidates.append((d, canon))
        # Subject-position mentions win over object-position ones
        pool = subject_candidates if subject_candidates else object_candidates
        closest: tuple[int, str] | None = min(pool, key=lambda x: x[0]) if pool else None
        return closest[1] if closest else ""

    clauses: list[dict] = []
    scene_id = 1
    clause_id = 0
    last_explicit_speaker = ""
    last_explicit_speaker_clause = -999999
    last_explicit_speaker_scene = 1
    iter_units = (
        [
            (
                _coerce_text(u.get("text")).strip(),
                int(u.get("start") or 0),
                int(u.get("end") or 0),
            )
            for u in (sentence_units or [])
            if _coerce_text(u.get("text")).strip()
        ]
        if sentence_units
        else list(_iter_sentences_with_spans(source_text))
    )
    for sentence, s_start, s_end in iter_units:
        if not sentence:
            continue
        s_low = sentence.lower()
        if any(m in s_low for m in transition_markers) and clauses:
            scene_id += 1
        sentence_voice = "speech" if re.search(r'[\"«»""]', sentence) else "narration"
        if any(t in s_low for t in thought_markers):
            sentence_voice = "thought"

        if re.search(r'[\"«»""]', sentence):
            segs = [sentence]
        else:
            raw_segs = [x.strip() for x in clause_splitter.split(sentence) if x.strip()]
            segs = []
            carry = ""
            for part in raw_segs:
                candidate = f"{carry} {part}".strip() if carry else part
                if _has_verb(candidate):
                    segs.append(candidate)
                    carry = ""
                else:
                    carry = candidate
            if carry:
                if segs:
                    segs[-1] = f"{segs[-1]} {carry}".strip()
                else:
                    segs = [carry]
        # Hard cap: each sentence span (ended by ';' or '.') can produce max 2 segments/panels.
        if len(segs) > 2:
            segs = [segs[0], " ".join(segs[1:]).strip()]
        if not segs:
            segs = [sentence]
        cursor = s_start
        for seg in segs:
            loc = source_text.lower().find(seg.lower(), cursor)
            if loc < 0:
                loc = cursor
            end = loc + len(seg)
            cursor = end
            raw_fragment = (source_text[max(0, loc):max(0, end)] or "").strip() or seg
            clause_id += 1
            chars = _extract_chars(raw_fragment)
            voice = sentence_voice
            low = raw_fragment.lower()
            explicit_speaker = _infer_explicit_speaker_in_text(raw_fragment) or _infer_explicit_speaker_in_text(sentence)
            if explicit_speaker:
                last_explicit_speaker = explicit_speaker
                last_explicit_speaker_clause = clause_id
                last_explicit_speaker_scene = scene_id
            if any(v in low for v in thought_markers):
                voice = "thought"
            elif any(v in low for v in speech_verbs) or re.search(r'[\"«»""]', raw_fragment):
                voice = "speech"
            q = re.search(r'[\"«»""]([^\"«»""]{1,320})[\"«»""]', raw_fragment)
            qtxt = (q.group(1) or "").strip() if q else ""

            # ── Determine speaker-eligible characters ─────────────────────────
            # Characters appearing as the OBJECT of actions are not the speaker.
            # e.g. "ignoring Name", "toward Name", "watching Name" → Name is object
            _OBJECT_VERBS = (
                "ignorando", "verso", "guardando", "chiamando", "salutando",
                "fissando", "spingendo", "abbracciando", "afferrando",
                "ignorò", "guardò", "chiamò", "spinse",
            )
            object_chars: set[str] = set()
            for ov in _OBJECT_VERBS:
                for mm in re.finditer(rf"\b{re.escape(ov)}\s+(\w+)", low):
                    nm = alias_map.get(_name_key(mm.group(1)), mm.group(1).title())
                    if nm in {c for _, c in name_variants}:
                        object_chars.add(nm)
            speaker_eligible = [c for c in chars if c not in object_chars]

            # ── "tra sé / tra di sé" → the character is muttering to themselves
            #    The speaker must be the clause subject, not an object character
            is_self_mutter = any(k in low for k in ("tra sé", "tra di sé",
                                                      "tra se", "tra di se",
                                                      "borbottò", "pensò tra sé"))

            # When all chars are objects, pass empty list so we fall to span search
            quote_speaker = _infer_quote_speaker(sentence, raw_fragment,
                                                  speaker_eligible) if qtxt else ""

            # ── Unnamed-voice carry-over (highest priority after direct match) ─
            # When the last speaker was a voice-attribution ("Padre", "Madre",
            # "Nonno") AND it was within 2 clauses, inherit it BEFORE span search.
            # This handles "Name!" / "There's a fire outside!" by an offscreen parent.
            _is_unnamed_voice = (
                last_explicit_speaker
                and last_explicit_speaker not in {c for _, c in name_variants}
                and last_explicit_speaker_scene == scene_id
                and (clause_id - last_explicit_speaker_clause) <= 2
            )
            if qtxt and not quote_speaker and _is_unnamed_voice:
                quote_speaker = last_explicit_speaker

            # For self-mutter / object-only clauses, use span search for subject
            if qtxt and (is_self_mutter or not speaker_eligible) and not quote_speaker:
                quote_speaker = _infer_speaker_near_span(loc, end)

            if qtxt and not quote_speaker:
                quote_speaker = _infer_speaker_near_span(loc, end)
            if qtxt and not quote_speaker:
                inferred = _infer_speaker_from_source(source_text, qtxt) or ""
                quote_speaker = alias_map.get(_name_key(inferred), inferred) if inferred else ""
            if qtxt and not quote_speaker and explicit_speaker:
                quote_speaker = explicit_speaker

            # Track last_explicit_speaker for ALL speaker labels (incl. "Padre", "Madre")
            if qtxt and quote_speaker:
                last_explicit_speaker = quote_speaker
                last_explicit_speaker_clause = clause_id
                last_explicit_speaker_scene = scene_id

            if (
                qtxt
                and not quote_speaker
                and last_explicit_speaker
                and last_explicit_speaker_scene == scene_id
                and (clause_id - last_explicit_speaker_clause) <= 3
            ):
                quote_speaker = last_explicit_speaker
            if quote_speaker and quote_speaker not in chars:
                chars = [quote_speaker] + chars
            subject = chars[0] if chars else "Narrator"
            verb = _extract_verb_token(raw_fragment)
            obj = chars[1] if len(chars) > 1 else ""
            context_slice = _extract_exact_context_slice(source_text, loc, end, _local_context_slice_for_caption(raw_fragment))
            verb_list = [verb] if verb else []
            word_count = len(re.findall(r"[a-zà-ú0-9']+", low))
            if not qtxt and (word_count < 3 or not (_has_verb(raw_fragment) or verb)):
                if clauses and int(clauses[-1].get("scene_id") or 0) == scene_id:
                    prev = clauses[-1]
                    prev["clause_text"] = f"{(prev.get('clause_text') or '').strip()} {raw_fragment}".strip()
                    prev["sentence_text"] = prev["clause_text"]
                    prev["source_end"] = end
                    prev_chars = list(prev.get("characters") or [])
                    for ch in chars:
                        if ch not in prev_chars:
                            prev_chars.append(ch)
                    prev["characters"] = prev_chars
                    prev_env = set(prev.get("environment_tags") or [])
                    prev_env.update(_detect_env(seg))
                    prev["environment_tags"] = sorted(prev_env)
                    if not _coerce_text(prev.get("context_slice")).strip():
                        prev["context_slice"] = context_slice
                    prev_verbs = list(prev.get("verb_list") or [])
                    for vv in verb_list:
                        if vv and vv not in prev_verbs:
                            prev_verbs.append(vv)
                    prev["verb_list"] = prev_verbs
                continue
            clauses.append(
                {
                    "clause_id": clause_id,
                    "scene_id": scene_id,
                    "source_start": loc,
                    "source_end": end,
                    "sentence_text": sentence,
                    "clause_text": raw_fragment,
                    "voice": voice,
                    "characters": chars,
                    "environment_tags": _detect_env(raw_fragment),
                    "location_hint": _detect_location(raw_fragment),
                    "subject": subject,
                    "verb": verb,
                    "object": obj,
                    "verb_list": verb_list,
                    "quoted_text": qtxt,
                    "quote_speaker": quote_speaker,
                    "context_slice": context_slice,
                    "context_has_verb": bool(verb_list) or _context_contains_probable_verb(context_slice),
                    "context_has_verb_llm": False,
                    "context_detection_source": "local",
                    "macro_env": "inside" if "inside" in _detect_env(raw_fragment) and "outside" not in _detect_env(raw_fragment) else ("outside" if "outside" in _detect_env(raw_fragment) and "inside" not in _detect_env(raw_fragment) else ""),
                    "micro_env": _detect_object_anchor_local(raw_fragment) or _detect_location(raw_fragment),
                    "transition_event": _detect_transition_event_local(raw_fragment),
                    "view_only_event": _detect_view_only_event_local(raw_fragment),
                    "object_anchor": _detect_object_anchor_local(raw_fragment),
                    "movement_intent": _classify_movement_intent_local(raw_fragment)[0],
                    "movement_intent_confidence": _classify_movement_intent_local(raw_fragment)[1],
                    "movement_intent_source": "local",
                    "state_source_clause_id": clause_id,
                    "last_transition_clause_id": clause_id if _detect_transition_event_local(raw_fragment) else 0,
                }
            )
    return clauses


def build_scene_ledger_from_clauses(clauses: list[dict]) -> list[dict]:
    """Group clause units into scene ledger rows."""
    by_scene: dict[int, dict] = {}
    for c in clauses:
        sid = int(c.get("scene_id") or 0)
        row = by_scene.setdefault(
            sid,
            {
                "scene_id": sid,
                "start": int(c.get("source_start") or 0),
                "end": int(c.get("source_end") or 0),
                "characters": set(),
                "environment_tags": set(),
                "clauses": [],
            },
        )
        row["start"] = min(row["start"], int(c.get("source_start") or row["start"]))
        row["end"] = max(row["end"], int(c.get("source_end") or row["end"]))
        row["characters"].update(c.get("characters") or [])
        row["environment_tags"].update(c.get("environment_tags") or [])
        row["clauses"].append(c)
    out = []
    for sid in sorted(by_scene.keys()):
        r = by_scene[sid]
        out.append(
            {
                "scene_id": sid,
                "start": r["start"],
                "end": r["end"],
                "characters": sorted(r["characters"]),
                "environment_tags": sorted(r["environment_tags"]),
                "clauses": r["clauses"],
            }
        )
    return out


def initialize_state_from_bible(bible: dict | None = None) -> dict:
    """Initialize deterministic continuity state from character bible."""
    chars = (bible or {}).get("characters", {}) or {}
    state = {
        "characters": {},
        "narrative": {
            "last_focus_character": "",
            "primary_view_character": _pick_primary_view_character(bible),
        },
        "environment": {
            # Default to an indoor domestic baseline. Stories that open outside
            # will be corrected by the first transition/outside clause; stories
            # that open at home (the vast majority) are immediately correct.
            "current": "indoor_calm",
            "history": ["indoor_calm"],
            "location": "house_room",
            "location_history": ["house_room"],
        },
    }
    for name, meta in chars.items():
        meta = meta or {}
        state["characters"][name] = {
            "form": "default",
            "outfit": (meta.get("signature_outfit") or "").strip(),
            "age": (meta.get("age_appearance") or "").strip(),
            # Default INSIDE — most manga stories open in a domestic/interior
            # setting. Characters that start outside will be corrected by the
            # first accepted-relocation transition clause. Starting outside was
            # causing every character to appear outdoors from panel 1.
            "macro_env": "inside",
            "micro_env": "house_room",
            "state_source_clause_id": 0,
            "last_transition_clause_id": 0,
        }
    return state


def _update_state_from_clause(state: dict, clause: dict, bible: dict | None = None):
    txt = (clause.get("clause_text") or "").lower()
    chars = clause.get("characters") or []
    all_char_keys = set((state.get("characters") or {}).keys())
    named_chars = [c for c in chars if c in all_char_keys]
    focus_chars = []
    for c in named_chars:
        if _is_object_like_entity_name(c):
            continue
        c_low = c.lower()
        if f"ignorando {c_low}" in txt or f"ignoring {c_low}" in txt:
            continue
        if f"verso {c_low}" in txt or f"towards {c_low}" in txt or f"toward {c_low}" in txt:
            continue
        if f"accanto a {c_low}" in txt or f"next to {c_low}" in txt:
            continue
        focus_chars.append(c)
    if focus_chars:
        state.setdefault("narrative", {})["last_focus_character"] = focus_chars[0]
    last_focus = ((state.get("narrative") or {}).get("last_focus_character") or "").strip()
    # Environment persistence
    env_tags = clause.get("environment_tags") or []
    low = (clause.get("clause_text") or "").lower()
    primary_view = _coerce_text((state.get("narrative") or {}).get("primary_view_character")).strip().lower()
    primary_view_mentioned = bool(primary_view) and primary_view in low
    viewpoint_noticed = primary_view_mentioned and any(
        k in low for k in ("guard", "vede", "si ferm", "nota", "notices", "looks", "sguardo", "osserv")
    )
    # Keep calm baseline until the event is explicitly noticed by viewpoint character.
    if any(k in low for k in ("incendio", "fiamme", "flames", "fire")) and not viewpoint_noticed:
        env_tags = [x for x in env_tags if x != "weather"]
    if env_tags:
        env = "+".join(sorted(env_tags))
        if env != state["environment"].get("current"):
            state["environment"]["current"] = env
            state["environment"]["history"].append(env)
            state["environment"]["history"] = state["environment"]["history"][-10:]
    loc = (clause.get("location_hint") or "").strip()
    if loc and loc != state["environment"].get("location"):
        state["environment"]["location"] = loc
        state["environment"]["location_history"].append(loc)
        state["environment"]["location_history"] = state["environment"]["location_history"][-10:]

    macro = (clause.get("macro_env") or "").strip()
    micro = (clause.get("micro_env") or clause.get("location_hint") or "").strip()
    transition = (clause.get("transition_event") or "").strip()
    view_only = bool(clause.get("view_only_event"))
    object_anchor = (clause.get("object_anchor") or "").strip()
    movement_intent = (_coerce_text(clause.get("movement_intent")) or "neutral").strip().lower()
    gate_decision = (_coerce_text(clause.get("transition_gate_decision")) or "").strip().lower()

    # Local sanity-check on transition_event: the LLM enrichment occasionally
    # marks transitions on clauses that contain no transition vocabulary at
    # all (e.g. "the hero stared at her in surprise" tagged as
    # `transition=enter`). When that happens we silently downgrade the
    # transition to "" so the macro-update path below cannot flip an
    # already-relocated character back. We trust the LLM only when the
    # clause text itself contains a recognisable cue.
    if transition:
        _local_tx = _detect_transition_event_local(_coerce_text(clause.get("clause_text")))
        if not _local_tx:
            # No textual evidence in the clause for any transition. Strip
            # the LLM's hallucinated transition tag.
            transition = ""
            clause["transition_event_suppressed_reason"] = "no_local_textual_evidence"
        elif transition in ("enter_inside", "enter") and _local_tx in ("exit_to_outside", "exit"):
            # LLM said "enter" but the clause clearly contains an exit verb.
            transition = _local_tx
            clause["transition_event_corrected"] = {"from": clause.get("transition_event"), "to": _local_tx}
        elif transition in ("exit_to_outside", "exit") and _local_tx in ("enter_inside", "enter"):
            transition = _local_tx
            clause["transition_event_corrected"] = {"from": clause.get("transition_event"), "to": _local_tx}
    # Defensive inline gate: if the gate step was skipped (sync/test pipelines that
    # call compile_panels_from_ledger directly without apply_movement_intent_transition_gate),
    # reproduce the same accept/reject logic here so _update_state_from_clause behaves
    # identically regardless of whether the caller ran the gate pass.
    if not gate_decision and transition and movement_intent == "relocate":
        conf = float(clause.get("movement_intent_confidence") or 0.0)
        local_mv, local_conf = _classify_movement_intent_local(
            _coerce_text(clause.get("clause_text")).strip()
        )
        if local_conf > conf:
            conf = local_conf
        if conf >= 0.62 and not view_only:
            gate_decision = "accepted_relocation"
        elif view_only or movement_intent in {"observe", "neutral"}:
            gate_decision = "rejected_relocation"
        else:
            gate_decision = "no_transition"
    cid = int(clause.get("clause_id") or 0)
    target_chars = list(focus_chars)
    if not target_chars and last_focus and last_focus in all_char_keys:
        if transition or view_only or object_anchor:
            target_chars = [last_focus]
    if bool(clause.get("interaction_colocation_applied")) and focus_chars:
        target_chars = list(focus_chars)
    qlink = clause.get("question_identity_link") or {}
    linked_char = _coerce_text(qlink.get("linked_character")).strip()
    if linked_char and linked_char in all_char_keys and linked_char not in target_chars:
        target_chars.append(linked_char)
    # Fix 1: for an accepted-relocation beat where focus heuristics still found no
    # target, fall back to any character explicitly listed in the clause before
    # giving up and marking the panel offscreen.  This prevents the
    # intent=relocate / relocated=False mismatch on environment-heavy transitions.
    if (
        not target_chars
        and transition
        and movement_intent == "relocate"
        and gate_decision == "accepted_relocation"
    ):
        clause_chars = [ch for ch in (clause.get("characters") or []) if ch in all_char_keys]
        if clause_chars:
            target_chars = clause_chars
    if not target_chars:
        clause["offscreen_environment_panel"] = True
        clause["viewpoint_mode"] = "offscreen_cutaway"
    else:
        clause["offscreen_environment_panel"] = False
        clause["viewpoint_mode"] = "onscreen_physical"

    # Pristine-state seeding — before any branch logic, every bible
    # character mentioned in this clause whose state is still the raw
    # init default (never touched by any prior clause) gets seeded from
    # the clause's most reliable environment signal. This fixes the case
    # where a character is introduced mid-chapter by being OBSERVED
    # (view_only clause) in an outdoor scene: without seeding, the
    # view_only branch below does nothing, and the character is stuck
    # at the default inside/house_room forever. With seeding, a newly
    # introduced character descending onto an outdoor battlefield is correctly placed
    # outside the moment he first appears.
    mentioned_names = list(dict.fromkeys(
        [n for n in (clause.get("characters") or []) if n]
        + list(focus_chars)
    ))
    _seed_macro, _seed_micro = _infer_clause_seed_env(clause)
    if _seed_macro:
        _seeded_here: list[str] = []
        for _ch in mentioned_names:
            if _ch not in state.get("characters", {}):
                continue
            if _is_object_like_entity_name(_ch):
                continue
            _chs = state["characters"][_ch]
            if not _is_pristine_char_state(_chs):
                continue
            _chs["macro_env"] = _seed_macro
            if _seed_micro:
                _chs["micro_env"] = _clamp_micro_to_macro(_seed_macro, _seed_micro)
            _chs["state_source_clause_id"] = cid
            _seeded_here.append(_ch)
        if _seeded_here:
            clause["pristine_env_seeded"] = _seeded_here

    _any_relocation_applied = False
    placements = clause.get("ledger_character_placements") or {}
    for ch in target_chars:
        if ch not in state.get("characters", {}):
            continue
        chs = state["characters"][ch]
        pl = placements.get(ch) if isinstance(placements.get(ch), dict) else None
        if pl and clause.get("ledger_locked"):
            pm = (pl.get("macro_env") or "").strip().lower()
            pmi = (pl.get("micro_env") or "").strip().lower()
            eff_m = pm if pm in {"inside", "outside"} else (chs.get("macro_env") or "inside")
            if pm in {"inside", "outside"}:
                chs["macro_env"] = pm
            if pmi:
                chs["micro_env"] = _clamp_micro_to_macro(eff_m, pmi)
            chs["state_source_clause_id"] = cid
            tr_pl = (pl.get("inferred_transition") or "").strip()
            if tr_pl in {"exit_to_outside", "exit", "enter_inside", "enter"}:
                chs["last_transition_clause_id"] = cid
                clause["relocation_applied"] = True
                _any_relocation_applied = True
            continue
        if transition and not view_only and movement_intent == "relocate" and gate_decision == "accepted_relocation":
            if transition in ("exit_to_outside", "exit"):
                chs["macro_env"] = "outside"
                # Fix 2a: outside always gets an outdoor micro.
                chs["micro_env"] = _clamp_micro_to_macro("outside", chs.get("micro_env") or "city_exterior")
            elif transition in ("enter_inside", "enter"):
                chs["macro_env"] = "inside"
                # Fix 2b: clamp chosen micro so inside never inherits city_exterior.
                raw_micro = micro or chs.get("micro_env") or "house_room"
                chs["micro_env"] = _clamp_micro_to_macro("inside", raw_micro)
            chs["last_transition_clause_id"] = cid
            clause["relocation_applied"] = True
            _any_relocation_applied = True
        elif view_only and not transition:
            # Looking through window/object beat does not relocate character.
            # Domain consistency check: only apply micro if it is compatible with
            # the character's current macro domain.  An indoor micro like
            # "washing_machine_area" must NOT be stamped onto a character who is
            # already outside — that produces misleading OUTSIDE: washing_machine_area
            # entries and can corrupt subsequent prompt context.
            if micro in {"window_area", "doorway", "washing_machine_area"}:
                current_macro = chs.get("macro_env") or "inside"
                micro_is_indoor = micro in (_INSIDE_MICROS | {"washing_machine_area", "window_area", "doorway"})
                if micro_is_indoor and current_macro == "outside":
                    pass  # Silently discard: outdoor character seeing indoor object
                else:
                    chs["micro_env"] = micro
            clause["relocation_applied"] = False
        else:
            existing_macro = chs.get("macro_env") or ""
            last_trans = int(chs.get("last_transition_clause_id") or 0)
            prior_placement = int(chs.get("state_source_clause_id") or 0)
            if macro:
                # Guard: once a transition has established a character's location
                # (last_trans > 0), ONLY another transition may change their macro
                # domain. Non-transition context clues (e.g. an indoor object anchor
                # like "lavatrice" appearing after an exit) must never silently
                # reverse the established location.
                #
                # A character that has been pristine-seeded (prior_placement > 0
                # but last_trans == 0) is also considered "placed": adjacent-
                # context-suppressed indoor tags on view-only clauses must not
                # silently flip an outdoor battlefield character back inside.
                #
                # We allow the macro update when:
                #   a) Never seeded or transitioned (very first touch — last_trans=0
                #      AND prior_placement=0); or
                #   b) The clause confirms the existing macro (same domain, no flip); or
                #   c) No existing macro yet (character freshly introduced mid-scene).
                allow_macro_update = (
                    (not last_trans and not prior_placement)  # a) first touch
                    or not existing_macro                     # c) freshly introduced
                    or macro == existing_macro                # b) same domain
                )
                if allow_macro_update:
                    chs["macro_env"] = macro
                else:
                    # Macro update blocked — the incoming macro belongs to the
                    # wrong domain (e.g. indoor object anchor firing after exit).
                    # Suppress micro update too: an indoor micro like
                    # "washing_machine_area" must not bleed into an outdoor state.
                    macro = ""
            eff_macro = chs.get("macro_env") or ""
            if micro and macro:
                # Fix 2c: clamp soft micro updates against the effective macro.
                chs["micro_env"] = _clamp_micro_to_macro(eff_macro, micro)
            elif macro and existing_macro and macro == existing_macro:
                # Same macro domain, no new micro — clamp stale micro.
                chs["micro_env"] = _clamp_micro_to_macro(eff_macro, chs.get("micro_env") or "")
            # Note: if macro was blocked above (macro == ""), micro is also skipped.
            clause["relocation_applied"] = False
        chs["state_source_clause_id"] = cid

    # Fix 3: if gate accepted relocation but no applicable character reached the
    # inner branch (e.g. pure environment beat after all fallbacks), record a
    # distinct reason so QA metrics can distinguish "gate blocked" from
    # "accepted but no chars to move".
    if (
        not _any_relocation_applied
        and not target_chars
        and transition
        and movement_intent == "relocate"
        and gate_decision == "accepted_relocation"
    ):
        clause["relocation_applied"] = False
        clause["relocation_skipped_reason"] = "no_applicable_chars_in_scene"

    # Do not infer outfit changes from loose substring markers (e.g. "mette" appears
    # in many non-clothing Italian clauses). Costume stays bible signature_outfit unless
    # a future structured clothing-change pass extracts an explicit new garment phrase.

def compile_panels_from_ledger(
    clauses: list[dict],
    state: dict,
    chapter_number: int,
    style: str,
    bible: dict | None = None,
) -> list[dict]:
    """Compile deterministic panel intents from clause ledger."""
    # Keep Preludio optional (can be omitted as requested).
    filtered: list[dict] = []
    for c in clauses:
        txt = (c.get("clause_text") or "").strip()
        low = txt.lower()
        if low.startswith("preludio"):
            continue
        filtered.append(c)

    # Merge compatible narration units into longer panels to reduce over-fragmentation.
    units: list[dict] = []
    cur: dict | None = None
    for c in filtered:
        quoted = (c.get("quoted_text") or "").strip()
        chars = list(c.get("characters") or [])
        env_tags = list(c.get("environment_tags") or [])
        txt = (c.get("clause_text") or "").strip()
        if cur is None:
            cur = {
                "scene_id": c.get("scene_id"),
                "voice": c.get("voice") or "narration",
                "characters": chars,
                "environment_tags": env_tags,
                "location_hint": c.get("location_hint") or "",
                "source_start": c.get("source_start"),
                "source_end": c.get("source_end"),
                "texts": [txt],
                "quoted_text": quoted,
                "quote_speaker": c.get("quote_speaker") or "",
                "clause_ids": [c.get("clause_id")],
                "subject": c.get("subject"),
                "verb": c.get("verb"),
                "object": c.get("object"),
                "clauses": [c],
            }
            continue
        compatible = (
            not quoted
            and not (cur.get("quoted_text") or "").strip()
            and cur.get("scene_id") is not None
            and c.get("scene_id") is not None
            and cur.get("scene_id") == c.get("scene_id")
            and (cur.get("voice") or "narration") == (c.get("voice") or "narration")
            and set(cur.get("characters") or []) == set(chars)
            and set(cur.get("environment_tags") or []) == set(env_tags)
            and len(" ".join(cur.get("texts") or [])) + len(txt) <= 260
        )
        if compatible:
            cur["texts"].append(txt)
            cur["clause_ids"].append(c.get("clause_id"))
            cur["source_end"] = c.get("source_end")
            cur["clauses"].append(c)
            if not cur.get("location_hint"):
                cur["location_hint"] = c.get("location_hint") or ""
            if not cur.get("quote_speaker"):
                cur["quote_speaker"] = c.get("quote_speaker") or ""
        else:
            units.append(cur)
            cur = {
                "scene_id": c.get("scene_id"),
                "voice": c.get("voice") or "narration",
                "characters": chars,
                "environment_tags": env_tags,
                "location_hint": c.get("location_hint") or "",
                "source_start": c.get("source_start"),
                "source_end": c.get("source_end"),
                "texts": [txt],
                "quoted_text": quoted,
                "quote_speaker": c.get("quote_speaker") or "",
                "clause_ids": [c.get("clause_id")],
                "subject": c.get("subject"),
                "verb": c.get("verb"),
                "object": c.get("object"),
                "clauses": [c],
            }
    if cur is not None:
        units.append(cur)

    panels: list[dict] = []
    ppp = PANELS_PER_PAGE.get(style, 6)
    for i, u in enumerate(units, start=1):
        chars = list(u.get("characters") or [])
        voice = u.get("voice") or "narration"
        quoted = (u.get("quoted_text") or "").strip()
        unit_text = " ".join([t for t in (u.get("texts") or []) if t]).strip()
        # Clause-level strict mapping: if no character in clause and no direct quote speaker evidence, environment-only panel.
        if not chars and not quoted:
            chars_present: list[str] = []
        else:
            chars_present = chars
        for c in (u.get("clauses") or []):
            _update_state_from_clause(state, c, bible)

        env = state.get("environment", {}).get("current", "")
        location = (u.get("location_hint") or state.get("environment", {}).get("location") or "").strip()
        transition_events = [(_coerce_text(c.get("transition_event")).strip()) for c in (u.get("clauses") or []) if _coerce_text(c.get("transition_event")).strip()]
        view_only_present = any(bool(c.get("view_only_event")) for c in (u.get("clauses") or []))
        object_anchors = [(_coerce_text(c.get("object_anchor")).strip()) for c in (u.get("clauses") or []) if _coerce_text(c.get("object_anchor")).strip()]
        tracked_env_map = {}
        last_focus = ((state.get("narrative") or {}).get("last_focus_character") or "").strip()
        # Canonicalize every name through the bible alias map so that
        # nicknames collapse onto the canonical entry instead of producing
        # two parallel entries in the
        # tracked_env_map. Without this, downstream environment continuity
        # treats the same person as two distinct characters and the
        # per-panel attribution becomes inconsistent.
        _alias_map_local = _build_alias_to_primary_map(bible)
        def _canon_local(_n: str) -> str:
            return _alias_map_local.get(_name_key(_n), _n)
        raw_tracked = (
            chars_present
            + [x for c in (u.get("clauses") or []) for x in (c.get("characters") or [])]
            + ([last_focus] if last_focus else [])
        )
        tracked_chars = list(dict.fromkeys(_canon_local(c) for c in raw_tracked if c))
        # Drop tokens that the bible flags as object-like / non-people.
        tracked_chars = [c for c in tracked_chars if not _is_object_like_entity_name(c)]
        for ch in tracked_chars:
            chs = (state.get("characters") or {}).get(ch, {})
            tracked_env_map[ch] = {
                "macro_env": (chs.get("macro_env") or ""),
                "micro_env": (chs.get("micro_env") or ""),
                "state_source_clause_id": int(chs.get("state_source_clause_id") or 0),
                "last_transition_clause_id": int(chs.get("last_transition_clause_id") or 0),
            }
        continuity_windows = [c.get("continuity_window") for c in (u.get("clauses") or []) if isinstance(c.get("continuity_window"), dict)]
        colocation_applied = any(bool(c.get("interaction_colocation_applied")) for c in (u.get("clauses") or []))
        remote_exception = any(bool(c.get("interaction_remote_exception")) for c in (u.get("clauses") or []))
        question_identity_links = [c.get("question_identity_link") for c in (u.get("clauses") or []) if isinstance(c.get("question_identity_link"), dict)]
        flip_suppressed = any(bool((c.get("continuity_window") or {}).get("flip_suppressed")) for c in (u.get("clauses") or []))
        movement_intents = [(_coerce_text(c.get("movement_intent")).strip().lower()) for c in (u.get("clauses") or []) if _coerce_text(c.get("movement_intent")).strip()]
        movement_conflict = any(bool(c.get("movement_intent_conflict")) for c in (u.get("clauses") or []))
        relocation_applied = any(bool(c.get("relocation_applied")) for c in (u.get("clauses") or []))
        offscreen_panel = bool(not chars_present)
        viewpoint_mode = "offscreen_cutaway" if offscreen_panel else ("observe" if view_only_present else "onscreen_physical")
        continuity_reason = ""
        for c in (u.get("clauses") or []):
            cw = c.get("continuity_window") or {}
            if (cw.get("reason") or "") not in ("", "original"):
                continuity_reason = cw.get("reason") or ""
                break
        setting = " ".join([
            f"scene {u.get('scene_id')}",
            "inside" if "inside" in (u.get("environment_tags") or []) else "",
            "outside" if "outside" in (u.get("environment_tags") or []) else "",
        ]).strip()
        if location:
            setting = (setting + f". location={location}").strip()
        if env:
            setting = (setting + f". continuity_env={env}").strip()
        if transition_events:
            setting = (setting + f". transition={transition_events[-1]}").strip()
        if view_only_present:
            setting = (setting + ". view_only_no_relocation").strip()
        if object_anchors:
            setting = (setting + f". object_anchor={object_anchors[-1]}").strip()
        if not setting:
            setting = "same location continuity"
        if colocation_applied:
            setting = (setting + ". interaction_colocation_applied").strip()
        if remote_exception:
            setting = (setting + ". interaction_remote_exception").strip()
        if flip_suppressed:
            setting = (setting + ". adjacent_context_flip_suppressed").strip()
        if view_only_present and chars_present:
            macros = [m.get("macro_env") for m in tracked_env_map.values() if (m.get("macro_env") or "").strip()]
            micros = [m.get("micro_env") for m in tracked_env_map.values() if (m.get("micro_env") or "").strip()]
            if macros:
                setting = (setting + f". viewpoint_macro_env={macros[0]}").strip()
            if micros:
                setting = (setting + f". viewpoint_micro_env={micros[0]}").strip()
        if chars_present:
            macros = [m.get("macro_env") for m in tracked_env_map.values() if (m.get("macro_env") or "").strip()]
            micros = [m.get("micro_env") for m in tracked_env_map.values() if (m.get("micro_env") or "").strip()]
            if macros and not any(x in setting.lower() for x in ("inside", "outside")):
                setting = f"{setting}. tracked_macro_env={macros[0]}".strip(". ")
            if micros and "location=" not in setting.lower():
                setting = f"{setting}. tracked_micro_env={micros[0]}".strip(". ")

        outfit_override = {}
        character_states = {}
        for ch in chars_present:
            chs = (state.get("characters") or {}).get(ch, {})
            if chs.get("outfit"):
                outfit_override[ch] = chs["outfit"]
            if chs.get("form"):
                character_states[ch] = chs["form"]

        dialog = []
        if quoted:
            speaker = (u.get("quote_speaker") or "").strip()
            if not speaker:
                speaker = chars_present[0] if len(chars_present) == 1 else ("Narrator" if voice == "narration" else "Unknown")
            if speaker and speaker not in ("Narrator", "Unknown") and speaker not in chars_present:
                chars_present = [speaker] + chars_present
                chs = (state.get("characters") or {}).get(speaker, {})
                if chs.get("outfit"):
                    outfit_override[speaker] = chs["outfit"]
                if chs.get("form"):
                    character_states[speaker] = chs["form"]
            dialog.append(
                {
                    "character": speaker,
                    "type": "thought" if voice == "thought" else ("narration" if speaker == "Narrator" else "speech"),
                    "text": quoted,
                }
            )
        caption = None
        context_has_verb_llm = False
        context_source = "local"
        if voice == "narration" and not dialog:
            context_candidates = []
            for c in (u.get("clauses") or []):
                cs = _coerce_text(c.get("context_slice")).strip()
                if cs:
                    context_candidates.append((cs, bool(c.get("context_has_verb"))))
                if c.get("context_detection_source") == "llm":
                    context_source = "llm"
                    context_has_verb_llm = context_has_verb_llm or bool(c.get("context_has_verb_llm"))
            if context_candidates:
                with_verb = [x[0] for x in context_candidates if x[1]]
                caption = _local_context_slice_for_caption(with_verb[0] if with_verb else context_candidates[0][0])
            else:
                caption = _local_context_slice_for_caption(unit_text)

        action = (
            f"subject={u.get('subject') or 'Narrator'}; "
            f"object={u.get('object') or 'scene'}. "
            f"Render exact sentence moment: {unit_text}"
        )
        if transition_events:
            action += f" Explicit transition event: {transition_events[-1]}."
        elif view_only_present:
            action += " View-only beat through window; character location does not change."
        if not chars_present:
            action += " Environment-only panel; no visible characters."

        panel = {
            "panel_id": f"ch{chapter_number:02d}_p{i:03d}",
            "page": ((i - 1) // ppp) + 1,
            "position_on_page": ((i - 1) % ppp) + 1,
            "layout_importance": "normal",
            "shot_type": "MS" if chars_present else "LS",
            "characters_present": chars_present,
            "character_states": character_states,
            "outfit_override": outfit_override,
            "setting": setting,
            "environment_state": env or setting,
            "action": action,
            "emotion_dominant": "neutral",
            "emotion_transition": "",
            "camera_notes": "clause-locked deterministic framing",
            "dialog": dialog,
            "sfx": [],
            "caption": caption,
            "context_slice": caption or "",
            "context_has_verb_llm": context_has_verb_llm,
            "context_detection_source": context_source,
            "character_environment_map": tracked_env_map,
            "environment_transition_reason": continuity_reason or ("transition_event" if transition_events else ("view_only_event" if view_only_present else "continuity_persistence")),
            "environment_evidence_window": continuity_windows[:3],
            "interaction_colocation_applied": colocation_applied,
            "interaction_remote_exception": remote_exception,
            "adjacent_context_flip_suppressed": flip_suppressed,
            "question_identity_links": question_identity_links[:3],
            "movement_intent": movement_intents[0] if movement_intents else "neutral",
            "movement_intent_conflict": movement_conflict,
            "relocation_applied": relocation_applied,
            "viewpoint_mode": viewpoint_mode,
            "offscreen_environment_panel": offscreen_panel,
            "source_clause_ids": [x for x in (u.get("clause_ids") or []) if x is not None],
            "source_scene_id": u.get("scene_id"),
            "source_start": u.get("source_start"),
            "source_end": u.get("source_end"),
            "_source_excerpt": unit_text[:500],
        }
        panels.append(panel)
    return panels


async def emit_llm_prompts_from_compiled_panels(
    panels: list[dict],
    openai_api_key: str,
    book_language: str,
    model: str = "gpt-4o-mini",
) -> list[dict]:
    """
    Constrained LLM pass: may refine only cinematic fields (shot/layout/action/camera/emotion),
    never cast/dialog/state.
    """
    if not panels or not openai_api_key:
        return panels
    batch_size = 14
    refined = [dict(p) for p in panels]
    for b in range(0, len(refined), batch_size):
        chunk = refined[b:b + batch_size]
        payload = [
            {
                "panel_id": p.get("panel_id"),
                "layout_importance": p.get("layout_importance"),
                "shot_type": p.get("shot_type"),
                "setting": p.get("setting"),
                "action": p.get("action"),
                "emotion_dominant": p.get("emotion_dominant"),
                "camera_notes": p.get("camera_notes"),
                "characters_present": p.get("characters_present"),
                "dialog": p.get("dialog"),
            }
            for p in chunk
        ]
        system = (
            "You refine storyboard cinematic clarity only. "
            "Do NOT change characters_present, dialog text, source_scene_id, or source_clause_ids. "
            "Never invent clothing, colors, or garments for characters: do not add sweaters, jackets, "
            "pants colors, etc. unless they already appear in the provided action/setting lines. "
            "Do not contradict outfit_override or character wardrobe implied by the panel payload. "
            "Return JSON object: {\"panels\":[...]} containing same panel_id values."
        )
        user = (
            f"Book language={book_language}. Improve action/camera for readability while preserving deterministic cast.\n"
            f"Panels JSON:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            parsed = await chat_json_any(
                openai_api_key=openai_api_key,
                system=system,
                user=user,
                model=model,
                timeout_s=120,
                max_attempts=6,
                temperature=0.1,
                max_output_tokens=2800,
                error_context="panel-cinematic-refine",
            )
            incoming = {p.get("panel_id"): p for p in (parsed.get("panels") or []) if p.get("panel_id")}
            for i, p in enumerate(chunk):
                newp = incoming.get(p.get("panel_id"))
                if not newp:
                    continue
                # Merge allowed cinematic fields only.
                for k in ("layout_importance", "shot_type", "setting", "action", "emotion_dominant", "emotion_transition", "camera_notes"):
                    if newp.get(k):
                        refined[b + i][k] = newp[k]
        except Exception:
            # Deterministic compile remains authoritative on failures.
            continue
    return refined


async def critique_panel_plans_against_bible_llm(
    panels: list[dict],
    source_text: str,
    bible: dict | None,
    openai_api_key: str,
    book_language: str,
    model: str = "gpt-4o-mini",
) -> list[dict]:
    """
    Optional batched LLM pass: catch invented wardrobe / micro-setting drift in action lines
    against the character bible. Bounded batches (~few cents on gpt-4o-mini at chapter scale).
    Disable with MANGA_PLAN_CRITIQUE=0. Cap batches with MANGA_PLAN_CRITIQUE_MAX_BATCHES (default 48).
    """
    if not panels or not openai_api_key or not bible:
        return panels
    if (os.getenv("MANGA_PLAN_CRITIQUE") or "1").strip().lower() in ("0", "false", "off", "no"):
        return panels
    max_batches = max(1, int(os.getenv("MANGA_PLAN_CRITIQUE_MAX_BATCHES") or "48"))
    alias_map = _build_alias_to_primary_map(bible)
    canon_outfits: dict[str, str] = {}
    for name, meta in (bible.get("characters") or {}).items():
        o = ((meta or {}).get("signature_outfit") or "").strip()
        if o:
            canon_outfits[name] = o

    out = [dict(p) for p in panels]
    batch_size = 8
    batches_done = 0
    for b in range(0, len(out), batch_size):
        if batches_done >= max_batches:
            break
        chunk = out[b : b + batch_size]
        payload = []
        for p in chunk:
            pid = p.get("panel_id")
            pres = [alias_map.get(_name_key(str(x)), str(x)) for x in (p.get("characters_present") or [])]
            outfits = {}
            for ch in pres:
                if ch in canon_outfits:
                    outfits[ch] = canon_outfits[ch]
            payload.append(
                {
                    "panel_id": pid,
                    "characters_present": pres,
                    "canonical_outfits": outfits,
                    "action": (_coerce_text(p.get("action")) or "")[:520],
                    "setting": (_coerce_text(p.get("setting")) or "")[:320],
                }
            )
        system = (
            "You verify manga panel PLAN text against the locked character outfits. "
            "Each item includes canonical_outfits from the bible — those garments are authoritative. "
            "If action or setting introduces DIFFERENT specific clothing (colors, sweater type, jacket) "
            "not supported by canonical_outfits or the quoted clause meaning, rewrite ONLY the action string "
            "to remove the contradiction while keeping the same story beat (camera, motion, emotion). "
            "If already consistent, return the same action. "
            "Never add new characters. Never change panel_id. "
            "Return JSON {\"patches\":[{\"panel_id\":string,\"action\":string}]}, one entry per panel_id in input."
        )
        user = json.dumps(
            {
                "book_language": book_language,
                "source_excerpt": (source_text or "")[:3500],
                "panels": payload,
            },
            ensure_ascii=False,
        )
        try:
            parsed = await chat_json_any(
                openai_api_key=openai_api_key,
                system=system,
                user=user,
                model=model,
                timeout_s=120,
                max_attempts=6,
                temperature=0.05,
                max_output_tokens=1800,
                error_context="panel-plan-bible-critique",
            )
            by_id = {x.get("panel_id"): x for x in (parsed.get("patches") or []) if x.get("panel_id")}
            for i, p in enumerate(chunk):
                pid = p.get("panel_id")
                upd = by_id.get(pid)
                if not upd:
                    continue
                new_act = _coerce_text(upd.get("action")).strip()
                if new_act:
                    out[b + i]["action"] = new_act
                    out[b + i]["plan_critique_applied"] = True
        except Exception:
            continue
        batches_done += 1
    return out


async def enrich_clauses_with_context_llm(
    clauses: list[dict],
    openai_api_key: str,
    bible: dict | None = None,
    model: str = "gpt-4o-mini",
) -> list[dict]:
    """
    Contextual enrichment pass (previous 4 sentences):
    - speaker attribution for quoted speech
    - voice refinement
    - location hint refinement
    - multilingual verb detection and context-window slice extraction
    Keeps deterministic parse fields as base and only patches ambiguous entries.
    """
    if not clauses or not openai_api_key:
        return clauses

    alias_map = _build_alias_to_primary_map(bible)
    known_names = sorted((bible or {}).get("characters", {}).keys())
    enriched = [dict(c) for c in clauses]
    candidates = []
    for i, c in enumerate(enriched):
        if not _coerce_text(c.get("clause_text")).strip():
            continue
        has_quote = bool((c.get("quoted_text") or "").strip())
        needs_speaker = has_quote and not (c.get("quote_speaker") or "").strip()
        needs_loc = not (c.get("location_hint") or "").strip()
        needs_context = (c.get("voice") or "narration") == "narration" and not has_quote
        if needs_speaker or needs_loc or needs_context:
            candidates.append(i)
    if not candidates:
        return enriched

    # Credit-safe cap.
    candidates = candidates[:140]
    batch_size = 24
    for b in range(0, len(candidates), batch_size):
        idxs = candidates[b:b + batch_size]
        payload = []
        for i in idxs:
            cur = enriched[i]
            prev = enriched[max(0, i - 4):i]
            payload.append(
                {
                    "clause_id": cur.get("clause_id"),
                    "prev_context": [p.get("sentence_text", "") or p.get("clause_text", "") for p in prev],
                    "current_sentence": cur.get("sentence_text", ""),
                    "current_clause": cur.get("clause_text", ""),
                    "current_voice": cur.get("voice", ""),
                    "quoted_text": cur.get("quoted_text", ""),
                    "current_location_hint": cur.get("location_hint", ""),
                    "current_context_slice": cur.get("context_slice", ""),
                }
            )
        system = (
            "You perform strict local narrative analysis for manga planning. "
            "For each item, use previous 4 clauses + current clause to infer: "
            "voice (narration/speech/thought), quote_speaker, location_hint, verb list, and best context slice. "
            "Context slice rule: for the current clause, choose text up to the first comma that still contains a verb; "
            "if that part has no verb, include additional comma segments until a verb is present; "
            "if no comma, use the sentence span before '.' or ';'. "
            "Verb detection must be grammatical and semantic (do NOT output nouns/adjectives as verbs). "
            "Never invent new characters. quote_speaker must be one of known characters or empty string. "
            "location_hint must be one of: bedroom, house_room, house_interior, school_interior, city_exterior, empty. "
            "Return JSON object {\"items\":[...]} with fields: "
            "clause_id, voice, quote_speaker, location_hint, verbs, best_context_slice, has_verb_before_first_comma, confidence."
        )
        user = json.dumps(
            {
                "known_characters": known_names,
                "items": payload,
            },
            ensure_ascii=False,
        )
        try:
            parsed = await chat_json_any(
                openai_api_key=openai_api_key,
                system=system,
                user=user,
                model=model,
                timeout_s=90,
                max_attempts=6,
                temperature=0.0,
                max_output_tokens=1700,
                error_context="clause-context-enrichment",
            )
            by_id = {
                int(x.get("clause_id")): x
                for x in (parsed.get("items") or [])
                if str(x.get("clause_id", "")).isdigit()
            }
            for i in idxs:
                c = enriched[i]
                cid = int(c.get("clause_id") or 0)
                upd = by_id.get(cid)
                if not upd:
                    continue
                conf = float(upd.get("confidence") or 0.0)
                # Context/verbs may still be useful with lower confidence than speaker changes.
                conf_ok_soft = conf >= 0.62
                conf_ok_strict = conf >= 0.72
                new_voice = (upd.get("voice") or "").strip().lower()
                if conf_ok_soft and new_voice in {"narration", "speech", "thought"}:
                    c["voice"] = new_voice
                sp = (upd.get("quote_speaker") or "").strip()
                if conf_ok_strict and sp:
                    canon = alias_map.get(_name_key(sp), sp)
                    if canon in known_names:
                        c["quote_speaker"] = canon
                        chars = list(c.get("characters") or [])
                        if canon not in chars:
                            c["characters"] = [canon] + chars
                loc = (upd.get("location_hint") or "").strip()
                if (
                    conf_ok_soft
                    and loc in {"bedroom", "house_room", "house_interior", "school_interior", "city_exterior"}
                    and not c.get("ledger_locked")
                ):
                    c["location_hint"] = loc
                if conf_ok_soft:
                    verbs_raw = upd.get("verbs")
                    if isinstance(verbs_raw, list):
                        verbs = [str(v).strip().lower() for v in verbs_raw if str(v).strip()]
                    elif isinstance(verbs_raw, str):
                        verbs = [v.strip().lower() for v in verbs_raw.split(",") if v.strip()]
                    else:
                        verbs = []
                    if verbs:
                        c["verb_list"] = verbs[:8]
                    best_slice = _coerce_text(upd.get("best_context_slice")).strip()
                    if best_slice:
                        c["context_slice"] = best_slice
                    has_v_field = upd.get("has_verb_before_first_comma")
                    has_v = bool(has_v_field) if isinstance(has_v_field, bool) else bool(c.get("verb_list"))
                    c["context_has_verb"] = has_v
                    c["context_has_verb_llm"] = has_v
                    c["context_detection_source"] = "llm"
        except Exception:
            continue
    return enriched


async def enrich_clauses_with_location_transitions_llm(
    clauses: list[dict],
    openai_api_key: str,
    model: str = "gpt-4o-mini",
) -> list[dict]:
    """
    Focused LLM pass for location/transition extraction.
    Returns bounded updates with deterministic local fallback.
    """
    if not clauses:
        return clauses

    enriched = [dict(c) for c in clauses]
    for c in enriched:
        if c.get("ledger_locked"):
            continue
        txt = _coerce_text(c.get("clause_text")).strip()
        if not txt:
            continue
        if not _coerce_text(c.get("movement_intent")).strip():
            mv, mv_conf = _classify_movement_intent_local(txt)
            c["movement_intent"] = mv
            c["movement_intent_confidence"] = mv_conf
            c["movement_intent_source"] = "local"
        if not c.get("transition_event"):
            c["transition_event"] = _detect_transition_event_local(txt)
        if not c.get("object_anchor"):
            c["object_anchor"] = _detect_object_anchor_local(txt)
        if c.get("view_only_event") is None:
            c["view_only_event"] = _detect_view_only_event_local(txt)
        if not c.get("micro_env"):
            c["micro_env"] = (c.get("object_anchor") or c.get("location_hint") or "").strip()
        if not c.get("macro_env"):
            tags = list(c.get("environment_tags") or [])
            if "inside" in tags and "outside" not in tags:
                c["macro_env"] = "inside"
            elif "outside" in tags and "inside" not in tags:
                c["macro_env"] = "outside"
        c.setdefault("location_detection_source", "local")

    if not openai_api_key:
        return enriched

    candidates = [
        i for i, c in enumerate(enriched)
        if _coerce_text(c.get("clause_text")).strip()
        and not c.get("ledger_locked")
        and (
            not (c.get("location_hint") or "").strip()
            or not (c.get("transition_event") or "").strip()
            or not (c.get("object_anchor") or "").strip()
            or bool(c.get("view_only_event"))
            or not _coerce_text(c.get("movement_intent")).strip()
        )
    ][:120]
    if not candidates:
        return enriched

    batch_size = 20
    for b in range(0, len(candidates), batch_size):
        idxs = candidates[b:b + batch_size]
        payload = []
        for i in idxs:
            cur = enriched[i]
            prev = enriched[max(0, i - 4):i]
            payload.append(
                {
                    "clause_id": cur.get("clause_id"),
                    "prev_context": [p.get("clause_text", "") for p in prev],
                    "current_clause": cur.get("clause_text", ""),
                    "current_location_hint": cur.get("location_hint", ""),
                    "current_movement_intent": cur.get("movement_intent", ""),
                }
            )
        system = (
            "You extract narrative location continuity signals for manga planning. "
            "For each item return: location_hint, macro_env, micro_env, transition_event, view_only_event, object_anchor, movement_intent, confidence. "
            "location_hint must be one of bedroom, house_room, house_interior, school_interior, city_exterior, empty. "
            "macro_env must be inside, outside, or empty. "
            "transition_event must be one of exit_to_outside, enter_inside, exit, enter, empty. "
            "view_only_event is true when character looks through window/outside without relocating. "
            "movement_intent must be one of relocate, observe, neutral. "
            "object_anchor examples: washing_machine_area, window_area, doorway. "
            "Never invent events not grounded in the clause text."
        )
        user = json.dumps({"items": payload}, ensure_ascii=False)
        try:
            parsed = await chat_json_any(
                openai_api_key=openai_api_key,
                system=system,
                user=user,
                model=model,
                timeout_s=90,
                max_attempts=6,
                temperature=0.0,
                max_output_tokens=1400,
                error_context="clause-location-transition-enrichment",
            )
            by_id = {
                int(x.get("clause_id")): x
                for x in (parsed.get("items") or [])
                if str(x.get("clause_id", "")).isdigit()
            }
            for i in idxs:
                c = enriched[i]
                upd = by_id.get(int(c.get("clause_id") or 0))
                if not upd:
                    continue
                if c.get("ledger_locked"):
                    continue
                conf = float(upd.get("confidence") or 0.0)
                if conf < 0.66:
                    continue

                # Local-evidence guard. The LLM frequently hallucinates
                # macro_env / transition_event on clauses whose raw text
                # has no such cue (e.g. bedroom-scene thoughts getting
                # stamped macro=outside). Before accepting the LLM's
                # overrides we compare against the clause's own text:
                #   - if the clause text contains NO outdoor cue, reject
                #     an LLM "outside" macro / exit transition;
                #   - if the clause text contains NO indoor/entry cue,
                #     reject an LLM "inside" enter transition.
                _clause_txt = _coerce_text(c.get("clause_text")).strip()
                _local_tx = _detect_transition_event_local(_clause_txt)
                _low = _clause_txt.lower()
                _has_outdoor_raw = any(k in (" " + _low) for k in _PRISTINE_OUTDOOR_CUES)
                _has_indoor_raw = any(
                    k in (" " + _low) for k in (_PRISTINE_SCHOOL_CUES + _PRISTINE_INDOOR_CUES)
                )
                _deterministic_loc = (c.get("location_hint") or "").strip().lower()
                _deterministic_macro = (c.get("macro_env") or "").strip().lower()

                loc = (upd.get("location_hint") or "").strip()
                if loc in {"bedroom", "house_room", "house_interior", "school_interior", "city_exterior"}:
                    # Don't let the LLM flip an indoor micro to city_exterior
                    # if the deterministic pipeline already placed this clause
                    # indoors (e.g. "bedroom" from a "letto" keyword).
                    if (
                        loc == "city_exterior"
                        and _deterministic_loc in (_INSIDE_MICROS | _INDOOR_ANCHOR_MICROS)
                        and not _has_outdoor_raw
                    ):
                        c["location_hint_llm_rejected"] = {
                            "llm": loc, "kept": _deterministic_loc,
                            "reason": "no_outdoor_raw_evidence",
                        }
                    else:
                        c["location_hint"] = loc

                macro = (upd.get("macro_env") or "").strip()
                if macro in {"inside", "outside"}:
                    accept = True
                    if macro == "outside" and not _has_outdoor_raw:
                        # LLM says outside but the text has no outdoor cue.
                        # Only accept if the deterministic pass already agreed
                        # (macro=outside) OR the location_hint is outdoor.
                        if _deterministic_macro != "outside" and (
                            _deterministic_loc not in _OUTSIDE_MICROS
                        ):
                            accept = False
                    if macro == "inside" and not _has_indoor_raw:
                        if _deterministic_macro != "inside" and (
                            _deterministic_loc not in (_INSIDE_MICROS | _INDOOR_ANCHOR_MICROS)
                        ):
                            # Soft acceptance: if the LLM disagrees but we
                            # have no indoor raw evidence, only accept when
                            # the deterministic pipeline is also silent
                            # (macro=""). Otherwise keep the deterministic.
                            if _deterministic_macro:
                                accept = False
                    if accept:
                        c["macro_env"] = macro
                    else:
                        c["macro_env_llm_rejected"] = {
                            "llm": macro, "kept": _deterministic_macro,
                            "reason": "no_local_raw_evidence",
                        }

                micro = (upd.get("micro_env") or "").strip()
                if micro:
                    c["micro_env"] = micro
                tr = (upd.get("transition_event") or "").strip()
                if tr in {"exit_to_outside", "enter_inside", "exit", "enter"}:
                    # Transition-event local-evidence guard. Only accept
                    # the LLM transition if the clause text itself contains
                    # a recognisable transition verb; otherwise keep whatever
                    # the deterministic detector found (or empty).
                    if _local_tx:
                        # Deterministic pass recognized a transition — prefer
                        # the LLM's specific tag only when it agrees in domain.
                        if (
                            _local_tx in ("exit_to_outside", "exit")
                            and tr in ("exit_to_outside", "exit")
                        ) or (
                            _local_tx in ("enter_inside", "enter")
                            and tr in ("enter_inside", "enter")
                        ):
                            c["transition_event"] = tr
                        else:
                            c["transition_event"] = _local_tx
                            c["transition_event_llm_rejected"] = {
                                "llm": tr, "kept": _local_tx,
                                "reason": "domain_mismatch_with_local",
                            }
                    else:
                        # No deterministic transition → LLM must not invent one.
                        c["transition_event_llm_rejected"] = {
                            "llm": tr, "kept": "",
                            "reason": "no_local_textual_evidence",
                        }
                if isinstance(upd.get("view_only_event"), bool):
                    c["view_only_event"] = bool(upd.get("view_only_event"))
                obj = (upd.get("object_anchor") or "").strip()
                if obj:
                    c["object_anchor"] = obj
                mv = (upd.get("movement_intent") or "").strip().lower()
                if mv in {"relocate", "observe", "neutral"}:
                    c["movement_intent"] = mv
                    c["movement_intent_source"] = "llm"
                    c["movement_intent_confidence"] = conf
                c["location_detection_source"] = "llm"
        except Exception:
            continue
    return enriched


def _compress_narrator_context_windows(panels: list[dict]) -> list[dict]:
    """
    Reduce narrator-heavy context windows:
    - keep context text only when concise (<= CONTEXT_WINDOW_MAX_CHARS)
    - use first-comma-with-verb slicing strategy for context text
    """
    has_llm_context_meta = any((x.get("context_detection_source") or "").strip().lower() == "llm" for x in panels)
    for p in panels:
        ds = list(p.get("dialog") or [])
        cap_src = _coerce_text(p.get("context_slice") or p.get("caption")).strip()
        cap = _local_context_slice_for_caption(cap_src) if cap_src else ""
        detection_source = (p.get("context_detection_source") or "local").strip().lower()
        has_verb_llm = bool(p.get("context_has_verb_llm"))
        if cap:
            verb_gate_ok = (
                (detection_source == "llm" and has_verb_llm)
                or (not has_llm_context_meta and _context_contains_probable_verb(cap))
            )
            if (
                len(cap) <= CONTEXT_WINDOW_MAX_CHARS
                and verb_gate_ok
                and len(cap.split()) >= 3
            ):
                p["caption"] = cap
            else:
                p["caption"] = ""
        else:
            p["caption"] = ""

        # Keep only concise narrator context dialog; never force into character speech.
        new_ds = []
        for d in ds:
            sp = (d.get("character") or "").strip().lower()
            txt = _coerce_text(d.get("text")).strip()
            if not txt:
                continue
            if sp == "narrator":
                txt2 = _local_context_slice_for_caption(txt)
                verb_gate_ok = (
                    (detection_source == "llm" and has_verb_llm)
                    or (not has_llm_context_meta and _context_contains_probable_verb(txt2))
                )
                if (
                    len(txt2) <= CONTEXT_WINDOW_MAX_CHARS
                    and verb_gate_ok
                    and len(txt2.split()) >= 3
                ):
                    d["text"] = txt2
                    new_ds.append(d)
                continue
            new_ds.append(d)
        p["dialog"] = new_ds
    return panels


def _enforce_character_environment_continuity(panels: list[dict]) -> list[dict]:
    """
    Deterministic no-jump guardrails:
    - no inside/outside flip without transition cues
    - view-only beats do not relocate character
    - speaking character panel setting follows tracked character environment
    """
    transition_cues = ("exit_to_outside", "enter_inside", "transition", "door", "usc", "entr", "open")
    for i, p in enumerate(panels):
        env_map = p.get("character_environment_map") or {}
        speakers = [
            (d.get("character") or "").strip()
            for d in (p.get("dialog") or [])
            if (d.get("character") or "").strip() and (d.get("character") or "").strip().lower() not in {"narrator", "unknown"}
        ]
        if speakers:
            sp = speakers[0]
            tr = env_map.get(sp) or {}
            macro = (tr.get("macro_env") or "").strip().lower()
            micro = (tr.get("micro_env") or "").strip()
            setting = _coerce_text(p.get("setting")).strip()
            if macro and macro not in setting.lower():
                p["setting"] = (setting + f". speaker_macro_env={macro}").strip(". ")
            if micro and "location=" not in setting.lower() and "tracked_micro_env=" not in setting.lower():
                p["setting"] = (_coerce_text(p.get("setting")).strip() + f". tracked_micro_env={micro}").strip(". ")

        if i == 0:
            continue
        prev = panels[i - 1]
        prev_set = f"{_coerce_text(prev.get('setting')).lower()} {_coerce_text(prev.get('action')).lower()}"
        cur_set = f"{_coerce_text(p.get('setting')).lower()} {_coerce_text(p.get('action')).lower()}"
        prev_inside = "inside" in prev_set
        prev_outside = "outside" in prev_set
        cur_inside = "inside" in cur_set
        cur_outside = "outside" in cur_set
        flipped = (prev_inside and cur_outside) or (prev_outside and cur_inside)
        if flipped and not any(c in cur_set for c in transition_cues):
            p["action"] = (_coerce_text(p.get("action")).rstrip(". ") + ". Keep same environment continuity; no relocation without explicit transition.").strip()
            # keep prior coarse env cue when jump is illegal
            if prev_inside and "inside" not in _coerce_text(p.get("setting")).lower():
                p["setting"] = (_coerce_text(p.get("setting")).strip() + ". inside continuity").strip(". ")
            if prev_outside and "outside" not in _coerce_text(p.get("setting")).lower():
                p["setting"] = (_coerce_text(p.get("setting")).strip() + ". outside continuity").strip(". ")
    return panels


def _enforce_local_context_window_on_panels(
    panels: list[dict],
    radius: int = 2,
) -> list[dict]:
    """Suppress isolated environment flips using nearby panel evidence."""
    if not panels:
        return panels

    def _panel_macro(p: dict) -> str:
        blob = f"{_coerce_text(p.get('setting')).lower()} {_coerce_text(p.get('action')).lower()}"
        if "inside" in blob:
            return "inside"
        if "outside" in blob:
            return "outside"
        return ""

    out = [dict(p) for p in panels]
    for i, p in enumerate(out):
        cur_macro = _panel_macro(p)
        if not cur_macro:
            continue
        transition_blob = f"{_coerce_text(p.get('setting')).lower()} {_coerce_text(p.get('action')).lower()} {_coerce_text(p.get('environment_transition_reason')).lower()}"
        if any(k in transition_blob for k in ("transition=", "exit_to_outside", "enter_inside", "explicit transition")):
            continue
        lo = max(0, i - radius)
        hi = min(len(out), i + radius + 1)
        neighbors = [_panel_macro(out[j]) for j in range(lo, hi) if j != i]
        neighbors = [x for x in neighbors if x]
        if len(neighbors) < 2:
            continue
        majority = Counter(neighbors).most_common(1)[0][0]
        if majority and majority != cur_macro and neighbors.count(cur_macro) <= 1:
            if majority not in _coerce_text(p.get("setting")).lower():
                p["setting"] = (_coerce_text(p.get("setting")).strip() + f". {majority} continuity").strip(". ")
            p["adjacent_context_flip_suppressed"] = True
            p["environment_transition_reason"] = "adjacent_context_suppression"
            p["environment_evidence_window"] = (p.get("environment_evidence_window") or []) + [
                {"window_radius": radius, "majority_macro": majority, "suppressed_macro": cur_macro}
            ]
            out[i] = p
    return out


def _reindex_panel_sequence(panels: list[dict]) -> list[dict]:
    """Keep panel IDs/pages monotonic after deterministic splits."""
    for idx, p in enumerate(panels, start=1):
        chapter_num = p.get("panel_id", "ch01_p001")[2:4]
        if not str(chapter_num).isdigit():
            chapter_num = "01"
        p["panel_id"] = f"ch{int(chapter_num):02d}_p{idx:03d}"
        p["position_on_page"] = ((idx - 1) % PANELS_PER_PAGE["manga"]) + 1
        p["page"] = ((idx - 1) // PANELS_PER_PAGE["manga"]) + 1
    return panels


def _is_short_sensory_realization_group(
    *,
    quote_text: str,
    source_excerpt: str,
) -> bool:
    """Generic sensory/clue beat: a short realization following smell/notice evidence."""
    quote = _coerce_text(quote_text).strip()
    if not quote or len(quote) > 80:
        return False
    if len(re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9']+", quote)) > 7:
        return False
    blob = _coerce_text(source_excerpt).lower()
    sensory_terms = (
        "odore", "odour", "odor", "smell", "scent", "annus", "fiut",
        "sentì", "senti", "percepì", "percepi", "noticed", "notò", "noto",
        "realizz", "identific", "riconobbe", "recogn",
    )
    clue_terms = (
        "metal", "metallic", "ferro", "chimic", "chemical", "clue", "traccia",
        "segno", "liquido", "gas", "fumo", "smoke", "ash", "cenere",
        "sapore", "taste", "brivido", "aura",
    )
    return any(term in blob for term in sensory_terms) and any(term in blob for term in clue_terms)


def _split_overmerged_dialogue_beats(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """
    A panel should not carry two distant spoken/thought beats. This catches
    cases like an offscreen door warning being merged with a later unrelated
    thought several sentences later.
    """
    if not panels or not source_text:
        return panels
    quote_records = _source_quote_records(source_text, bible)
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible or {}).get("characters", {}).keys())
    out: list[dict] = []

    def _canon(name: str) -> str:
        raw = _coerce_text(name).strip()
        if not raw:
            return ""
        if raw.lower() in ("narrator", "unknown"):
            return raw.title()
        return alias_map.get(_name_key(raw), raw)

    def _best_record(norm: str, panel_pos: int) -> dict | None:
        recs = quote_records.get(norm) or []
        recs = [r for r in recs if (r.get("type") or "").strip().lower() in SPOKEN_DIALOG_TYPES]
        if not recs:
            return None
        if panel_pos < 0:
            return recs[0]
        return min(recs, key=lambda r: abs(int(r.get("pos") or 0) - panel_pos))

    for p in panels:
        dialogs = list(p.get("dialog") or [])
        if len(dialogs) <= 1:
            out.append(p)
            continue
        panel_pos = _panel_context_source_pos(p, source_text)
        items: list[dict] = []
        for order, d in enumerate(dialogs):
            txt = _coerce_text(d.get("text")).strip()
            norm = _normalize_dialog_text(txt)
            if not norm:
                continue
            rec = _best_record(norm, panel_pos)
            if rec is None and (d.get("type") or "speech").lower() == "narration":
                continue
            d2 = dict(d)
            pos = panel_pos + order
            end = pos
            if rec:
                pos = int(rec.get("pos") or pos)
                end = int(rec.get("end") or pos)
                d2["text"] = rec.get("text") or txt
                if rec.get("speaker"):
                    d2["character"] = _canon(rec.get("speaker") or "")
                rtype = (rec.get("type") or "").strip().lower()
                if rtype in SPOKEN_DIALOG_TYPES:
                    d2["type"] = rtype
            else:
                d2["character"] = _canon(d2.get("character") or "")
            items.append({"dialog": d2, "pos": pos, "end": end})
        if len(items) <= 1:
            p["dialog"] = [x["dialog"] for x in items]
            out.append(p)
            continue

        items.sort(key=lambda x: x["pos"])
        groups: list[list[dict]] = []
        for item in items:
            if not groups:
                groups.append([item])
                continue
            prev = groups[-1][-1]
            prev_sp = _canon(prev["dialog"].get("character") or "").lower()
            cur_sp = _canon(item["dialog"].get("character") or "").lower()
            close = abs(int(item["pos"]) - int(prev["pos"])) <= 240
            if close and prev_sp == cur_sp:
                groups[-1].append(item)
            else:
                groups.append([item])

        if len(groups) <= 1:
            p["dialog"] = [x["dialog"] for x in items]
            out.append(p)
            continue

        for g_idx, group in enumerate(groups):
            np = dict(p)
            np["dialog"] = [x["dialog"] for x in group]
            if g_idx > 0:
                np["caption"] = ""
            start = min(int(x["pos"]) for x in group)
            end = max(int(x["end"]) for x in group)
            np["source_start"] = start
            np["source_end"] = end
            np["_source_excerpt"] = source_text[max(0, start - 180):min(len(source_text), end + 260)]
            visible_speakers = [
                _canon(x["dialog"].get("character") or "")
                for x in group
                if _canon(x["dialog"].get("character") or "")
                and _canon(x["dialog"].get("character") or "").lower() not in ("narrator", "unknown")
                and not _is_offscreen_speaker(_canon(x["dialog"].get("character") or ""))
            ]
            visible_speakers = [x for x in visible_speakers if not known or x in known]
            if visible_speakers:
                np["characters_present"] = list(dict.fromkeys(visible_speakers))
            quote_text = " / ".join(_coerce_text(x["dialog"].get("text")).strip() for x in group)
            speaker_text = ", ".join(visible_speakers) if visible_speakers else "offscreen voice"
            action = _coerce_text(np.get("action")).strip()
            if _is_short_sensory_realization_group(
                quote_text=quote_text,
                source_excerpt=source_text[max(0, start - 220):end],
            ):
                action = (
                    f"Separate close-up beat: {speaker_text} senses, notices, or identifies the clue "
                    "and delivers only this short realization. Do not include earlier warnings or later action in this panel."
                )
            elif any(_is_offscreen_speaker(_canon(x["dialog"].get("character") or "")) for x in group):
                action = (
                    "Separate door-knock beat: offscreen parents speak from behind the closed door; "
                    "the visible room occupant reacts inside the room. No later realization beat yet."
                )
            else:
                action = (
                    f"Separate dialogue beat: {speaker_text} delivers only this line: {quote_text}. "
                    "Do not combine with earlier or later dialogue beats. "
                    + action
                ).strip()
            np["action"] = action
            np["dialogue_split_from_overmerged_panel"] = True
            out.append(np)

    return _reindex_panel_sequence(out)


def _enforce_scene_isolation(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
) -> list[dict]:
    """Keep simultaneous locations from borrowing each other's cast."""
    if not panels or not source_text:
        return panels
    alias_map = _build_alias_to_primary_map(bible)
    known = set((bible or {}).get("characters", {}).keys())

    def C(name: str) -> str:
        return alias_map.get(_name_key(name), name)

    first_offsets = _first_character_offsets(source_text, bible)
    aliases_by_char: dict[str, list[str]] = {}
    for primary, meta in ((bible or {}).get("characters") or {}).items():
        aliases_by_char.setdefault(primary, []).append(primary)
        for alias in (meta or {}).get("aliases") or []:
            if str(alias or "").strip():
                aliases_by_char.setdefault(primary, []).append(str(alias))

    def _source_window(p: dict) -> tuple[int, str]:
        pos = _panel_context_source_pos(p, source_text)
        try:
            end = int(p.get("source_end") or pos)
        except Exception:
            end = pos
        if pos >= 0:
            local_end = min(len(source_text), max(end, pos) + 220, pos + 720)
            return pos, source_text[max(0, pos - 60):local_end]
        return -1, " ".join(
            _coerce_text(p.get(k))
            for k in ("_source_excerpt", "action", "caption", "setting")
        )

    def _mentioned_in_window(char: str, text: str) -> bool:
        low = text.lower()
        for surface in aliases_by_char.get(char) or [char]:
            if re.search(rf"(?<!\w){re.escape(surface.lower())}(?!\w)", low):
                return True
        return False

    def _filter_panel(p: dict, remove: set[str], reason: str) -> None:
        if not remove:
            return
        kept_chars = []
        for ch in (p.get("characters_present") or []):
            canon = C(ch)
            if canon in remove or ch in remove:
                continue
            kept_chars.append(canon if known and canon in known else ch)
        p["characters_present"] = list(dict.fromkeys(kept_chars))
        kept_dialog = []
        for d in (p.get("dialog") or []):
            sp = C(d.get("character") or "")
            if (sp in remove or (d.get("character") or "") in remove) and not _is_offscreen_speaker(sp):
                continue
            kept_dialog.append(d)
        p["dialog"] = kept_dialog
        if remove:
            p["scene_isolation_note"] = reason

    for p in panels:
        pos, window = _source_window(p)
        low = window.lower()
        setting_low = _coerce_text(p.get("setting")).lower()
        action_low = _coerce_text(p.get("action")).lower()
        blob = f"{low} {setting_low} {action_low}"

        chars = [C(ch) for ch in (p.get("characters_present") or [])]
        if pos >= 0 and first_offsets:
            premature = {
                ch for ch in chars
                if ch in first_offsets and pos < int(first_offsets.get(ch) or 0) and not _mentioned_in_window(ch, window)
            }
            _filter_panel(p, premature, "Character appears before first source mention in this chapter segment.")

        is_cutaway = any(k in blob for k in ("nel frattempo", "intanto", "meanwhile", "elsewhere", "cutaway"))
        is_distinct_location = any(k in blob for k in ("scuola", "school", "classroom", "aula", "lab", "politecnico", "home", "house", "casa"))
        if is_cutaway or is_distinct_location:
            remove = {
                ch for ch in chars
                if ch in known and not _mentioned_in_window(ch, window)
            }
            _filter_panel(p, remove, "Cutaway/location panel keeps only characters supported by this source window.")

        if any(k in blob for k in ("pugni", "calci", "impatto", "battaglia", "scontro", "fight", "battle", "punch", "kick", "impact")):
            remove = {
                ch for ch in (p.get("characters_present") or [])
                if ch in known and not _mentioned_in_window(ch, window) and not _mentioned_in_window(ch, action_low)
            }
            _filter_panel(p, remove, "Fight beat keeps only source-supported active participants.")
            p["action"] = (
                _coerce_text(p.get("action")).rstrip(". ")
                + ". Active fight choreography: show attack, dodge, impact, or recovery motion; no side-by-side posing."
            ).strip()

    return panels


def collect_context_substring_failures(panels: list[dict], source_text: str) -> list[dict]:
    """Return context/dialog items that are not verbatim substrings of source text."""
    failures: list[dict] = []
    src = source_text or ""
    for i, p in enumerate(panels):
        cap = _coerce_text(p.get("caption")).strip()
        if cap and cap not in src:
            failures.append({"panel_index": i, "panel_id": p.get("panel_id"), "kind": "caption", "text": cap})
        for d in (p.get("dialog") or []):
            if (d.get("character") or "").strip().lower() != "narrator":
                continue
            txt = _coerce_text(d.get("text")).strip()
            if txt and txt not in src:
                failures.append({"panel_index": i, "panel_id": p.get("panel_id"), "kind": "narrator_dialog", "text": txt})
    return failures


def validate_and_repair_panels_deterministically(
    panels: list[dict],
    source_text: str,
    bible: dict | None = None,
    clauses: list[dict] | None = None,
) -> list[dict]:
    """
    Deterministic validation gate for sentence-first pipeline.
    """
    all_panels = list(panels or [])
    all_panels = _normalize_character_names_to_bible(all_panels, bible)
    all_panels = _enforce_bible_character_whitelist(all_panels, bible)
    all_panels = _enforce_first_named_appearance_order(all_panels, source_text, bible)
    all_panels = _enforce_character_intro_gates(all_panels, source_text, bible)
    all_panels = _enforce_word_level_scene_alignment(all_panels, source_text, bible)
    all_panels = _enforce_opening_location_grounding(all_panels, source_text, clauses=clauses)
    all_panels = _fix_narration_dialog_types(all_panels)
    all_panels = _promote_first_person_captions_to_thought_dialog(all_panels)
    all_panels = _strict_backfill_missing_quotes_from_source(all_panels, source_text)
    all_panels = _extract_quoted_speech_from_captions(all_panels, source_text)
    all_panels = _reassign_dialog_speakers_from_source(all_panels, source_text)
    all_panels = _promote_action_named_speakers(all_panels, bible)
    all_panels = _resolve_remaining_unknown_speakers(all_panels, source_text, {}, bible)
    all_panels = _clean_dialog_against_source(all_panels, source_text, bible)
    all_panels = _enforce_dialog_speaker_scene_presence(all_panels, source_text, bible)
    all_panels = _recover_characters_present_from_metadata(all_panels, bible)
    all_panels = _enforce_character_intro_gates(all_panels, source_text, bible)
    all_panels = _enforce_hybrid_subject_focus(all_panels, bible)
    all_panels = _enforce_story_staging_guards(all_panels, bible)
    all_panels = _lock_signature_outfits_for_continuity(all_panels, bible)
    all_panels = _apply_environment_continuity(all_panels)
    all_panels = _enforce_interior_exterior_pov_coherence(all_panels)
    all_panels = _enforce_environment_transition_guard(all_panels)
    all_panels = _enforce_interior_exterior_pov_coherence(all_panels)
    all_panels = _enforce_character_environment_continuity(all_panels)
    all_panels = _enforce_local_context_window_on_panels(all_panels, radius=2)
    all_panels = _split_overmerged_dialogue_beats(all_panels, source_text, bible)
    all_panels = _enforce_scene_isolation(all_panels, source_text, bible)
    all_panels = _enforce_character_intro_gates(all_panels, source_text, bible)
    all_panels = _enforce_fight_faceoff_constraints(all_panels)
    all_panels = _enforce_max_dialog_per_panel(all_panels)
    all_panels = _sanitize_caption_integrity(all_panels)
    all_panels = _strict_backfill_missing_quotes_from_source(all_panels, source_text)
    all_panels = _extract_quoted_speech_from_captions(all_panels, source_text)
    all_panels = _reassign_dialog_speakers_from_source(all_panels, source_text)
    all_panels = _promote_action_named_speakers(all_panels, bible)
    all_panels = _resolve_remaining_unknown_speakers(all_panels, source_text, {}, bible)
    all_panels = _clean_dialog_against_source(all_panels, source_text, bible)
    all_panels = _enforce_dialog_speaker_scene_presence(all_panels, source_text, bible)
    all_panels = _recover_characters_present_from_metadata(all_panels, bible)
    all_panels = _enforce_character_intro_gates(all_panels, source_text, bible)
    all_panels = _enforce_hybrid_subject_focus(all_panels, bible)
    all_panels = _enforce_story_staging_guards(all_panels, bible)
    all_panels = _enforce_interior_exterior_pov_coherence(all_panels)
    all_panels = _enforce_environment_transition_guard(all_panels)
    all_panels = _enforce_interior_exterior_pov_coherence(all_panels)
    # Drop broken narrator-only dialog fragments that are not quoted speech.
    bad_end = {"e", "ma", "che", "di", "a", "da", "con", "per", "su", "in", "to", "and", "or"}
    quoted_source_norm = {
        _normalize_dialog_text((m.group(1) or "").strip())
        for m in re.finditer(r'[\"«»“”]([^\"«»“”]{1,320})[\"«»“”]', source_text or "")
        if (m.group(1) or "").strip()
    }
    for p in all_panels:
        keep = []
        for d in (p.get("dialog") or []):
            sp = (d.get("character") or "").strip().lower()
            txt = _coerce_text(d.get("text")).strip()
            if not txt:
                continue
            if sp == "narrator" and not re.search(r'[\"«»“”]', txt):
                norm_txt = _normalize_dialog_text(txt)
                if norm_txt in quoted_source_norm:
                    keep.append(d)
                    continue
                txt2 = _complete_caption_phrase(txt, max_chars=CONTEXT_WINDOW_MAX_CHARS)
                if not txt2:
                    continue
                d["text"] = txt2
            keep.append(d)
        p["dialog"] = keep
    # Hard transition marker injection on any remaining adjacent env flip.
    inside_kw = ("inside", "room", "house", "stanza", "interno")
    outside_kw = ("outside", "street", "strada", "esterno", "outdoor")
    for i in range(1, len(all_panels)):
        prev = f"{_coerce_text(all_panels[i-1].get('setting')).lower()} {_coerce_text(all_panels[i-1].get('action')).lower()}"
        cur = f"{_coerce_text(all_panels[i].get('setting')).lower()} {_coerce_text(all_panels[i].get('action')).lower()}"
        prev_out = any(k in prev for k in outside_kw)
        cur_out = any(k in cur for k in outside_kw)
        prev_inside = any(k in prev for k in inside_kw) and not prev_out
        cur_inside = any(k in cur for k in inside_kw) and not cur_out
        jump = (prev_inside and cur_out) or (prev_out and cur_inside)
        if (
            jump
            and "transition" not in cur
            and "door" not in cur
            and "window" not in cur
            and "finestra" not in cur
            and "transition" not in prev
            and "door" not in prev
            and "window" not in prev
            and "finestra" not in prev
        ):
            all_panels[i]["action"] = (_coerce_text(all_panels[i].get("action")).rstrip(". ") + ". Transition through door/window is explicit.").strip()
    all_panels = _enforce_interior_exterior_pov_coherence(all_panels)
    all_panels = _compress_narrator_context_windows(all_panels)
    all_panels = _drop_frontmatter_quote_windows(all_panels, source_text, bible)
    all_panels = _dedupe_repeated_dialog_across_nearby_panels(all_panels, window=5)
    all_panels = _clean_dialog_against_source(all_panels, source_text, bible)
    all_panels = _split_overmerged_dialogue_beats(all_panels, source_text, bible)
    all_panels = _enforce_scene_isolation(all_panels, source_text, bible)
    all_panels = _enforce_character_intro_gates(all_panels, source_text, bible)
    all_panels = _drop_frontmatter_quote_windows(all_panels, source_text, bible)
    all_panels, _contract_meta = apply_narrative_contracts_to_panels(
        all_panels, source_text, bible
    )
    all_panels, _lettering_meta = apply_lettering_payload_to_panels(
        all_panels, source_text, bible
    )
    return all_panels


async def plan_manga(
    text: str,
    title: str,
    chapter_number: int,
    style: str,
    tier: str,
    openai_api_key: str,
    book_language: str = "en",
    bible: dict | None = None,
    adjacent_chapter_texts: list[str] | None = None,
    workflow_callback=None,
) -> dict:
    """
    Sentence-first planner:
    1) parse source text into clause-level logical units
    2) compile deterministic panel intents with bible-locked state continuity
    3) optionally refine cinematic fields with constrained LLM pass
    4) validate/repair deterministically before returning
    """
    def _wf(node_id: str, status: str, metrics: dict | None = None, detail: str | None = None):
        if not workflow_callback:
            return
        try:
            workflow_callback(node_id, status, metrics or {}, detail)
        except Exception:
            pass

    word_count = len(text.split())
    target_panels = estimate_panels_for_chapter(word_count, style, text)

    from manga_agents.planning_profile import (
        PlanningBudgetMeter,
        annotate_panel_risks,
        apply_profile_environment,
        get_profile,
        high_risk_panels,
        load_cached_plan,
        plan_cache_key,
        provider_for_model,
        save_cached_plan,
    )

    profile = get_profile(os.getenv("MANGA_PLANNING_PROFILE"), tier=tier)
    force_profile = (
        profile.name == "balanced_master"
        or (os.getenv("MANGA_PLANNING_PROFILE_FORCE") or "").strip().lower() in {"1", "true", "yes", "on"}
    )
    apply_profile_environment(profile, force=force_profile)
    llm_plan_model = (os.getenv("MANGA_PLAN_MODEL") or profile.macro_model).strip()
    budget_meter = PlanningBudgetMeter.from_env()

    model_overrides = {
        "macro": llm_plan_model,
        "comprehender": os.getenv("MANGA_COMPREHENDER_LLM_MODEL") or llm_plan_model,
        "spatial": os.getenv("SPATIAL_LEDGER_MODEL") or profile.spatial_model,
        "dialogue": os.getenv("MANGA_DIALOGUE_LLM_MODEL") or profile.dialogue_model,
        "contextualizer": os.getenv("MANGA_CONTEXTUALIZER_LLM_MODEL") or profile.contextualizer_model,
        "specialists": os.getenv("MANGA_SPECIALIST_MODEL") or profile.specialist_model,
        "cinematic": os.getenv("MANGA_CINEMATIC_REFINE_MODEL") or profile.cinematic_model,
    }
    preview_profile = profile.name == "preview"
    master_profile = profile.name == "balanced_master"
    wide_deepseek_balanced = (
        profile.name == "balanced"
        and (os.getenv("MANGA_DEEPSEEK_CONTEXT_MODE") or "wide").strip().lower() == "wide"
        and provider_for_model(model_overrides.get("specialists") or llm_plan_model) == "deepseek"
    )
    cache_key = plan_cache_key(
        chapter_text=text,
        bible=bible,
        adjacent_chapter_texts=adjacent_chapter_texts or [],
        profile=profile,
        model_overrides=model_overrides,
    )
    _wf(
        "plan_cache",
        "running",
        {
            "profile": profile.name,
            "cache_key": cache_key,
            "models": model_overrides,
        },
    )
    cached_plan = load_cached_plan(cache_key) if profile.cache_plans else None
    if cached_plan and cached_plan.get("panels"):
        if profile.name == "balanced_master":
            try:
                from manga_agents.deepseek_wide_planner import reassert_panel_contract_authority
                cached_plan["panels"] = reassert_panel_contract_authority(
                    list(cached_plan.get("panels") or []),
                    bible,
                )
                cached_plan["panels"], _cached_lettering_meta = apply_lettering_payload_to_panels(
                    cached_plan["panels"],
                    text,
                    bible,
                )
                cached_plan["cached_plan_reasserted_contracts"] = True
            except Exception as exc:
                cached_plan["cached_plan_reassert_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        cached_plan["plan_cache"] = {
            "hit": True,
            "cache_key": cache_key,
            "profile": profile.name,
        }
        _wf(
            "plan_cache",
            "done",
            {
                "hit": True,
                "cache_key": cache_key,
                "profile": profile.name,
                "panels": len(cached_plan.get("panels") or []),
            },
        )
        return cached_plan
    _wf(
        "plan_cache",
        "done",
        {
            "hit": False,
            "cache_key": cache_key,
            "profile": profile.name,
        },
    )

    def _reserve(pass_id: str, model: str, input_chars: int, output_tokens: int) -> dict:
        quote = budget_meter.reserve(
            pass_id=pass_id,
            model=model,
            input_chars=input_chars,
            output_tokens=output_tokens,
            cached_input_fraction=0.0,
        )
        quote["planning_profile"] = profile.name
        return quote

    # ── Phase 0: whole-chapter comprehension ────────────────────────────────
    # ONE LLM read of the full chapter that produces the authoritative map
    # downstream passes consult: scene boundaries, per-character visual
    # locks (with named transformations + char ranges), reference
    # resolution table for deictics ('la creatura', 'lui', 'quello'),
    # and continuity contracts. Failure here is a silent no-op — the
    # legacy local-window logic still runs.
    comprehension: dict = {}
    comprehension_stats: dict = {"enabled": False, "reason_disabled": "not_attempted"}
    comprehension_model = model_overrides["comprehender"]
    comprehension_quote = (
        {
            "estimated_cost_usd": 0.0,
            "input_tokens_est": 0,
            "output_tokens_est": 0,
            "budget_remaining_usd": budget_meter.remaining,
            "profile_mode": "preview_local",
        }
        if preview_profile
        else _reserve(
            "chapter_comprehension",
            comprehension_model,
            len(text) + len(str(bible or {})),
            24000,
        )
    )
    _wf("chapter_comprehension", "running", {"words": word_count, **comprehension_quote})
    if wide_deepseek_balanced and (os.getenv("MANGA_LEGACY_COMPREHENDER_IN_WIDE_MODE") or "").strip().lower() not in {"1", "true", "yes", "on"}:
        comprehension_stats = {
            "enabled": False,
            "reason_disabled": "handled_by_deepseek_wide_context_council",
        }
        _wf(
            "chapter_comprehension",
            "skipped",
            {
                "model": comprehension_model,
                "provider": provider_for_model(comprehension_model),
                "planning_profile": profile.name,
                "reason": comprehension_stats["reason_disabled"],
                "estimated_cost_usd": 0.0,
            },
        )
    else:
        try:
            from manga_agents.chapter_comprehender import comprehend_chapter
            comprehension, comprehension_stats = await asyncio.wait_for(
                comprehend_chapter(
                    chapter_text=text,
                    bible=bible,
                    chapter_label=f"{title} ch{chapter_number}",
                    model=comprehension_model,
                ),
                timeout=int(os.getenv("MANGA_COMPREHENDER_TIMEOUT_S") or "900"),
            )
            if comprehension_stats.get("enabled"):
                print(
                    f"[manga_planner] Comprehender: model={comprehension_stats.get('model')} "
                    f"provider={comprehension_stats.get('provider')} "
                    f"scenes={len(comprehension.get('scene_breakdown') or [])} "
                    f"locks={len(comprehension.get('character_visual_locks') or {})} "
                    f"refs={len(comprehension.get('reference_resolution') or [])} "
                    f"contracts={len(comprehension.get('continuity_contracts') or [])}"
                )
            elif comprehension_stats.get("reason_disabled"):
                print(f"[manga_planner] Comprehender skipped: "
                      f"{comprehension_stats.get('reason_disabled')}")
            _wf(
                "chapter_comprehension",
                "done" if comprehension_stats.get("enabled") else "skipped",
                {
                    "model": comprehension_stats.get("model"),
                    "provider": comprehension_stats.get("provider"),
                    "planning_profile": profile.name,
                    "estimated_cost_usd": comprehension_quote.get("estimated_cost_usd"),
                    "scenes": len(comprehension.get("scene_breakdown") or []),
                    "locks": len(comprehension.get("character_visual_locks") or {}),
                    "refs": len(comprehension.get("reference_resolution") or []),
                    "contracts": len(comprehension.get("continuity_contracts") or []),
                },
            )
        except Exception as e:
            comprehension_stats = {
                "enabled": False,
                "error": f"{type(e).__name__}: {str(e)[:160]}",
            }
            print(f"[manga_planner] Comprehender failed: {comprehension_stats.get('error')}")
            _wf("chapter_comprehension", "failed", {"error": comprehension_stats.get("error")})

    sentence_quote = (
        {
            "estimated_cost_usd": 0.0,
            "input_tokens_est": 0,
            "output_tokens_est": 0,
            "budget_remaining_usd": budget_meter.remaining,
            "profile_mode": "master_local" if master_profile else ("wide_local" if wide_deepseek_balanced else "preview_local"),
        }
        if preview_profile or wide_deepseek_balanced or master_profile
        else _reserve(
            "sentence_units",
            llm_plan_model,
            len(text) * 2 + len(str(bible or {})),
            16000,
        )
    )
    _wf("sentence_units", "running", sentence_quote)
    if preview_profile:
        sentence_units, split_stats = _split_sentence_units_local(text)
        split_stats = dict(split_stats or {})
        split_stats["source"] = "local_preview"
    elif master_profile and (os.getenv("MANGA_SENTENCE_UNITS_LLM_IN_MASTER_MODE") or "").strip().lower() not in {"1", "true", "yes", "on"}:
        sentence_units, split_stats = _split_sentence_units_local(text)
        split_stats = dict(split_stats or {})
        split_stats["source"] = "local_balanced_master"
    elif wide_deepseek_balanced and (os.getenv("MANGA_SENTENCE_UNITS_LLM_IN_WIDE_MODE") or "").strip().lower() not in {"1", "true", "yes", "on"}:
        sentence_units, split_stats = _split_sentence_units_local(text)
        split_stats = dict(split_stats or {})
        split_stats["source"] = "local_wide_context"
    else:
        try:
            sentence_units, split_stats = await asyncio.wait_for(
                consolidate_sentence_units_with_llm(
                    source_text=text,
                    openai_api_key=openai_api_key,
                    model=llm_plan_model,
                ),
                timeout=int(os.getenv("MANGA_SENTENCE_UNITS_TIMEOUT_S") or "120"),
            )
        except Exception:
            sentence_units, split_stats = _split_sentence_units_local(text)
            split_stats = dict(split_stats or {})
            split_stats["source"] = "local_timeout_fallback"
    clauses = parse_text_to_clauses(text, bible, sentence_units=sentence_units)
    if not preview_profile and not wide_deepseek_balanced and not master_profile:
        try:
            clauses = await asyncio.wait_for(
                enrich_clauses_with_location_transitions_llm(
                    clauses=clauses,
                    openai_api_key=openai_api_key,
                    model=llm_plan_model,
                ),
                timeout=int(os.getenv("MANGA_LOCATION_ENRICH_TIMEOUT_S") or "180"),
            )
        except Exception:
            pass
        try:
            clauses = await asyncio.wait_for(
                enrich_clauses_with_context_llm(
                    clauses=clauses,
                    openai_api_key=openai_api_key,
                    bible=bible,
                    model=llm_plan_model,
                ),
                timeout=int(os.getenv("MANGA_CONTEXT_ENRICH_TIMEOUT_S") or "180"),
            )
        except Exception:
            pass
    clauses = apply_local_continuity_window_to_clauses(clauses, window_radius=2)
    clauses = enforce_interaction_colocation_on_clauses(clauses)
    clauses = link_question_characters_with_adjacent_context(
        clauses=clauses,
        bible=bible,
        adjacent_chapter_texts=adjacent_chapter_texts or [],
    )
    _wf(
        "sentence_units",
        "done",
        {
            "units": len(sentence_units or []),
            "clauses": len(clauses or []),
                "source": (split_stats or {}).get("source"),
                "llm_merges": (split_stats or {}).get("llm_merges", 0),
                "planning_profile": profile.name,
                "model": llm_plan_model,
                "provider": provider_for_model(llm_plan_model),
                "estimated_cost_usd": sentence_quote.get("estimated_cost_usd"),
        },
    )

    ledger = None
    spatial_meta: dict = {"spatial_ledger_skipped": True}
    if spatial_ledger_enabled() and openai_api_key and clauses and not wide_deepseek_balanced and not master_profile:
        spatial_model = model_overrides["spatial"]
        spatial_quote = _reserve(
            "spatial_ledger",
            spatial_model,
            len(text) + len(str(bible or {})) + len(str(adjacent_chapter_texts or [])),
            18000,
        )
        _wf("spatial_ledger", "running", {"clauses": len(clauses), **spatial_quote})
        try:
            ledger = await asyncio.wait_for(
                build_spatial_ledger_llm(
                    chapter_text=text,
                    bible=bible,
                    openai_api_key=openai_api_key,
                    adjacent_chapter_texts=adjacent_chapter_texts,
                    chapter_label=title,
                ),
                timeout=int(os.getenv("MANGA_SPATIAL_LEDGER_TIMEOUT_S") or "900"),
            )
            ledger = validate_and_repair_ledger(ledger, text, bible)
            ledger_warnings = apply_ledger_to_clauses(clauses, ledger, text, bible)
            spatial_meta = {
                "spatial_ledger_skipped": False,
                "spatial_ledger_notes": list(ledger.validation_notes or []),
                "spatial_ledger_warnings": ledger_warnings,
                "spatial_ledger": ledger.to_dict(),
            }
            _wf(
                "spatial_ledger",
                "done",
                {
                    "model": spatial_model,
                    "provider": provider_for_model(spatial_model),
                    "planning_profile": profile.name,
                    "estimated_cost_usd": spatial_quote.get("estimated_cost_usd"),
                    "notes": len(spatial_meta.get("spatial_ledger_notes") or []),
                    "warnings": len(spatial_meta.get("spatial_ledger_warnings") or []),
                },
            )
        except Exception as e:
            err_str = str(e) or f"{type(e).__name__}"
            print(f"[plan_manga] spatial_ledger skipped: {err_str}")
            spatial_meta = {"spatial_ledger_skipped": True, "spatial_ledger_error": err_str}
            ledger = None
            _wf("spatial_ledger", "failed", {"error": err_str[:160]})
    else:
        _wf("spatial_ledger", "skipped", {"reason": "disabled_or_no_clauses"})

    clauses = apply_movement_intent_transition_gate(clauses)

    if not clauses:
        return {
            "chapter_title": f"Chapter {chapter_number}",
            "chapter_summary": "No content.",
            "panels": [],
            "target_panels": target_panels,
            "actual_panels": 0,
            "windows_used": 1,
        }

    # Clause-level mapping: at least one panel per clause.
    cinematic_model = model_overrides["cinematic"]
    cinematic_quote = (
        {
            "estimated_cost_usd": 0.0,
            "input_tokens_est": 0,
            "output_tokens_est": 0,
            "budget_remaining_usd": budget_meter.remaining,
            "profile_mode": "master_local" if master_profile else ("wide_local" if wide_deepseek_balanced else "preview_local"),
        }
        if preview_profile or wide_deepseek_balanced or master_profile
        else _reserve(
            "panel_compile",
            cinematic_model,
            len(str(clauses)) + len(str(bible or {})),
            9000,
        )
    )
    _wf("panel_compile", "running", {"clauses": len(clauses), "target_panels": target_panels, **cinematic_quote})
    state = initialize_state_from_bible(bible)
    compiled = compile_panels_from_ledger(
        clauses=clauses,
        state=state,
        chapter_number=chapter_number,
        style=style,
        bible=bible,
    )
    if not preview_profile and not wide_deepseek_balanced and not master_profile:
        compiled = await emit_llm_prompts_from_compiled_panels(
            panels=compiled,
            openai_api_key=openai_api_key,
            book_language=book_language,
            model=cinematic_model,
        )
    final_panels = validate_and_repair_panels_deterministically(
        panels=compiled,
        source_text=text,
        bible=bible,
        clauses=clauses,
    )
    _wf("panel_compile", "done", {
        "compiled_panels": len(compiled),
        "validated_panels": len(final_panels),
        "model": cinematic_model,
        "provider": provider_for_model(cinematic_model),
        "planning_profile": profile.name,
        "estimated_cost_usd": cinematic_quote.get("estimated_cost_usd"),
    })

    # ── Phase 2: LLM dialogue attribution ────────────────────────────────────
    # After the deterministic regex pipeline has done its best, a single
    # Claude Sonnet 4.6 call over the full chapter fixes: ambiguous pronouns,
    # implicit speakers, dialogue split across panels, non-Italian passages.
    # Fails silently (keeps regex output) when ANTHROPIC_API_KEY is unset or
    # the API call errors — so no regression vs the prior pipeline.
    dialogue_model = model_overrides["dialogue"]
    if wide_deepseek_balanced or master_profile:
        dialogue_quote = {
            "estimated_cost_usd": 0.0,
            "input_tokens_est": 0,
            "output_tokens_est": 0,
            "budget_remaining_usd": budget_meter.remaining,
            "reason": "handled_by_gpt54_chapter_master" if master_profile else "handled_by_deepseek_wide_context_council",
        }
        _wf("dialogue_attribution", "skipped", {"panels": len(final_panels), **dialogue_quote})
    else:
        dialogue_quote = _reserve(
            "dialogue_attribution",
            dialogue_model,
            len(text) + len(str(final_panels)),
            12000,
        )
        _wf("dialogue_attribution", "running", {"panels": len(final_panels), **dialogue_quote})
        try:
            from manga_agents.dialogue_attributor import run_llm_dialogue_pass
            final_panels, llm_mini_mappings, llm_stats = await run_llm_dialogue_pass(
                panels=final_panels,
                bible=bible,
                source_text=text,
                model=dialogue_model,
            )
            if llm_stats.get("overridden") or llm_stats.get("filled"):
                print(
                    f"[manga_planner] LLM dialogue pass: "
                    f"filled={llm_stats.get('filled', 0)} "
                    f"overridden={llm_stats.get('overridden', 0)} "
                    f"kept={llm_stats.get('kept', 0)} "
                    f"invalid={llm_stats.get('invalid', 0)}"
                )
            # Feed the mappings into the final low-confidence resolve pass so
            # lines below the override threshold still inform the regex fallback.
            if llm_mini_mappings:
                final_panels = _resolve_remaining_unknown_speakers(
                    final_panels, text, llm_mini_mappings, bible
                )
            dialogue_workflow_status = "done"
            if llm_stats.get("disabled") or llm_stats.get("no_records"):
                dialogue_workflow_status = "skipped"
            _wf(
                "dialogue_attribution",
                dialogue_workflow_status,
                {
                    "filled": llm_stats.get("filled", 0),
                    "overridden": llm_stats.get("overridden", 0),
                    "kept": llm_stats.get("kept", 0),
                    "invalid": llm_stats.get("invalid", 0),
                    "disabled": llm_stats.get("disabled", 0),
                    "no_records": llm_stats.get("no_records", 0),
                    "model": dialogue_model,
                    "provider": provider_for_model(dialogue_model),
                    "planning_profile": profile.name,
                    "estimated_cost_usd": dialogue_quote.get("estimated_cost_usd"),
                },
            )
        except Exception as e:
            print(f"[manga_planner] LLM dialogue pass skipped: "
                  f"{type(e).__name__}: {str(e)[:160]}")
            _wf("dialogue_attribution", "failed", {"error": f"{type(e).__name__}: {str(e)[:160]}"})

    if ledger is not None:
        by_id = {int(c.get("clause_id") or 0): c for c in clauses if int(c.get("clause_id") or 0) > 0}
        apply_ledger_to_panels(final_panels, by_id, ledger, bible)

    # ── Phase 3: full-chapter context contextualizer ─────────────────────────
    # Single Claude Sonnet 4.6 pass that reads each panel in light of the
    # WHOLE chapter (not just its local clause). Resolves:
    #   - orphan fragment panels (e.g. "...whose eyes were very bright" cut
    #     loose from "a dark man in the shadows") -> merged into parent
    #   - POV drift (a fleeing character running toward a refuge should
    #     depict the fleeing character, not the destination character)
    #   - mid-word truncated narrator captions
    # Failure here (no ANTHROPIC_API_KEY, network error, JSON parse fail)
    # leaves final_panels unchanged — no regression.
    contextualizer_stats: dict = {"enabled": False, "reason_disabled": "not_attempted"}
    contextualizer_model = model_overrides["contextualizer"]
    contextualizer_quote = (
        {
            "estimated_cost_usd": 0.0,
            "input_tokens_est": 0,
            "output_tokens_est": 0,
            "budget_remaining_usd": budget_meter.remaining,
            "reason": "handled_by_gpt54_chapter_master" if master_profile else "handled_by_deepseek_wide_context_council",
        }
        if wide_deepseek_balanced or master_profile
        else (
            {
                "estimated_cost_usd": 0.0,
                "input_tokens_est": 0,
                "output_tokens_est": 0,
                "budget_remaining_usd": budget_meter.remaining,
                "profile_mode": "preview_local",
            }
            if preview_profile
            else _reserve(
                "panel_context",
                contextualizer_model,
                len(text) + len(str(final_panels)) + len(str(spatial_meta)) + len(str(comprehension)),
                18000,
            )
        )
    )
    _wf("panel_context", "skipped" if (wide_deepseek_balanced or master_profile) else "running", {"panels_in": len(final_panels), **contextualizer_quote})
    if wide_deepseek_balanced or master_profile:
        contextualizer_stats = {
            "enabled": False,
            "reason_disabled": "handled_by_gpt54_chapter_master" if master_profile else "handled_by_deepseek_wide_context_council",
        }
    else:
        try:
            from manga_agents.panel_contextualizer import contextualize_panels_with_claude
            final_panels, contextualizer_stats = await contextualize_panels_with_claude(
                panels=final_panels,
                bible=bible,
                source_text=text,
                spatial_meta=spatial_meta,
                clauses=clauses,
                comprehension=comprehension,
                model=contextualizer_model,
            )
            if contextualizer_stats.get("enabled"):
                print(
                    f"[manga_planner] Contextualizer pass: "
                    f"in={contextualizer_stats.get('panels_in', 0)} "
                    f"out={contextualizer_stats.get('panels_out', 0)} "
                    f"revised={contextualizer_stats.get('n_revised', 0)} "
                    f"merged={contextualizer_stats.get('n_merged', 0)} "
                    f"calls={contextualizer_stats.get('llm_calls', 0)}"
                    + (f" error={contextualizer_stats.get('error')}"
                       if contextualizer_stats.get('error') else "")
                )
            _wf(
                "panel_context",
                "done" if contextualizer_stats.get("enabled") else "skipped",
                {
                    "panels_in": contextualizer_stats.get("panels_in", len(final_panels)),
                    "panels_out": contextualizer_stats.get("panels_out", len(final_panels)),
                    "revised": contextualizer_stats.get("n_revised", 0),
                    "merged": contextualizer_stats.get("n_merged", 0),
                    "calls": contextualizer_stats.get("llm_calls", 0),
                    "model": contextualizer_model,
                    "provider": provider_for_model(contextualizer_model),
                    "planning_profile": profile.name,
                    "estimated_cost_usd": contextualizer_quote.get("estimated_cost_usd"),
                },
            )
        except Exception as e:
            contextualizer_stats = {"enabled": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
            print(f"[manga_planner] Contextualizer pass skipped: {contextualizer_stats['error']}")
            _wf("panel_context", "failed", {"error": contextualizer_stats.get("error")})

    final_panels, contract_meta = apply_narrative_contracts_to_panels(
        final_panels, text, bible
    )
    _wf(
        "contract_gate",
        "done",
        {
            "phase": "pre_risk",
            "panels": len(final_panels),
            "contradictions": contract_meta.get("contradiction_count", 0),
            "repaired_panels": contract_meta.get("repaired_panels", 0),
            "escalated_panels": contract_meta.get("requires_gpt54_audit", 0),
            "events": contract_meta.get("events", 0),
            "planning_profile": profile.name,
        },
    )

    final_panels = annotate_panel_risks(final_panels)
    risky_panels = high_risk_panels(final_panels)
    _wf(
        "risk_scorer",
        "done",
        {
            "panels": len(final_panels),
            "high_risk": len(risky_panels),
            "planning_profile": profile.name,
            "threshold": 0.44,
        },
    )

    # ── Phase 3b: specialist planning council ───────────────────────────────
    # Multiple high-accuracy agents independently audit the same planned panels
    # for environment continuity, cast/identity, action choreography, and
    # dialogue/caption placement. Their conservative merged patches become
    # prompt locks before any panel is rendered.
    specialist_stats: dict = {"enabled": False, "reason": "not_attempted"}
    specialist_model_name = model_overrides["specialists"]
    specialist_flag = (os.getenv("MANGA_SPECIALIST_AGENTS") or ("1" if profile.use_specialists else "0")).strip().lower()
    specialists_should_run = (
        profile.use_specialists
        and not wide_deepseek_balanced
        and not master_profile
        and specialist_flag not in {"0", "false", "off", "no"}
    )
    specialist_quote = (
        _reserve(
            "planning_specialists",
            specialist_model_name,
            (len(text) + len(str(bible or {})) + len(str(final_panels[:profile.max_specialist_panels]))) * 4,
            18000 * 4,
        )
        if specialists_should_run
        else {
            "estimated_cost_usd": 0.0,
            "input_tokens_est": 0,
            "output_tokens_est": 0,
            "budget_remaining_usd": budget_meter.remaining,
            "reason": "handled_by_gpt54_chapter_master" if master_profile else ("handled_by_deepseek_wide_context_council" if wide_deepseek_balanced else "disabled_by_profile"),
        }
    )
    _wf(
        "planning_specialists",
        "running" if specialists_should_run else "skipped",
        {"panels": len(final_panels), "high_risk": len(risky_panels), **specialist_quote},
    )
    if specialists_should_run:
        try:
            from manga_agents.planning_specialists import run_planning_specialists
            final_panels, specialist_stats = await asyncio.wait_for(
                run_planning_specialists(
                    panels=final_panels,
                    source_text=text,
                    bible=bible,
                    openai_api_key=openai_api_key,
                    book_language=book_language,
                    spatial_meta=spatial_meta,
                    comprehension=comprehension,
                    model=specialist_model_name,
                ),
                timeout=int(os.getenv("MANGA_SPECIALIST_TIMEOUT_S") or "900"),
            )
            _wf(
                "planning_specialists",
                "done" if specialist_stats.get("enabled") else "skipped",
                {
                    "model": specialist_stats.get("model"),
                    "agents": specialist_stats.get("agents", 0),
                    "audited": specialist_stats.get("audited_panels", 0),
                    "patches": specialist_stats.get("patches_applied", 0),
                    "failed": specialist_stats.get("failed_agents", 0),
                    "provider": provider_for_model(specialist_stats.get("model") or specialist_model_name),
                    "planning_profile": profile.name,
                    "estimated_cost_usd": specialist_quote.get("estimated_cost_usd"),
                    "risk_only": specialist_stats.get("risk_only", False),
                },
            )
            if specialist_stats.get("enabled"):
                print(
                    f"[manga_planner] Specialist agents: model={specialist_stats.get('model')} "
                    f"agents={specialist_stats.get('agents')} "
                    f"patches={specialist_stats.get('patches_applied')} "
                    f"dialog={specialist_stats.get('dialog_patches')} "
                    f"failed={specialist_stats.get('failed_agents')}"
                )
        except Exception as e:
            specialist_stats = {"enabled": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
            print(f"[manga_planner] Specialist agents skipped: {specialist_stats['error']}")
            _wf("planning_specialists", "failed", {"error": specialist_stats.get("error")})

    _wf("deterministic_repairs", "running", {"panels": len(final_panels)})
    critique_meta: dict[str, Any] = {}
    if master_profile and not (os.getenv("MANGA_PLAN_CRITIQUE_MODEL") or "").strip():
        critique_meta = {"critique_skipped": "handled_by_gpt54_chapter_master"}
    elif wide_deepseek_balanced and not (os.getenv("MANGA_PLAN_CRITIQUE_MODEL") or "").strip():
        critique_meta = {"critique_skipped": "handled_by_deepseek_wide_context_council"}
    elif preview_profile and not (os.getenv("MANGA_PLAN_CRITIQUE_MODEL") or "").strip():
        critique_meta = {"critique_skipped": "preview_profile"}
    else:
        try:
            critique_model = (os.getenv("MANGA_PLAN_CRITIQUE_MODEL") or "").strip()
            critique_panels = final_panels
            merge_critique_subset = False
            escalation_reason = ""
            if not critique_model:
                risky_for_escalation = high_risk_panels(final_panels)
                if profile.gpt54_escalation and risky_for_escalation:
                    max_escalate = int(
                        os.getenv("MANGA_GPT54_ESCALATION_MAX_PANELS")
                        or ("24" if profile.name == "premium" else "12")
                    )
                    critique_model = "gpt-5.4"
                    critique_panels = risky_for_escalation[:max(1, max_escalate)]
                    merge_critique_subset = True
                    escalation_reason = f"risk_scorer:{len(critique_panels)}_panels"
                else:
                    critique_model = cinematic_model
            _reserve(
                "plan_critique",
                critique_model,
                len(text[:3500]) + len(str(critique_panels)),
                1800 * max(1, min(len(critique_panels) // 8 + 1, int(os.getenv("MANGA_PLAN_CRITIQUE_MAX_BATCHES") or "48"))),
            )
            critiqued_panels = await critique_panel_plans_against_bible_llm(
                critique_panels,
                text,
                bible,
                openai_api_key,
                book_language,
                model=critique_model,
            )
            if merge_critique_subset:
                by_id = {p.get("panel_id"): p for p in critiqued_panels if p.get("panel_id") is not None}
                final_panels = [by_id.get(p.get("panel_id"), p) for p in final_panels]
            else:
                final_panels = critiqued_panels
            critique_meta = {
                "critique_model": critique_model,
                "critique_provider": provider_for_model(critique_model),
                "escalation_reason": escalation_reason or "none",
                "critique_panels": len(critique_panels),
            }
            _wf("deterministic_repairs", "running", {"panels": len(final_panels), **critique_meta})
        except Exception as exc:
            critique_meta = {"critique_skipped": f"{type(exc).__name__}: {str(exc)[:120]}"}
    # The contextualizer can legitimately rewrite captions and merge panels, but
    # we still want deterministic repair passes afterward so spoken lines remain
    # in `dialog` and on-screen cast metadata stays populated.
    final_panels = _normalize_character_names_to_bible(final_panels, bible)
    final_panels = _extract_quoted_speech_from_captions(final_panels, text)
    final_panels = _reassign_dialog_speakers_from_source(final_panels, text)
    final_panels = _promote_action_named_speakers(final_panels, bible)
    final_panels = _resolve_remaining_unknown_speakers(final_panels, text, {}, bible)
    final_panels = _clean_dialog_against_source(final_panels, text, bible)
    final_panels = _enforce_dialog_speaker_scene_presence(final_panels, text, bible)
    final_panels = _recover_characters_present_from_metadata(final_panels, bible)
    final_panels = _enforce_character_intro_gates(final_panels, text, bible)
    final_panels = _enforce_hybrid_subject_focus(final_panels, bible)
    final_panels = _enforce_story_staging_guards(final_panels, bible)
    final_panels = _ensure_speakers_in_characters_present(final_panels)
    final_panels = _enforce_interior_exterior_pov_coherence(final_panels)
    final_panels = _split_overmerged_dialogue_beats(final_panels, text, bible)
    final_panels = _enforce_scene_isolation(final_panels, text, bible)
    final_panels = _enforce_character_intro_gates(final_panels, text, bible)
    final_panels = _sanitize_caption_integrity(final_panels)
    final_panels = _compress_narrator_context_windows(final_panels)
    final_panels = _drop_frontmatter_quote_windows(final_panels, text, bible)
    final_panels = _lock_signature_outfits_for_continuity(final_panels, bible)

    # Attach trace metadata for QA and debugging.
    final_panels = _enforce_word_level_scene_alignment(final_panels, text, bible)
    final_panels = _enforce_dialog_chronology_by_source_position(final_panels, text)
    final_panels = _strict_backfill_missing_quotes_from_source(final_panels, text)
    final_panels = _extract_quoted_speech_from_captions(final_panels, text)
    final_panels = _recover_quote_like_dialog_from_panel_text(final_panels, text)
    mini_mappings: dict[str, dict] = {}
    try:
        mini_mappings = await _resolve_ambiguous_dialog_with_mini(
            final_panels, text, bible, openai_api_key,
        )
        final_panels = _apply_mini_attribution_mappings(
            final_panels, mini_mappings, bible,
        )
    except Exception:
        mini_mappings = {}
    final_panels = _reassign_dialog_speakers_from_source(final_panels, text)
    final_panels = _promote_action_named_speakers(final_panels, bible)
    final_panels = _resolve_remaining_unknown_speakers(final_panels, text, mini_mappings, bible)
    final_panels = _clean_dialog_against_source(final_panels, text, bible)
    final_panels = _enforce_dialog_speaker_scene_presence(final_panels, text, bible)
    final_panels = _recover_characters_present_from_metadata(final_panels, bible)
    final_panels = _enforce_character_intro_gates(final_panels, text, bible)
    final_panels = _enforce_hybrid_subject_focus(final_panels, bible)
    final_panels = _enforce_story_staging_guards(final_panels, bible)
    final_panels = _ensure_speakers_in_characters_present(final_panels)
    final_panels = _enforce_interior_exterior_pov_coherence(final_panels)
    final_panels = _split_overmerged_dialogue_beats(final_panels, text, bible)
    final_panels = _enforce_scene_isolation(final_panels, text, bible)
    final_panels = _enforce_character_intro_gates(final_panels, text, bible)
    final_panels = _strip_dialog_text_from_caption_context(final_panels)
    final_panels = _sanitize_caption_integrity(final_panels)
    final_panels = _compress_narrator_context_windows(final_panels)
    final_panels = _drop_frontmatter_quote_windows(final_panels, text, bible)
    final_panels = _clean_dialog_against_source(final_panels, text, bible)
    final_panels = _enforce_story_staging_guards(final_panels, bible)
    final_panels = _split_overmerged_dialogue_beats(final_panels, text, bible)
    final_panels = _enforce_scene_isolation(final_panels, text, bible)
    final_panels = _enforce_character_intro_gates(final_panels, text, bible)
    final_panels = _drop_frontmatter_quote_windows(final_panels, text, bible)
    final_panels, final_contract_meta = apply_narrative_contracts_to_panels(
        final_panels, text, bible
    )
    final_panels, lettering_meta = apply_lettering_payload_to_panels(
        final_panels, text, bible
    )
    master_context_meta: dict[str, Any] = {"enabled": False, "reason": "not_attempted"}
    if master_profile:
        master_model = (os.getenv("MANGA_MASTER_PLANNER_MODEL") or profile.macro_model or "gpt-5.4").strip()
        master_quote = _reserve(
            "chapter_master_planner",
            master_model,
            len(text) + len(str(bible or {})) + len(str(final_panels)),
            int(os.getenv("MANGA_MASTER_PLANNER_BUDGETED_OUTPUT_TOKENS") or "60000"),
        )
        _wf(
            "chapter_master_planner",
            "running",
            {
                "model": master_model,
                "provider": provider_for_model(master_model),
                "planning_profile": profile.name,
                "panels": len(final_panels),
                **master_quote,
            },
        )
        try:
            from manga_agents.chapter_master_planner import run_chapter_master_planner

            final_panels, master_context_meta = await run_chapter_master_planner(
                panels=final_panels,
                source_text=text,
                bible=bible,
                openai_api_key=openai_api_key,
                model=master_model,
                style=style,
                color_mode="color",
                spatial_meta=spatial_meta,
                comprehension=comprehension,
                adjacent_chapter_texts=adjacent_chapter_texts,
            )
            prompt_audit_meta = (master_context_meta.get("prompt_audit") or {}).get("summary") or {}
            merge_meta = master_context_meta.get("merge") or {}
            _wf(
                "chapter_master_planner",
                "done" if master_context_meta.get("enabled") else "skipped",
                {
                    "model": master_context_meta.get("model") or master_model,
                    "provider": master_context_meta.get("provider") or provider_for_model(master_model),
                    "contracts_received": merge_meta.get("contracts_received", 0),
                    "contracts_applied": merge_meta.get("contracts_applied", 0),
                    "semantic_failures": prompt_audit_meta.get("semantic_failure_count", 0),
                    "remaining_blockers": prompt_audit_meta.get("blocker_count", 0),
                    "estimated_cost_usd": master_quote.get("estimated_cost_usd"),
                    "reason": master_context_meta.get("reason"),
                },
            )
            final_panels, final_contract_meta = apply_narrative_contracts_to_panels(
                final_panels, text, bible
            )
            from manga_agents.deepseek_wide_planner import reassert_panel_contract_authority
            final_panels = reassert_panel_contract_authority(final_panels, bible)
            final_panels, lettering_meta = apply_lettering_payload_to_panels(
                final_panels, text, bible
            )
        except Exception as exc:
            master_context_meta = {"enabled": False, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
            _wf("chapter_master_planner", "failed", {"error": master_context_meta.get("error")})
            if (os.getenv("MANGA_REQUIRE_MASTER_PLANNER") or "1").strip().lower() not in {"0", "false", "off", "no"}:
                raise
    wide_context_meta: dict[str, Any] = {"enabled": False, "reason": "not_attempted"}
    if (os.getenv("MANGA_DEEPSEEK_CONTEXT_MODE") or "wide").strip().lower() == "wide":
        wide_model = model_overrides.get("specialists") or model_overrides.get("contextualizer") or profile.specialist_model
        try:
            from manga_agents.deepseek_wide_planner import run_deepseek_wide_context_council
            _wf(
                "wide_context_packet",
                "running",
                {
                    "model": wide_model,
                    "provider": provider_for_model(wide_model),
                    "planning_profile": profile.name,
                    "panels": len(final_panels),
                },
            )
            final_panels, wide_context_meta = await run_deepseek_wide_context_council(
                panels=final_panels,
                source_text=text,
                bible=bible,
                openai_api_key=openai_api_key,
                profile_name=profile.name,
                model=wide_model,
                style=style,
                color_mode="color",
                spatial_meta=spatial_meta,
                comprehension=comprehension,
                adjacent_chapter_texts=adjacent_chapter_texts,
            )
            packet_meta = wide_context_meta.get("wide_context_packet_meta") or {}
            _wf(
                "wide_context_packet",
                "done" if wide_context_meta.get("enabled") else "skipped",
                {
                    "model": wide_context_meta.get("model") or wide_model,
                    "provider": wide_context_meta.get("provider") or provider_for_model(wide_model),
                    "input_tokens_est": packet_meta.get("estimated_input_tokens"),
                    "source_dialogue_count": packet_meta.get("source_dialogue_count"),
                    "reason": wide_context_meta.get("reason"),
                },
            )
            merge_meta = wide_context_meta.get("merge") or {}
            agent_errors = [
                f"{item.get('role')}: {item.get('error')}"
                for item in (wide_context_meta.get("agent_results") or [])
                if item.get("error")
            ][:6]
            timeouts = (wide_context_meta.get("agent_timeouts") or {}).get("timed_out_roles") or []
            _wf(
                "deepseek_council",
                "done" if wide_context_meta.get("enabled") else "skipped",
                {
                    "agents": len(wide_context_meta.get("agents") or []),
                    "contracts_received": merge_meta.get("contracts_received", 0),
                    "contracts_applied": merge_meta.get("contracts_applied", 0),
                    "failed_agents": merge_meta.get("failed_agents", 0),
                    "timed_out_roles": timeouts,
                    "agent_errors": agent_errors,
                    "panel_scope": wide_context_meta.get("panel_scope"),
                    "panels_audited": wide_context_meta.get("panels_audited"),
                },
            )
            prompt_audit_meta = (wide_context_meta.get("prompt_audit") or {}).get("summary") or {}
            adjudication = wide_context_meta.get("adjudication_report") or {}
            _wf(
                "adjudicator_gate",
                "done",
                {
                    "remaining_blockers": adjudication.get("remaining_blockers", 0),
                    "retries": adjudication.get("retries", 0),
                },
            )
            _wf(
                "prompt_audit",
                "done",
                {
                    "failed_panels": prompt_audit_meta.get("failed_panels", 0),
                    "blocker_count": prompt_audit_meta.get("blocker_count", 0),
                    "panels": prompt_audit_meta.get("panels", len(final_panels)),
                },
            )
            final_panels, final_contract_meta = apply_narrative_contracts_to_panels(
                final_panels, text, bible
            )
            final_panels, lettering_meta = apply_lettering_payload_to_panels(
                final_panels, text, bible
            )
        except Exception as exc:
            wide_context_meta = {"enabled": False, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
            print(f"[manga_planner] DeepSeek wide-context council skipped: {wide_context_meta['error']}")
            _wf("wide_context_packet", "failed", {"error": wide_context_meta.get("error")})
    from manga_agents.chronology_guard import enforce_panel_chronology
    from manga_agents.visual_state_ledger import apply_visual_state_ledger
    from manga_agents.impact_event_guard import apply_impact_event_guard
    from manga_agents.scene_object_ledger import apply_scene_object_ledger
    from manga_agents.cast_presence_guard import apply_cast_presence_guard
    from manga_agents.location_persistence_guard import apply_location_persistence_guard
    final_panels, chronology_meta = enforce_panel_chronology(final_panels, source_text=text)
    _wf(
        "chronology_guard",
        "done" if chronology_meta.get("enabled") else "skipped",
        {
            "inversions_before": chronology_meta.get("inversions_before"),
            "inversions_after": chronology_meta.get("inversions_after"),
            "moved_panels": chronology_meta.get("moved_panels"),
            "max_index_shift": chronology_meta.get("max_index_shift"),
            "unknown_source_offsets": chronology_meta.get("unknown_source_offsets"),
            "source_realigned_count": chronology_meta.get("source_realigned_count"),
        },
    )
    final_panels, visual_state_meta = apply_visual_state_ledger(final_panels, text, bible)
    final_panels, impact_event_meta = apply_impact_event_guard(final_panels, text, bible)
    final_panels, scene_object_meta = apply_scene_object_ledger(final_panels, text, bible)
    final_panels, cast_presence_meta = apply_cast_presence_guard(final_panels, text, bible)
    final_panels, location_persistence_meta = apply_location_persistence_guard(final_panels, text, bible)
    final_panels, late_visual_state_meta = apply_visual_state_ledger(final_panels, text, bible)
    _wf(
        "visual_state_ledger",
        "done",
        {
            "forms_started": visual_state_meta.get("forms_started"),
            "forms_carried": visual_state_meta.get("forms_carried"),
            "injuries_started": visual_state_meta.get("injuries_started"),
            "injuries_carried": visual_state_meta.get("injuries_carried"),
            "states_cleared": visual_state_meta.get("states_cleared"),
            "late_forms_carried": late_visual_state_meta.get("forms_carried"),
            "late_injuries_carried": late_visual_state_meta.get("injuries_carried"),
            "mega_events_detected": impact_event_meta.get("mega_events_detected"),
            "impact_target_locks": impact_event_meta.get("target_locks_applied"),
            "violent_events_detected": impact_event_meta.get("violent_events_detected"),
            "violent_event_locks": impact_event_meta.get("violent_event_locks_applied"),
            "object_locks_started": scene_object_meta.get("object_locks_started"),
            "object_locks_carried": scene_object_meta.get("object_locks_carried"),
            "nonphysical_refs_removed": cast_presence_meta.get("nonphysical_references_removed"),
            "offscreen_companions_pruned": cast_presence_meta.get("offscreen_companions_pruned"),
            "ungrounded_location_jumps_repaired": location_persistence_meta.get("ungrounded_location_jumps_repaired"),
            "missing_locations_inherited": location_persistence_meta.get("missing_locations_inherited"),
        },
    )
    _wf(
        "contract_gate",
        "done",
        {
            "phase": "final",
            "panels": len(final_panels),
            "contradictions": final_contract_meta.get("contradiction_count", 0),
            "repaired_panels": final_contract_meta.get("repaired_panels", 0),
            "escalated_panels": final_contract_meta.get("requires_gpt54_audit", 0),
            "events": final_contract_meta.get("events", 0),
            "planning_profile": profile.name,
        },
    )
    _wf(
        "deterministic_repairs",
        "done",
        {
            "panels": len(final_panels),
            "dialogue_panels": sum(1 for p in final_panels if p.get("dialog")),
            "missing_dialogue_count": lettering_meta.get("missing_dialogue_count", 0),
            "caption_repaired_count": lettering_meta.get("caption_repaired_count", 0),
            "caption_split_count": lettering_meta.get("caption_split_count", 0),
            **critique_meta,
        },
    )

    summary = (
        f"Sentence-first deterministic adaptation with {len(clauses)} clause beats "
        f"(forced_newline_splits={split_stats.get('forced_newline_splits', 0)}, "
        f"short_merges={split_stats.get('short_merges', 0)}, "
        f"llm_unit_merges={split_stats.get('llm_merges', 0)}). "
        f"Env window and co-location constraints active."
    )
    question_links = sum(1 for c in clauses if c.get("question_identity_link_applied"))
    result = {
        "chapter_title": f"Chapter {chapter_number}",
        "chapter_summary": summary,
        "panels": final_panels,
        "target_panels": max(target_panels, len(clauses)),
        "actual_panels": len(final_panels),
        "windows_used": 1,
        "clause_units": len(clauses),
        "sentence_split_stats": split_stats,
        "question_identity_links": question_links,
        "spatial_ledger_meta": spatial_meta,
        "narrative_contract_meta": final_contract_meta,
        "lettering_payload_meta": lettering_meta,
        "contextualizer_meta": contextualizer_stats,
        "specialist_meta":     specialist_stats,
        "master_context_meta": master_context_meta,
        "wide_context_meta":   wide_context_meta,
        "chronology_guard_meta": chronology_meta,
        "visual_state_ledger_meta": visual_state_meta,
        "impact_event_guard_meta": impact_event_meta,
        "scene_object_ledger_meta": scene_object_meta,
        "cast_presence_guard_meta": cast_presence_meta,
        "location_persistence_guard_meta": location_persistence_meta,
        "prompt_audit":        (
            (master_context_meta.get("prompt_audit") if isinstance(master_context_meta, dict) else None)
            or (wide_context_meta.get("prompt_audit") if isinstance(wide_context_meta, dict) else None)
        ),
        "adjudication_report": (
            (master_context_meta.get("adjudication_report") if isinstance(master_context_meta, dict) else None)
            or (wide_context_meta.get("adjudication_report") if isinstance(wide_context_meta, dict) else None)
        ),
        "comprehension":       comprehension,
        "comprehension_meta":  comprehension_stats,
        "planning_profile":    profile.name,
        "planning_cache":      {"hit": False, "cache_key": cache_key},
        "planning_cost_estimate": {
            "budget_usd": budget_meter.budget_usd,
            "estimated_spent_usd": budget_meter.spent_estimate_usd,
            "quotes": budget_meter.quotes,
        },
        "planning_models":     model_overrides,
    }
    cache_path = save_cached_plan(cache_key, result) if profile.cache_plans else None
    if cache_path:
        result["planning_cache"]["path"] = str(cache_path)
    return result


def _build_character_info(bible: dict) -> str:
    """
    Build a character reference block for the system prompt.
    Groups by presence type so the planner knows who to draw vs reference.
    """
    chars = bible.get("characters", {})
    if not chars:
        return "No characters defined."

    groups = {"active": [], "mentioned": [], "background": []}
    for name, desc in chars.items():
        presence = desc.get("presence", "active")
        group = groups.get(presence, groups["active"])

        parts = [f"  {name} [{presence.upper()}]: {desc.get('age_appearance', '?')}, {desc.get('gender_presentation', '?')}"]
        if presence == "active":
            parts.append(f"    Hair: {desc.get('hair', '?')}, Eyes: {desc.get('eyes', '?')}")
            parts.append(f"    Outfit: {desc.get('signature_outfit', '?')}")
            parts.append(f"    Features: {desc.get('distinctive_features', 'none')}")
            transforms = desc.get("transformations", {})
            if transforms:
                parts.append("    TRANSFORMATIONS:")
                for state_name, state_desc in transforms.items():
                    parts.append(f"      → {state_name}: {state_desc.get('visual', '?')} "
                               f"(trigger: {state_desc.get('trigger', '?')})")
        elif presence == "mentioned":
            parts.append(f"    ⚠ MENTIONED ONLY — do NOT draw in full. Use thought/flashback/silhouette.")
        group.append("\n".join(parts))

    lines = []
    if groups["active"]:
        lines.append("ACTIVE CHARACTERS (draw in full):")
        lines.extend(groups["active"])
    if groups["mentioned"]:
        lines.append("\nMENTIONED-ONLY (thought bubbles / silhouettes only):")
        lines.extend(groups["mentioned"])
    if groups["background"]:
        lines.append("\nBACKGROUND (basic visual, no detail needed):")
        lines.extend(groups["background"])

    return "\n".join(lines)


# ── Chapter splitting (unchanged) ────────────────────────────────────────────

def split_book_into_chapters(
    text: str,
    max_chars_per_chapter: int = 25000,
) -> list[dict]:
    import re

    # Match many chapter marker styles across languages
    chapter_pattern = re.compile(
        r'\n\s*('
        r'chapter\s+\w+'                     # English: Chapter 1
        r'|capitolo\s+\w+'                   # Italian: Capitolo 1
        r'|episodio\s+\w+'                   # Italian: Episodio 1
        r'|episode\s+\w+'                    # English: Episode 1
        r'|part\s+\w+'                       # Part 1
        r'|section\s+\w+'                    # Section 1
        r'|prologue|prologo|preludio'        # Prologue variants
        r'|epilogue|epilogo'                 # Epilogue variants
        r'|atto\s+\w+'                       # Italian: Atto I
        r'|libro\s+\w+'                      # Italian: Libro 1
        r'|volume\s+\w+'                     # Volume 1
        r'|\*\s*\*\s*\*'                     # *** separator
        r')',
        re.IGNORECASE,
    )
    splits = [m.start() for m in chapter_pattern.finditer(text)]

    if len(splits) >= 2:
        segments = []
        boundaries = [0] + splits + [len(text)]
        for i in range(len(boundaries) - 1):
            chunk = text[boundaries[i]:boundaries[i + 1]].strip()
            if not chunk:
                continue
            while len(chunk) > max_chars_per_chapter:
                mid = max_chars_per_chapter
                cut = chunk.rfind('\n\n', 0, mid)
                if cut == -1 or cut < mid // 2:
                    cut = chunk.rfind('. ', 0, mid)
                if cut == -1 or cut < mid // 2:
                    cut = chunk.rfind(' ', 0, mid)
                if cut == -1:
                    cut = mid
                else:
                    cut += 1
                segments.append(chunk[:cut].strip())
                chunk = chunk[cut:].strip()
            if chunk:
                segments.append(chunk)
    else:
        segments = []
        start = 0
        while start < len(text):
            end = start + max_chars_per_chapter
            if end < len(text):
                cut = text.rfind('\n\n', start, end)
                if cut == -1 or cut <= start:
                    cut = text.rfind('. ', start, end)
                if cut == -1 or cut <= start:
                    cut = text.rfind(' ', start, end)
                if cut == -1 or cut <= start:
                    cut = end
                else:
                    cut += 1
                end = cut
            segments.append(text[start:end].strip())
            start = end

    # ── Merge small adjacent scenes into proper chapters ──
    # A "chapter" should be ~15-25K chars containing multiple scenes.
    # Don't make chapters with only 600 chars (tiny scenes).
    MIN_CHAPTER_CHARS = 12000
    merged = []
    buffer = ""
    for seg in segments:
        if not seg:
            continue
        if len(buffer) + len(seg) + 2 <= max_chars_per_chapter:
            buffer = (buffer + "\n\n" + seg) if buffer else seg
        else:
            # Current buffer is full enough — flush it
            if buffer:
                merged.append(buffer)
            buffer = seg
        # If buffer reached the minimum, we can keep extending only until max
        if len(buffer) >= max_chars_per_chapter:
            merged.append(buffer)
            buffer = ""
    if buffer:
        # Append remaining buffer to last chapter if it's small
        if merged and len(buffer) < MIN_CHAPTER_CHARS and len(merged[-1]) + len(buffer) + 2 <= max_chars_per_chapter:
            merged[-1] = merged[-1] + "\n\n" + buffer
        else:
            merged.append(buffer)

    return [
        {"chapter_number": i + 1, "text": seg}
        for i, seg in enumerate(merged)
        if seg
    ]


# ── Cost estimation ──────────────────────────────────────────────────────────

def estimate_manga_cost(
    chapters: list[dict] | int,
    style: str,
    tier: str,
) -> dict:
    if isinstance(chapters, int):
        chapter_count = chapters
        word_counts   = [3000] * chapter_count
        chapter_texts = [""] * chapter_count
    else:
        chapter_count = len(chapters)
        word_counts   = [
            ch.get("word_count") or len(ch.get("text", "").split())
            for ch in chapters
        ]
        chapter_texts = [ch.get("text", "") for ch in chapters]

    chapter_panels = [
        estimate_panels_for_chapter(wc, style, txt)
        for wc, txt in zip(word_counts, chapter_texts)
    ]
    total_panels   = sum(chapter_panels)
    ppp            = PANELS_PER_PAGE.get(style, 6)
    total_pages    = sum(math.ceil(p / ppp) for p in chapter_panels)

    try:
        from manga_agents.panel_director import estimate_cost_per_panel
        image_cost_per_panel = estimate_cost_per_panel(tier)
    except Exception:
        image_cost_per_panel = {
            "budget":   0.018,
            "standard": 0.061,
            "premium":  0.180,
        }.get(tier, 0.061)

    try:
        from manga_agents.planning_profile import estimate_llm_cost_usd, get_profile
        profile = get_profile(os.getenv("MANGA_PLANNING_PROFILE"), tier=tier)
        avg_chars = max(8000, int(sum(len(t or "") for t in chapter_texts) / max(1, chapter_count)))
        # One macro read, spatial/context/dialogue passes, and a specialist
        # council. This is a planning estimate, not a provider invoice.
        llm_cost_per_chapter = {
            "preview": estimate_llm_cost_usd(model=profile.macro_model, input_chars=avg_chars, output_tokens=9000),
            "balanced": (
                estimate_llm_cost_usd(model=profile.macro_model, input_chars=avg_chars * 4, output_tokens=36000)
                + estimate_llm_cost_usd(model=profile.cinematic_model, input_chars=avg_chars, output_tokens=9000)
            ),
            "premium": (
                estimate_llm_cost_usd(model=profile.macro_model, input_chars=avg_chars * 5, output_tokens=52000)
                + estimate_llm_cost_usd(model=profile.cinematic_model, input_chars=avg_chars, output_tokens=9000)
            ),
        }.get(profile.name, 0.35)
    except Exception:
        profile = None
        llm_cost_per_chapter = {"budget": 0.08, "standard": 0.20, "premium": 0.35}.get(tier, 0.20)

    img_cost  = total_panels * image_cost_per_panel
    llm_cost  = chapter_count * llm_cost_per_chapter
    total_usd = img_cost + llm_cost
    credits   = max(1, int(total_usd / 0.01))

    return {
        "chapters":        chapter_count,
        "total_panels":    total_panels,
        "total_pages":     total_pages,
        "cost_usd":        round(total_usd, 2),
        "credits":         credits,
        "per_chapter": [
            {
                "chapter":  i + 1,
                "words":    word_counts[i],
                "panels":   chapter_panels[i],
                "pages":    math.ceil(chapter_panels[i] / ppp),
            }
            for i in range(chapter_count)
        ],
        "breakdown": {
            "image_cost_usd": round(img_cost, 2),
            "llm_cost_usd":   round(llm_cost, 2),
            "planning_profile": getattr(profile, "name", None),
        },
    }
