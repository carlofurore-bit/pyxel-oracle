"""
quality_tiers.py
=================
Single source of truth for Economic / Standard / Premium tiers.
Every feature in the app uses these definitions.

PHILOSOPHY:
  Economic  = cheapest possible, still usable. Great for free tier experimentation.
  Standard  = best quality/price ratio. Default for all users.
  Premium   = best available quality, regardless of cost.

PROMPT ENGINEERING is ALWAYS applied regardless of tier.
The cheap option gets the same prompt quality as premium — it just runs on a cheaper model.
"""

TIERS = {

    # ── MUSIC ─────────────────────────────────────────────────────────────────
    "music": {
        "economic": {
            "label": "MIDI only",
            "description": "Local synthesis, all instruments, MIDI export",
            "provider": "fluidsynth",
            "credits": 1,
            "dollars": 0.01,
            "quality_note": "Sounds like a synthesizer. Good for MIDI editing in GarageBand.",
        },
        "standard": {
            "label": "Suno AI",
            "description": "AI-generated audio, Initial D quality, MIDI export",
            "provider": "kie_suno",
            "credits": 5,
            "dollars": 0.05,
            "quality_note": "Professional quality audio. Best value option.",
            "default": True,
        },
        "premium": {
            "label": "Suno V5 + stems",
            "description": "Suno V5 with stem separation for individual track editing",
            "provider": "kie_suno_stems",
            "credits": 12,
            "dollars": 0.12,
            "quality_note": "Highest quality + individual instrument stems for GarageBand.",
        },
    },

    # ── IMAGE ─────────────────────────────────────────────────────────────────
    "image": {
        "economic": {
            "label": "720p fast",
            "description": "DALL-E 3 standard, 720p, ~15s",
            "provider": "openai_dalle3_standard",
            "credits": 4,
            "dollars": 0.04,
            "quality_note": "Good for quick iterations and prototyping.",
        },
        "standard": {
            "label": "1080p",
            "description": "DALL-E 3 HD, 1080p, ~30s",
            "provider": "openai_dalle3_hd",
            "credits": 8,
            "dollars": 0.08,
            "quality_note": "High quality for most use cases.",
            "default": True,
        },
        "premium": {
            "label": "4K refined",
            "description": "DALL-E 3 HD + GPT-4o refinement, 4K",
            "provider": "openai_dalle3_hd_refined",
            "credits": 25,
            "dollars": 0.25,
            "quality_note": "Maximum quality with AI post-processing.",
        },
    },

    # ── VIDEO ─────────────────────────────────────────────────────────────────
    "video_short": {
        "economic": {
            "label": "Hailuo 6s 768p",
            "description": "Hailuo 2.3 via KIE, 768p, 6 seconds, ~$0.27",
            "provider": "kie_hailuo_std",
            "credits": 27,
            "dollars": 0.27,
            "quality_note": "Good physics, great for testing. No native audio.",
        },
        "standard": {
            "label": "Kling 3.0 10s",
            "description": "Kling 3.0 via KIE, 1080p pro, 10 seconds, ~$1.00",
            "provider": "kie_kling3",
            "credits": 100,
            "dollars": 1.00,
            "quality_note": "Multi-shot, native audio, anime support. Best value.",
            "default": True,
        },
        "premium": {
            "label": "Veo 3.1 Fast 8s",
            "description": "Veo 3.1 Fast via KIE, 720p, 8 seconds, ~$0.80",
            "provider": "kie_veo_fast",
            "credits": 80,
            "dollars": 0.80,
            "quality_note": "Best photorealism. Native lip-sync + dialogue.",
        },
    },

    "video_long": {
        "economic": {
            "label": "Hailuo 10s 768p",
            "description": "Hailuo 2.3 via KIE, 768p, 10 seconds",
            "provider": "kie_hailuo_std",
            "credits": 45,
            "dollars": 0.45,
        },
        "standard": {
            "label": "Kling 3.0 15s",
            "description": "Kling 3.0 via KIE, 1080p pro, 15 seconds",
            "provider": "kie_kling3",
            "credits": 150,
            "dollars": 1.50,
            "default": True,
        },
        "premium": {
            "label": "Veo 3.1 Quality 8s",
            "description": "Veo 3.1 Quality via KIE, 1080p, 8 seconds",
            "provider": "kie_veo_quality",
            "credits": 400,
            "dollars": 4.00,
            "quality_note": "Cinematic quality. For final renders.",
        },
    },

    # ── MOVIE SCENE ───────────────────────────────────────────────────────────
    "movie_scene": {
        "economic": {
            "label": "Budget scene",
            "description": "Hailuo 768p 6s + Suno music + GPT-4o-mini director",
            "provider": "kie_hailuo_std",
            "video_provider": "kie_hailuo_std",
            "music_provider": "kie_suno",
            "director_model": "gpt-4o-mini",
            "credits": 33,   # 27 (video) + 5 (suno) + 1 (director)
            "dollars": 0.33,
            "quality_note": "Fast iteration. Good for testing story flow.",
        },
        "standard": {
            "label": "Standard scene",
            "description": "Kling 3.0 multi-shot 10s + Suno music + GPT-4o director",
            "video_provider": "kie_kling3",
            "music_provider": "kie_suno",
            "director_model": "gpt-4o",
            "credits": 106,  # 100 (video 10s) + 5 (suno) + 1 (director)
            "dollars": 1.06,
            "quality_note": "Multi-shot dialogue with native audio. AI soundtrack. Best value.",
            "default": True,
        },
        "premium": {
            "label": "Premium scene",
            "description": "Veo 3.1 Quality 8s + Suno V5 stems + GPT-4o director",
            "video_provider": "kie_veo_quality",
            "music_provider": "kie_suno_stems",
            "director_model": "gpt-4o",
            "credits": 422,  # 400 (Veo Quality 8s) + 12 (suno stems) + 10 (director)
            "dollars": 4.22,
            "quality_note": "Highest quality. Photorealistic lip-sync. Full stem export.",
        },
    },

    # ── DIAGRAM ───────────────────────────────────────────────────────────────
    "diagram": {
        "economic": {
            "label": "SVG vector",
            "description": "Vector diagram, instant, editable",
            "provider": "openai_svg",
            "credits": 4,
            "dollars": 0.04,
            "default": True,
        },
        "standard": {
            "label": "Image 720p",
            "description": "Rendered image, 720p",
            "provider": "openai_image_720",
            "credits": 10,
            "dollars": 0.10,
        },
        "premium": {
            "label": "Image 4K",
            "description": "High-res rendered image, 4K",
            "provider": "openai_image_4k",
            "credits": 25,
            "dollars": 0.25,
        },
    },
}


