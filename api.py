"""
Pyxel Oracle — FastAPI Backend
Replaces Streamlit. Serves a React frontend and exposes REST + WebSocket endpoints.
"""

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from pathlib import Path
from typing import Optional
import asyncio, base64, json, uuid, os, sys

# Add project root
sys.path.insert(0, str(Path(__file__).parent))

import yaml
from io import BytesIO

# ── Config ────────────────────────────────────────────────────────────────────
configs_dir = Path(__file__).parent / "configs"
config_path = configs_dir / "model_config.yaml"

model_config_data = {}
if config_path.exists():
    with open(config_path, "r", encoding="utf-8") as f:
        model_config_data = yaml.safe_load(f) or {}

def get_config_val(section, key, env_var, default=""):
    val = os.getenv(env_var)
    if not val and section in model_config_data:
        val = model_config_data[section].get(key)
    return val or default

# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="Pyxel Oracle API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include Stripe router
import sys as _sys
if str(Path(__file__).parent) not in _sys.path:
    _sys.path.insert(0, str(Path(__file__).parent))
from stripe_integration import router as stripe_router
app.include_router(stripe_router)
print("Stripe integration loaded OK")

try:
    from music_engine.api_endpoint import music_router
    app.include_router(music_router)
    print("Music engine loaded OK")
except Exception as _me:
    print(f"Music engine not loaded: {_me}")

try:
    from voice_mirror.api_endpoint import mirror_router
    app.include_router(mirror_router)
    print("Voice Mirror loaded OK")
except Exception as _me:
    print(f"Voice Mirror not loaded: {_me}")

try:
    from virtualenv.router import router as virtualenv_router
    app.include_router(virtualenv_router)
    print("Virtual Environment loaded OK")
except Exception as _ve:
    print(f"Virtual Environment not loaded: {_ve}")

try:
    from manga_router import router as manga_router
    app.include_router(manga_router)
    print("Manga engine loaded OK")
except Exception as _me:
    print(f"Manga engine not loaded: {_me}")

# ── Request/Response Models ───────────────────────────────────────────────────
class DiagramRequest(BaseModel):
    method_content: str
    caption: str
    num_candidates: int = 1
    exp_mode: str = "demo_full"
    retrieval_setting: str = "auto"
    aspect_ratio: str = "16:9"
    max_critic_rounds: int = 0
    main_model_name: str = ""
    image_gen_model_name: str = ""
    use_svg_mode: bool = False

class DiagramV2Request(BaseModel):
    description: str
    tier:  str = "premium"    # standard | premium | ultra
    style: str = "academic"   # academic | engineering | medical | product

class DirectImageRequest(BaseModel):
    prompt: str
    quality: str = "medium"          # low | medium | high
    size: str = "1536x1024"
    enhance: bool = True             # kept for backward compat — overridden by mode
    mode: str = "contextualized"     # contextualized | anime | logo | pure

class RefineRequest(BaseModel):
    image_b64: str
    edit_prompt: str
    aspect_ratio: str = "16:9"
    resolution: str = "2K"

class VideoRequest(BaseModel):
    prompt: str
    duration: int = 4
    quality: str = "standard"
    size: str = "1280x720"
    enhance_prompt: bool = True

class ImageToVideoRequest(BaseModel):
    image_b64: str
    prompt: str
    duration: int = 4
    quality: str = "standard"
    size: str = "1280x720"

# ── Active job store (in-memory, replace with Redis for production) ────────────
jobs: dict = {}

# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"status": "ok", "version": "1.0.0"}

@app.get("/api/config/models")
async def get_models():
    """Return current model configuration."""
    return {
        "main_model": get_config_val("defaults", "main_model_name", "MAIN_MODEL_NAME", "gpt-4o"),
        "image_model": get_config_val("defaults", "image_gen_model_name", "IMAGE_GEN_MODEL_NAME", "gpt-image-1"),
        "video_provider": get_config_val("defaults", "video_provider", "VIDEO_PROVIDER", "openai"),
        "has_openai": bool(get_config_val("api_keys", "openai_api_key", "OPENAI_API_KEY", "")),
        "has_google": bool(get_config_val("api_keys", "google_api_key", "GOOGLE_API_KEY", "")),
    }

@app.post("/api/diagram/generate")
async def generate_diagram(req: DiagramRequest):
    """
    Generate diagrams synchronously — waits for result, returns directly.
    No job IDs, no polling, no stale state issues.
    """
    try:
        from agents.planner_agent import PlannerAgent
        from agents.visualizer_agent import VisualizerAgent
        from agents.stylist_agent import StylistAgent
        from agents.critic_agent import CriticAgent
        from agents.retriever_agent import RetrieverAgent
        from agents.vanilla_agent import VanillaAgent
        from agents.polish_agent import PolishAgent
        from agents.context_enricher_agent import ContextEnricherAgent
        from agents.caption_sharpener_agent import CaptionSharpenerAgent
        from agents.verifier_agent import VerifierAgent
        from utils import config
        from utils.paperviz_processor import PaperVizProcessor

        _ref = Path(__file__).parent / "data/rootBench/diagram/ref.json"
        _retrieval = req.retrieval_setting if _ref.exists() else "none"

        exp_config = config.ExpConfig(
            dataset_name="Demo",
            split_name="demo",
            exp_mode=req.exp_mode,
            retrieval_setting=_retrieval,
            main_model_name=req.main_model_name,
            image_gen_model_name=req.image_gen_model_name,
            work_dir=Path(__file__).parent,
        )
        exp_config.use_svg_mode = req.use_svg_mode

        processor = PaperVizProcessor(
            exp_config=exp_config,
            vanilla_agent=VanillaAgent(exp_config=exp_config),
            context_enricher_agent=ContextEnricherAgent(exp_config=exp_config),
            caption_sharpener_agent=CaptionSharpenerAgent(exp_config=exp_config),
            planner_agent=PlannerAgent(exp_config=exp_config),
            visualizer_agent=VisualizerAgent(exp_config=exp_config),
            stylist_agent=StylistAgent(exp_config=exp_config),
            critic_agent=CriticAgent(exp_config=exp_config),
            retriever_agent=RetrieverAgent(exp_config=exp_config),
            polish_agent=PolishAgent(exp_config=exp_config),
        )

        inputs = [
            {
                "filename": f"candidate_{i}",
                "caption": req.caption,
                "content": req.method_content,
                "visual_intent": req.caption,
                "additional_info": {"rounded_ratio": req.aspect_ratio},
                "max_critic_rounds": req.max_critic_rounds,
                "candidate_id": i,
            }
            for i in range(req.num_candidates)
        ]

        results = []
        async for result_data in processor.process_queries_batch(
            inputs, max_concurrent=1, do_eval=False
        ):
            # Print SVG errors and generated code for debugging
            for key in list(result_data.keys()):
                if '_exec_error' in key:
                    print(f"[SVG ERROR FULL] {key}:\n{result_data[key]}")
                if '_code' in key and result_data.get(key):
                    print(f"[GENERATED CODE] {key}:\n{result_data[key][:800]}")
            results.append(result_data)

        return {"status": "completed", "results": _serialize_results(results)}

    except Exception as e:
        import traceback as _tb
        tb = _tb.format_exc()
        print(f"[DIAGRAM ERROR]\n{tb}")
        raise HTTPException(status_code=500, detail=str(e))


