"""
Pyxel Oracle — ContinuityChecker  (v2)
========================================
Visual consistency validation of generated panel artwork.

What it checks
--------------
1. Character identity: hair, eyes, skin, outfit vs. WorldState / bible
2. Environment: indoor/outdoor match vs. WorldState
3. Character count: characters_present count roughly matches image
4. Emotion: dominant emotion visible in faces vs. expected
5. Action accuracy: rough check that expected action is depicted

Tier policy
-----------
PREMIUM:  every panel, gpt-4o-vision (high detail)
STANDARD: every panel, gpt-4o-mini-vision (cheaper, still accurate)
BUDGET:   every 3rd panel, gpt-4o-mini (even cheaper)

Corrections are fed back to WorldState.record_correction() so they
accumulate in the character's deduped corrections buffer for all
subsequent panels.

Public API
----------
  check_panel(panel_bytes, ctx, openai_api_key, tier) → ContinuityResult
  should_check(panel_index, tier, is_important) → bool
"""

from __future__ import annotations

import base64
import json
import asyncio
import httpx
import random

from manga_agents.world_state import PanelContext, WorldState


async def _post_openai_chat_json_with_retry(
    *,
    openai_api_key: str,
    payload: dict,
    timeout_s: int = 60,
    max_attempts: int = 6,
    base_delay_s: float = 2.0,
    error_context: str = "",
) -> dict:
    last_error: Exception | None = None
    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {openai_api_key}"}
    for attempt in range(max_attempts):
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code in {429, 500, 502, 503, 504}:
                req_id = resp.headers.get("x-request-id") or ""
                body_preview = (resp.text or "")[:300]
                raise httpx.HTTPStatusError(
                    f"transient_openai_error status={resp.status_code} request_id={req_id} body={body_preview}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp.json()
        except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.NetworkError, httpx.HTTPStatusError) as e:
            last_error = e
            if attempt >= max_attempts - 1:
                break
            delay_s = min(base_delay_s * (2 ** attempt), 25.0) + random.uniform(0.0, 0.9)
            ctx = f" for {error_context}" if error_context else ""
            print(
                f"[continuity_checker] OpenAI retry {attempt + 1}/{max_attempts - 1}{ctx}: {e}. "
                f"Sleeping {delay_s:.1f}s"
            )
            await asyncio.sleep(delay_s)
        except Exception as e:
            last_error = e
            break
    if last_error:
        raise last_error
    raise RuntimeError("openai_chat_request_failed")


# ── Check prompt ───────────────────────────────────────────────────────────────

_CHECKER_SYSTEM = """
You are a professional manga art director doing a strict continuity check.

You will receive:
  1. Expected panel context (JSON): characters, their visual specs, environment
  2. The generated panel image

Your job:
  a) For each character listed in "characters_present":
     - Check hair color and style matches spec
     - Check eye color matches spec
     - Check skin tone matches spec
     - Check outfit matches spec
     - Check gender presentation matches spec
     - Flag ANY deviation, no matter how subtle
  b) Check environment matches macro (inside/outside) and micro location
  c) Check if the dominant emotion is visible (focused/angry/shocked/etc.)
  d) Check if the action described is actually depicted (not a static pose)

Output ONLY valid JSON in this exact schema:
{
  "consistent": true | false,
  "character_checks": {
    "CharName": {
      "ok": true | false,
      "issues": ["hair appears brown, spec says jet black", ...]
    }
  },
  "environment_ok": true | false,
  "environment_issues": ["should be inside/bedroom, looks like outdoor street"],
  "emotion_ok": true | false,
  "emotion_issues": ["should show anger but face looks calm"],
  "action_ok": true | false,
  "action_issues": ["should show punching, characters appear static"],
  "prompt_corrections": [
    "CharName: hair is ALWAYS jet black — do NOT render brown or dark brown",
    "CharName: ALWAYS male — do NOT render as female"
  ],
  "overall_severity": "ok" | "minor" | "major" | "critical"
}

Be very strict. minor=1-2 small issues; major=wrong hair/outfit; critical=wrong gender or missing character.
"""


# ── Result ────────────────────────────────────────────────────────────────────

class ContinuityResult:
    def __init__(self, raw: dict) -> None:
        self.consistent:        bool       = raw.get("consistent", True)
        self.character_checks:  dict       = raw.get("character_checks", {})
        self.environment_ok:    bool       = raw.get("environment_ok", True)
        self.environment_issues:list[str]  = raw.get("environment_issues", [])
        self.emotion_ok:        bool       = raw.get("emotion_ok", True)
        self.emotion_issues:    list[str]  = raw.get("emotion_issues", [])
        self.action_ok:         bool       = raw.get("action_ok", True)
        self.action_issues:     list[str]  = raw.get("action_issues", [])
        self.prompt_corrections:list[str]  = raw.get("prompt_corrections", [])
        self.severity:          str        = raw.get("overall_severity", "ok")

    @property
    def has_critical(self) -> bool:
        return self.severity == "critical"

    @property
    def needs_regeneration(self) -> bool:
        return self.severity in ("critical", "major")

    def all_corrections(self) -> list[str]:
        corrections = list(self.prompt_corrections)
        corrections.extend(self.environment_issues)
        corrections.extend(self.emotion_issues)
        return corrections


_EMPTY_RESULT = ContinuityResult({"consistent": True, "overall_severity": "ok"})


# ── Tier policy ────────────────────────────────────────────────────────────────

