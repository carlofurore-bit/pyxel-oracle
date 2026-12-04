"""
music_engine/fal_render.py  (or video_engine/fal_render.py)
=============================================================
Budget video generation via fal.ai (LTX Video 2.0 Fast).
Cost: $0.04/second at 1080p = 16 credits for 4s = 4 credits/second.

Also provides Sora 2 via KIE for standard quality.

SETUP:
  pip install fal-client
  Set: $env:FAL_API_KEY = "your_fal_key"
  Get key at: fal.ai/dashboard

MODELS:
  Budget:   fal-ai/ltx-2/text-to-video/fast  ($0.04/s at 1080p)
  Standard: KIE Sora 2                        ($0.04/s via KIE)
  Premium:  OpenAI Sora 2                     ($0.10/s at 720p)
  Ultra:    OpenAI Sora 2 Pro                 ($0.30-0.50/s)
"""

import os
import time
import requests
from typing import Optional

try:
    import fal_client
    FAL_AVAILABLE = True
except ImportError:
    FAL_AVAILABLE = False

KIE_BASE = "https://api.kie.ai"
FAL_BASE  = "https://fal.run"

# ─────────────────────────────────────────────────────────────────────────────
# PROMPT ENGINEERING FOR VIDEO
# ─────────────────────────────────────────────────────────────────────────────

def build_video_prompt(user_prompt: str, style: str = "cinematic",
                        openai_key: Optional[str] = None) -> str:
    """
    Use GPT-4o-mini to enhance a user's video prompt for maximum quality.
    Falls back to user prompt if OpenAI unavailable.
    """
    if not openai_key:
        openai_key = os.environ.get("OPENAI_API_KEY")

    if not openai_key:
        return _rule_based_video_prompt(user_prompt, style)

    try:
        from openai import OpenAI
        client = OpenAI(api_key=openai_key)
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{
                "role": "system",
                "content": (
                    "You are a cinematographer writing AI video generation prompts. "
                    "Rewrite the user's description as a precise, vivid video prompt. "
                    "Include: camera movement, lighting, mood, visual style. "
                    "Under 300 characters. Output only the prompt, nothing else."
                )
            }, {
                "role": "user",
                "content": f"Style: {style}. Scene: {user_prompt}"
            }],
            temperature=0.7,
            max_tokens=100,
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        print(f"[fal_render] GPT prompt failed: {e}")
        return _rule_based_video_prompt(user_prompt, style)


def _rule_based_video_prompt(prompt: str, style: str) -> str:
    style_prefixes = {
        "cinematic": "Cinematic shot, dramatic lighting, smooth camera movement. ",
        "anime":     "Anime style, vibrant colors, dynamic action. ",
        "realistic": "Photorealistic, natural lighting, subtle camera motion. ",
        "dark":      "Dark atmosphere, moody lighting, slow dolly shot. ",
    }
    prefix = style_prefixes.get(style, "")
    return f"{prefix}{prompt}"


# ─────────────────────────────────────────────────────────────────────────────
# BUDGET: LTX VIDEO via fal.ai
# ─────────────────────────────────────────────────────────────────────────────