def get_tier(feature: str, quality: str) -> dict:
    """Get tier config for a feature+quality combination."""
    feature_tiers = TIERS.get(feature, {})
    tier = feature_tiers.get(quality)
    if not tier:
        # Fall back to standard
        tier = next((t for t in feature_tiers.values() if t.get("default")), None)
    if not tier:
        raise ValueError(f"Unknown feature/quality: {feature}/{quality}")
    return {**tier, "feature": feature, "quality": quality}


def get_default_tier(feature: str) -> dict:
    """Get the default (standard) tier for a feature."""
    return get_tier(feature, "standard")


def get_all_tiers(feature: str) -> dict:
    """Get all three tiers for a feature."""
    return {
        q: get_tier(feature, q)
        for q in ["economic", "standard", "premium"]
        if q in TIERS.get(feature, {})
    }


def tier_for_frontend(feature: str) -> list:
    """
    Return tier list formatted for the frontend quality selector.
    Shows economic as cheapest, standard as default, premium as best.
    """
    result = []
    for quality in ["economic", "standard", "premium"]:
        if quality in TIERS.get(feature, {}):
            t = TIERS[feature][quality]
            result.append({
                "quality": quality,
                "label": t.get("label", quality.title()),
                "description": t.get("description", ""),
                "credits": t["credits"],
                "dollars": t["dollars"],
                "quality_note": t.get("quality_note", ""),
                "default": t.get("default", False),
            })
    return result