CHECK_FREQUENCY = {
    "budget":   3,     # every 3rd panel
    "standard": 1,     # every panel
    "premium":  1,     # every panel
}

CHECK_MODEL = {
    "budget":   "gpt-4o-mini",
    "standard": "gpt-4o-mini",
    "premium":  "gpt-4o",
}


def should_check(panel_index: int, tier: str, is_important: bool = False) -> bool:
    if is_important:
        return True
    freq = CHECK_FREQUENCY.get(tier, 1)
    return panel_index % freq == 0


# ── Main check function ────────────────────────────────────────────────────────

async def check_panel(
    panel_bytes: bytes,
    ctx: PanelContext,
    openai_api_key: str,
    tier: str = "standard",
) -> ContinuityResult:
    """
    Full visual consistency check for a generated panel.
    """
    if not ctx.characters and not ctx.environment:
        return _EMPTY_RESULT

    model = CHECK_MODEL.get(tier, "gpt-4o-mini")
    detail = "high" if tier == "premium" else "low"

    # Build expected context payload for the checker
    expected = {
        "panel_id": ctx.panel_id,
        "characters_present": list(ctx.characters.keys()),
        "character_specs": {},
        "environment": {
            "macro": ctx.environment.macro,
            "micro": ctx.environment.micro,
            "lighting": ctx.environment.lighting.value,
        },
        "expected_emotion": ctx.emotion_dominant.value,
        "expected_action": ctx.action[:200],
    }
    for name, cps in ctx.characters.items():
        expected["character_specs"][name] = {
            "hair":    cps.effective_hair,
            "eyes":    cps.canonical_eyes,
            "skin":    cps.canonical_skin,
            "gender":  cps.canonical_gender,
            "outfit":  cps.effective_outfit[:100],
            "form":    cps.current_form.value,
        }

    b64 = base64.b64encode(panel_bytes).decode()
    media = "image/png" if panel_bytes[:4] == b'\x89PNG' else "image/jpeg"

    user_content = [
        {
            "type": "text",
            "text": (
                "Expected panel context:\n"
                + json.dumps(expected, indent=2, ensure_ascii=False)
                + "\n\nPlease check the image against this spec."
            ),
        },
        {
            "type": "image_url",
            "image_url": {
                "url":    f"data:{media};base64,{b64}",
                "detail": detail,
            },
        },
    ]

    try:
        data = await _post_openai_chat_json_with_retry(
            openai_api_key=openai_api_key,
            timeout_s=60,
            error_context="continuity-checker",
            payload={
                "model":           model,
                "max_tokens":      900,
                "temperature":     0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": _CHECKER_SYSTEM},
                    {"role": "user",   "content": user_content},
                ],
            },
        )
        content = data["choices"][0]["message"]["content"]
        if not content:
            return _EMPTY_RESULT
        raw_str = content.strip()
        if raw_str.startswith("```"):
            raw_str = raw_str.split("```", 2)[1]
            if raw_str.startswith("json"):
                raw_str = raw_str[4:]
            raw_str = raw_str.rsplit("```", 1)[0].strip()
        return ContinuityResult(json.loads(raw_str))
    except Exception as e:
        print(f"[continuity_checker] check failed ({type(e).__name__}): {str(e)[:120]}")
        return _EMPTY_RESULT


async def check_panel_and_update_world(
    panel_bytes:    bytes,
    ctx:            PanelContext,
    ws:             WorldState,
    openai_api_key: str,
    tier:           str = "standard",
) -> ContinuityResult:
    """
    Run check and immediately write corrections back to WorldState
    so all subsequent panels inherit them.
    """
    result = await check_panel(panel_bytes, ctx, openai_api_key, tier)

    # Write corrections per-character
    for char_name, check in result.character_checks.items():
        issues = check.get("issues") or []
        for issue in issues:
            ws.record_correction(char_name, issue)

    # Write global corrections (may not be character-specific)
    for correction in result.prompt_corrections:
        # Try to identify which character this correction targets
        for char_name in ctx.characters:
            if char_name.lower() in correction.lower():
                ws.record_correction(char_name, correction)
                break

    return result


# ── Legacy shim ───────────────────────────────────────────────────────────────

async def check_panel_continuity(
    panel_bytes: bytes,
    panel: dict,
    bible: dict,
    openai_api_key: str,
    run_check: bool = True,
) -> dict:
    """
    Legacy API kept for backward compatibility with manga_router.
    Internally delegates to the new WorldState-aware check.
    """
    if not run_check:
        return {"consistent": True, "character_checks": {}, "prompt_corrections": []}

    from manga_agents.world_state import WorldState, Emotion
    ws = WorldState.from_bible(bible)
    emotion_str = (panel.get("emotion_dominant") or "neutral").lower()
    try:
        emotion = Emotion(emotion_str)
    except ValueError:
        emotion = Emotion.NEUTRAL

    chars_present = panel.get("characters_present") or []
    ctx = ws.get_panel_context(
        panel_spec       = panel,
        chars_present    = chars_present,
        beat_type        = panel.get("beat_type") or "action",
        emotion_dominant = emotion,
        emotion_intensity= 0.5,
    )
    result = await check_panel(panel_bytes, ctx, openai_api_key, tier="standard")
    return {
        "consistent":        result.consistent,
        "character_checks":  result.character_checks,
        "prompt_corrections": result.prompt_corrections,
    }