def generate_ltx_video(
    prompt: str,
    duration_seconds: int = 4,
    resolution: str = "1080p",
    api_key: Optional[str] = None,
) -> Optional[bytes]:
    """
    Generate video using LTX Video 2.0 Fast via fal.ai.
    Cost: $0.04/second at 1080p.
    Returns MP4 bytes or None.
    """
    if api_key is None:
        api_key = os.environ.get("FAL_API_KEY")
    if not api_key:
        print("[fal_render] No FAL_API_KEY set.")
        return None

    os.environ["FAL_KEY"] = api_key  # fal_client reads this

    if not FAL_AVAILABLE:
        print("[fal_render] fal-client not installed. Run: pip install fal-client")
        return None

    # LTX Video generates at ~24fps. 4s = 97 frames, 8s = 193 frames.
    num_frames = duration_seconds * 24 + 1

    res_map = {"720p": (1280, 720), "1080p": (1920, 1080)}
    width, height = res_map.get(resolution, (1920, 1080))

    print(f"[fal_render] LTX Video: {duration_seconds}s {resolution} — prompt: {prompt[:60]}...")

    try:
        result = fal_client.subscribe(
            "fal-ai/ltx-2/text-to-video/fast",
            arguments={
                "prompt": prompt,
                "num_frames": num_frames,
                "width": width,
                "height": height,
                "num_inference_steps": 30,
                "guidance_scale": 3.5,
            },
            with_logs=True,
            on_queue_update=lambda update: print(f"[fal_render] {update}"),
        )
        video_url = result.get("video", {}).get("url")
        if video_url:
            print(f"[fal_render] LTX done: {video_url[:80]}")
            return _download(video_url)
        print(f"[fal_render] No URL in result: {result}")
        return None
    except Exception as e:
        print(f"[fal_render] LTX error: {e}")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# STANDARD: SORA 2 via KIE (60% cheaper than OpenAI direct)
# ─────────────────────────────────────────────────────────────────────────────

def generate_sora_kie(
    prompt: str,
    duration_seconds: int = 4,
    resolution: str = "720p",
    api_key: Optional[str] = None,
) -> Optional[bytes]:
    """
    Generate video using Sora 2 via KIE.ai.
    Cost: ~$0.04/second (60% off OpenAI's $0.10/s).
    Returns MP4 bytes or None.
    """
    if api_key is None:
        api_key = os.environ.get("KIE_API_KEY")
    if not api_key:
        print("[fal_render] No KIE_API_KEY set.")
        return None

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    # KIE Sora 2 endpoint (same pattern as music)
    payload = {
        "prompt": prompt,
        "duration": duration_seconds,
        "resolution": resolution,
        "model": "sora-2",
        "callBackUrl": "https://hook.pyxeloracle.com/video",
    }

    print(f"[fal_render] Sora 2 via KIE: {duration_seconds}s — {prompt[:60]}...")

    try:
        resp = requests.post(
            f"{KIE_BASE}/api/v1/video/generate",
            headers=headers, json=payload, timeout=30
        )
        data = resp.json()
        print(f"[fal_render] KIE submit: {str(data)[:200]}")

        task_id = (data.get("data", {}).get("taskId") or
                   data.get("taskId") or data.get("task_id"))
        if not task_id:
            print("[fal_render] No task_id from KIE")
            return None

        # Poll for completion
        start = time.time()
        while time.time() - start < 180:
            poll = requests.get(
                f"{KIE_BASE}/api/v1/video/record-info",
                headers=headers, params={"taskId": task_id}, timeout=15
            )
            pdata = poll.json().get("data", {})
            status = (pdata.get("status") or "").upper()
            print(f"[fal_render] KIE status: {status}")

            if status == "SUCCESS":
                url = (pdata.get("videoUrl") or pdata.get("video_url") or
                       pdata.get("response", {}).get("videoUrl"))
                if url:
                    return _download(url)
                break
            elif status in ("FAILED", "ERROR"):
                print(f"[fal_render] KIE task failed: {pdata}")
                return None
            time.sleep(5)

        print("[fal_render] KIE timeout")
        return None

    except Exception as e:
        print(f"[fal_render] KIE error: {e}")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# PREMIUM: SORA 2 via OpenAI official API
# ─────────────────────────────────────────────────────────────────────────────