def _serialize_results(results: list) -> list:
    """Convert result dicts to JSON-safe format, truncating huge base64 fields."""
    out = []
    for r in results:
        candidate = {
            "candidate_id": r.get("candidate_id", 0),
            "verifier_score": r.get("target_diagram_verifier_score"),
            "verifier_checklist": r.get("target_diagram_verifier_checklist", []),
            "verifier_failures": r.get("target_diagram_verifier_failures", []),
            "verifier_triggered": r.get("target_diagram_verifier_triggered", False),
            "images": {},
            "svg": {},
            "descriptions": {},
        }
        task = "diagram"
        # Try critic rounds first, then stylist, then planner
        found = False
        for round_idx in range(3, -1, -1):
            k = f"target_{task}_critic_desc{round_idx}_base64_jpg"
            if k in r and r[k]:
                candidate["images"]["final"] = r[k]
                candidate["descriptions"]["final"] = r.get(f"target_{task}_critic_desc{round_idx}", "")
                svg_k = k.replace("_base64_jpg", "_svg")
                if svg_k in r and r[svg_k]:
                    candidate["svg"]["final"] = r[svg_k]
                found = True
                break

        if not found:
            # Stylist fallback (SVG mode with full pipeline uses this)
            sk = f"target_{task}_stylist_desc0_base64_jpg"
            if sk in r and r[sk]:
                candidate["images"]["final"] = r[sk]
                candidate["descriptions"]["final"] = r.get(f"target_{task}_stylist_desc0", "")
                svg_k = sk.replace("_base64_jpg", "_svg")
                if svg_k in r and r[svg_k]:
                    candidate["svg"]["final"] = r[svg_k]
                found = True

        if not found:
            # Planner fallback
            pk = f"target_{task}_desc0_base64_jpg"
            if pk in r and r[pk]:
                candidate["images"]["final"] = r[pk]
                candidate["descriptions"]["final"] = r.get(f"target_{task}_desc0", "")
                svg_k = pk.replace("_base64_jpg", "_svg")
                if svg_k in r and r[svg_k]:
                    candidate["svg"]["final"] = r[svg_k]
        out.append(candidate)
    return out


@app.get("/api/diagram/v2/tiers")
async def diagram_v2_tiers():
    """Return credit tiers for the diagram generator."""
    return {
        "tiers": [
            {
                "key":      "standard",
                "label":    "Standard",
                "credits":  8,
                "detail":   "Single full-canvas diagram · medium quality · ~40 s",
                "cost_usd": 0.075,
            },
            {
                "key":      "premium",
                "label":    "Premium",
                "credits":  16,
                "detail":   "Single full-canvas diagram · high quality · ~60 s",
                "cost_usd": 0.195,
                "default":  True,
            },
            {
                "key":      "ultra",
                "label":    "Ultra",
                "credits":  28,
                "detail":   "Two candidates generated, best returned · high quality · ~90 s",
                "cost_usd": 0.385,
            },
        ]
    }


@app.post("/api/diagram/v2/generate")
async def generate_diagram_v2(req: DiagramV2Request):
    """
    Multi-panel textbook figure generator.
    Decomposes the description (GPT-4o) then generates all panels in
    parallel via gpt-image-1, and composes a PIL textbook layout.

    Returns job_id immediately; poll GET /api/job/{job_id} for progress.

    Progress stages:
       8  — Analysing figure structure (GPT-4o decompose)
      22  — Plan ready, image generation starting
      30  — Illustrations generating in parallel (~30-90 s)
      80  — Composing final figure layout (PIL)
     100  — Complete

    Final results keys:
      image_b64   — JPEG base64 of composed multi-panel figure
      plan        — structured plan (title, central, panels, style)
      cost_usd    — estimated API cost
      credits     — credits consumed
      panel_count — 1 central + N detail panels
      tier, style — echo of request params
    """
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "status": "queued", "progress": 0,
        "status_msg": "Queued", "results": None, "error": None,
    }

    async def _run():
        try:
            from diagram_composer import run_diagram_v2
            jobs[job_id]["status"] = "running"

            def _cb(pct: int, msg: str):
                jobs[job_id]["progress"]   = pct
                jobs[job_id]["status_msg"] = msg

            result = await run_diagram_v2(
                description=req.description,
                tier=req.tier,
                style=req.style,
                progress_cb=_cb,
            )
            jobs[job_id].update({
                "status":   "completed",
                "progress": 100,
                "results":  result,
            })

        except Exception as exc:
            import traceback as _tb
            tb = _tb.format_exc()
            print(f"[DiagramV2 ERROR]\n{tb}")
            jobs[job_id].update({
                "status": "failed",
                "error":  str(exc),
                "traceback": tb,
            })

    asyncio.create_task(_run())
    return {"job_id": job_id}


@app.get("/api/job/{job_id}")
async def get_job(job_id: str):
    # Check main job store
    if job_id in jobs:
        job = jobs[job_id]
        return {
            "job_id": job_id,
            "status": job["status"],
            "progress": job["progress"],
            "phase": job.get("phase", ""),
            "total_panels": job.get("total_panels", 0),
            "total_pages": job.get("total_pages", 0),
            "done_panels": job.get("done_panels", 0),
            "done_pages": job.get("done_pages", 0),
            "workflow": job.get("workflow"),
            "results": job.get("results") or job.get("partial_results"),
            "error": job.get("error"),
            "traceback": job.get("traceback", ""),
        }
    # Check virtualenv job store
    try:
        from virtualenv.router import _jobs as ve_jobs
        if job_id in ve_jobs:
            return ve_jobs[job_id]
    except Exception:
        pass
    raise HTTPException(status_code=404, detail="Job not found")


