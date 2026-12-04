"""
Pyxel Oracle — PanelDirector
v10 — Defaults manga rendering to GPT Image 2 for better story intent,
      staging, and instruction following. Seedream remains available through
      MANGA_IMAGE_MODEL=seedream/flux_2_pro/flux_2_max.

     The GPT Image path sanitizes renderer prompts before API calls and
     fails fast on non-retryable safety blocks.
"""

import asyncio
import base64
import io
import os
import re
import httpx
import random
from PIL import Image
from manga_agents.prompt_builder import (
    _detect_hybrid_panel_focus,
    build_panel_prompt,
    get_image_size,
)

MAX_RETRIES = 4


class RendererPromptSafetyError(RuntimeError):
    """Raised when the image provider rejects a prompt for safety/moderation."""


def _env_on(name: str, default: str = "1") -> bool:
    return (os.getenv(name) or default).strip().lower() not in {"0", "false", "off", "no"}

# Displayed per-panel cost meter for the default tier routing below. GPT-image-2
# is token-billed, so the real charge varies with prompt/reference/image-token
# use; these values are calibrated to the observed manga panel shape rather
# than only the flat output-image table.
COST_PER_PANEL = {
    "budget":   0.006,   # gpt-image-2 low, 1024 square baseline
    "standard": 0.053,   # gpt-image-2 medium, 1024 square baseline
    "premium":  0.211,   # gpt-image-2 high, 1024 square baseline
}

# Baseline square-image estimates from OpenAI's public calculator/pricing
# table. Real edit/reference-heavy panels can be higher because reference
# images add input-image tokens; this meter is a floor, not an invoice.
MODEL_COST_PER_PANEL = {
    "gpt_image_1_mini": {"budget": 0.005, "standard": 0.020, "premium": 0.055},
    "gpt_image_1":      {"budget": 0.009, "standard": 0.034, "premium": 0.133},
    "gpt_image_1.5":    {"budget": 0.009, "standard": 0.034, "premium": 0.133},
    "gpt_image_2":      {"budget": 0.006, "standard": 0.053, "premium": 0.211},
    "flux_2_pro":       {"budget": 0.045, "standard": 0.055, "premium": 0.075},
    "flux_2_max":       {"budget": 0.085, "standard": 0.095, "premium": 0.120},
    "seedream":         {"budget": 0.030, "standard": 0.030, "premium": 0.040},
}

QUALITY_MAP = {
    "budget":   "low",
    "standard": "medium",
    "premium":  "high",
}

# ── Image-model routing (Phase 1) ─────────────────────────────────────────────
# Env override: MANGA_IMAGE_MODEL=gpt_image_2 | gpt_image_1.5 |
# gpt_image_1_mini | flux_2_pro | flux_2_max | seedream. When unset, budget
# uses GPT Image 2 low for cheap canaries, standard uses GPT Image 1.5 medium,
# and premium stays on GPT Image 2 high.
TIER_IMAGE_MODEL = {
    "budget":   "gpt_image_2",
    "standard": "gpt_image_1.5",
    "premium":  "gpt_image_2",
}

SEEDREAM_MAX_REFS = 10           # Seedream 4 accepts up to 14; keep headroom.
SEEDREAM_PROMPT_CAP = 3500       # safety cap below Seedream's ~4k soft limit.
OPENAI_MAX_REFS = 8              # Keep image-token cost bounded per panel.
FLUX2_MAX_REFS = 8               # Replicate/BFL FLUX.2 Pro/Max API cap.
FLUX2_PROMPT_CAP = 4200          # Keep JSON payloads compact and stable.
FLUX2_REF_MAX_SIDE = 640         # Compress refs to control input-MP billing.
FLUX2_MODEL_SLUGS = {
    "flux_2_pro": "black-forest-labs/flux-2-pro",
    "flux_2_max": "black-forest-labs/flux-2-max",
}


def _resolve_image_model(tier: str) -> str:
    override = (os.getenv("MANGA_IMAGE_MODEL") or "").strip().lower()
    if override:
        return override
    return TIER_IMAGE_MODEL.get(tier, "seedream")


def _normalise_image_model(name: str) -> str:
    raw = (name or "").strip().lower().replace("-", "_")
    compact = raw.replace("_", "").replace(".", "")
    if raw in ("gpt", "gpt2", "gpt_image", "gptimage", "gpt_image_2", "gpt_image2", "gptimage2", "image_2"):
        return "gpt_image_2"
    if compact in ("gptimage2", "image2"):
        return "gpt_image_2"
    if compact in ("gptimage15", "image15"):
        return "gpt_image_1.5"
    if compact in ("gptimage1mini", "gptimage1min", "image1mini"):
        return "gpt_image_1_mini"
    if compact in ("gptimage1", "image1"):
        return "gpt_image_1"
    if raw in ("gpt_image_1_5", "gpt_image_1.5", "gpt_image15", "gptimage15"):
        return "gpt_image_1.5"
    if raw in ("gpt_image_1_mini", "gpt_image_1mini", "gptimage1mini", "image_1_mini"):
        return "gpt_image_1_mini"
    if raw in ("gpt_image_1", "gptimage1", "image_1"):
        return "gpt_image_1"
    if compact in ("flux", "flux2", "flux2pro", "fluxpro"):
        return "flux_2_pro"
    if compact in ("flux2max", "fluxmax"):
        return "flux_2_max"
    if raw in ("flux", "flux2", "flux_2", "flux_2_pro", "flux2pro", "flux_pro", "fluxpro"):
        return "flux_2_pro"
    if raw in ("flux_2_max", "flux2max", "flux_max", "fluxmax"):
        return "flux_2_max"
    if raw in ("seedream", "seedream4", "seedream_4"):
        return "seedream"
    return raw


def _openai_image_api_model(model_choice: str) -> str:
    model_choice = _normalise_image_model(model_choice)
    if model_choice == "gpt_image_1_mini":
        return "gpt-image-1-mini"
    if model_choice == "gpt_image_1":
        return "gpt-image-1"
    if model_choice == "gpt_image_1.5":
        return "gpt-image-1.5"
    return "gpt-image-2"


def estimate_cost_per_panel(tier: str, model_choice: str | None = None) -> float:
    """Return the UI/telemetry cost estimate for the active manga image route."""
    route = _normalise_image_model(model_choice or _resolve_image_model(tier))
    table = MODEL_COST_PER_PANEL.get(route) or MODEL_COST_PER_PANEL["gpt_image_2"]
    return float(table.get(tier) or table.get("standard") or COST_PER_PANEL.get(tier, 0.061))