def generate_sora_openai(
    prompt: str,
    duration_seconds: int = 4,
    resolution: str = "720p",
    quality: str = "standard",  # "standard" | "pro"
    api_key: Optional[str] = None,
) -> Optional[bytes]:
    """
    Generate video using Sora 2 via official OpenAI API.
    Cost: $0.10/s (standard) or $0.30-0.50/s (pro).
    """
    if api_key is None:
        api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("[fal_render] No OPENAI_API_KEY set.")
        return None

    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key)

        model = "sora-2" if quality == "standard" else "sora-2-pro"
        size_map = {"480p": "480p", "720p": "720p", "1024p": "1024p"}
        size = size_map.get(resolution, "720p")

        print(f"[fal_render] Sora 2 OpenAI ({model}): {duration_seconds}s {size}")

        response = client.video.generate(
            model=model,
            prompt=prompt,
            duration=duration_seconds,
            size=size,
        )

        if response and hasattr(response, "data") and response.data:
            video_url = response.data[0].url
            return _download(video_url)

        print(f"[fal_render] OpenAI no URL in response")
        return None

    except Exception as e:
        print(f"[fal_render] OpenAI Sora error: {e}")
        return None


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENTRY POINT — routes to correct model based on quality tier
# ─────────────────────────────────────────────────────────────────────────────

def generate_video(
    prompt: str,
    quality: str = "budget",      # budget | standard | premium | ultra
    duration_seconds: int = 4,
    style: str = "cinematic",
    enhance_prompt: bool = True,
    fal_key: Optional[str] = None,
    kie_key: Optional[str] = None,
    openai_key: Optional[str] = None,
) -> Optional[bytes]:
    """
    Main entry point. Routes to correct model based on quality.
    Enhances prompt with GPT-4o-mini if enhance_prompt=True.

    quality:
      budget   → LTX Video via fal.ai  ($0.04/s = 4 credits/s)
      standard → Sora 2 via KIE        ($0.04/s = 4 credits/s)
      premium  → Sora 2 OpenAI 720p    ($0.10/s = 10 credits/s)
      ultra    → Sora 2 Pro OpenAI     ($0.30/s = 30 credits/s)
    """
    if enhance_prompt:
        prompt = build_video_prompt(prompt, style, openai_key or os.environ.get("OPENAI_API_KEY"))

    print(f"[fal_render] Generating {quality} {duration_seconds}s video")
    print(f"[fal_render] Prompt: {prompt[:100]}")

    if quality == "budget":
        return generate_ltx_video(prompt, duration_seconds, "1080p",
                                   fal_key or os.environ.get("FAL_API_KEY"))

    elif quality == "standard":
        result = generate_sora_kie(prompt, duration_seconds, "720p",
                                    kie_key or os.environ.get("KIE_API_KEY"))
        if result: return result
        # Fallback to LTX if KIE fails
        print("[fal_render] KIE failed, falling back to LTX budget")
        return generate_ltx_video(prompt, duration_seconds, "1080p",
                                   fal_key or os.environ.get("FAL_API_KEY"))

    elif quality == "premium":
        return generate_sora_openai(prompt, duration_seconds, "720p", "standard",
                                     openai_key or os.environ.get("OPENAI_API_KEY"))

    elif quality == "ultra":
        return generate_sora_openai(prompt, duration_seconds, "1024p", "pro",
                                     openai_key or os.environ.get("OPENAI_API_KEY"))

    print(f"[fal_render] Unknown quality: {quality}")
    return None


def _download(url: str) -> Optional[bytes]:
    try:
        resp = requests.get(url, timeout=120)
        if resp.status_code == 200:
            print(f"[fal_render] Downloaded {len(resp.content)//1024}KB")
            return resp.content
        print(f"[fal_render] Download failed: {resp.status_code}")
        return None
    except Exception as e:
        print(f"[fal_render] Download error: {e}")
        return None


def is_available() -> dict:
    """Check which video providers are configured."""
    return {
        "budget_ltx":      bool(os.environ.get("FAL_API_KEY")) and FAL_AVAILABLE,
        "standard_sora_kie": bool(os.environ.get("KIE_API_KEY")),
        "premium_sora":    bool(os.environ.get("OPENAI_API_KEY")),
        "ultra_sora_pro":  bool(os.environ.get("OPENAI_API_KEY")),
        "fal_client_installed": FAL_AVAILABLE,
    }