@app.post("/api/image/refine")
async def refine_image(req: RefineRequest):
    """Refine/edit an uploaded image."""
    try:
        image_bytes = base64.b64decode(req.image_b64)
        # Import refine function from demo or duplicate it here
        from demo import refine_image_with_nanoviz
        refined_bytes, message = await refine_image_with_nanoviz(
            image_bytes=image_bytes,
            edit_prompt=req.edit_prompt,
            aspect_ratio=req.aspect_ratio,
            image_size=req.resolution,
        )
        if refined_bytes:
            return {"success": True, "image_b64": base64.b64encode(refined_bytes).decode(), "message": message}
        return {"success": False, "message": message}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))



async def _build_image_prompt(raw_prompt: str, mode: str, api_key: str, model: str) -> dict:
    """
    Expands the user prompt via gpt-4o-mini into a model-optimised image prompt.

    Core contracts:
    ─────────────────────────────────────────────────────────────────────────────
    SUBJECT FIDELITY  Unusual/hybrid subjects are never simplified or dropped.
                      Enforced by RULE 0 + locked_subject field + Python safety net.

    FACE TRANSPLANT   "X with human face" = anatomical face replacement, not anthro-
                      morphism. Detected by regex. RULE 1 injected when detected.
                      Flux prompts MUST open with face keywords, not animal keywords,
                      because Flux weights the first tokens most heavily.

    FACE-FIRST ORDER  For Flux + face-transplant prompts, the enhanced_prompt MUST
                      begin with the human face anatomy tokens before anything else.
                      Wrong: "pig body with human face …"  (pig wins)
                      Right: "human face on pig, human eyes, human nose, human mouth,
                              human lips, human skin, pig body, pig ears …"  (face wins)

    NEGATIVE PROMPT   Returns a "negative_prompt" key for Flux calls to suppress
                      default animal-face rendering.

    BG PEOPLE AVOID   Background people cause glitch artefacts. Prefer trees/ramps.

    MODEL FORMAT      gpt-image-1 → flowing prose.
                      Flux (Dev + Pro Ultra) → comma-separated keyword clusters,
                      camera/film vocab, NO prose sentences.
    ─────────────────────────────────────────────────────────────────────────────
    Returns dict with keys: locked_subject, thinking_steps, enhanced_prompt,
                             negative_prompt (always present, empty str for gpt).
    Pure mode skips the LLM entirely.
    """
    import httpx as _httpx, json as _json, re as _re

    # ── Pure mode: no expansion ───────────────────────────────────────────────
    if mode == "pure":
        return {
            "locked_subject": raw_prompt.strip(),
            "thinking_steps": [],
            "enhanced_prompt": (
                raw_prompt.strip()
                + ", isolated on pure white background, clean neutral lighting, "
                  "no shadows, no reflections, no background elements"
            ),
            "negative_prompt": "",
        }

    IS_FLUX = model == "flux"

    # ── Face-transplant detection (Italian + English) ─────────────────────────
    _FACE_PATTERNS = [
        r"\b(human|umana?|umano)\s+(face|faccia|viso|volto)\b",
        r"\b(face|faccia|viso|volto)\s+(umana?|umano|human)\b",
        r"\bfaccia\s+d[aei]\s+uomo\b",
        r"\bwith\s+a\s+(human|man[']?s|woman[']?s)\s+face\b",
        r"\bcon\s+(la\s+)?(faccia|viso|volto)\s+(umana?|di\s+uomo|di\s+donna)\b",
    ]
    has_face_transplant = any(
        _re.search(p, raw_prompt, _re.IGNORECASE) for p in _FACE_PATTERNS
    )

    # ── Shared rule blocks ────────────────────────────────────────────────────
    RULE_0 = (
        "══════════════════════════════════════════════\n"
        "RULE 0 — SUBJECT FIDELITY (highest priority)\n"
        "══════════════════════════════════════════════\n"
        "NEVER simplify, remove, or normalise any element of the user's subject.\n"
        "  ✗  'pig with human face' → 'a pig'       FORBIDDEN\n"
        "  ✗  'dragon on bicycle'   → 'a dragon'    FORBIDDEN\n"
        "  ✓  Copy the EXACT subject into locked_subject (translate to English).\n"
        "  ✓  enhanced_prompt MUST open with the locked_subject content.\n"
        "══════════════════════════════════════════════\n\n"
    )

    RULE_1_FACE_GPT = (
        "══════════════════════════════════════════════\n"
        "RULE 1 — FACE TRANSPLANT (gpt-image-1 prose format)\n"
        "══════════════════════════════════════════════\n"
        "'Human face' = ANATOMICAL REPLACEMENT, not anthropomorphism.\n\n"
        "The animal keeps its body. Its FACE AREA is replaced by a real human face:\n"
        "  • real human eyes: irises, whites, eyelids, eyelashes\n"
        "  • real human nose: bridge, nostrils, tip\n"
        "  • real human mouth: lips, teeth, chin\n"
        "  • human skin texture on the face area only\n"
        "  • human facial expression\n\n"
        "FORBIDDEN: anthropomorphic, slightly-human-looking, cute hybrid, animal mask.\n"
        "REQUIRED: uncanny-valley realistic face transplant, photorealistic.\n\n"
        "In locked_subject write: '<animal> body with a real human face surgically\n"
        "transplanted (human eyes, human nose, human lips, human skin on face area)'\n\n"
        "In enhanced_prompt include verbatim:\n"
        "  'realistic human face transplanted onto <animal> head, genuine human eyes\n"
        "   with eyelashes, human nose bridge, human lips and chin, human skin texture\n"
        "   on the face, <animal> body and fur intact, uncanny realistic hybrid'\n"
        "══════════════════════════════════════════════\n\n"
    )

    RULE_1_FACE_FLUX = (
        "══════════════════════════════════════════════\n"
        "RULE 1 — FACE TRANSPLANT (Flux keyword format)\n"
        "══════════════════════════════════════════════\n"
        "'Human face' = ANATOMICAL REPLACEMENT. Flux weights the FIRST TOKENS most.\n\n"
        "CRITICAL TOKEN ORDER FOR FLUX:\n"
        "enhanced_prompt MUST start with HUMAN FACE KEYWORDS before any animal keyword.\n\n"
        "  ✗  WRONG order: 'pig body, pink fur, human face on head, …'\n"
        "     (Flux sees 'pig' first → renders pig face)\n\n"
        "  ✓  CORRECT order: 'human face on pig, human eyes, human nose, human mouth,\n"
        "     human lips, human eyelashes, human skin on pig head, pink pig body, pig\n"
        "     ears, pig fur, …'\n"
        "     (Flux sees 'human face' first → renders human face)\n\n"
        "In locked_subject: 'human face on <animal>, human eyes human nose human lips'\n\n"
        "The enhanced_prompt MUST open with:\n"
        "  'human face on <animal>, human eyes, human nose bridge, human lips,\n"
        "   human eyelashes, human skin texture on face, <animal> body and ears intact'\n\n"
        "negative_prompt MUST include:\n"
        "  '<animal> face, animal face, <animal> snout, pig snout, animal nose,\n"
        "   anthropomorphic, cartoon, cute animal face'\n"
        "══════════════════════════════════════════════\n\n"
    )

    BG_RULE = (
        "BACKGROUND RULE: prefer trees, ramps, buildings, empty space.\n"
        "AVOID background people/crowds — they cause AI glitch artefacts.\n"
        "If bystanders are needed, describe as: 'blurred distant silhouettes'.\n\n"
    )

    # ── Default negative prompts per model ────────────────────────────────────
    DEFAULT_NEG_FLUX = (
        "cartoon, anime, illustration, painting, blurry, low quality, ugly, "
        "deformed, watermark, text, logo, cropped, out of frame"
    )
    FACE_NEG_FLUX = (
        "pig face, pig snout, animal face, animal nose, pig nose, snout, "
        "anthropomorphic pig, cartoon pig, cute pig, pig expression, "
        "cartoon, illustration, blurry, low quality, deformed, watermark"
    )

    # ── System prompts ────────────────────────────────────────────────────────
    rule_face_gpt  = RULE_1_FACE_GPT  if has_face_transplant else ""
    rule_face_flux = RULE_1_FACE_FLUX if has_face_transplant else ""

    JSON_GPT = (
        '{"locked_subject":"<exact subject in English>",'
        '"thinking_steps":["Subject locked: …","Environment: …","Lighting: …","Composition: …"],'
        '"enhanced_prompt":"<prose 80-160 words opening with locked_subject content>",'
        '"negative_prompt":""}'
    )
    JSON_FLUX = (
        '{"locked_subject":"<exact subject, face-first if face transplant>",'
        '"thinking_steps":["Subject locked: …","Token order: …","Environment: …","Camera: …"],'
        '"enhanced_prompt":"<keyword clusters 60-130 words, face-anatomy tokens FIRST if transplant>",'
        '"negative_prompt":"<comma-separated suppression keywords>"}'
    )

    SYSTEM_PROMPTS = {

        "contextualized_gpt": (
            RULE_0 + rule_face_gpt + BG_RULE
            + "You are an expert prompt engineer for gpt-image-1 (OpenAI).\n"
            "gpt-image-1 reads prose linearly — most important info first, style tags at end.\n\n"
            "After locking the subject, add: environment, secondary elements (no BG people),\n"
            "lighting (source, direction, colour temp, shadows), composition.\n\n"
            "Return ONLY valid JSON:\n" + JSON_GPT + "\n\n"
            "Format: flowing prose. "
            "End: photorealistic, high detail, professional photography, sharp focus"
        ),

        "contextualized_flux": (
            RULE_0 + rule_face_flux + BG_RULE
            + "You are an expert prompt engineer for Flux (Black Forest Labs, Replicate).\n"
            "Flux reads LAION-style captions → dense comma-separated keyword clusters.\n"
            "Flux weights FIRST TOKENS most — put the most critical concept first.\n"
            "Camera/film keywords boost raw=True photorealism.\n\n"
            "Structure (in this order):\n"
            "  1. [locked_subject keywords — face anatomy FIRST if face transplant]\n"
            "  2. [action/pose keywords]\n"
            "  3. [environment: specific location, time, weather — no crowd nouns]\n"
            "  4. [secondary elements — objects, nature, ramps, no people]\n"
            "  5. [lighting + camera: Leica Q2, 35mm f/2.8, Kodak Portra 400, etc.]\n"
            "  6. [quality tags]\n\n"
            "Return ONLY valid JSON:\n" + JSON_FLUX + "\n\n"
            "Format: comma-separated keywords, NO prose. "
            "End: RAW photo, 8K UHD, photorealism, sharp focus, film grain"
        ),

        "anime_gpt": (
            RULE_0 + rule_face_gpt + BG_RULE
            + "You are an anime art director at a Studio Ghibli-calibre production.\n"
            "Building prompts for gpt-image-1 (reads prose well).\n"
            "Fantastical hybrids are NORMAL in anime — preserve every detail.\n\n"
            "Expand: characters (expressive eyes, stylised hair), background (trees/nature/\n"
            "architecture, NO crowds), lighting (cel-shadows, rim lights, god rays), emotion.\n\n"
            "Return ONLY valid JSON:\n"
            + JSON_GPT.replace("80-160", "80-140") + "\n\n"
            "End: anime style, Studio Ghibli quality, 2D cel animation, "
            "clean line art, vibrant colour palette, masterpiece"
        ),

        "anime_flux": (
            RULE_0 + rule_face_flux + BG_RULE
            + "You are an anime art director using Flux (raw=False artistic mode).\n"
            "Flux responds to dense keyword clusters and style movement tags.\n"
            "Fantastical subjects valid — keep ALL details, face-anatomy FIRST if transplant.\n\n"
            "Structure: [subject keywords], [character design], [setting — nature preferred],\n"
            "[lighting], [style movement tags], [quality tags].\n\n"
            "Return ONLY valid JSON:\n"
            + JSON_FLUX.replace("60-130", "60-110") + "\n\n"
            "Include: anime key visual, Studio Ghibli inspired, Makoto Shinkai lighting.\n"
            "End: anime style, 2D illustration, vivid palette, masterpiece, cel shading"
        ),

        "logo_gpt": (
            RULE_0 + BG_RULE
            + "You are a senior brand designer building prompts for gpt-image-1.\n"
            "One iconic symbol, 1-2 named colors, deliberate negative space, scalable.\n\n"
            "Return ONLY valid JSON:\n"
            '{"locked_subject":"<brand concept>",'
            '"thinking_steps":["Symbol: …","Color: …","Negative space: …"],'
            '"enhanced_prompt":"<30-70 words>",'
            '"negative_prompt":""}\n\n'
            "End: flat vector logo, minimal geometric design, pure white background, "
            "no gradients, no shadows, no textures, SVG-style clean lines"
        ),

        "logo_flux": (
            RULE_0
            + "Minimal logo prompt. Lock subject, one symbol, 1-2 colors.\n"
            "Return ONLY valid JSON:\n"
            '{"locked_subject":"<concept>","thinking_steps":["Symbol: …"],'
            '"enhanced_prompt":"<concise flat-design keywords>",'
            '"negative_prompt":"gradients, shadows, textures, complex illustration, photo"}\n'
            "End: flat design logo, minimal vector, white background, no gradients, "
            "no shadows, bold geometric icon"
        ),
    }

    key = f"{mode}_{('flux' if IS_FLUX else 'gpt')}"
    system = SYSTEM_PROMPTS.get(key, SYSTEM_PROMPTS["contextualized_gpt"])

    async with _httpx.AsyncClient() as client:
        resp = await client.post(
            "https://api.openai.com/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": raw_prompt.strip()},
                ],
                "max_tokens": 900,
                "temperature": 0.55,
                "response_format": {"type": "json_object"},
            },
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30,
        )
        resp.raise_for_status()
        raw_text = resp.json()["choices"][0]["message"]["content"].strip()
        raw_text = raw_text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        result = _json.loads(raw_text)

    # ── Python safety nets ────────────────────────────────────────────────────
    locked   = result.get("locked_subject", "").strip()
    enhanced = result.get("enhanced_prompt", raw_prompt).strip()
    neg      = result.get("negative_prompt", "").strip()

    # 1. If locked_subject not at start → prepend it
    if locked and not enhanced.lower().startswith(locked.lower()[:25]):
        enhanced = locked + ", " + enhanced
        result["thinking_steps"] = (
            [f"⚠ Subject re-anchored: {locked}"] + result.get("thinking_steps", [])
        )

    # 2. For Flux + face transplant: if face-anatomy tokens aren't in the first
    #    60 chars, force them to the front (overrides model drift on token order)
    if IS_FLUX and has_face_transplant:
        FACE_ANCHOR = (
            "human face on animal, human eyes, human nose, human mouth, "
            "human lips, human skin on face, "
        )
        if "human eyes" not in enhanced[:120].lower():
            enhanced = FACE_ANCHOR + enhanced
            result["thinking_steps"] = (
                ["⚠ Face-anchor prepended (token order fix)"]
                + result.get("thinking_steps", [])
            )
        # Ensure negative prompt suppresses animal face
        if "snout" not in neg.lower():
            neg = FACE_NEG_FLUX + (", " + neg if neg else "")
    elif IS_FLUX and not neg:
        neg = DEFAULT_NEG_FLUX

    result["enhanced_prompt"]  = enhanced
    result["negative_prompt"]  = neg
    return result