def _smart_image_routing_enabled() -> bool:
    v = (os.getenv("MANGA_SMART_IMAGE_ROUTING") or "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def _hybrid_preview_routing_enabled() -> bool:
    """
    Keep preview runs single-renderer by default. Mixing mini and GPT Image 2
    inside one chapter can create exactly the kind of subtle identity drift we
    are trying to diagnose.
    """
    v = (os.getenv("MANGA_ALLOW_HYBRID_PREVIEW") or "0").strip().lower()
    return v not in ("0", "false", "no", "off")


def _fixed_renderer_canary_enabled() -> bool:
    v = (os.getenv("MANGA_FIXED_RENDERER_CANARY") or "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def _panel_needs_intent_model(panel: dict) -> bool:
    """
    Cheaper/reference-heavy renderers are useful for likeness, but can drift
    toward front-facing posed figures. Route high-intent manga beats to GPT
    Image 2, which has been better at action, reaction, and spatial staging.
    """
    blob = " ".join(
        str(panel.get(k) or "")
        for k in (
            "setting", "action", "caption", "scene_understanding_llm",
            "camera_notes", "beat_type", "shot_type",
        )
    ).lower()
    chars = [c for c in (panel.get("characters_present") or []) if str(c).strip()]
    if len(chars) >= 2 and any(k in blob for k in ("reaction", "reazione", "dietro", "behind", "foreground", "background", "profondit", "depth")):
        return True
    if any(k in blob for k in (
        "fight", "combat", "scontro", "pre-scontro", "duello", "sfida", "faceoff",
        "attacc", "colpis", "pugno", "calcio", "impatto", "aura",
        "corre", "correndo", "fuga", "rifugio", "scappa", "mid-stride",
        "indietreg", "sobbalz", "orrore", "terror", "paura", "spavent",
        "minaccia", "nemesis", "nemico", "ombra", "shadow", "materializz",
        "door close-up", "porta chiusa", "offscreen parent",
        "no side-by-side", "no shoulder-to-shoulder", "staging",
    )):
        return True
    return False


def _select_image_model_for_panel(panel: dict, tier: str) -> str:
    base = _normalise_image_model(_resolve_image_model(tier))
    if _fixed_renderer_canary_enabled() and (os.getenv("MANGA_IMAGE_MODEL") or "").strip():
        return base
    forced = _normalise_image_model(
        str(panel.get("image_model") or panel.get("render_model") or "")
    )
    if forced:
        return forced
    if base == "seedream" and _smart_image_routing_enabled() and _panel_needs_intent_model(panel):
        return "gpt_image_2"
    if (
        base == "gpt_image_1_mini"
        and _hybrid_preview_routing_enabled()
        and _panel_needs_intent_model(panel)
    ):
        return "gpt_image_2"
    return base


def _resolve_replicate_token(replicate_token: str | None) -> str | None:
    if replicate_token:
        return replicate_token
    env_tok = os.getenv("REPLICATE_API_TOKEN") or os.getenv("REPLICATE_TOKEN")
    if env_tok:
        return env_tok
    # Fallback: read from configs/model_config.yaml so users who keep their
    # keys in the project config (rather than persistent env vars) still get
    # the Seedream path. Cheap one-shot read; result is small.
    try:
        from pathlib import Path
        cfg = Path(__file__).resolve().parent.parent / "configs" / "model_config.yaml"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8")
            m = re.search(r'replicate_api_key:\s*["\']([^"\']+)["\']', txt)
            if m:
                return m.group(1).strip() or None
    except Exception:
        pass
    return None


def manga_panel_rendering_enabled() -> bool:
    """Panel image API calls only when MANGA_GENERATE_PANELS is 1/true/on (default: off)."""
    v = (os.getenv("MANGA_GENERATE_PANELS") or "0").strip().lower()
    return v in ("1", "true", "yes", "on")


async def _post_openai_images_with_retry(
    *,
    openai_api_key: str,
    payload: dict,
    timeout_s: int = 180,
    max_attempts: int = 6,
    base_delay_s: float = 2.0,
    error_context: str = "",
) -> dict:
    last_error: Exception | None = None
    url = "https://api.openai.com/v1/images/generations"
    headers = {"Authorization": f"Bearer {openai_api_key}"}
    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code in {429, 500, 502, 503, 504}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:350]
                raise httpx.HTTPStatusError(
                    f"transient_openai_error status={resp.status_code} request_id={req_id} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            # Non-retryable client errors (400, 401, 403, 404, 422): surface
            # the actual API error message and FAIL FAST so the caller's
            # higher-level retry loop (which mutates the prompt) gets a chance
            # — and so we don't burn 5 retries on a content-policy rejection.
            if 400 <= resp.status_code < 500 and resp.status_code not in {408, 409, 425, 429}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:600]
                ctx = f" [{error_context}]" if error_context else ""
                print(
                    f"[panel_director] OpenAI {resp.status_code} (non-retryable){ctx} "
                    f"request_id={req_id} body={body_preview}",
                    flush=True,
                )
                raise httpx.HTTPStatusError(
                    f"openai_client_error status={resp.status_code} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp.json()
        except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.NetworkError, httpx.HTTPStatusError) as e:
            last_error = e
            # Don't retry HTTPStatusError raised for non-retryable 4xx — those
            # are content/auth/schema errors that won't fix themselves.
            if (
                isinstance(e, httpx.HTTPStatusError)
                and e.response is not None
                and 400 <= e.response.status_code < 500
                and e.response.status_code not in {408, 409, 425, 429}
            ):
                break
            if attempt >= max_attempts - 1:
                break
            delay_s = min(base_delay_s * (2 ** attempt), 30.0) + random.uniform(0.0, 0.9)
            ctx = f" for {error_context}" if error_context else ""
            print(
                f"[panel_director] OpenAI retry {attempt + 1}/{max_attempts - 1}{ctx}: {e}. "
                f"Sleeping {delay_s:.1f}s",
                flush=True,
            )
            await asyncio.sleep(delay_s)
        except Exception as e:
            last_error = e
            break
    if last_error:
        raise last_error
    raise RuntimeError("openai_image_request_failed")


async def _post_openai_image_edit_with_retry(
    *,
    openai_api_key: str,
    data: dict,
    files: list[tuple[str, tuple[str, bytes, str]]],
    timeout_s: int = 220,
    max_attempts: int = 4,
    base_delay_s: float = 2.0,
    error_context: str = "",
) -> dict:
    last_error: Exception | None = None
    url = "https://api.openai.com/v1/images/edits"
    headers = {"Authorization": f"Bearer {openai_api_key}"}
    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(url, headers=headers, data=data, files=files)
            if resp.status_code in {429, 500, 502, 503, 504}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:350]
                raise httpx.HTTPStatusError(
                    f"transient_openai_edit_error status={resp.status_code} request_id={req_id} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            if 400 <= resp.status_code < 500 and resp.status_code not in {408, 409, 425, 429}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:600]
                ctx = f" [{error_context}]" if error_context else ""
                print(
                    f"[panel_director] OpenAI edit {resp.status_code} (non-retryable){ctx} "
                    f"request_id={req_id} body={body_preview}",
                    flush=True,
                )
                raise httpx.HTTPStatusError(
                    f"openai_edit_client_error status={resp.status_code} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp.json()
        except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.NetworkError, httpx.HTTPStatusError) as e:
            last_error = e
            if (
                isinstance(e, httpx.HTTPStatusError)
                and e.response is not None
                and 400 <= e.response.status_code < 500
                and e.response.status_code not in {408, 409, 425, 429}
            ):
                break
            if attempt >= max_attempts - 1:
                break
            delay_s = min(base_delay_s * (2 ** attempt), 30.0) + random.uniform(0.0, 0.9)
            ctx = f" for {error_context}" if error_context else ""
            print(
                f"[panel_director] OpenAI edit retry {attempt + 1}/{max_attempts - 1}{ctx}: {e}. "
                f"Sleeping {delay_s:.1f}s",
                flush=True,
            )
            await asyncio.sleep(delay_s)
        except Exception as e:
            last_error = e
            break
    if last_error:
        raise last_error
    raise RuntimeError("openai_image_edit_request_failed")


def reset_introduced_chars():
    pass


def _to_grayscale(img_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(img_bytes)).convert("L").convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _as_png_reference(img_bytes: bytes) -> bytes:
    try:
        img = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return img_bytes


_RENDERER_SAFETY_REWRITES = (
    (r"\bblood rain\b", "dark crimson rain"),
    (r"\bpioggia di sangue\b", "pioggia rosso scuro"),
    (r"\bsangue\b", "liquido rosso scuro"),
    (r"\bblood\b", "dark crimson liquid"),
    (r"\bred stains?\s+at\s+the\s+mouth\b", "dark crimson ritual marks near the mouth"),
    (r"\bmouth\s+stained\s+with\s+red\b", "mouth marked with dark crimson color"),
    (r"\bflesh/clothing\b", "clothing"),
    (r"\bflesh\b", "clothing"),
    (r"\bseduzion[ea]\b", "mysterious presence"),
    (r"\bseductively\b", "quietly"),
    (r"\bseductive\b", "mysterious"),
    (r"\bseducing\b", "beckoning"),
    (r"\bperversione\b", "menacing surreal energy"),
    (r"\bpervers[aoei]?\b", "menacing"),
    (r"\bperverse\b", "menacing"),
    (r"\bprovocazion[ea]\b", "bold theatrical presence"),
    (r"\bprovocant[ei]\b", "bold"),
    (r"\bprovocative\b", "bold"),
    (r"\bsexy[-\s]?shop\b", "odd specialty shop"),
    (r"\bsexy\b", "flashy"),
    (r"\berotic[ao]?\b", "dramatic"),
    (r"\berotismo\b", "dramatic tension"),
    (r"\bsensual[ei]?\b", "elegant"),
    (r"\bintimacy\b", "private moment"),
    (r"\bintimità\b", "momento privato"),
    (r"\battillati\b", "aderenti e non espliciti"),
    (r"\btight\s+leggings\b", "striped fitted lower-body markings"),
    (r"\blingerie\b", "stylized costume"),
    (r"\bbreasts?\b", "torso"),
    (r"\btetta\b", "torace"),
    (r"\btoys\b", "props"),
    (r"\bgiocattoli\b", "oggetti scenici"),
    (r"\bciclo\b", "misterioso impedimento"),
)


_RENDERER_SAFETY_RISK_PATTERNS = (
    r"\bseduzion[ea]\b",
    r"\bseductiv(?:e|ely)\b",
    r"\bperversione\b",
    r"\bperverse\b",
    r"\bprovocazion[ea]\b",
    r"\bprovocative\b",
    r"\bsexy[-\s]?shop\b",
    r"\bsexy\b",
    r"\berotic[ao]?\b",
    r"\bsensual[ei]?\b",
    r"\blingerie\b",
    r"\bbreasts?\b",
    r"\btetta\b",
)


def _renderer_safe_visual_text(text: str) -> str:
    out = str(text or "")
    for pat, repl in _RENDERER_SAFETY_REWRITES:
        out = re.sub(pat, repl, out, flags=re.IGNORECASE)
    return out


def _renderer_prompt_safety_issues(prompt: str) -> list[str]:
    issues: list[str] = []
    for pat in _RENDERER_SAFETY_RISK_PATTERNS:
        if re.search(pat, prompt or "", flags=re.IGNORECASE):
            issues.append(f"renderer_safety_risk:{pat}")
    return issues


def _http_error_body_text(error: httpx.HTTPStatusError) -> str:
    try:
        return error.response.text or ""
    except Exception:
        return str(error)


def _is_safety_block_error(error: httpx.HTTPStatusError) -> bool:
    body = _http_error_body_text(error).lower()
    return any(
        marker in body
        for marker in (
            "safety system",
            "moderation",
            "content policy",
            "policy violation",
            "rejected",
            "sexual",
            "unsafe",
            "content_filter",
        )
    )


def _sanitize_prompt(prompt: str) -> str:
    """
    Strip content that commonly triggers OpenAI content filters:
    - Explicit violence descriptions
    - Anything sexual
    - Excessive length (cap at 4000 chars)
    Also strip non-ASCII control characters that cause 400 errors.
    """
    # Remove control characters except newlines
    prompt = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', prompt)
    prompt = _renderer_safe_visual_text(prompt)

    # Keep both head and tail so end-of-prompt identity locks are preserved.
    if len(prompt) > 4000:
        head = prompt[:2400]
        tail = prompt[-1500:]
        prompt = head + "\n\n[...trimmed for API stability...]\n\n" + tail

    return prompt


def _trim_prompt_preserve_tail(prompt: str, cap: int) -> str:
    """
    Seedream continuity relies heavily on the end-of-prompt identity lock, so
    we never hard-cut from the front only. Keep both the early scene setup and
    the late identity/transformation constraints.
    """
    if len(prompt) <= cap:
        return prompt
    marker = "\n\n[...trimmed for Seedream length cap...]\n\n"
    anchor_idx = prompt.rfind("IDENTITY ANCHOR")
    if anchor_idx != -1:
        anchor_start = max(0, anchor_idx - 120)
        anchor_tail = prompt[anchor_start:]
        if len(anchor_tail) + len(marker) + 500 <= cap:
            head_budget = max(400, cap - len(anchor_tail) - len(marker))
            return prompt[:head_budget] + marker + anchor_tail
    tail_budget = min(1400, max(900, cap // 3))
    head_budget = max(400, cap - tail_budget - len(marker))
    return prompt[:head_budget] + marker + prompt[-tail_budget:]


def _bible_character_identity_line(name: str, bible: dict | None) -> str:
    meta = ((bible or {}).get("characters") or {}).get(name) or {}
    parts: list[str] = []
    fields = (
        ("gender", "gender_presentation"),
        ("age", "age_appearance"),
        ("skin", "skin"),
        ("hair", "hair"),
        ("eyes", "eyes"),
        ("build", "build"),
        ("outfit", "signature_outfit"),
        ("features", "distinctive_features"),
    )
    for label, key in fields:
        val = str(meta.get(key) or "").strip()
        if val and val.lower() not in {"unspecified", "none", "null", "n/a"}:
            parts.append(f"{label}={val[:120]}")
    return f"{name}: " + " | ".join(parts) if parts else f"{name}: match reference sheet exactly"


def _character_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())

def _build_compact_reference_prompt(
    *,
    panel: dict,
    bible: dict | None,
    style: str,
    color_mode: str,
    prompt: str,
) -> str:
    """
    Compact prompt for shorter/cheaper reference-image renderers. Instead of
    chopping a GPT Image 2-oriented prompt in the middle, build a complete
    version that keeps scene intent, staging, identity, and transformation locks.
    """
    setting = str(panel.get("setting") or "").strip()
    action = str(panel.get("action") or "").strip()
    caption = str(panel.get("caption") or "").strip()
    camera = str(panel.get("camera_notes") or "").strip()
    shot = str(panel.get("shot_type") or "MS").strip()
    layout = str(panel.get("layout_importance") or "normal").strip()
    lock_text = str(panel.get("character_visual_locks_text") or "").strip()
    transformation = _build_transformation_lock(panel)
    focus = _detect_hybrid_panel_focus(panel, bible or {})
    hybrid_target = str(focus.get("target") or "").strip()
    observers = [str(o).strip() for o in (focus.get("observers") or []) if str(o).strip()]
    if hybrid_target:
        chars = [hybrid_target] + [o for o in observers if o != hybrid_target]
    else:
        chars = [str(c).strip() for c in (panel.get("characters_present") or []) if str(c).strip()]

    lines = [
        "STYLE: single colored manga panel, clean precise ink linework, cel shading, shounen manga, detailed background, no written text.",
        "OUTPUT: pure artwork only; no speech bubbles, captions, labels, logos, watermark, letters, or numbers.",
        "",
        "PANEL INTENT:",
        f"- Setting: {setting}",
        f"- Shot/layout: {shot}, {layout}",
        f"- Action: {action}",
    ]
    if caption:
        lines.append(f"- Story caption meaning only, do not draw text: {caption}")
    if camera:
        lines.append(f"- Camera/staging: {camera}")

    lines.extend([
        "",
        "STAGING RULES:",
        "- Integrate figures into the environment with contact shadows, occlusion, perspective, and depth.",
        "- Do not make a front-facing lineup or two characters standing like stickers on a background.",
        "- Use 3/4 angle, foreground/background depth, diagonal eyelines, and visible reaction/action relationship.",
    ])
    if len(chars) >= 2:
        lines.append("- Multi-character panel: make the subject hierarchy clear; secondary observers are smaller or foreground/background, not equal pose-sheet figures.")
    if hybrid_target:
        lines.append(f"- Visual focus: {hybrid_target} dominates the composition.")
    if observers:
        lines.append(f"- Observer-only characters stay fully human and secondary: {', '.join(observers[:3])}.")
    if transformation:
        lines.extend(["", transformation])
    elif any(k in f"{setting} {action} {camera}".lower() for k in ("chimera", "hybrid creature")):
        lines.extend([
            "",
            "HYBRID CREATURE LOCK: render the chimera as ONE SINGLE fused organism with one continuous body.",
        ])

    lines.extend(["", "CHARACTER REFERENCE LOCKS:"])
    if chars:
        for ch in chars:
            lines.append("- " + _bible_character_identity_line(ch, bible))
            lines.append(f"  Match the attached reference sheet for {ch}; preserve face, hair, body type, and palette.")
    else:
        lines.append("- No visible named characters unless the panel explicitly says otherwise.")
    if lock_text:
        lines.extend(["", "PLANNER VISUAL LOCKS:", lock_text])

    lines.extend([
        "",
        "ANTI-DRIFT:",
        "- Do not swap hair, eye color, outfit, gender, or age between characters.",
        "- Do not add extra named characters or duplicate versions of the same character.",
        "- Preserve the same faces and silhouettes as the attached sheets.",
    ])

    compact = "\n".join(line for line in lines if line is not None)
    if len(compact) <= SEEDREAM_PROMPT_CAP:
        return compact
    return _trim_prompt_preserve_tail(compact, SEEDREAM_PROMPT_CAP)


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name) or default))
    except Exception:
        return default


def _strip_dialogue_literals(text: str) -> str:
    out = re.sub(r"[\"“”«»][^\"“”«»]{1,260}[\"“”«»]", "", text or "")
    out = re.sub(r"\bCONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bNARRATIVE CONTRACT LOCK:[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDo not stage this as[^.]*\.?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"(?:Original outside context:\s*){1,}", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip(" .;")
    return out


def _low_prompt_time_lighting(panel: dict) -> str:
    lighting_lock = str(panel.get("lighting_lock") or "").strip()
    if lighting_lock:
        return lighting_lock
    time_lock = str(panel.get("time_of_day_lock") or panel.get("time_of_day") or "").strip().lower()
    if time_lock in {"night", "late_night"}:
        return "night continuity; fire glow may tint the scene if present, but it must not become daylight"
    if time_lock in {"morning", "afternoon", "day", "daylight"}:
        return "daylight continuity"
    if time_lock in {"evening", "sunset", "dusk"}:
        return "evening continuity"
    blob = " ".join(
        str(panel.get(k) or "")
        for k in ("setting", "action", "caption", "context_slice", "_source_excerpt")
    ).lower()
    if any(k in blob for k in ("notte", "night", "oscurità", "oscurita", "buio")):
        return "night continuity; red fire glow may tint the scene but must not become daylight"
    if any(k in blob for k in ("luce del giorno", "pieno giorno", "daylight", "morning", "mattina")):
        return "daylight continuity"
    if any(k in blob for k in ("incendio", "fire", "fiamme", "bagliore rossastro")):
        return "same scene lighting; fire glow only, no time jump"
    return "continue the established scene lighting"


def _clean_low_env_anchor(text: str) -> str:
    anchor = _strip_dialogue_literals(text)
    anchor = re.sub(
        r"(?:Interior bedroom/window vantage:\s*)?(?:indoor foreground with a visible window frame/glass,\s*)?"
        r"(?:outside landscape visible beyond the window\.?\s*){1,}",
        "interior window viewpoint with exterior visible beyond glass. ",
        anchor,
        flags=re.IGNORECASE,
    )
    anchor = re.sub(
        r"\bno\s+(?:bedroom|room|interior|indoor|window(?:-view)?|finestra|interno|camera)(?:\s*,?\s*no\s+(?:bedroom|room|interior|indoor|window(?:-view)?|finestra|interno|camera))*\.?",
        "",
        anchor,
        flags=re.IGNORECASE,
    )
    parts = [p.strip() for p in re.split(r"(?<=[.!?;])\s+|\s{2,}", anchor) if p.strip()]
    deduped: list[str] = []
    seen: set[str] = set()
    for part in parts:
        key = re.sub(r"[^a-z0-9à-ú]+", "", part.lower())[:90]
        if key and key not in seen:
            seen.add(key)
            deduped.append(part)
    return " ".join(deduped).strip()


def _low_prompt_chars(panel: dict, bible: dict | None, available_reference_sheets: set[str]) -> list[str]:
    payload = panel.get("lettering_payload") or {}
    contract = panel.get("narrative_contract") or {}
    visible = payload.get("visible_cast") or (contract.get("visible_cast") if isinstance(contract, dict) else None)
    chars = [str(c).strip() for c in (visible or panel.get("characters_present") or []) if str(c).strip()]
    forbidden = payload.get("forbidden_cast") or (contract.get("forbidden_cast") if isinstance(contract, dict) else [])
    forbidden = [str(c).strip() for c in (forbidden or []) if str(c).strip()]
    action = _strip_dialogue_literals(panel.get("action") or panel.get("scene_understanding_llm") or panel.get("caption") or "")
    if not action:
        action = "show the source story beat clearly through body language and staging"
    speaker_summary = str(payload.get("dialogue_owner_summary") or "").strip()
    if not speaker_summary:
        ds = panel.get("dialog") or []
        if ds:
            owners = []
            for d in ds:
                ch = str(d.get("character") or "Unknown").strip()
                if ch.lower() == "narrator":
                    owners.append("narrator caption only")
                else:
                    owners.append(f"{ch} speaks")
            speaker_summary = "; ".join(dict.fromkeys(owners))
        else:
            speaker_summary = "no spoken dialogue"
    body_summary = str(payload.get("body_location_summary") or "").strip()
    if not body_summary and isinstance(contract, dict):
        body = contract.get("body_location_by_character") or {}
        body_summary = ", ".join(
            f"{name}={loc.get('macro_env')}/{loc.get('micro_env')}"
            for name, loc in body.items()
            if isinstance(loc, dict)
        )
    if body_summary and chars:
        allowed_names = set(chars)
        filtered_parts = []
        for part in re.split(r"\s*,\s*", body_summary):
            name = part.split("=", 1)[0].strip()
            if name in allowed_names:
                filtered_parts.append(part)
        if filtered_parts:
            body_summary = ", ".join(filtered_parts)
    camera = str(payload.get("camera_location") or "").strip()
    if not camera and isinstance(contract, dict):
        cam = contract.get("camera_location") or {}
        if isinstance(cam, dict) and cam.get("macro_env"):
            camera = f"{cam.get('macro_env')}/{cam.get('micro_env') or 'scene'}"
    setting = _clean_low_env_anchor(panel.get("setting") or "")
    env_anchor = setting[:140] or camera or "stable scene background"
    caption = str(payload.get("narrator_caption") or panel.get("caption") or "").strip()
    caption_limit = min(120, _env_int("MANGA_CAPTION_MAX_CHARS", 140))
    shot = str(panel.get("shot_type") or "MS").strip()
    layout = str(panel.get("layout_importance") or "normal").strip()
    camera_angle = str(panel.get("camera_angle") or "").strip()
    camera_distance = str(panel.get("camera_distance") or "").strip()
    motion_type = str(panel.get("motion_type") or "").strip()
    slot_aspect = panel.get("_slot_aspect_hint")
    listener = ""
    panel_contract = panel.get("panel_contract") or {}
    if isinstance(panel_contract, dict):
        listener = str(panel_contract.get("listener_or_target") or "").strip()
    impact_target = str(payload.get("impact_target_summary") or "").strip()
    if not impact_target:
        event_lock = panel.get("catastrophic_event_lock") if isinstance(panel.get("catastrophic_event_lock"), dict) else {}
        if event_lock.get("target"):
            impact_target = f"massive falling object targets {event_lock.get('target')}; other cast observes"

    lines = [
        "MUST SHOW:",
        f"- Visible cast: {', '.join(chars) if chars else 'no named character visible'}",
        f"- Exact visible character count: {len(chars)}. "
        + (
            f"Draw only {', '.join(chars)}; no extra people, bodies, silhouettes, reflections, photos, or implied companions."
            if chars
            else "Draw no people, bodies, silhouettes, reflections, portraits, or character-like figures."
        ),
        f"- Forbidden cast: {', '.join(forbidden) if forbidden else 'none'}",
        f"- Dialogue ownership: {speaker_summary[:240]}. Literal words are added later as bubbles; draw no text.",
        f"- Action ownership: {action[:200]}",
        f"- Time/lighting: {_low_prompt_time_lighting(panel)}.",
    ]
    if impact_target:
        lines.append(f"- Catastrophic event target: {impact_target[:220]}.")
    object_locks = panel.get("persistent_object_locks") or payload.get("persistent_object_locks") or []
    catastrophic_object_present = False
    if object_locks:
        for lock in object_locks[:3]:
            if not isinstance(lock, dict):
                continue
            name = str(lock.get("canonical_name") or "persistent object").strip()
            visual = str(lock.get("canonical_visual") or "").strip()
            if str(lock.get("kind") or "").lower() == "catastrophic_object" or "catastrophic" in name.lower():
                catastrophic_object_present = True
            if visual:
                lines.append(f"- Persistent object continuity: {name}: {visual[:260]}.")
    if catastrophic_object_present:
        danger_target = ""
        if listener and listener in chars:
            danger_target = listener
        else:
            for lock in object_locks:
                if isinstance(lock, dict) and str(lock.get("target") or "").strip() in chars:
                    danger_target = str(lock.get("target") or "").strip()
                    break
        observers = [name for name in chars if name != danger_target]
        if danger_target and observers:
            lines.append(
                f"- Danger-zone staging: {danger_target} is the only character in the falling object's impact path. "
                f"{', '.join(observers)} must be far away at the frame edge/foreground/background, never side-by-side with {danger_target}, never directly under the object."
            )
    violent_event = str(payload.get("violent_event_summary") or "").strip()
    if not violent_event:
        event_lock = panel.get("violent_event_lock") if isinstance(panel.get("violent_event_lock"), dict) else {}
        if event_lock:
            target = event_lock.get("target") or "the affected character or object"
            violent_event = f"high-impact violent event focuses on {target}; do not stage it as calm posing"
    if violent_event:
        lines.append(f"- High-impact event emphasis: {violent_event[:220]}.")
    nonphysical_refs = panel.get("nonphysical_reference_cast") or payload.get("nonphysical_reference_cast") or []
    if nonphysical_refs:
        names = [
            str(item.get("name") if isinstance(item, dict) else item).strip()
            for item in nonphysical_refs
            if str(item.get("name") if isinstance(item, dict) else item).strip()
        ]
        if names:
            lines.append(
                f"- Referenced-only cast: {', '.join(dict.fromkeys(names))}. They are letters/memories/thoughts only; do not draw them as physical current-scene characters."
            )
    offscreen_only = panel.get("offscreen_only_cast") or payload.get("offscreen_only_cast") or []
    offscreen_only = [str(x).strip() for x in offscreen_only if str(x).strip()]
    if offscreen_only:
        lines.append(
            f"- Offscreen-only cast: {', '.join(dict.fromkeys(offscreen_only))}. They may exist nearby but must not appear in this panel or join the action."
        )
    if forbidden:
        lines.append(f"- Never depict forbidden cast even partially: {', '.join(forbidden[:8])}.")
    if listener:
        lines.append(f"- Speaker/listener or target staging: {listener[:180]}.")
    if caption:
        lines.append(f"- Narrator/context window: narrator caption only, complete phrase added later; do not draw text. Meaning: {caption[:caption_limit]}")
    if body_summary:
        lines.append(f"- Body locations: {body_summary[:220]}")
    if camera:
        lines.append(f"- Camera location: {camera}")
    if panel.get("location_ambiguity_mode") == "neutral_closeup_background":
        lines.append(
            "- Location ambiguity: exact place is not stated; use a tight expression close-up with neutral/abstract background, do not invent a detailed room or street."
        )
    if isinstance(contract, dict) and str(contract.get("allowed_view_mode") or "") == "through_window":
        lines.append(
            "- View/camera rule: visible characters stay physically inside; any exterior event is seen only beyond window/glass."
        )
    repair_lock = str(panel.get("repair_prompt_lock") or "").strip()
    if repair_lock:
        lines.extend(["", repair_lock[:900]])

    visual_states = panel.get("visual_state_locks") or payload.get("visual_state_locks") or {}
    if not isinstance(visual_states, dict):
        visual_states = {}
    active_forms = panel.get("active_form_locks") or payload.get("active_form_locks") or {}
    if isinstance(active_forms, dict):
        active_forms = {k: v for k, v in active_forms.items() if str(k).strip() in chars}
    for name, state in visual_states.items():
        if str(name).strip() in chars and isinstance(state, dict) and state.get("form"):
            active_forms[str(name).strip()] = str(state.get("form") or "")
    if isinstance(active_forms, dict) and active_forms:
        lines.extend(["", "ACTIVE FORM LOCKS:"])
        for name, desc in active_forms.items():
            if str(name).strip() in chars and str(desc).strip():
                lines.append(f"- {name}: {_renderer_safe_visual_text(str(desc).strip())[:300]}")
    injury_lines: list[str] = []
    for name, state in visual_states.items():
        if str(name).strip() not in chars or not isinstance(state, dict):
            continue
        injuries = [str(x).strip() for x in (state.get("injuries") or []) if str(x).strip()]
        if injuries:
            injury_lines.append(f"- {name}: {'; '.join(injuries)[:360]}")
    if injury_lines:
        lines.extend([
            "",
            "PERSISTENT INJURY / BATTLE DAMAGE LOCKS:",
            *injury_lines,
            "- These marks persist across panels until the source explicitly heals or clears them; do not revert to an unwounded reference-sheet body.",
        ])

    transformation = _build_transformation_lock(panel)
    if transformation:
        lines.extend(["", "TRANSFORMATION:", transformation])

    lines.extend([
        "",
        "COMPOSITION:",
        f"- Shot/layout: {shot}, {layout}.",
        f"- Camera intent: {camera_distance or 'medium'} distance, {camera_angle or 'three-quarter'} angle, {motion_type or 'still'} motion.",
        "- Prioritize who acts/speaks/listens over background detail.",
        "- Use active manga staging: 3/4 angle, diagonal eyelines, foreground/background depth, grounded feet, contact shadows.",
        "- Keep every face and speaking/reaction expression fully inside frame; avoid front-facing lineup.",
    ])
    if slot_aspect:
        try:
            lines.append(f"- Target panel aspect ratio: {float(slot_aspect):.2f}; compose to fit this slot without cropping faces.")
        except (TypeError, ValueError):
            pass
    render_size = str(panel.get("render_size") or "").strip()
    render_aspect = panel.get("render_target_aspect")
    if render_size:
        lines.append(f"- Render canvas: {render_size} ({render_aspect or 'slot-matched'} aspect), not a generic square unless the slot is square.")
    if panel.get("render_detail_tier") == "large_panel_detail":
        lines.append(
            "- Large-panel detail: use the extra space for dense ink texture, realistic anatomy, nuanced facial micro-expression, fabric folds, sweat/shadow detail, and layered environment depth."
        )
        if str(panel.get("shot_type") or "").upper() in {"ECU", "CU"}:
            lines.append(
                "- Emotional close-up: make the eyes, mouth tension, posture, and lighting carry the scene; avoid flat sticker posing."
            )
    if panel.get("render_quality_hint") == "gpt-image-2-high":
        lines.append("- Mega-panel direction: high-detail manga spectacle, strong scale contrast, tiny figures against the massive event.")
    if panel.get("cinematic_reason"):
        lines.append(f"- Visual reason: {str(panel.get('cinematic_reason'))[:180]}.")
    lines.extend([
        "",
        "ENVIRONMENT MINIMUM:",
        f"- Stable anchor: {env_anchor}",
        "- Keep the macro location and lighting/weather consistent; fine place names are optional in low mode.",
        "",
        "REFERENCE USE:",
    ])
    if chars:
        for ch in chars:
            if ch in available_reference_sheets:
                state = visual_states.get(ch) if isinstance(visual_states, dict) else None
                has_state_override = (
                    (isinstance(active_forms, dict) and active_forms.get(ch))
                    or (isinstance(state, dict) and (state.get("form") or state.get("injuries")))
                )
                if has_state_override:
                    lines.append(
                        f"- {ch}: use attached reference for identity/face only; visual state locks above control current form, wounds, clothing damage, limbs, and hybrid traits."
                    )
                else:
                    lines.append(f"- {ch}: match attached reference sheet exactly for face, hair, outfit, silhouette, and palette.")
            else:
                lines.append("- " + _bible_character_identity_line(ch, bible))
    else:
        lines.append("- No character reference should become an on-screen character unless listed above.")
    lines.extend([
        "",
        "STYLE: single clean colored manga panel, cel shading, pure artwork only.",
        "NO TEXT: no speech bubbles, captions, labels, letters, numbers, logos, or watermark inside the image.",
    ])
    return lines


def _build_low_intent_prompt(
    *,
    panel: dict,
    bible: dict | None,
    style: str,
    color_mode: str,
    prompt: str,
    available_reference_sheets: set[str] | None = None,
) -> str:
    """Intent-first prompt for GPT Image low quality / low token attention."""
    ref_names = available_reference_sheets or set()
    max_chars = _env_int("MANGA_LOW_PROMPT_MAX_CHARS", 1600)
    prompt_text = "\n".join(_low_prompt_chars(panel, bible, ref_names))
    if len(prompt_text) <= max_chars:
        return prompt_text
    # Remove low-priority environment/detail before cutting action or cast.
    prompt_text = re.sub(
        r"\nENVIRONMENT MINIMUM:\n(?:- .+\n?){1,3}",
        "\nENVIRONMENT MINIMUM:\n- Keep macro location and lighting/weather consistent.\n",
        prompt_text,
    )
    if len(prompt_text) <= max_chars:
        return prompt_text
    # Keep a clean compact reference footer instead of truncating through the
    # middle of per-character reference lines.
    reference_footer = "- Attached sheets define identities for every visible named character."
    if (
        "PERSISTENT INJURY / BATTLE DAMAGE LOCKS" in prompt_text
        or "ACTIVE FORM LOCKS" in prompt_text
        or "\nTRANSFORMATION:" in prompt_text
    ):
        reference_footer = (
            "- Attached sheets define identity/face only; active form and wound locks above "
            "override current body, outfit, battle damage, limbs, and hybrid traits."
        )
    prompt_text = re.sub(
        r"\nREFERENCE USE:\n.*?(?=\nSTYLE:|\nNO TEXT|\Z)",
        f"\nREFERENCE USE:\n{reference_footer}",
        prompt_text,
        flags=re.DOTALL,
    )
    if len(prompt_text) <= max_chars:
        return prompt_text
    keep = prompt_text[: max_chars - 180].rstrip()
    keep = re.sub(r"\nREFERENCE USE:\n.*\Z", "", keep, flags=re.DOTALL).rstrip()
    return keep + f"\nREFERENCE USE:\n{reference_footer}\nNO TEXT in the image."


def _qa_low_intent_prompt(
    prompt: str,
    panel: dict,
    available_reference_sheets: set[str] | None = None,
) -> list[str]:
    failures: list[str] = []
    head = prompt[:500].lower()
    if "must show" not in head or "visible cast" not in head or "action ownership" not in head:
        failures.append("cast_action_not_prioritized")
    if "dialogue ownership" not in head:
        failures.append("dialogue_ownership_not_prioritized")
    env_idx = prompt.lower().find("environment minimum")
    action_idx = prompt.lower().find("action ownership")
    if env_idx >= 0 and action_idx >= 0 and env_idx < action_idx:
        failures.append("environment_before_action")
    ref_names = available_reference_sheets or set()
    for ch in ref_names:
        m = re.search(rf"{re.escape(ch)}:[^\n]+", prompt, re.IGNORECASE)
        if m and re.search(r"\b(?:gender|age|skin|hair|eyes|build|outfit|features)=", m.group(0), re.IGNORECASE):
            failures.append(f"redundant_reference_identity:{ch}")
            break
    if len(prompt) > _env_int("MANGA_LOW_PROMPT_MAX_CHARS", 1600) + 80:
        failures.append("low_prompt_too_long")
    return failures


def _build_seedream_compact_prompt(
    *,
    panel: dict,
    bible: dict | None,
    style: str,
    color_mode: str,
    prompt: str,
) -> str:
    return _build_compact_reference_prompt(
        panel=panel,
        bible=bible,
        style=style,
        color_mode=color_mode,
        prompt=prompt,
    )


def _clean_flux_visual_text(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"\bnull\b\.?", "", text, flags=re.IGNORECASE).strip()
    # Strip direct quoted speech from renderer prompts. Lettering is handled
    # by the compositor, and FLUX otherwise tries to draw balloons itself.
    text = re.sub(r"[\"“”«»][^\"“”«»]{1,180}[\"“”«»]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .;")
    return text[:520]


def _build_flux2_compact_prompt(
    *,
    panel: dict,
    bible: dict | None,
    style: str,
    color_mode: str,
    prompt: str,
) -> str:
    """
    FLUX.2 reads negative instructions poorly, so this is a positive-only
    manga prompt: describe the desired composition, blank lettering-safe zones,
    exact cast, and reference usage without "no X" exclusion lists.
    """
    setting = str(panel.get("setting") or "").strip()
    action = str(panel.get("action") or "").strip()
    caption = str(panel.get("caption") or "").strip()
    scene_summary = _clean_flux_visual_text(panel.get("scene_understanding_llm"))
    visual_action = scene_summary or _clean_flux_visual_text(action) or _clean_flux_visual_text(caption)
    camera = str(panel.get("camera_notes") or "").strip()
    shot = str(panel.get("shot_type") or "MS").strip()
    layout = str(panel.get("layout_importance") or "normal").strip()
    lock_text = str(panel.get("character_visual_locks_text") or "").strip()
    focus = _detect_hybrid_panel_focus(panel, bible or {})
    hybrid_target = str(focus.get("target") or "").strip()
    observers = [str(o).strip() for o in (focus.get("observers") or []) if str(o).strip()]
    if hybrid_target:
        chars = [hybrid_target] + [o for o in observers if o != hybrid_target]
    else:
        chars = [str(c).strip() for c in (panel.get("characters_present") or []) if str(c).strip()]

    scene_blob = " ".join(
        str(panel.get(k) or "")
        for k in ("setting", "action", "caption", "context_slice", "scene_understanding_llm")
    ).lower()
    has_hybrid = "chimera" in scene_blob or "hybrid creature" in scene_blob

    color_line = (
        "full color Japanese action animation keyframe"
        if color_mode != "bw"
        else "black-and-white Japanese action animation keyframe with screentone-like ink values"
    )
    lines = [
        "STRICT RAW ILLUSTRATION ASSET: draw a single clean scene frame for later page assembly.",
        f"Create one {color_line}: clean precise ink linework, cel shading, shounen action energy, detailed believable backgrounds.",
        "The image contains only characters, scenery, props, lighting, and abstract unmarked shapes.",
        "Use facial expression, body posture, eyeline, lighting, and composition to convey emotion and intent.",
        "Keep quiet empty background texture near the upper-left and upper margins for later graphic design placement.",
        "Fill all four corners with continuous natural scene artwork matching the surrounding background.",
        "",
        "PANEL INTENT",
        f"Setting: {setting}",
        f"Shot and layout: {shot}, {layout}",
        f"Visual action: {visual_action}",
    ]
    if camera:
        lines.append(f"Camera and staging: {camera}")

    lines.extend([
        "",
        "COMPOSITION AND DYNAMISM",
        "Use active asymmetrical staging with 3/4 body angles, diagonal motion, foreground/background depth, contact shadows, occlusion, and clear eyelines.",
        "Integrate every figure physically into the setting with grounded feet, accurate scale, perspective, and environmental lighting.",
        "For multi-character panels, make the subject hierarchy obvious: primary subject largest or most lit, secondary observers smaller or offset in depth.",
        "Keep every visible face, head, and speaking expression fully inside the panel with breathing room.",
    ])
    if hybrid_target:
        lines.append(f"Primary visual focus: {hybrid_target}.")
    if observers:
        lines.append(f"Secondary fully-human observers: {', '.join(observers[:3])}.")
    if has_hybrid:
        lines.extend([
            "",
            "HYBRID CREATURE LOCK",
            "Use the described anatomy for one continuous body and preserve the subject identity.",
            "The transformed character remains a single named character with the same face and hair identity from the reference sheet.",
        ])

    lines.extend(["", "EXACT CAST AND REFERENCE LOCKS"])
    if chars:
        for idx, ch in enumerate(chars[:FLUX2_MAX_REFS], start=1):
            lines.append(f"Reference image {idx} is {ch}. {_bible_character_identity_line(ch, bible)}")
            lines.append(f"Preserve {ch}'s face, hair, body type, outfit palette, silhouette, and age from the reference sheet.")
    else:
        lines.append("This panel contains only the described environment and unnamed background elements.")

    if lock_text:
        lines.extend(["", "PLANNER VISUAL LOCKS", lock_text])

    lines.extend([
        "",
        "CONTINUITY",
        "Show exactly one visual instance of each named character listed above.",
        "Keep identities, hair, eye color, outfit, gender presentation, and age stable across panels.",
        "Use the attached location reference only as environment identity and atmosphere, while creating a new manga scene.",
    ])

    compact = "\n".join(line for line in lines if line is not None)
    if len(compact) <= FLUX2_PROMPT_CAP:
        return compact
    return _trim_prompt_preserve_tail(compact, FLUX2_PROMPT_CAP)


def _build_transformation_lock(panel: dict) -> str:
    scene_text = " ".join(
        str(panel.get(key) or "")
        for key in (
            "setting",
            "action",
            "caption",
            "context_slice",
            "scene_understanding_llm",
        )
    ).lower()
    if not scene_text:
        return ""

    if "chimera" in scene_text or "hybrid creature" in scene_text:
        return (
            "TRANSFORMATION LOCK: preserve the character identity and render the "
            "anatomy described in the scene as one continuous body."
        )
    return ""


def _simplify_prompt(prompt: str) -> str:
    """
    More aggressive simplification for second retry.
    Keep only the essential: style, character, action, no-text block.
    """
    lines = prompt.split("\n")
    essential = []
    for line in lines:
        line_lower = line.lower().strip()
        # Keep style, character, action, and no-text lines
        if any(kw in line_lower for kw in [
            "manga", "manhwa", "comic", "panel", "character", "hair", "eyes",
            "wearing", "outfit", "action", "shot type", "setting",
            "identity lock", "reference sheet", "gender", "skin",
            "continuity", "correction", "environment", "emotion",
            "no text", "zero text", "no words", "scene",
        ]):
            essential.append(line)
    simplified = "\n".join(essential)
    # Fallback: if too short, use first 2000 chars of original
    if len(simplified) < 100:
        simplified = prompt[:2000]
    return simplified[:3000]


def _build_retry_identity_prompt(
    panel: dict,
    bible: dict,
    style: str,
    corrections_buffer: list[str] | None,
    available_reference_sheets: set[str],
    extra_lock_text: str = "",
) -> str:
    """
    Compact but strict retry prompt that preserves identity/state/continuity.
    Used when regular prompt fails due to API rejection.
    """
    action = panel.get("action", "character standing")
    setting = panel.get("setting", "indoor scene")
    known_chars = set((bible.get("characters", {}) or {}).keys())
    chars = [
        c for c in (panel.get("characters_present", []) or [])
        if not known_chars or c in known_chars
    ]
    states = panel.get("character_states", {}) or {}
    overrides = panel.get("outfit_override", {}) or {}

    refs = []
    for name in chars:
        c = (bible.get("characters", {}) or {}).get(name, {})
        state = states.get(name, "default")
        gender = c.get("gender_presentation", "")
        hair = c.get("hair", "")
        eyes = c.get("eyes", "")
        skin = c.get("skin", "")
        outfit = overrides.get(name) or c.get("signature_outfit", "")
        bits = []
        if state and state != "default":
            bits.append(f"state={state}")
        if gender:
            bits.append(f"gender={gender}")
        if skin:
            bits.append(f"skin={skin}")
        if hair:
            bits.append(f"hair={hair}")
        if eyes:
            bits.append(f"eyes={eyes}")
        if outfit:
            bits.append(f"outfit={outfit}")
        if name in available_reference_sheets:
            bits.append("match saved reference sheet exactly")
        refs.append(f"{name}: {', '.join(bits)}")

    corr = ""
    if corrections_buffer:
        tail = corrections_buffer[-4:]
        corr = " Continuity corrections: " + " | ".join(tail)

    return (
        f"Single {style} panel illustration. Scene: {setting}. Action: {action}. "
        f"Characters must remain IDENTICAL to bible: {'; '.join(refs) if refs else 'no characters'}. "
        "Do not change face identity, gender presentation, hair, skin, or outfit between adjacent panels. "
        "Stage the story beat actively; avoid group-photo lineup and passive shoulder-to-shoulder posing. "
        "For door/parent voice scenes, show the door and offscreen voice, not a phone call, and draw no in-art speech balloon. "
        "For shadow nemesis reveals, isolate the nemesis in darkness, not beside the heroes, with no extra silhouette person. "
        "No text in image."
        + corr
        + (f" {extra_lock_text.strip()}" if extra_lock_text.strip() else "")
    )


async def generate_panel_artwork(
    panel: dict,
    bible: dict,
    style: str,
    tier: str,
    openai_api_key: str,
    replicate_token: str | None = None,
    corrections_buffer: list[str] | None = None,
    color_mode: str = "color",
    character_sheets: dict[str, bytes] | None = None,
    location_sheets: dict[str, bytes] | None = None,
    prompt_override: str | None = None,
) -> bytes | None:
    """
    prompt_override: if provided, use this prompt directly instead of rebuilding
    from the raw bible via the legacy shim.  MangaPipeline passes the WorldState-
    aware prompt here so chapter palette, mutations, and corrections are preserved.

    Returns None when MANGA_GENERATE_PANELS is not enabled (no API call).
    """
    if not manga_panel_rendering_enabled():
        return None
    available_reference_sheets = set((character_sheets or {}).keys())
    if prompt_override:
        from manga_agents.prompt_builder import _build_negative
        positive_prompt = prompt_override
        negative_prompt = _build_negative(color_mode)
    else:
        positive_prompt, negative_prompt = build_panel_prompt(
            panel,
            bible,
            style,
            corrections_buffer,
            color_mode=color_mode,
            available_reference_sheets=available_reference_sheets,
        )
    size_str, w, h = get_image_size(
        style,
        panel.get("layout_importance", "normal"),
        shot_type=panel.get("shot_type") or "MS",
        slot_aspect=panel.get("_slot_aspect_hint"),
    )
    panel["render_size"] = size_str
    panel["render_target_aspect"] = round(w / h, 3) if h else None
    try:
        rect = panel.get("_layout_slot_rect_frac") or []
        slot_area = float(rect[2]) * float(rect[3]) if len(rect) == 4 else 0.0
    except (TypeError, ValueError):
        slot_area = 0.0
    if (
        slot_area >= 0.26
        or str(panel.get("layout_importance") or "").lower() in {"wide", "splash"}
        or (
            str(panel.get("shot_type") or "").upper() in {"ECU", "CU"}
            and float(panel.get("emotional_intensity") or 0.0) >= 0.45
        )
    ):
        panel["render_detail_tier"] = "large_panel_detail"
        panel["render_detail_reason"] = (
            "large_slot" if slot_area >= 0.26 else "emotional_closeup_or_wide_panel"
        )
    quality = (os.getenv("MANGA_IMAGE_QUALITY") or "").strip().lower()
    if quality not in {"low", "medium", "high"}:
        quality = QUALITY_MAP.get(tier, "medium")
    if (
        str(panel.get("render_quality_hint") or "").strip() == "gpt-image-2-high"
        and _env_on("MANGA_ALLOW_MEGA_PANEL_HIGH", "0")
    ):
        quality = "high"
        panel["render_quality_applied"] = "high"

    # ── Inject explicit OUTDOOR/INDOOR scene marker so Seedream + gpt-image
    # don't drift back to bedroom interior when the panel is supposed to be
    # outside (this was the "environment regresses to inside after exit"
    # bug). Reads the panel's setting and prepends a hard label.
    setting_l = (panel.get("setting") or "").lower()
    macro_marker = ""
    if any(k in setting_l for k in ("esterno", "outside", "city_exterior", "street", "strada", "battaglia", "crater", "cratere", "campo")):
        macro_marker = "OUTDOOR SCENE: characters are physically outside the building. "
    elif any(k in setting_l for k in ("interno", "inside", "stanza", "camera", "bedroom", "house_room", "aula", "classroom", "school_interior")):
        macro_marker = "INDOOR SCENE: characters are physically inside a building. "

    # ── Inject the planner's STRICT IDENTITY LOCK text (built by the
    # tmp_enrich_present_and_locks pass from chapter.comprehension's
    # character_visual_locks). This is the bible-derived hair/eyes/skin/
    # outfit string per present character, which the renderer must respect
    # to prevent character drift (for example, a referenced hero rendered with
    # wrong hair/no
    # hoodie" bug).
    lock_text = (panel.get("character_visual_locks_text") or "").strip()
    extra = ""
    if macro_marker:
        extra += " " + macro_marker
    if lock_text:
        extra += " " + lock_text + "."
    transformation_lock = _build_transformation_lock(panel)
    if transformation_lock:
        extra += " " + transformation_lock

    full_positive_prompt = positive_prompt + extra
    current_prompt = _sanitize_prompt(full_positive_prompt)
    last_error = None

    # ── Reference sheets for identity/environment locking ────────────────────
    model_choice = _select_image_model_for_panel(panel, tier)
    rep_token = _resolve_replicate_token(replicate_token)
    loc_pairs = _match_location_sheets(location_sheets, panel, bible, max_refs=2)
    char_budget = max(min(SEEDREAM_MAX_REFS, OPENAI_MAX_REFS) - len(loc_pairs), 1)
    ref_pairs = _filter_sheets_to_present(
        character_sheets, panel, bible=bible, max_refs=char_budget,
    )
    ref_bytes = [b for (_, b) in ref_pairs] + [b for (_, b) in loc_pairs]
    base_model_choice = _normalise_image_model(_resolve_image_model(tier))
    if model_choice.startswith("gpt_image") and base_model_choice and base_model_choice != model_choice:
        print(
            f"[panel_director] smart routing -> {_openai_image_api_model(model_choice)} "
            f"for panel {panel.get('panel_id')}",
            flush=True,
        )

    if model_choice in {"gpt_image_1_mini", "gpt_image_1.5", "gpt_image_2"}:
        low_profile = (os.getenv("MANGA_LOW_PROMPT_PROFILE") or "intent_first").strip().lower()
        if quality == "low" and low_profile in {"intent_first", "intent-first", "1", "true", "on"}:
            current_prompt = _sanitize_prompt(
                _build_low_intent_prompt(
                    panel=panel,
                    bible=bible,
                    style=style,
                    color_mode=color_mode,
                    prompt=full_positive_prompt,
                    available_reference_sheets=available_reference_sheets,
                )
            )
            panel["render_prompt_profile"] = "low_intent_first"
            panel["low_prompt_chars"] = len(current_prompt)
            qa_failures = _qa_low_intent_prompt(
                current_prompt,
                panel,
                available_reference_sheets=available_reference_sheets,
            )
            panel["low_prompt_qa_failures"] = qa_failures
            qa_enabled = (os.getenv("MANGA_LOW_PROMPT_QA") or "1").strip().lower() not in {"0", "false", "off", "no"}
            if qa_enabled and qa_failures:
                raise RuntimeError(
                    "Low prompt QA failed before rendering: "
                    + ", ".join(qa_failures[:6])
                )
        else:
            current_prompt = _sanitize_prompt(
                _build_compact_reference_prompt(
                    panel=panel,
                    bible=bible,
                    style=style,
                    color_mode=color_mode,
                    prompt=full_positive_prompt,
                )
            )
            panel["render_prompt_profile"] = "compact_reference"

    # ── FLUX.2 path through Replicate (no fal.ai) ────────────────────────────
    if model_choice in FLUX2_MODEL_SLUGS:
        if not rep_token:
            raise RuntimeError(
                f"{model_choice} selected but no Replicate API token is configured"
            )
        flux_prompt = _sanitize_prompt(
            _build_flux2_compact_prompt(
                panel=panel,
                bible=bible,
                style=style,
                color_mode=color_mode,
                prompt=full_positive_prompt,
            )
        )
        for flux_attempt in range(3):
            try:
                img_bytes = await _call_flux2_replicate_generate(
                    model_choice=model_choice,
                    prompt=flux_prompt,
                    size_str=size_str,
                    replicate_token=rep_token,
                    reference_images=ref_pairs + loc_pairs,
                )
                if color_mode == "bw":
                    img_bytes = _to_grayscale(img_bytes)
                return img_bytes
            except Exception as e:
                last_error = e
                print(
                    f"[panel_director] FLUX.2 attempt {flux_attempt + 1} failed: "
                    f"{type(e).__name__}: {str(e)[:180]}",
                    flush=True,
                )
                if flux_attempt < 2:
                    delay = 4.0 + flux_attempt * 5.0
                    if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429:
                        delay += 8.0
                    await asyncio.sleep(delay)
        raise RuntimeError(f"FLUX.2 generation failed after retries: {last_error}")

    # ── Seedream path (explicit opt-in / compatibility path) ─────────────────
    if model_choice == "seedream" and rep_token:
        seedream_prompt = _sanitize_prompt(
            _build_seedream_compact_prompt(
                panel=panel,
                bible=bible,
                style=style,
                color_mode=color_mode,
                prompt=full_positive_prompt,
            )
        )
        for seedream_attempt in range(3):
            try:
                img_bytes = await _call_seedream_generate(
                    prompt=seedream_prompt,
                    size_str=size_str,
                    tier=tier,
                    replicate_token=rep_token,
                    reference_images=ref_bytes,
                )
                if color_mode == "bw":
                    img_bytes = _to_grayscale(img_bytes)
                return img_bytes
            except Exception as e:
                last_error = e
                print(
                    f"[panel_director] Seedream attempt {seedream_attempt + 1} failed: "
                    f"{type(e).__name__}: {str(e)[:160]}"
                )
                if seedream_attempt < 2:
                    delay = 4.0 + seedream_attempt * 5.0
                    if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429:
                        delay += 6.0
                    await asyncio.sleep(delay)
        # Both Seedream attempts failed — log and fall through to GPT Image 2.
        print(
            "[panel_director] Seedream failed twice, falling back to gpt-image-2 "
            f"for panel {panel.get('panel_id')}"
        )

    # ── GPT Image path (default) ──────────────────────────────────────────────
    openai_model = "gpt-image-2" if model_choice == "seedream" else _openai_image_api_model(model_choice)
    quality_ladder = [quality]
    if openai_model == "gpt-image-1.5":
        if quality == "low":
            quality_ladder = ["low", "medium", "high"]
        elif quality == "medium":
            quality_ladder = ["medium", "high"]
    for quality_choice in quality_ladder:
        prompt_for_quality = current_prompt
        for attempt in range(MAX_RETRIES):
            try:
                img_bytes = await _call_gpt_generate(
                    prompt_for_quality, size_str, quality_choice, openai_api_key,
                    model=openai_model,
                    reference_images=ref_bytes,
                )
                if quality_choice != quality:
                    print(
                        f"[panel_director] {openai_model} succeeded at {quality_choice} "
                        f"after lower-quality failure for panel {panel.get('panel_id')}",
                        flush=True,
                    )
                if color_mode == "bw":
                    img_bytes = _to_grayscale(img_bytes)
                return img_bytes
            except httpx.HTTPStatusError as e:
                last_error = e
                # Log actual error body
                try:
                    error_body = e.response.json()
                    error_msg = error_body.get("error", {}).get("message", "")
                    print(
                        f"[panel_director] {openai_model} {quality_choice} "
                        f"attempt {attempt+1} API error: {error_msg[:200]}"
                    )
                except Exception:
                    print(f"[panel_director] {openai_model} {quality_choice} attempt {attempt+1} HTTP {e.response.status_code}")

                if (
                    e.response.status_code == 400
                    and _env_on("MANGA_FAIL_FAST_ON_SAFETY_BLOCK", "1")
                    and _is_safety_block_error(e)
                ):
                    raise RendererPromptSafetyError(
                        f"renderer_prompt_safety_blocked panel={panel.get('panel_id')} "
                        f"model={openai_model} quality={quality_choice}: "
                        f"{_http_error_body_text(e)[:500]}"
                    ) from e

                if e.response.status_code == 400:
                    if attempt == 0:
                        # First retry: sanitize more aggressively
                        print("[panel_director] 400 error — simplifying prompt")
                        prompt_for_quality = _sanitize_prompt(_simplify_prompt(full_positive_prompt))
                    elif attempt == 1:
                        # Second retry: minimal prompt
                        print("[panel_director] Still failing — using minimal prompt")
                        prompt_for_quality = _build_retry_identity_prompt(
                            panel=panel,
                            bible=bible,
                            style=style,
                            corrections_buffer=corrections_buffer,
                            available_reference_sheets=available_reference_sheets,
                            extra_lock_text=extra,
                        )
                    else:
                        # Final retry attempts: keep strongest identity lock variant.
                        prompt_for_quality = _build_retry_identity_prompt(
                            panel=panel,
                            bible=bible,
                            style=style,
                            corrections_buffer=corrections_buffer,
                            available_reference_sheets=available_reference_sheets,
                            extra_lock_text=extra,
                        )
                        await asyncio.sleep(2)
                else:
                    if attempt < MAX_RETRIES - 1:
                        await asyncio.sleep(2 + attempt * 2)
            except Exception as e:
                last_error = e
                print(
                    f"[panel_director] {openai_model} {quality_choice} "
                    f"attempt {attempt+1} error: {type(e).__name__}: {str(e)[:100]}"
                )
                if attempt < MAX_RETRIES - 1:
                    await asyncio.sleep(2 + attempt * 2)
        next_quality = None
        if quality_ladder.index(quality_choice) < len(quality_ladder) - 1:
            next_quality = quality_ladder[quality_ladder.index(quality_choice) + 1]
        if next_quality:
            print(
                f"[panel_director] Escalating {openai_model} panel {panel.get('panel_id')} "
                f"from {quality_choice} to {next_quality} after render errors.",
                flush=True,
            )

    raise RuntimeError(f"Panel generation failed after {MAX_RETRIES} attempts: {last_error}")


# ── Seedream 4 via Replicate (character-reference-aware path) ────────────────

def _panel_env_signature(panel: dict) -> tuple[str, str]:
    """
    Read the panel's dominant (macro_env, micro_env) from its
    character_environment_map. Falls back to ('', '') when missing.
    """
    env_map = panel.get("character_environment_map") or {}
    macros: dict[str, int] = {}
    micros: dict[str, int] = {}
    for char_env in env_map.values():
        if not isinstance(char_env, dict):
            continue
        macro = (char_env.get("macro_env") or "").strip().lower()
        micro = (char_env.get("micro_env") or "").strip().lower()
        if macro:
            macros[macro] = macros.get(macro, 0) + 1
        if micro:
            micros[micro] = micros.get(micro, 0) + 1
    macro = max(macros, key=macros.get) if macros else ""
    micro = max(micros, key=micros.get) if micros else ""
    return macro, micro


def _match_location_sheets(
    location_sheets: dict[str, bytes] | None,
    panel: dict,
    bible: dict,
    max_refs: int = 2,
) -> list[tuple[str, bytes]]:
    """
    Pick up to `max_refs` location reference sheets that best fit this panel.

    Matching priority:
      1) location name or alias appears in panel['setting'] text (case-insensitive)
      2) exact (macro_env, micro_env) match against the panel's environment map
      3) micro_env match only
      4) macro_env match only
    """
    if not location_sheets:
        return []
    locations_meta = (bible.get("locations") or {})
    if not locations_meta:
        return []

    setting_text = (panel.get("setting") or "").lower()
    panel_macro, panel_micro = _panel_env_signature(panel)

    name_hits: list[str]   = []
    exact_hits: list[str]  = []
    micro_hits: list[str]  = []
    macro_hits: list[str]  = []

    for name in location_sheets.keys():
        meta = locations_meta.get(name) or {}
        aliases = [name] + list(meta.get("aliases") or [])
        loc_macro = (meta.get("macro_env") or "").strip().lower()
        loc_micro = (meta.get("micro_env") or "").strip().lower()

        name_match = any(
            a and a.lower() in setting_text
            for a in aliases
        )
        if name_match:
            name_hits.append(name)
            continue
        if loc_macro and loc_micro and loc_macro == panel_macro and loc_micro == panel_micro:
            exact_hits.append(name)
            continue
        if loc_micro and loc_micro == panel_micro:
            micro_hits.append(name)
            continue
        if loc_macro and loc_macro == panel_macro:
            macro_hits.append(name)

    ordered: list[str] = []
    seen: set[str] = set()
    for bucket in (name_hits, exact_hits, micro_hits, macro_hits):
        for n in bucket:
            if n not in seen:
                ordered.append(n)
                seen.add(n)
            if len(ordered) >= max_refs:
                break
        if len(ordered) >= max_refs:
            break

    return [(n, location_sheets[n]) for n in ordered if n in location_sheets]


def _filter_sheets_to_present(
    character_sheets: dict[str, bytes] | None,
    panel: dict,
    bible: dict | None = None,
    max_refs: int = SEEDREAM_MAX_REFS,
) -> list[tuple[str, bytes]]:
    """
    Return (name, bytes) pairs for characters present in this panel, preserving
    the order declared by the planner. Characters not in character_sheets are
    silently dropped. Caps at max_refs.
    """
    if not character_sheets:
        return []
    present = panel.get("characters_present") or []
    hybrid_focus = _detect_hybrid_panel_focus(panel, bible or {})
    hybrid_target = str(hybrid_focus.get("target") or "").strip()
    if hybrid_target:
        preferred_names: list[str] = [hybrid_target]
        if not bool(hybrid_focus.get("focus_only")):
            for observer in hybrid_focus.get("observers") or []:
                obs_name = str(observer or "").strip()
                if (
                    obs_name
                    and obs_name != hybrid_target
                    and obs_name in present
                    and obs_name not in preferred_names
                ):
                    preferred_names.append(obs_name)
        ordered_focus = [
            (name, character_sheets[name])
            for name in preferred_names
            if name in character_sheets
        ]
        if ordered_focus:
            return ordered_focus[:max_refs]
    ordered: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for name in present:
        if name in character_sheets and name not in seen:
            ordered.append((name, character_sheets[name]))
            seen.add(name)
        if len(ordered) >= max_refs:
            break
    return ordered


def _encode_data_url(png_bytes: bytes) -> str:
    """Replicate accepts data URLs for image inputs; Seedream reads these fine."""
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _parse_size(size_str: str) -> tuple[int, int]:
    try:
        w_s, h_s = size_str.lower().split("x")
        return int(w_s), int(h_s)
    except Exception:
        return 1024, 1024


def _clamp_seedream_dim(value: int, tier: str) -> int:
    """
    Seedream 4 accepts width/height in [1024, 4096] when size='custom'.
    For premium we float a bit higher; standard stays near 1024 for cost.
    """
    if tier == "premium":
        lo, hi = 1024, 3072
    else:
        lo, hi = 1024, 2048
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _round_flux_dim(value: int) -> int:
    value = max(256, min(2048, int(value or 1024)))
    return max(256, min(2048, int(round(value / 16) * 16)))


def _as_flux_reference(img_bytes: bytes, name: str = "") -> bytes:
    """
    FLUX.2 providers bill by input megapixels. Character/location sheets only
    need identity cues, so shrink them before embedding as data URLs.
    """
    try:
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = img.size
        max_side = max(w, h)
        if max_side > FLUX2_REF_MAX_SIDE:
            scale = FLUX2_REF_MAX_SIDE / float(max_side)
            new_size = (max(64, int(w * scale)), max(64, int(h * scale)))
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            img = img.resize(new_size, resampling)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        return img_bytes


async def _call_flux2_replicate_generate(
    *,
    model_choice: str,
    prompt: str,
    size_str: str,
    replicate_token: str,
    reference_images: list[bytes] | list[tuple[str, bytes]],
) -> bytes:
    """
    FLUX.2 Pro/Max through Replicate, explicitly avoiding fal.ai.
    Replicate exposes the official BFL models with `input_images` (max 8).
    """
    slug = FLUX2_MODEL_SLUGS.get(model_choice)
    if not slug:
        raise ValueError(f"Unsupported FLUX.2 model choice: {model_choice}")

    raw_w, raw_h = _parse_size(size_str)
    width = _round_flux_dim(raw_w)
    height = _round_flux_dim(raw_h)
    refs: list[str] = []
    for item in (reference_images or [])[:FLUX2_MAX_REFS]:
        if isinstance(item, tuple):
            ref_name, ref_bytes = item
        else:
            ref_name, ref_bytes = "", item
        if ref_bytes:
            refs.append(_encode_data_url(_as_flux_reference(ref_bytes, str(ref_name))))
    payload: dict = {
        "input": {
            "prompt":           _trim_prompt_preserve_tail(prompt, FLUX2_PROMPT_CAP),
            "aspect_ratio":     "custom",
            "width":            width,
            "height":           height,
            "output_format":    "png",
            "output_quality":   100,
            "safety_tolerance": 2,
        }
    }
    if refs:
        payload["input"]["input_images"] = refs

    url = f"https://api.replicate.com/v1/models/{slug}/predictions"
    headers = {
        "Authorization": f"Bearer {replicate_token}",
        "Content-Type":  "application/json",
        "Prefer":        "wait=60",
    }

    async with httpx.AsyncClient(timeout=240) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        deadline = asyncio.get_event_loop().time() + 240
        while data.get("status") in ("starting", "processing"):
            if asyncio.get_event_loop().time() >= deadline:
                raise RuntimeError(
                    f"FLUX.2 polling timed out after 240s (id={data.get('id')})"
                )
            await asyncio.sleep(1.5)
            get_url = (data.get("urls") or {}).get("get")
            if not get_url:
                break
            poll = await client.get(
                get_url, headers={"Authorization": f"Bearer {replicate_token}"}
            )
            poll.raise_for_status()
            data = poll.json()

        status = data.get("status")
        if status != "succeeded":
            err = data.get("error") or f"status={status}"
            raise RuntimeError(f"FLUX.2 generation failed: {str(err)[:240]}")

        output = data.get("output")
        if isinstance(output, list) and output:
            img_url = output[0]
        elif isinstance(output, str):
            img_url = output
        else:
            raise ValueError("FLUX.2 response had no output URL")

        r = await client.get(img_url)
        r.raise_for_status()
        return r.content


async def _call_seedream_generate(
    prompt: str,
    size_str: str,
    tier: str,
    replicate_token: str,
    reference_images: list[bytes],
) -> bytes:
    """
    Replicate sync prediction via the model-scoped endpoint. Character reference
    PNGs are sent as data URLs on `image_input` so Seedream can lock identity
    across panels (the whole point of Phase 1).

    We pin size='custom' with explicit width/height so the rendered aspect
    matches panel_geometry exactly (presets distort non-1:1 panels). We also
    disable enhance_prompt — our prompt_builder already produces a carefully
    engineered identity-locked prompt that Seedream shouldn't rewrite.
    """
    raw_w, raw_h = _parse_size(size_str)
    width = _clamp_seedream_dim(raw_w, tier)
    height = _clamp_seedream_dim(raw_h, tier)

    payload: dict = {
        "input": {
            "prompt":          _trim_prompt_preserve_tail(prompt, SEEDREAM_PROMPT_CAP),
            "size":            "custom",
            "width":           width,
            "height":          height,
            "max_images":      1,
            "enhance_prompt":  False,
        }
    }
    if reference_images:
        payload["input"]["image_input"] = [_encode_data_url(b) for b in reference_images]

    url = "https://api.replicate.com/v1/models/bytedance/seedream-4/predictions"
    headers = {
        "Authorization": f"Bearer {replicate_token}",
        "Content-Type":  "application/json",
        "Prefer":        "wait=60",
    }

    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        # If the sync wait timed out, poll the get URL until terminal.
        deadline = asyncio.get_event_loop().time() + 180
        while data.get("status") in ("starting", "processing"):
            if asyncio.get_event_loop().time() >= deadline:
                raise RuntimeError(
                    f"Seedream polling timed out after 180s (id={data.get('id')})"
                )
            await asyncio.sleep(1.5)
            get_url = (data.get("urls") or {}).get("get")
            if not get_url:
                break
            poll = await client.get(
                get_url, headers={"Authorization": f"Bearer {replicate_token}"}
            )
            poll.raise_for_status()
            data = poll.json()

        status = data.get("status")
        if status != "succeeded":
            err = (data.get("error") or f"status={status}")
            raise RuntimeError(f"Seedream generation failed: {str(err)[:220]}")

        output = data.get("output")
        if isinstance(output, list) and output:
            img_url = output[0]
        elif isinstance(output, str):
            img_url = output
        else:
            raise ValueError("Seedream response had no output URL")

        r = await client.get(img_url)
        r.raise_for_status()
        return r.content


async def _call_gpt_generate(
    prompt: str,
    size_str: str,
    quality: str,
    openai_api_key: str,
    model: str = "gpt-image-2",
    reference_images: list[bytes] | None = None,
) -> bytes:
    model = model or "gpt-image-2"
    refs = [_as_png_reference(b) for b in (reference_images or [])[:OPENAI_MAX_REFS] if b]
    if refs:
        ref_prompt = (
            prompt
            + "\n\nREFERENCE INPUTS: The attached images are character/location reference sheets. "
              "Use them only to preserve faces, hair, outfits, silhouettes, palettes, and setting identity. "
              "Do not copy the sheet layout; create the requested manga panel as a new scene."
        )
        files = [
            ("image[]", (f"reference_{idx}.png", img_bytes, "image/png"))
            for idx, img_bytes in enumerate(refs)
        ]
        edit_payload = {
            "model":         model,
            "prompt":        ref_prompt,
            "size":          size_str,
            "quality":       quality,
            "output_format": "png",
            "n":             "1",
        }
        # GPT Image 2 and GPT Image 1 Mini reject input_fidelity on image edits.
        # Keep it only for older compatible image-edit models so reference-sheet
        # calls work.
        if model in {"gpt-image-1", "gpt-image-1.5"}:
            edit_payload["input_fidelity"] = "high"

        data = await _post_openai_image_edit_with_retry(
            openai_api_key=openai_api_key,
            timeout_s=220,
            error_context=f"panel-image-edit-{model}",
            data=edit_payload,
            files=files,
        )
    else:
        data = await _post_openai_images_with_retry(
            openai_api_key=openai_api_key,
            timeout_s=180,
            error_context=f"panel-image-generation-{model}",
            payload={
                "model":          model,
                "prompt":         prompt,
                "size":           size_str,
                "quality":        quality,
                "output_format":  "png",
                "n":              1,
            },
        )

    item = data["data"][0]
    if "b64_json" in item and item["b64_json"]:
        return base64.b64decode(item["b64_json"])
    elif "url" in item:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.get(item["url"])
            return r.content
    raise ValueError("No image data in response")