@app.post("/api/image/generate")
async def generate_image_direct(req: DirectImageRequest):
    """
    Prompt → mode-aware expansion (gpt-4o-mini) → image model.

    Quality routing (requires REPLICATE_API_TOKEN; graceful fallback to gpt-image-1):
      low    → gpt-image-1 low        (~$0.016)
      medium → Flux Dev via Replicate (~$0.003, open-weight, fast, 1344×768)
      high   → Flux 1.1 Pro Ultra     (~$0.060, native 2K, raw=photorealism)

    Logo always uses gpt-image-1 (superior constrained flat-design following).
    Negative prompt passed to all Flux calls to suppress animal-face defaults.
    """
    try:
        import yaml, httpx
        cfg_path = Path(__file__).parent / "configs" / "model_config.yaml"
        cfg = yaml.safe_load(cfg_path.read_text()) if cfg_path.exists() else {}

        api_key = (
            os.getenv("OPENAI_API_KEY")
            or cfg.get("api_keys", {}).get("openai_api_key")
            or ""
        )
        replicate_token = (
            os.getenv("REPLICATE_API_TOKEN")
            or cfg.get("api_keys", {}).get("replicate_api_token")
            or ""
        )
        if not api_key:
            raise HTTPException(status_code=500, detail="No OPENAI_API_KEY configured")

        has_replicate  = bool(replicate_token)
        is_logo        = req.mode == "logo"
        use_flux_dev   = req.quality == "medium" and has_replicate and not is_logo
        use_flux_ultra = req.quality == "high"   and has_replicate and not is_logo
        use_flux       = use_flux_dev or use_flux_ultra
        target_model   = "flux" if use_flux else "gpt"

        # ── Step 1: prompt expansion ─────────────────────────────────────────
        context_chain: list[str] = []
        enhanced_prompt = req.prompt
        negative_prompt = ""

        try:
            ctx = await _build_image_prompt(req.prompt, req.mode, api_key, target_model)
            context_chain   = ctx.get("thinking_steps", [])
            enhanced_prompt = ctx.get("enhanced_prompt", req.prompt)
            negative_prompt = ctx.get("negative_prompt", "")
        except Exception as ctx_err:
            context_chain = [f"Expansion skipped: {str(ctx_err)[:120]}"]
            enhanced_prompt = req.prompt

        # ── Step 2: image generation ─────────────────────────────────────────
        raw_bytes: bytes | None = None
        model_used = "gpt-image-1"

        async def _poll_replicate(client, prediction: dict) -> dict:
            poll_url = prediction.get("urls", {}).get("get", "")
            polls = 0
            while (
                prediction.get("status") not in ("succeeded", "failed", "canceled")
                and poll_url and polls < 30
            ):
                await asyncio.sleep(3)
                polls += 1
                pr = await client.get(
                    poll_url,
                    headers={"Authorization": f"Token {replicate_token}"},
                    timeout=30,
                )
                prediction = pr.json()
            return prediction

        if use_flux_ultra:
            # Flux 1.1 Pro Ultra — native 2K
            # raw=True for photorealism (contextualized/pure), False for artistic
            flux_raw = req.mode in ("contextualized", "pure")
            model_used = "flux-1.1-pro-ultra"
            flux_input: dict = {
                "prompt": enhanced_prompt,
                "aspect_ratio": "16:9",
                "output_format": "jpg",
                "output_quality": 92,
                "raw": flux_raw,
            }
            if negative_prompt:
                flux_input["negative_prompt"] = negative_prompt

            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    "https://api.replicate.com/v1/models/"
                    "black-forest-labs/flux-1.1-pro-ultra/predictions",
                    json={"input": flux_input},
                    headers={
                        "Authorization": f"Token {replicate_token}",
                        "Content-Type": "application/json",
                        "Prefer": "wait=60",
                    },
                    timeout=180,
                )
                resp.raise_for_status()
                prediction = await _poll_replicate(client, resp.json())
                if prediction.get("status") != "succeeded":
                    raise HTTPException(500, f"Flux Ultra failed: {prediction.get('error')}")
                output = prediction["output"]
                img_url = output[0] if isinstance(output, list) else output
                raw_bytes = (await client.get(img_url, timeout=60)).content

        elif use_flux_dev:
            # Flux Dev — open-weight, fast, 1344×768
            model_used = "flux-dev"
            flux_input = {
                "prompt": enhanced_prompt,
                "width": 1344,
                "height": 768,
                "num_inference_steps": 28,
                "guidance": 3.5,
                "output_format": "jpg",
                "output_quality": 90,
                "go_fast": True,
            }
            if negative_prompt:
                flux_input["negative_prompt"] = negative_prompt

            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    "https://api.replicate.com/v1/models/"
                    "black-forest-labs/flux-dev/predictions",
                    json={"input": flux_input},
                    headers={
                        "Authorization": f"Token {replicate_token}",
                        "Content-Type": "application/json",
                        "Prefer": "wait=60",
                    },
                    timeout=180,
                )
                resp.raise_for_status()
                prediction = await _poll_replicate(client, resp.json())
                if prediction.get("status") != "succeeded":
                    raise HTTPException(500, f"Flux Dev failed: {prediction.get('error')}")
                output = prediction["output"]
                img_url = output[0] if isinstance(output, list) else output
                raw_bytes = (await client.get(img_url, timeout=60)).content

        else:
            # gpt-image-1 — low quality, logo mode, or no Replicate token
            gpt_quality = {"low": "low", "medium": "medium", "high": "high"}.get(
                req.quality, "medium"
            )
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    "https://api.openai.com/v1/images/generations",
                    json={
                        "model": "gpt-image-1",
                        "prompt": enhanced_prompt,
                        "size": req.size,
                        "quality": gpt_quality,
                        "output_format": "png",
                        "n": 1,
                    },
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=180,
                )
                resp.raise_for_status()
                data = resp.json()

            b64 = data["data"][0].get("b64_json") or data["data"][0].get("url")
            if not b64:
                raise HTTPException(500, "No image returned")
            if b64.startswith("http"):
                async with httpx.AsyncClient() as client:
                    raw_bytes = (await client.get(b64, timeout=60)).content
            else:
                raw_bytes = base64.b64decode(b64)

        # ── Step 3: encode to JPEG ───────────────────────────────────────────
        from PIL import Image
        from io import BytesIO
        img = Image.open(BytesIO(raw_bytes)).convert("RGB")
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=92)
        jpg_b64 = base64.b64encode(buf.getvalue()).decode()

        costs = {
            "low":    0.016,
            "medium": 0.003 if use_flux_dev   else 0.064,
            "high":   0.060 if use_flux_ultra  else 0.256,
        }
        return {
            "success":         True,
            "image_b64":       jpg_b64,
            "cost_usd":        costs.get(req.quality, 0.064),
            "model_used":      model_used,
            "context_chain":   context_chain,
            "enhanced_prompt": enhanced_prompt,
            "negative_prompt": negative_prompt,
        }

    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=traceback.format_exc())


@app.post("/api/video/generate")
async def generate_video_endpoint(req: VideoRequest):
    """Submit a text-to-video job."""
    job_id = str(uuid.uuid4())
    jobs[job_id] = {"status": "queued", "progress": 0, "results": None, "error": None}

    async def run_video():
        try:
            jobs[job_id]["status"] = "running"
            jobs[job_id]["progress"] = 5
            from demo import generate_video, enhance_video_prompt
            prompt = req.prompt
            if req.enhance_prompt:
                jobs[job_id]["progress"] = 15
                prompt = await enhance_video_prompt(req.prompt)
                jobs[job_id]["enhanced_prompt"] = prompt
            jobs[job_id]["progress"] = 20
            video_bytes, message = await generate_video(
                prompt=prompt, duration=req.duration,
                quality=req.quality, size=req.size,
            )
            if video_bytes:
                jobs[job_id]["status"] = "completed"
                jobs[job_id]["progress"] = 100
                jobs[job_id]["results"] = {
                    "video_b64": base64.b64encode(video_bytes).decode(),
                    "enhanced_prompt": jobs[job_id].get("enhanced_prompt", prompt),
                    "message": message,
                }
            else:
                jobs[job_id]["status"] = "failed"
                jobs[job_id]["error"] = message
        except Exception as e:
            import traceback
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = str(e)

    asyncio.create_task(run_video())
    return {"job_id": job_id}


@app.post("/api/video/animate")
async def animate_image_endpoint(req: ImageToVideoRequest):
    """Submit an image-to-video job."""
    job_id = str(uuid.uuid4())
    jobs[job_id] = {"status": "queued", "progress": 0}

    async def run_animate():
        try:
            jobs[job_id]["status"] = "running"
            jobs[job_id]["progress"] = 10
            from demo import generate_video
            image_bytes = base64.b64decode(req.image_b64)
            video_bytes, message = await generate_video(
                prompt=req.prompt, image_bytes=image_bytes,
                duration=req.duration, quality=req.quality, size=req.size,
            )
            if video_bytes:
                jobs[job_id]["status"] = "completed"
                jobs[job_id]["progress"] = 100
                jobs[job_id]["results"] = {"video_b64": base64.b64encode(video_bytes).decode(), "message": message}
            else:
                jobs[job_id]["status"] = "failed"
                jobs[job_id]["error"] = message
        except Exception as e:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = str(e)

    asyncio.create_task(run_animate())
    return {"job_id": job_id}



# ── Quality Tiers endpoint ────────────────────────────────────────────────────

@app.get("/api/tiers/{feature}")
async def get_tiers(feature: str):
    """Return quality tiers for a feature (music, video_4s, video_8s, movie_scene, image, diagram)."""
    try:
        from quality_tiers import tier_for_frontend
        return {"success": True, "tiers": tier_for_frontend(feature)}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/credit_costs")
async def get_credit_costs():
    """Return all credit costs for frontend display."""
    from credit_tracker import CREDIT_COSTS, PLAN_CREDITS
    return {"costs": CREDIT_COSTS, "plans": PLAN_CREDITS}


# ── Text extraction helper ────────────────────────────────────────────────────

def extract_text_from_upload(raw_bytes: bytes, filename: str) -> str:
    """Extract plain text from .txt, .md, .pdf, or .docx uploads."""
    name_lower = filename.lower()

    # Plain text / markdown
    if name_lower.endswith((".txt", ".md")):
        return raw_bytes.decode("utf-8", errors="replace")

    # PDF extraction
    if name_lower.endswith(".pdf"):
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(stream=raw_bytes, filetype="pdf")
            pages = [page.get_text() for page in doc]
            doc.close()
            text = "\n\n".join(pages)
            if text.strip():
                return text
        except ImportError:
            pass
        # Fallback: pdfplumber
        try:
            import pdfplumber
            from io import BytesIO
            with pdfplumber.open(BytesIO(raw_bytes)) as pdf:
                return "\n\n".join(p.extract_text() or "" for p in pdf.pages)
        except ImportError:
            pass
        # Fallback: PyPDF2
        try:
            from PyPDF2 import PdfReader
            from io import BytesIO
            reader = PdfReader(BytesIO(raw_bytes))
            return "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except ImportError:
            raise HTTPException(status_code=500,
                detail="PDF support requires PyMuPDF, pdfplumber, or PyPDF2. "
                       "Install with: pip install pymupdf")

    # DOCX extraction
    if name_lower.endswith(".docx"):
        try:
            from docx import Document
            from io import BytesIO
            doc = Document(BytesIO(raw_bytes))
            return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
        except ImportError:
            raise HTTPException(status_code=500,
                detail="DOCX support requires python-docx. Install with: pip install python-docx")

    # Fallback: treat as plain text
    return raw_bytes.decode("utf-8", errors="replace")


# ── Book to Movie endpoints ───────────────────────────────────────────────────
import sys as _sys2
_sys2.path.insert(0, str(Path(__file__).parent))

@app.post("/api/book/analyse")
async def analyse_book(
    file: UploadFile = File(...),
    title: str = Form("Untitled"),
    include_voice: bool = Form(True),
    include_music: bool = Form(True),
    max_duration_min: int = Form(0),
):
    """Upload a book file and get scene split + cost estimate. Costs ~$0.02 in API calls."""
    try:
        from movie_agents.scene_splitter import split_book_into_scenes, check_book_size
        raw = await file.read()
        text = extract_text_from_upload(raw, file.filename or "book.txt")
        if not text.strip():
            raise HTTPException(status_code=400, detail="Could not extract text from file. Try .txt, .pdf, or .docx format.")
        sizing = check_book_size(text)
        from movie_agents.scene_splitter import estimate_scene_cost_all_tiers
        result = await split_book_into_scenes(
            text=text, title=title,
            include_voice=include_voice, include_music=include_music,
            max_duration_min=int(max_duration_min),
        )
        # Add analysis cost to result for UI warning
        result["analysis_cost_usd"] = 0.02
        return result
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=traceback.format_exc())


@app.post("/api/book/create_project")
async def create_book_project(
    file: UploadFile = File(...),
    title: str = Form("Untitled"),
    user_id: str = Form("default_user"),
    include_voice: bool = Form(True),
    include_music: bool = Form(True),
    max_duration_min: int = Form(0),
):
    """Create a new movie project from a book. Returns project_id."""
    try:
        from movie_agents.scene_splitter import split_book_into_scenes
        from movie_agents.narrative_memory import build_global_memory
        from movie_utils.book_project_store import create_project, save_project

        text = extract_text_from_upload(await file.read(), file.filename or "book.txt")
        if not text.strip():
            raise HTTPException(status_code=400, detail="Could not extract text from file.")
        analysis = await split_book_into_scenes(
            text=text, title=title,
            include_voice=include_voice, include_music=include_music,
            max_duration_min=int(max_duration_min),
        )
        project = create_project(
            user_id=user_id,
            title=title,
            book_text=text,
            scenes=analysis["scenes"],
            cost_estimate=analysis["total_cost_usd"],
        )
        # Build global memory in background
        asyncio.create_task(
            build_global_memory(
                user_id, project["project_id"],
                text, title, analysis["narrative"]
            )
        )
        return {
            "project_id": project["project_id"],
            "total_scenes": project["total_scenes"],
            "cost_estimate_usd": project["cost_estimate_usd"],
            "scenes_preview": [
                {"idx": s["idx"], "title": s["title"], "type": s["type"],
                 "duration_s": s["estimated_duration_s"],
                 "cost_usd": s["estimated_cost_usd"]}
                for s in project["scenes"][:10]
            ],
        }
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=traceback.format_exc())


@app.get("/api/book/projects/{user_id}")
async def list_projects(user_id: str):
    """List all movie projects for a user."""
    from movie_utils.book_project_store import list_user_projects
    return list_user_projects(user_id)


@app.get("/api/book/project/{user_id}/{project_id}")
async def get_project(user_id: str, project_id: str):
    """Get full project state."""
    from movie_utils.book_project_store import load_project
    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@app.post("/api/book/generate_scene/{user_id}/{project_id}/{scene_idx}")
async def generate_scene(user_id: str, project_id: str, scene_idx: int,
                         quality: str = "standard"):
    """
    Generate a single scene video. Returns job_id to poll.
    Charges user only after approval.
    """
    job_id = str(uuid.uuid4())
    jobs[job_id] = {"status": "queued", "progress": 0}

    async def run_scene():
        try:
            from movie_agents.narrative_memory import build_scene_prompt
            from movie_utils.book_project_store import (
                load_project, load_scene_text, update_scene_status,
                save_preview_video,
            )
            from demo import generate_video

            jobs[job_id]["status"] = "running"
            jobs[job_id]["progress"] = 10

            project = load_project(user_id, project_id)
            if not project:
                jobs[job_id]["status"] = "failed"
                jobs[job_id]["error"] = "Project not found"
                return

            scene_meta = project["scenes"][scene_idx]
            scene_text = load_scene_text(user_id, project_id, scene_idx)

            update_scene_status(user_id, project_id, scene_idx, "generating")
            jobs[job_id]["progress"] = 20

            # Build scene prompt using memory
            # Pass protected dialogue so it appears verbatim in voice_script
            dialogue_lines = scene_meta.get("dialogue", [])
            prompt_data = await build_scene_prompt(
                user_id, project_id, scene_idx,
                scene_text, scene_meta["type"],
                dialogue_lines=dialogue_lines,
            )
            jobs[job_id]["progress"] = 40

            # Generate video
            duration_s = min(scene_meta["estimated_duration_s"], 12)
            snapped = min([4, 8, 12], key=lambda x: abs(x - duration_s))
            # Map quality to size
            size_map = {"budget":"1920x1080","standard":"1280x720",
                        "premium":"1280x720","ultra":"1920x1080"}
            video_bytes, message = await generate_video(
                prompt=prompt_data["video_prompt"],
                duration=snapped, quality=quality,
                size=size_map.get(quality,"1280x720"),
            )
            # Generate scene music using Suno
            scene_music_b64 = None
            try:
                import os as _os
                kie_key = _os.environ.get("KIE_API_KEY","")
                if kie_key:
                    from music_engine.suno_render import render_with_suno
                    music_mood = prompt_data.get("music_mood","")
                    mood_map = {"tense":"tense","calm":"peaceful","euphoric":"euphoric",
                                "dark":"melancholic","triumphant":"triumphant"}
                    mood = next((v for k,v in mood_map.items() if k in music_mood.lower()),"melancholic")
                    genre_map = {"ambient":"classical","jazz":"jazz","rock":"rock",
                                 "classical":"classical","electronic":"eurobeat"}
                    genre = next((v for k,v in genre_map.items() if k in music_mood.lower()),"classical")
                    music_meta = {"_meta":{"genre":genre,"mood":mood,"bpm":90,
                                           "key":"C","total_seconds":snapped+4,
                                           "sections":[],"instruments":[]}}
                    music_bytes = render_with_suno(music_meta,api_key=kie_key)
                    if music_bytes:
                        import base64 as b64
                        scene_music_b64 = b64.b64encode(music_bytes).decode()
            except Exception as _me:
                print(f"[scene music] failed (non-fatal): {_me}")
            jobs[job_id]["progress"] = 90

            if video_bytes:
                preview_path = save_preview_video(
                    user_id, project_id, scene_idx, video_bytes
                )
                import base64
                update_scene_status(
                    user_id, project_id, scene_idx, "awaiting_approval",
                    prompt_used=prompt_data["video_prompt"],
                    voice_script=prompt_data.get("voice_script", ""),
                    music_mood=prompt_data.get("music_mood", ""),
                    scene_summary=prompt_data.get("scene_summary", ""),
                )
                jobs[job_id]["status"] = "completed"
                jobs[job_id]["progress"] = 100
                jobs[job_id]["results"] = {
                    "video_b64": base64.b64encode(video_bytes).decode(),
                    "voice_script": prompt_data.get("voice_script", ""),
                    "music_mood": prompt_data.get("music_mood", ""),
                    "music_b64": scene_music_b64,
                    "prompt_used": prompt_data["video_prompt"],
                    "scene_summary": prompt_data.get("scene_summary", ""),
                    "dialogue_count": prompt_data.get("dialogue_count", 0),
                    "dialogue_warning": prompt_data.get("dialogue_fidelity_warning"),
                    "quality": quality,
                }
            else:
                update_scene_status(user_id, project_id, scene_idx, "pending",
                                    error=message)
                jobs[job_id]["status"] = "failed"
                jobs[job_id]["error"] = message

        except Exception as e:
            import traceback
            update_scene_status(user_id, project_id, scene_idx, "pending",
                                error=str(e))
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = traceback.format_exc()

    asyncio.create_task(run_scene())
    return {"job_id": job_id}


@app.post("/api/book/approve_scene/{user_id}/{project_id}/{scene_idx}")
async def approve_scene(user_id: str, project_id: str, scene_idx: int,
                         video_b64: str = ""):
    """User approves a scene. Saves video, updates memory, charges credits."""
    from movie_utils.book_project_store import (
        load_project, update_scene_status,
        save_scene_video, update_rolling_memory,
    )
    import base64

    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    scene = project["scenes"][scene_idx]
    summary = scene.get("scene_summary", f"Scene {scene_idx+1} completed")

    if video_b64:
        path = save_scene_video(user_id, project_id, scene_idx,
                                 base64.b64decode(video_b64))
    updated = update_scene_status(
        user_id, project_id, scene_idx, "approved",
        video_path=str(path) if video_b64 else None,
    )
    # Deduct credits on approval (not on generation — user pays only for approved scenes)
    try:
        from credit_tracker import deduct_credits, CREDIT_COSTS
        scene_data = project["scenes"][scene_idx]
        cost_usd = scene_data.get("estimated_cost_usd", 0.25)
        credits = max(1, round(cost_usd * 100))
        deduct_credits(user_id, "book_scene",
                       description=f"Scene {scene_idx+1} approved",
                       override_cost=credits)
    except Exception as _ce:
        print(f"[credits] deduct failed (non-fatal): {_ce}")
    # Update rolling memory
    from movie_agents.narrative_memory import update_memory_after_approval
    await update_memory_after_approval(user_id, project_id, scene_idx,
                                        summary, updated)
    return {"status": "approved", "next_scene": scene_idx + 1}


@app.post("/api/book/reject_scene/{user_id}/{project_id}/{scene_idx}")
async def reject_scene(user_id: str, project_id: str, scene_idx: int):
    """User rejects a scene — resets to pending for regeneration at 50% cost."""
    from movie_utils.book_project_store import update_scene_status, load_project
    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    scene = project["scenes"][scene_idx]
    # Halve cost for regeneration
    new_cost = round(scene["estimated_cost_usd"] * 0.5, 2)
    update_scene_status(user_id, project_id, scene_idx, "pending",
                         estimated_cost_usd=new_cost)
    return {"status": "reset", "regeneration_cost_usd": new_cost}


@app.delete("/api/book/project/{user_id}/{project_id}")
async def delete_project_endpoint(user_id: str, project_id: str):
    from movie_utils.book_project_store import delete_project
    delete_project(user_id, project_id)
    return {"status": "deleted"}


# ── Serve React frontend (production build) ───────────────────────────────────
frontend_dist = Path(__file__).parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=str(frontend_dist / "assets")), name="assets")

    @app.get("/{full_path:path}")
    async def serve_react(full_path: str):
        index = frontend_dist / "index.html"
        return FileResponse(str(index))
else:
    @app.get("/")
    async def root():
        return {"message": "Pyxel Oracle API running. Build the React frontend and place in frontend/dist/"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api:app", host="0.0.0.0", port=8000, reload=True)
