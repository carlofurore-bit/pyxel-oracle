# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Pyxel Oracle — AI-powered visual generation suite.
Generate scientific diagrams, refine images, and create videos from text or images.
"""

import streamlit as st
import asyncio
import base64
import json
from io import BytesIO
from PIL import Image
from pathlib import Path
import sys
import os
from datetime import datetime

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

print("DEBUG: Importing agents...")
import yaml
import shutil
configs_dir = Path(__file__).parent / "configs"
config_path = configs_dir / "model_config.yaml"
template_path = configs_dir / "model_config.template.yaml"

if not config_path.exists() and template_path.exists():
    print(f"DEBUG: {config_path.name} not found. Auto-generating from template")
    shutil.copy2(template_path, config_path)
try:
    from agents.planner_agent import PlannerAgent
    print("DEBUG: Imported PlannerAgent")
    from agents.visualizer_agent import VisualizerAgent
    from agents.stylist_agent import StylistAgent
    from agents.critic_agent import CriticAgent
    from agents.retriever_agent import RetrieverAgent
    from agents.vanilla_agent import VanillaAgent
    from agents.polish_agent import PolishAgent
    from agents.verifier_agent import VerifierAgent
    print("DEBUG: Imported all agents")
    from utils import config
    from utils.paperviz_processor import PaperVizProcessor
    print("DEBUG: Imported utils")

    model_config_data = {}
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            model_config_data = yaml.safe_load(f) or {}

    def get_config_val(section, key, env_var, default=""):
        val = os.getenv(env_var)
        if not val and section in model_config_data:
            val = model_config_data[section].get(key)
        return val or default

except ImportError as e:
    print(f"DEBUG: ImportError: {e}")
    import traceback
    traceback.print_exc()
    raise e
except Exception as e:
    print(f"DEBUG: Exception during import: {e}")
    import traceback
    traceback.print_exc()
    raise e

st.set_page_config(
    layout="wide",
    page_title="Pyxel Oracle",
    page_icon="🔮"
)

# ── Subscription Plans ──────────────────────────────────────────────────────
PLANS = {
    "free": {
        "label": "Explorer",
        "price": "$0 / mo",
        "diagram_credits": 5,
        "image_credits": 3,
        "video_credits": 0,
        "color": "#6C63FF",
        "perks": ["5 diagram generations/mo", "3 image refinements/mo", "No video generation", "720p max resolution"],
    },
    "pro": {
        "label": "Creator",
        "price": "$19 / mo",
        "diagram_credits": 100,
        "image_credits": 50,
        "video_credits": 10,
        "color": "#00E5FF",
        "perks": ["100 diagram generations/mo", "50 image refinements/mo", "10 video generations/mo", "4K resolution", "Priority processing"],
    },
    "studio": {
        "label": "Studio",
        "price": "$79 / mo",
        "diagram_credits": 9999,
        "image_credits": 9999,
        "video_credits": 100,
        "color": "#FF6B6B",
        "perks": ["Unlimited diagrams", "Unlimited image refinements", "100 video generations/mo", "4K + 12s video", "API access", "Custom branding"],
    },
}

def init_session():
    """Initialize session state for subscription and credits."""
    if "plan" not in st.session_state:
        st.session_state.plan = "free"
    if "diagram_credits_used" not in st.session_state:
        st.session_state.diagram_credits_used = 0
    if "image_credits_used" not in st.session_state:
        st.session_state.image_credits_used = 0
    if "video_credits_used" not in st.session_state:
        st.session_state.video_credits_used = 0
    if "authenticated" not in st.session_state:
        st.session_state.authenticated = False
    if "username" not in st.session_state:
        st.session_state.username = ""

def get_plan():
    return PLANS[st.session_state.get("plan", "free")]

def credits_remaining(kind):
    plan = get_plan()
    used = st.session_state.get(f"{kind}_credits_used", 0)
    total = plan.get(f"{kind}_credits", 0)
    return max(0, total - used)

def consume_credit(kind):
    key = f"{kind}_credits_used"
    st.session_state[key] = st.session_state.get(key, 0) + 1

def check_credit(kind):
    """Returns True if user has credits. Shows error and returns False if not."""
    rem = credits_remaining(kind)
    plan = get_plan()
    if rem <= 0:
        st.error(f"⚡ You've used all your {kind} credits on the **" + plan["label"] + "** plan. Upgrade to continue.")
        return False
    return True

# ── Hyper-Dynamic CSS Theme ──────────────────────────────────────────────────
def inject_css():
    st.markdown("""
<style>
/* ── Base ── */
html, body, [data-testid="stApp"] {
    background: #0a0a0f !important;
    color: #e8e8f0 !important;
    font-family: \'Inter\', \'Segoe UI\', sans-serif !important;
}

/* ── Hide default Streamlit chrome ── */
#MainMenu, footer, header { visibility: hidden; }
[data-testid="stSidebar"] { background: #0d0d18 !important; border-right: 1px solid #1a1a2e; }
[data-testid="stSidebarContent"] { padding-top: 1rem; }

/* ── Animated gradient title ── */
.pyxel-title {
    font-size: 2.8rem;
    font-weight: 900;
    letter-spacing: -1px;
    background: linear-gradient(135deg, #6C63FF 0%, #00E5FF 40%, #FF6B6B 80%, #6C63FF 100%);
    background-size: 300% 300%;
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    background-clip: text;
    animation: gradShift 4s ease infinite;
    margin: 0;
    line-height: 1.1;
}
.pyxel-sub {
    font-size: 1rem;
    color: #6b7280;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    margin-top: 0.3rem;
    margin-bottom: 2rem;
}
@keyframes gradShift {
    0%   { background-position: 0% 50%; }
    50%  { background-position: 100% 50%; }
    100% { background-position: 0% 50%; }
}

/* ── Tabs ── */
[data-testid="stTabs"] button {
    background: transparent !important;
    color: #6b7280 !important;
    border-bottom: 2px solid transparent !important;
    font-weight: 600 !important;
    letter-spacing: 0.04em !important;
    transition: all 0.2s !important;
    padding: 0.6rem 1.4rem !important;
}
[data-testid="stTabs"] button[aria-selected="true"] {
    color: #00E5FF !important;
    border-bottom: 2px solid #00E5FF !important;
    background: transparent !important;
}
[data-testid="stTabs"] button:hover { color: #e8e8f0 !important; }

/* ── Cards ── */
.oracle-card {
    background: #13131f;
    border: 1px solid #1e1e32;
    border-radius: 16px;
    padding: 1.5rem;
    margin-bottom: 1rem;
    transition: border-color 0.3s, box-shadow 0.3s;
}
.oracle-card:hover {
    border-color: #6C63FF;
    box-shadow: 0 0 24px rgba(108,99,255,0.15);
}

/* ── Plan badges ── */
.plan-badge {
    display: inline-block;
    padding: 0.2rem 0.8rem;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
}
.plan-free    { background: rgba(108,99,255,0.15); color: #6C63FF; border: 1px solid #6C63FF; }
.plan-pro     { background: rgba(0,229,255,0.1);   color: #00E5FF; border: 1px solid #00E5FF; }
.plan-studio  { background: rgba(255,107,107,0.1); color: #FF6B6B; border: 1px solid #FF6B6B; }

/* ── Credit bar ── */
.credit-row {
    display: flex;
    align-items: center;
    gap: 0.8rem;
    margin: 0.4rem 0;
    font-size: 0.85rem;
    color: #9ca3af;
}
.credit-bar-bg {
    flex: 1;
    height: 4px;
    background: #1e1e32;
    border-radius: 2px;
    overflow: hidden;
}
.credit-bar-fill {
    height: 100%;
    border-radius: 2px;
    transition: width 0.4s ease;
}

/* ── Primary button ── */
[data-testid="stButton"] > button[kind="primary"] {
    background: linear-gradient(135deg, #6C63FF, #00E5FF) !important;
    color: #000 !important;
    border: none !important;
    font-weight: 700 !important;
    border-radius: 10px !important;
    letter-spacing: 0.04em !important;
    transition: opacity 0.2s, transform 0.1s !important;
}
[data-testid="stButton"] > button[kind="primary"]:hover {
    opacity: 0.9 !important;
    transform: translateY(-1px) !important;
}

/* ── Secondary buttons ── */
[data-testid="stButton"] > button {
    background: #13131f !important;
    color: #e8e8f0 !important;
    border: 1px solid #1e1e32 !important;
    border-radius: 10px !important;
    font-weight: 500 !important;
    transition: border-color 0.2s !important;
}
[data-testid="stButton"] > button:hover {
    border-color: #6C63FF !important;
}

/* ── Inputs ── */
[data-testid="stTextInput"] input,
[data-testid="stTextArea"] textarea,
[data-testid="stSelectbox"] > div > div {
    background: #13131f !important;
    border: 1px solid #1e1e32 !important;
    color: #e8e8f0 !important;
    border-radius: 10px !important;
}
[data-testid="stTextArea"] textarea:focus,
[data-testid="stTextInput"] input:focus {
    border-color: #6C63FF !important;
    box-shadow: 0 0 0 2px rgba(108,99,255,0.2) !important;
}

/* ── Dividers ── */
hr { border-color: #1e1e32 !important; }

/* ── Success / Error alerts ── */
[data-testid="stAlert"] {
    border-radius: 10px !important;
    border-left: 3px solid !important;
}

/* ── Expanders ── */
[data-testid="stExpander"] {
    background: #13131f !important;
    border: 1px solid #1e1e32 !important;
    border-radius: 10px !important;
}

/* ── Sidebar widgets ── */
[data-testid="stSidebar"] label { color: #9ca3af !important; font-size: 0.8rem !important; }
[data-testid="stSidebar"] [data-testid="stSelectbox"] > div > div { background: #0d0d18 !important; }

/* ── Scrollbar ── */
::-webkit-scrollbar { width: 6px; }
::-webkit-scrollbar-track { background: #0a0a0f; }
::-webkit-scrollbar-thumb { background: #1e1e32; border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: #6C63FF; }
</style>
""", unsafe_allow_html=True)

def render_header():
    st.markdown('''
<div style="padding: 1.5rem 0 0.5rem 0;">
  <div class="pyxel-title">Pyxel Oracle</div>
  <div class="pyxel-sub">AI Visual Intelligence Suite</div>
</div>''', unsafe_allow_html=True)

def render_credit_bar(kind, label, color):
    plan = get_plan()
    total = plan.get(f"{kind}_credits", 0)
    used = st.session_state.get(f"{kind}_credits_used", 0)
    remaining = max(0, total - used)
    pct = int((remaining / total * 100) if total > 0 else 0)
    if total == 9999:
        bar_html = f'<div class="credit-row"><span>{label}</span><span style="margin-left:auto;color:{color};">∞ Unlimited</span></div>'
    else:
        bar_html = f'''<div class="credit-row">
  <span>{label}</span>
  <div class="credit-bar-bg"><div class="credit-bar-fill" style="width:{pct}%;background:{color};"></div></div>
  <span style="min-width:48px;text-align:right;color:{color};">{remaining}/{total}</span>
</div>'''
    st.markdown(bar_html, unsafe_allow_html=True)

def render_sidebar_plan():
    plan = get_plan()
    plan_key = st.session_state.get("plan", "free")
    badge_class = f"plan-{plan_key}"
    st.markdown(f'''<div style="margin-bottom:1rem;">
  <span class="plan-badge {badge_class}">{plan["label"]}</span>
  <span style="color:#6b7280;font-size:0.8rem;margin-left:0.5rem;">{plan["price"]}</span>
</div>''', unsafe_allow_html=True)
    render_credit_bar("diagram", "Diagrams", "#6C63FF")
    render_credit_bar("image",   "Images",   "#00E5FF")
    render_credit_bar("video",   "Videos",   "#FF6B6B")
    st.markdown("<hr style=\'margin:1rem 0;\'>", unsafe_allow_html=True)

def render_pricing_page():
    st.markdown("<br>", unsafe_allow_html=True)
    cols = st.columns(3)
    plans_list = [("free","Explorer"), ("pro","Creator"), ("studio","Studio")]
    colors = {"free":"#6C63FF","pro":"#00E5FF","studio":"#FF6B6B"}
    for col, (key, name) in zip(cols, plans_list):
        p = PLANS[key]
        c = colors[key]
        is_current = st.session_state.get("plan","free") == key
        with col:
            border = f"2px solid {c}" if is_current else "1px solid #1e1e32"
            st.markdown(f'''<div style="background:#13131f;border:{border};border-radius:16px;padding:1.5rem;min-height:320px;">
  <div style="font-size:1.4rem;font-weight:800;color:{c};">{name}</div>
  <div style="font-size:2rem;font-weight:900;color:#e8e8f0;margin:0.5rem 0;">{p["price"]}</div>
  <hr style="border-color:#1e1e32;margin:1rem 0;">
  {"".join(f'<div style="color:#9ca3af;font-size:0.85rem;margin:0.3rem 0;">✦ {perk}</div>' for perk in p["perks"])}
</div>''', unsafe_allow_html=True)
            label = "Current Plan" if is_current else f"Switch to {name}"
            if st.button(label, key=f"plan_btn_{key}", use_container_width=True,
                         type="primary" if not is_current else "secondary",
                         disabled=is_current):
                st.session_state.plan = key
                st.session_state.diagram_credits_used = 0
                st.session_state.image_credits_used = 0
                st.session_state.video_credits_used = 0
                st.success(f"Switched to {name} plan! (Demo mode — no payment required yet)")
                st.rerun()


def clean_text(text):
    """Clean text by removing invalid UTF-8 surrogate characters."""
    if not text:
        return text
    if isinstance(text, str):
        # Remove surrogate characters that cause UnicodeEncodeError
        return text.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')
    return text

def base64_to_image(b64_str):
    """Convert base64 string to PIL Image."""
    if not b64_str:
        return None
    try:
        if "," in b64_str:
            b64_str = b64_str.split(",")[1]
        image_data = base64.b64decode(b64_str)
        return Image.open(BytesIO(image_data))
    except Exception:
        return None

def create_sample_inputs(method_content, caption, diagram_type="Pipeline", aspect_ratio="16:9", num_copies=10, max_critic_rounds=3):
    """Create multiple copies of the input data for parallel processing."""
    base_input = {
        "filename": "demo_input",
        "caption": caption,
        "content": method_content,
        "visual_intent": caption,
        "additional_info": {
            "rounded_ratio": aspect_ratio
        },
        "max_critic_rounds": max_critic_rounds  # Add critic rounds control
    }
    
    # Create num_copies identical inputs, each with a unique identifier
    inputs = []
    for i in range(num_copies):
        input_copy = base_input.copy()
        input_copy["filename"] = f"demo_input_candidate_{i}"
        input_copy["candidate_id"] = i
        inputs.append(input_copy)
    
    return inputs

async def process_parallel_candidates(data_list, exp_mode="dev_planner_critic", retrieval_setting="auto", main_model_name="", image_gen_model_name="", use_svg_mode=False):
    """Process multiple candidates in parallel using PaperVizProcessor."""
    exp_config = config.ExpConfig(
        dataset_name="Demo",
        split_name="demo",
        exp_mode=exp_mode,
        retrieval_setting=retrieval_setting,
        main_model_name=main_model_name,
        image_gen_model_name=image_gen_model_name,
        work_dir=Path(__file__).parent,
    )
    # Attach SVG mode flag — VisualizerAgent reads this via getattr
    exp_config.use_svg_mode = use_svg_mode

    verifier = VerifierAgent(exp_config=exp_config)
    processor = PaperVizProcessor(
        exp_config=exp_config,
        vanilla_agent=VanillaAgent(exp_config=exp_config),
        planner_agent=PlannerAgent(exp_config=exp_config),
        visualizer_agent=VisualizerAgent(exp_config=exp_config),
        stylist_agent=StylistAgent(exp_config=exp_config),
        critic_agent=CriticAgent(exp_config=exp_config),
        retriever_agent=RetrieverAgent(exp_config=exp_config),
        polish_agent=PolishAgent(exp_config=exp_config),
    )

    results = []
    concurrent_num = 10

    import asyncio as _asyncio
    async for result_data in processor.process_queries_batch(
        data_list, max_concurrent=concurrent_num, do_eval=False
    ):
        # Run verifier after critic loop completes
        try:
            result_data = await verifier.process(result_data)
        except Exception as e:
            print(f"[Verifier] skipped: {e}")
        results.append(result_data)

    return results

async def refine_image_with_nanoviz(image_bytes, edit_prompt, aspect_ratio="21:9", image_size="2K"):
    """
    Refine an image using an Image Editing API.
    Supports OpenRouter (priority), Google API key, and Vertex AI ADC as fallback.
    
    Args:
        image_bytes: Image data in bytes
        edit_prompt: Text description of desired changes
        aspect_ratio: Output aspect ratio (21:9, 16:9, 3:2)
        image_size: Output resolution (2K or 4K)
    
    Returns:
        Tuple of (edited_image_bytes, success_message)
    """
    image_model = get_config_val("defaults", "image_gen_model_name", "IMAGE_GEN_MODEL_NAME", "")

    # Encode image as base64 data URL for OpenRouter
    image_b64 = base64.b64encode(image_bytes).decode("utf-8")
    image_data_url = f"data:image/jpeg;base64,{image_b64}"

    # --- Path 1: OpenRouter (preferred, matches main pipeline priority) ---
    try:
        from utils.generation_utils import call_openrouter_image_generation_with_retry_async
        _has_openrouter = True
    except ImportError:
        _has_openrouter = False
    openrouter_api_key = get_config_val("api_keys", "openrouter_api_key", "OPENROUTER_API_KEY", "")
    if _has_openrouter and openrouter_api_key:
        try:
            contents = [
                {"type": "image", "data": image_b64, "mime_type": "image/jpeg"},
                {"type": "text", "text": edit_prompt},
            ]
            config = {
                "system_prompt": "",
                "temperature": 1.0,
                "aspect_ratio": aspect_ratio,
                "image_size": image_size,
            }
            result = await call_openrouter_image_generation_with_retry_async(
                model_name=image_model,
                contents=contents,
                config=config,
                max_attempts=3,
                retry_delay=10,
                error_context="refine_image",
            )
            if result and result[0] != "Error":
                return base64.b64decode(result[0]), "✅ Image refined successfully! (via OpenRouter)"
        except Exception as e:
            print(f"OpenRouter refine failed: {e}, falling back to Google API key...")

    # --- Path 2: OpenAI direct (gpt-image-1) ---
    openai_api_key = get_config_val("api_keys", "openai_api_key", "OPENAI_API_KEY", "")
    if openai_api_key:
        try:
            from openai import AsyncOpenAI
            import io
            openai_client = AsyncOpenAI(api_key=openai_api_key)
            size_map = {"2K": "1536x1024", "4K": "1536x1024"}
            out_size = size_map.get(image_size, "1536x1024")
            response = await openai_client.images.edit(
                model="gpt-image-1",
                image=("image.jpg", io.BytesIO(image_bytes), "image/jpeg"),
                prompt=edit_prompt,
                size=out_size,
                quality="high",
            )
            if response.data and response.data[0].b64_json:
                return base64.b64decode(response.data[0].b64_json), "✅ Image refined successfully! (via OpenAI)"
        except Exception as e:
            print(f"OpenAI refine failed: {e}, falling back to Google...")

    # --- Path 3 & 4: Gemini native SDK (Google API key or Vertex AI ADC) ---
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        return None, "❌ Error: google-genai SDK not installed and OpenRouter unavailable."

    google_api_key = get_config_val("api_keys", "google_api_key", "GOOGLE_API_KEY", "")
    project_id = get_config_val("google_cloud", "project_id", "GOOGLE_CLOUD_PROJECT", "")

    if google_api_key:
        client = genai.Client(api_key=google_api_key)
        via = "Google API key"
    elif project_id:
        location = get_config_val("google_cloud", "location", "GOOGLE_CLOUD_LOCATION", "global")
        client = genai.Client(vertexai=True, project=project_id, location=location)
        via = "Vertex AI"
    else:
        return None, "❌ Error: No API credentials configured. Set OPENROUTER_API_KEY, GOOGLE_API_KEY, or configure Vertex AI project in configs/model_config.yaml."

    try:
        contents = [
            types.Part.from_text(text=edit_prompt),
            types.Part.from_bytes(mime_type="image/jpeg", data=image_bytes),
        ]
        gen_config = types.GenerateContentConfig(
            temperature=1.0,
            max_output_tokens=8192,
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(
                aspect_ratio=aspect_ratio,
                image_size=image_size,
            ),
        )
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=image_model,
            contents=contents,
            config=gen_config,
        )
        if response.candidates and response.candidates[0].content.parts:
            for part in response.candidates[0].content.parts:
                if hasattr(part, "inline_data") and part.inline_data:
                    edited_image_data = part.inline_data.data
                    if isinstance(edited_image_data, bytes):
                        return edited_image_data, f"✅ Image refined successfully! (via {via})"
                    elif isinstance(edited_image_data, str):
                        return base64.b64decode(edited_image_data), f"✅ Image refined successfully! (via {via})"
        return None, f"❌ No image data found in {via} response"
    except Exception as e:
        return None, f"❌ {via} error: {str(e)}"



# ============================================================
# VIDEO GENERATION — Modular provider system
# Swap provider by changing video_provider in model_config.yaml
# Supported: "openai" (Sora), "replicate" (CogVideoX/open-source)
# ============================================================

async def enhance_video_prompt(raw_prompt: str) -> str:
    """
    Transform a bare prompt into a richly detailed cinematic description.
    Uses gpt-4o to add camera work, lighting, atmosphere, texture, and motion.
    Costs ~$0.001 per call — worth it to dramatically improve Sora output quality.
    """
    import re as _re

    # ── Extract and protect dialogue before enhancement ───────────────────────
    dialogue_segments = []
    for _m in _re.finditer(r'["\']((?:[^\"\']|\\.){{3,200}})["\']', raw_prompt):
        dialogue_segments.append(_m.group(1).strip())
    for _m in _re.finditer(r'(?:^|\n)\s*[A-Z][A-Za-z ]{{0,20}}:\s*(.+)', raw_prompt):
        seg = _m.group(1).strip().strip('"\'\' ')
        if len(seg) > 3 and seg not in dialogue_segments:
            dialogue_segments.append(seg)

    dialogue_instruction = ""
    if dialogue_segments:
        primary = max(dialogue_segments, key=len)
        all_lines = " / ".join(f'"{s}"' for s in dialogue_segments)
        dialogue_instruction = (
            "\n\nCRITICAL — DIALOGUE REQUIREMENT: The following lines MUST appear "
            "as on-screen subtitle text or speech captions in the video. "
            f"Include ALL of them verbatim: {all_lines}. "
            f'The most important line is: "{primary}". '
            "Place text in a clean readable font at the bottom third of the frame. "
            "Do NOT paraphrase or omit any line."
        )

    try:
        # Use Gemini Flash (88% cheaper) via provider router
        try:
            from voice_mirror.providers import llm_call
            system = """You are a prompt engineer for AI video generation.
Your task: enrich a video prompt with specific visual detail while STRICTLY preserving every constraint the user stated.

RULES — non-negotiable:
- If the prompt specifies a visual style (anime, noir, watercolor, Pixar, documentary, etc.), that style MUST appear verbatim in your output and govern all your additions. Never substitute or override it.
- If the prompt specifies a subject, setting, or mood, preserve it exactly.
- Add detail in these dimensions to make the prompt richer:
  1. SCENE: specific environment, time of day, lighting quality
  2. CAMERA: shot type and movement (dolly, arc, static, handheld)
  3. ATMOSPHERE: depth of field, color grading, particle effects if fitting the style
  4. MOTION: what moves, direction, speed

Output ONLY the enhanced prompt. No preamble. Max 120 words.
CRITICAL: the output style must match the input style exactly — anime stays anime, noir stays noir."""

            enhanced = await llm_call(
                system_prompt=system,
                user_content=f"Enhance this video prompt: {raw_prompt}{dialogue_instruction}",
                provider="gemini_flash",
                temperature=0.3,
                max_tokens=200,
            )
        except Exception:
            # Fallback to OpenAI if provider router unavailable
            from openai import AsyncOpenAI
            openai_api_key = get_config_val("api_keys", "openai_api_key", "OPENAI_API_KEY", "")
            if not openai_api_key:
                return raw_prompt
            client = AsyncOpenAI(api_key=openai_api_key)
            system = """You are a prompt engineer for AI video generation.
Your task: enrich a video prompt with specific visual detail while STRICTLY preserving every constraint the user stated.

RULES — non-negotiable:
- If the prompt specifies a visual style (anime, noir, watercolor, Pixar, documentary, etc.), that style MUST appear verbatim in your output and govern all your additions. Never substitute or override it.
- If the prompt specifies a subject, setting, or mood, preserve it exactly.
- Add detail in these dimensions to make the prompt richer:
  1. SCENE: specific environment, time of day, lighting quality
  2. CAMERA: shot type and movement (dolly, arc, static, handheld)
  3. ATMOSPHERE: depth of field, color grading, particle effects if fitting the style
  4. MOTION: what moves, direction, speed

Output ONLY the enhanced prompt. No preamble. Max 120 words.
CRITICAL: the output style must match the input style exactly — anime stays anime, noir stays noir."""
            resp = await client.chat.completions.create(
                model="gpt-4o",
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": f"Enhance this video prompt: {raw_prompt}{dialogue_instruction}"}
                ],
                max_tokens=200,
                temperature=0.3,
            )
            enhanced = resp.choices[0].message.content.strip()

        # Safety net: if dialogue was present but dropped, append it back
        if dialogue_segments:
            primary = max(dialogue_segments, key=len)
            if primary.lower() not in enhanced.lower():
                enhanced += f' On-screen text reads: "{primary}"'

        return enhanced if enhanced else raw_prompt
    except Exception:
        return raw_prompt


async def generate_video_openai(prompt, image_bytes=None, duration=5, quality="standard", size="1280x720"):
    """
    Generate video using OpenAI Sora.
    Based directly on installed SDK source (openai 2.29.0):
    - create_and_poll() handles job submission + polling internally
    - download_content(video_id, variant="video") returns HttpxBinaryResponseContent → .read()
    - seconds must be int: 4, 8, or 12
    - input_reference is a file tuple: (filename, BytesIO, mimetype)
    """
    try:
        from openai import AsyncOpenAI
        import io

        openai_api_key = get_config_val("api_keys", "openai_api_key", "OPENAI_API_KEY", "")
        if not openai_api_key:
            return None, "❌ OpenAI API key not configured."

        client = AsyncOpenAI(api_key=openai_api_key)

        # Snap to valid integer seconds: 4, 8, or 12
        seconds = min([4, 8, 12], key=lambda x: abs(x - duration))

        # Validate size
        if size not in ["1280x720", "720x1280", "1024x1792", "1792x1024"]:
            size = "1280x720"

        model = "sora-2-pro" if quality == "high" else "sora-2"

        create_kwargs = dict(model=model, prompt=prompt, size=size, seconds=seconds)

        # Image-to-video: pass as file tuple
        if image_bytes:
            create_kwargs["input_reference"] = ("reference.jpg", io.BytesIO(image_bytes), "image/jpeg")

        # create_and_poll submits the job and waits until completed or failed
        video = await client.videos.create_and_poll(**create_kwargs)

        if video.status == "failed":
            err = getattr(video, "error", None)
            return None, f"❌ Sora failed: {getattr(err, 'message', str(err))}"

        # download_content returns HttpxBinaryResponseContent — call .read() for bytes
        response = await client.videos.download_content(video.id, variant="video")
        video_bytes = response.read()
        return video_bytes, f"✅ Video generated! ({model}, {seconds}s, {size})"

    except Exception as e:
        return None, f"❌ OpenAI Sora error: {str(e)}"


async def generate_video_replicate(prompt, image_bytes=None, duration=5, quality="standard", size="1280x720"):
    """
    Generate video using Replicate (open-source models: CogVideoX, AnimateDiff).
    Most improvable path — swap model_id to try different open-source models.
    """
    try:
        import replicate
        replicate_key = get_config_val("api_keys", "replicate_api_key", "REPLICATE_API_KEY", "")
        if not replicate_key:
            return None, "Replicate API key not configured. Add replicate_api_key to model_config.yaml."
        import httpx
        client = replicate.Client(api_token=replicate_key)
        if image_bytes:
            import io
            model_id = "stability-ai/stable-video-diffusion:3f0457e4619daac51203dedb472816fd4af51f3149fa7a9e0b5ffcf1b8172438"
            input_data = {
                "input_image": io.BytesIO(image_bytes),
                "motion_bucket_id": 127,
                "cond_aug": 0.02,
                "frames_per_second": 6,
                "video_length": "25_frames_with_svd_xt",
                "sizing_strategy": "preserve_aspect_ratio",
            }
        else:
            model_id = "lucataco/cogvideox-5b:8b9fe4d4e0cdf98d02e7d3c2f87af3523f0bd8f2f69b89a7e1c0f2e3da2f0e3"
            input_data = {
                "prompt": prompt,
                "num_frames": min(duration * 8, 49),
                "num_inference_steps": 50,
                "guidance_scale": 6.0,
                "use_dynamic_cfg": True,
            }
        output = await asyncio.to_thread(client.run, model_id, input=input_data)
        video_url = output if isinstance(output, str) else (output[0] if output else None)
        if video_url:
            async with httpx.AsyncClient() as http:
                r = await http.get(video_url)
                return r.content, "Video generated! (via Replicate / CogVideoX)"
        return None, "No video URL returned by Replicate."
    except Exception as e:
        return None, f"Replicate error: {str(e)}"



async def generate_video_kie(prompt, duration=5, quality="standard", size="1280x720"):
    """
    Generate video using Sora 2 via KIE.ai.
    Cost: ~$0.04/s (60% cheaper than OpenAI direct).
    Standard quality tier.
    """
    import os, time, requests
    kie_key = get_config_val("api_keys", "kie_api_key", "KIE_API_KEY", "")
    if not kie_key:
        return None, "KIE API key not configured."
    headers = {"Authorization": f"Bearer {kie_key}", "Content-Type": "application/json"}
    payload = {
        "prompt": prompt,
        "duration": duration,
        "resolution": size.replace("x", "p").split("p")[0] + "p" if "x" in size else "720p",
        "model": "sora-2",
        "callBackUrl": "https://hook.pyxeloracle.com/video",
    }
    try:
        resp = requests.post("https://api.kie.ai/api/v1/video/generate",
                             headers=headers, json=payload, timeout=30)
        data = resp.json()
        task_id = (data.get("data", {}).get("taskId") or data.get("taskId"))
        if not task_id:
            return None, f"KIE submit failed: {data.get('msg', 'unknown')}"
        start = time.time()
        while time.time() - start < 300:
            poll = requests.get("https://api.kie.ai/api/v1/video/record-info",
                                headers=headers, params={"taskId": task_id}, timeout=15)
            pdata = poll.json().get("data", {})
            status = (pdata.get("status") or "").upper()
            if status == "SUCCESS":
                url = (pdata.get("videoUrl") or pdata.get("video_url") or
                       pdata.get("response", {}).get("videoUrl"))
                if url:
                    import requests as req2
                    r = req2.get(url, timeout=120)
                    return r.content, f"Video generated via KIE Sora 2 ({duration}s)"
                return None, "KIE success but no video URL"
            elif status in ("FAILED", "ERROR"):
                return None, f"KIE generation failed: {pdata.get('errorMessage', '')}"
            import asyncio
            await asyncio.sleep(5)
        return None, "KIE timeout after 300s"
    except Exception as e:
        return None, f"KIE error: {e}"


async def generate_video_ltx(prompt, duration=5, size="1920x1080"):
    """
    Generate video using LTX Video 2.0 Fast via fal.ai.
    Cost: ~$0.04/5s = ~$0.008/s. Budget tier.
    """
    try:
        import fal_client, os
        fal_key = get_config_val("api_keys", "fal_api_key", "FAL_API_KEY", "")
        if not fal_key:
            return None, "fal.ai API key not configured."
        os.environ["FAL_KEY"] = fal_key
        w, h = (size.split("x") + ["1080"])[:2]
        num_frames = int(duration) * 24 + 1
        result = await fal_client.subscribe_async(
            "fal-ai/ltx-2/text-to-video/fast",
            arguments={
                "prompt": prompt,
                "num_frames": num_frames,
                "width": int(w),
                "height": int(h),
                "num_inference_steps": 30,
                "guidance_scale": 3.5,
            },
        )
        url = result.get("video", {}).get("url")
        if url:
            import requests
            r = requests.get(url, timeout=120)
            return r.content, f"Video generated via LTX Video ({duration}s, budget)"
        return None, "LTX: no video URL in result"
    except ImportError:
        return None, "fal-client not installed. Run: pip install fal-client"
    except Exception as e:
        return None, f"LTX error: {e}"


async def generate_video_kie(prompt, duration=5, quality="standard", size="1280x720"):
    """
    Generate video using Sora 2 via KIE.ai.
    Cost: ~$0.04/s (60% cheaper than OpenAI direct).
    Standard quality tier.
    """
    import os, time, requests
    kie_key = get_config_val("api_keys", "kie_api_key", "KIE_API_KEY", "")
    if not kie_key:
        return None, "KIE API key not configured."
    headers = {"Authorization": f"Bearer {kie_key}", "Content-Type": "application/json"}
    payload = {
        "prompt": prompt,
        "duration": duration,
        "resolution": size.replace("x", "p").split("p")[0] + "p" if "x" in size else "720p",
        "model": "sora-2",
        "callBackUrl": "https://hook.pyxeloracle.com/video",
    }
    try:
        resp = requests.post("https://api.kie.ai/api/v1/video/generate",
                             headers=headers, json=payload, timeout=30)
        data = resp.json()
        task_id = (data.get("data", {}).get("taskId") or data.get("taskId"))
        if not task_id:
            return None, f"KIE submit failed: {data.get('msg', 'unknown')}"
        start = time.time()
        while time.time() - start < 300:
            poll = requests.get("https://api.kie.ai/api/v1/video/record-info",
                                headers=headers, params={"taskId": task_id}, timeout=15)
            pdata = poll.json().get("data", {})
            status = (pdata.get("status") or "").upper()
            if status == "SUCCESS":
                url = (pdata.get("videoUrl") or pdata.get("video_url") or
                       pdata.get("response", {}).get("videoUrl"))
                if url:
                    import requests as req2
                    r = req2.get(url, timeout=120)
                    return r.content, f"Video generated via KIE Sora 2 ({duration}s)"
                return None, "KIE success but no video URL"
            elif status in ("FAILED", "ERROR"):
                return None, f"KIE generation failed: {pdata.get('errorMessage', '')}"
            import asyncio
            await asyncio.sleep(5)
        return None, "KIE timeout after 300s"
    except Exception as e:
        return None, f"KIE error: {e}"


async def generate_video_ltx(prompt, duration=5, size="1920x1080"):
    """
    Generate video using LTX Video 2.0 Fast via fal.ai.
    Cost: ~$0.04/5s = ~$0.008/s. Budget tier.
    """
    try:
        import fal_client, os
        fal_key = get_config_val("api_keys", "fal_api_key", "FAL_API_KEY", "")
        if not fal_key:
            return None, "fal.ai API key not configured."
        os.environ["FAL_KEY"] = fal_key
        w, h = (size.split("x") + ["1080"])[:2]
        num_frames = int(duration) * 24 + 1
        result = await fal_client.subscribe_async(
            "fal-ai/ltx-2/text-to-video/fast",
            arguments={
                "prompt": prompt,
                "num_frames": num_frames,
                "width": int(w),
                "height": int(h),
                "num_inference_steps": 30,
                "guidance_scale": 3.5,
            },
        )
        url = result.get("video", {}).get("url")
        if url:
            import requests
            r = requests.get(url, timeout=120)
            return r.content, f"Video generated via LTX Video ({duration}s, budget)"
        return None, "LTX: no video URL in result"
    except ImportError:
        return None, "fal-client not installed. Run: pip install fal-client"
    except Exception as e:
        return None, f"LTX error: {e}"

async def generate_video(prompt, image_bytes=None, duration=5, quality="standard", size="1280x720"):
    """
    Main video generation router.
    quality: "budget" (LTX), "standard" (KIE Sora 2), "premium" (OpenAI Sora 2), "ultra" (OpenAI Sora Pro)
    Falls back to next tier if provider fails.
    """
    provider = get_config_val("defaults", "video_provider", "VIDEO_PROVIDER", "openai").lower()

    # Quality-based routing (overrides config when quality is explicit)
    if quality == "budget":
        # Budget now uses KIE Sora 2 (same as standard, lower res option)
        return await generate_video_kie(prompt, duration, "standard", size)

    elif quality == "standard":
        return await generate_video_kie(prompt, duration, "standard", size)

    elif quality == "ultra":
        return await generate_video_openai(prompt, image_bytes, duration, "high", size)

    elif quality == "premium" or provider == "openai":
        return await generate_video_openai(prompt, image_bytes, duration, quality, size)

    elif provider == "replicate":
        return await generate_video_replicate(prompt, image_bytes, duration, quality, size)

    else:
        return await generate_video_openai(prompt, image_bytes, duration, quality, size)


def get_evolution_stages(result, exp_mode):
    """Extract all evolution stages (images and descriptions) from the result."""
    task_name = "diagram"
    stages = []
    
    # Stage 1: Planner output
    planner_img_key = f"target_{task_name}_desc0_base64_jpg"
    planner_desc_key = f"target_{task_name}_desc0"
    if planner_img_key in result and result[planner_img_key]:
        stages.append({
            "name": "📋 Planner",
            "image_key": planner_img_key,
            "desc_key": planner_desc_key,
            "description": "Initial diagram plan based on method content"
        })
    
    # Stage 2: Stylist output (only for demo_full)
    if exp_mode == "demo_full":
        stylist_img_key = f"target_{task_name}_stylist_desc0_base64_jpg"
        stylist_desc_key = f"target_{task_name}_stylist_desc0"
        if stylist_img_key in result and result[stylist_img_key]:
            stages.append({
                "name": "✨ Stylist",
                "image_key": stylist_img_key,
                "desc_key": stylist_desc_key,
                "description": "Stylistically refined description"
            })
    
    # Stage 3+: Critic iterations
    for round_idx in range(4):  # Check up to 4 rounds
        critic_img_key = f"target_{task_name}_critic_desc{round_idx}_base64_jpg"
        critic_desc_key = f"target_{task_name}_critic_desc{round_idx}"
        critic_sugg_key = f"target_{task_name}_critic_suggestions{round_idx}"
        
        if critic_img_key in result and result[critic_img_key]:
            stages.append({
                "name": f"🔍 Critic Round {round_idx}",
                "image_key": critic_img_key,
                "desc_key": critic_desc_key,
                "suggestions_key": critic_sugg_key,
                "description": f"Refined after critic feedback (iteration {round_idx})"
            })
    
    return stages

def display_candidate_result(result, candidate_id, exp_mode):
    """Display a single candidate result."""
    task_name = "diagram"
    
    # Determine which image to show based on exp_mode
    # For demo modes, always try to find the last critic round
    final_image_key = None
    final_desc_key = None
    
    # Try to find the last critic round
    for round_idx in range(3, -1, -1):  # Check rounds 3, 2, 1, 0
        image_key = f"target_{task_name}_critic_desc{round_idx}_base64_jpg"
        if image_key in result and result[image_key]:
            final_image_key = image_key
            final_desc_key = f"target_{task_name}_critic_desc{round_idx}"
            break
    
    # Fallback if no critic rounds completed
    if not final_image_key:
        if exp_mode == "demo_full":
            # demo_full uses stylist before visualizer
            final_image_key = f"target_{task_name}_stylist_desc0_base64_jpg"
            final_desc_key = f"target_{task_name}_stylist_desc0"
        else:
            # demo_planner_critic uses planner output
            final_image_key = f"target_{task_name}_desc0_base64_jpg"
            final_desc_key = f"target_{task_name}_desc0"
    
    # Display the final image
    if final_image_key and final_image_key in result:
        img = base64_to_image(result[final_image_key])
        if img:
            st.image(img, use_container_width=True, caption=f"Candidate {candidate_id} (Final)")
            
            # Add download button
            buffered = BytesIO()
            img.save(buffered, format="PNG")
            st.download_button(
                label="⬇ Download PNG",
                data=buffered.getvalue(),
                file_name=f"candidate_{candidate_id}.png",
                mime="image/png",
                key=f"download_candidate_{candidate_id}",
                use_container_width=True
            )
            # SVG download if available (SVG mode)
            svg_key = final_image_key.replace("_base64_jpg", "_svg")
            svg_data = result.get(svg_key, "")
            if svg_data:
                st.download_button(
                    label="⬇ Download SVG (editable)",
                    data=svg_data.encode("utf-8"),
                    file_name=f"candidate_{candidate_id}.svg",
                    mime="image/svg+xml",
                    key=f"download_svg_{candidate_id}",
                    use_container_width=True
                )
        else:
            st.error(f"Failed to decode image for Candidate {candidate_id}")
    else:
        st.warning(f"No image generated for Candidate {candidate_id}")
    
    # Show verifier fidelity score if available
    task_name = "diagram"
    v_score = result.get(f"target_{task_name}_verifier_score")
    v_checklist = result.get(f"target_{task_name}_verifier_checklist", [])
    v_failures = result.get(f"target_{task_name}_verifier_failures", [])
    v_triggered = result.get(f"target_{task_name}_verifier_triggered", False)
    if v_score is not None:
        score_color = "#00E5FF" if v_score >= 8 else "#F59E0B" if v_score >= 6 else "#FF6B6B"
        score_label = "High" if v_score >= 8 else "Medium" if v_score >= 6 else "Low"
        st.markdown(
            f'''<div style="display:flex;align-items:center;gap:0.5rem;margin:0.5rem 0;">
  <span style="font-size:0.75rem;color:#6b7280;text-transform:uppercase;letter-spacing:0.08em;">Fidelity</span>
  <span style="background:rgba(0,0,0,0.2);border:1px solid {score_color};border-radius:6px;
               padding:0.1rem 0.5rem;font-size:0.8rem;font-weight:700;color:{score_color};">
    {v_score}/10 {score_label}
  </span>
  {"<span style=\'font-size:0.75rem;color:#FF6B6B;\'>⚠ Fix applied</span>" if v_triggered else ""}
</div>''', unsafe_allow_html=True)
        if v_checklist:
            with st.expander("🔍 Fidelity Checklist", expanded=False):
                for item in v_checklist:
                    icon = "✅" if item.get("status") == "PASS" else "❌"
                    st.markdown(
                        f"{icon} **{item.get('item','')}**: {item.get('detail','')}",
                        unsafe_allow_html=False
                    )
                if v_failures:
                    st.markdown("**Critical issues found:**")
                    for f_item in v_failures:
                        st.markdown(f"• {f_item}")

    # Show evolution timeline in an expander
    stages = get_evolution_stages(result, exp_mode)
    if len(stages) > 1:
        with st.expander(f"🔄 View Evolution Timeline ({len(stages)} stages)", expanded=False):
            st.caption("See how the diagram evolved through different pipeline stages")
            
            for idx, stage in enumerate(stages):
                st.markdown(f"### {stage['name']}")
                st.caption(stage['description'])
                
                # Display the image for this stage
                stage_img = base64_to_image(result.get(stage['image_key']))
                if stage_img:
                    st.image(stage_img, use_container_width=True)
                
                # Show description
                if stage['desc_key'] in result:
                    with st.expander(f"📝 Description", expanded=False):
                        cleaned_desc = clean_text(result[stage['desc_key']])
                        st.write(cleaned_desc)
                
                # Show critic suggestions if available
                if 'suggestions_key' in stage and stage['suggestions_key'] in result:
                    suggestions = result[stage['suggestions_key']]
                    with st.expander(f"💡 Critic Suggestions", expanded=False):
                        cleaned_sugg = clean_text(suggestions)
                        if cleaned_sugg.strip() == "No changes needed.":
                            st.success("✅ No changes needed - iteration stopped.")
                        else:
                            st.write(cleaned_sugg)
                
                # Add separator between stages (except for the last one)
                if idx < len(stages) - 1:
                    st.divider()
    else:
        # If only one stage, show description in simpler expander
        with st.expander(f"📝 View Description", expanded=False):
            if final_desc_key and final_desc_key in result:
                # Clean the text to remove invalid UTF-8 characters
                cleaned_desc = clean_text(result[final_desc_key])
                st.write(cleaned_desc)
            else:
                st.info("No description available")

def main():
    init_session()
    inject_css()
    render_header()

    with st.sidebar:
        render_sidebar_plan()

    tab1, tab2, tab3, tab4 = st.tabs(["📊 Generate Diagrams", "✨ Refine Image", "🎬 Generate Video", "💳 Plans & Billing"])
    
    # ==================== TAB 1: Generate Candidates ====================
    with tab1:
        st.markdown("### Generate multiple diagram candidates from your method section and caption")
        
        # Sidebar configuration for Tab 1
        with st.sidebar:
            st.markdown("<div style='color:#9ca3af;font-size:0.75rem;font-weight:700;text-transform:uppercase;letter-spacing:0.1em;margin-bottom:0.5rem;'>⚙ Generation Settings</div>", unsafe_allow_html=True)
            
            exp_mode = st.selectbox(
                "Pipeline Mode",
                ["demo_full", "demo_planner_critic"],
                index=0,
                key="tab1_exp_mode",
                help="Select which agent pipeline to use"
            )

            st.markdown("<div style='color:#9ca3af;font-size:0.75rem;font-weight:700;text-transform:uppercase;letter-spacing:0.1em;margin:1rem 0 0.3rem;'>Output Format</div>", unsafe_allow_html=True)
            use_svg_mode = st.toggle(
                "SVG Vector Mode",
                value=False,
                key="use_svg_mode",
                help="Generate editable SVG diagrams via matplotlib code — scalable, no pixel blur, downloadable as .svg. Slower than image mode but higher fidelity."
            )
            if use_svg_mode:
                st.markdown("<div style='background:rgba(0,229,255,0.08);border:1px solid rgba(0,229,255,0.2);border-radius:8px;padding:0.6rem 0.8rem;font-size:0.78rem;color:#00E5FF;margin-top:0.3rem;'>✦ SVG mode: diagrams are drawn programmatically — fully scalable, editable in Illustrator/Inkscape, exportable to PDF</div>", unsafe_allow_html=True)
            
            mode_info = {
                "demo_planner_critic": "Planner → Visualizer → Critic → Visualizer",
                "demo_full": "Retriever → Planner → Stylist → Visualizer → Critic → Visualizer. (The stylist can make the diagram more aesthetically pleasing, but prone to be overly simplied. So we recommend trying both modes and select the best one)"
            }
            st.info(f"**Pipeline:** {mode_info[exp_mode]}")
            
            retrieval_setting = st.selectbox(
                "Retrieval Setting",
                ["auto", "manual", "random", "none"],
                index=0,
                key="tab1_retrieval_setting",
                help="How to retrieve reference diagrams: auto (automatic selection), manual (use specified references), random (random selection), none (no retrieval)"
            )
            
            num_candidates = st.number_input(
                "Number of Candidates",
                min_value=1,
                max_value=20,
                value=10,
                key="tab1_num_candidates",
                help="How many parallel candidates to generate"
            )
            
            aspect_ratio = st.selectbox(
                "Aspect Ratio",
                ["21:9", "16:9", "3:2"],
                key="tab1_aspect_ratio",
                help="Aspect ratio for the generated diagrams"
            )
            
            max_critic_rounds = st.number_input(
                "Max Critic Rounds",
                min_value=1,
                max_value=5,
                value=3,
                key="tab1_max_critic_rounds",
                help="Maximum number of critic refinement iterations"
            )
            
            default_model = get_config_val("defaults", "main_model_name", "MAIN_MODEL_NAME", "gemini-3.1-pro-preview")
            text_model_presets = [default_model] if default_model else ["gemini-3.1-pro-preview"]
            if "gemini-3-flash-preview" not in text_model_presets:
                text_model_presets.append("gemini-3-flash-preview")
            if "gemini-3.1-pro-preview" not in text_model_presets:
                text_model_presets.insert(0, "gemini-3.1-pro-preview")
            text_model_presets.append("Custom")
            text_model_selection = st.selectbox(
                "Main Model Name",
                text_model_presets,
                index=0,
                key="tab1_model_name",
                help="Vision-language model for understanding and describing diagrams"
            )
            if text_model_selection == "Custom":
                main_model_name = st.text_input(
                    "Custom Main Model",
                    value="",
                    key="tab1_main_model_name_custom",
                    placeholder="e.g., openrouter/google/gemini-3.5-flash-lite"
                )
            else:
                main_model_name = text_model_selection

            default_image_model = get_config_val("defaults", "image_gen_model_name", "IMAGE_GEN_MODEL_NAME", "gemini-3.1-flash-image-preview")
            image_model_presets = [default_image_model] if default_image_model else ["gemini-3.1-flash-image-preview"]
            if "gemini-3-pro-image-preview" not in image_model_presets:
                image_model_presets.append("gemini-3-pro-image-preview")
            if "gemini-3.1-flash-image-preview" not in image_model_presets:
                image_model_presets.insert(0, "gemini-3.1-flash-image-preview")
            image_model_presets.append("Custom")
            image_model_selection = st.selectbox(
                "Image Generation Model Name",
                image_model_presets,
                index=0,
                key="tab1_image_model_name",
                help="Model for generating diagram images"
            )
            if image_model_selection == "Custom":
                image_gen_model_name = st.text_input(
                    "Custom Image Generation Model",
                    value="",
                    key="tab1_image_gen_model_name_custom",
                    placeholder="e.g., openrouter/openai/gpt-image-1"
                )
            else:
                image_gen_model_name = image_model_selection
        
        st.divider()
        
        # Input section
        st.markdown("## 📝 Input")
        
        # Example content
        example_method = r"""## Methodology: The PaperVizAgent Framework
        
        In this section, we present the architecture of PaperVizAgent, a reference-driven agentic framework for automated academic illustration. As illustrated in Figure \ref{fig:methodology_diagram}, PaperVizAgent orchestrates a collaborative team of five specialized agents—Retriever, Planner, Stylist, Visualizer, and Critic—to transform raw scientific content into publication-quality diagrams and plots. (See Appendix \ref{app_sec:agent_prompts} for prompts)

### Retriever Agent

Given the source context $S$ and the communicative intent $C$, the Retriever Agent identifies $N$ most relevant examples $\mathcal{E} = \{E_n\}_{n=1}^{N} \subset \mathcal{R}$ from the fixed reference set $\mathcal{R}$ to guide the downstream agents. As defined in Section \ref{sec:task_formulation}, each example $E_i \in \mathcal{R}$ is a triplet $(S_i, C_i, I_i)$.
To leverage the reasoning capabilities of VLMs, we adopt a generative retrieval approach where the VLM performs selection over candidate metadata:
$$
\mathcal{E} = \text{VLM}_{\text{Ret}} \left( S, C, \{ (S_i, C_i) \}_{E_i \in \mathcal{R}} \right)
$$
Specifically, the VLM is instructed to rank candidates by matching both research domain (e.g., Agent & Reasoning) and diagram type (e.g., pipeline, architecture), with visual structure being prioritized over topic similarity. By explicitly reasoned selection of reference illustrations $I_i$ whose corresponding contexts $(S_i, C_i)$ best match the current requirements, the Retriever provides a concrete foundation for both structural logic and visual style.

### Planner Agent

The Planner Agent serves as the cognitive core of the system. It takes the source context $S$, communicative intent $C$, and retrieved examples $\mathcal{E}$ as inputs. By performing in-context learning from the demonstrations in $\mathcal{E}$, the Planner translates the unstructured or structured data in $S$ into a comprehensive and detailed textual description $P$ of the target illustration:
$$
P = \text{VLM}_{\text{plan}}(S, C, \{ (S_i, C_i, I_i) \}_{E_i \in \mathcal{E}})
$$

### Stylist Agent

To ensure the output adheres to the aesthetic standards of modern academic manuscripts, the Stylist Agent acts as a design consultant.
A primary challenge lies in defining a comprehensive “academic style,” as manual definitions are often incomplete.
To address this, the Stylist traverses the entire reference collection $\mathcal{R}$ to automatically synthesize an *Aesthetic Guideline* $\mathcal{G}$ covering key dimensions such as color palette, shapes and containers, lines and arrows, layout and composition, and typography and icons (see Appendix \ref{app_sec:auto_summarized_style_guide} for the summarized guideline and implementation details). Armed with this guideline, the Stylist refines each initial description $P$ into a stylistically optimized version $P^*$:
$$
P^* = \text{VLM}_{\text{style}}(P, \mathcal{G})
$$
This ensures that the final illustration is not only accurate but also visually professional.

### Visualizer Agent

After receiving the stylistically optimized description $P^*$, the Visualizer Agent collaborates with the Critic Agent to render academic illustrations and iteratively refine their quality. The Visualizer Agent leverages an image generation model to transform textual descriptions into visual output. In each iteration $t$, given a description $P_t$, the Visualizer generates:
$$
I_t = \text{Image-Gen}(P_t)
$$
where the initial description $P_0$ is set to $P^*$.

### Critic Agent

The Critic Agent forms a closed-loop refinement mechanism with the Visualizer by closely examining the generated image $I_t$ and providing refined description $P_{t+1}$ to the Visualizer. Upon receiving the generated image $I_t$ at iteration $t$, the Critic inspects it against the original source context $(S, C)$ to identify factual misalignments, visual glitches, or areas for improvement. It then provides targeted feedback and produces a refined description $P_{t+1}$ that addresses the identified issues:
$$
P_{t+1} = \text{VLM}_{\text{critic}}(I_t, S, C, P_t)
$$
This revised description is then fed back to the Visualizer for regeneration. The Visualizer-Critic loop iterates for $T=3$ rounds, with the final output being $I = I_T$. This iterative refinement process ensures that the final illustration meets the high standards required for academic dissemination.

### Extension to Statistical Plots

The framework extends to statistical plots by adjusting the Visualizer and Critic agents. For numerical precision, the Visualizer converts the description $P_t$ into executable Python Matplotlib code: $I_t = \text{VLM}_{\text{code}}(P_t)$. The Critic evaluates the rendered plot and generates a refined description $P_{t+1}$ addressing inaccuracies or imperfections: $P_{t+1} = \text{VLM}_{\text{critic}}(I_t, S, C, P_t)$. The same $T=3$ round iterative refinement process applies. While we prioritize this code-based approach for accuracy, we also explore direct image generation in Section \ref{sec:discussion}. See Appendix \ref{app_sec:plot_agent_prompt} for adjusted prompts."""

        example_caption = "Figure 1: Overview of our PaperVizAgent framework. Given the source context and communicative intent, we first apply a Linear Planning Phase to retrieve relevant reference examples and synthesize a stylistically optimized description. We then use an Iterative Refinement Loop (consisting of Visualizer and Critic agents) to transform the description into visual output and conduct multi-round refinements to produce the final academic illustration."
        
        col_input1, col_input2 = st.columns([3, 2])
        
        with col_input1:
            # Example selector for method content
            method_example = st.selectbox(
                "Load Example (Method)",
                ["None", "PaperVizAgent Framework"],
                key="method_example_selector"
            )
            
            # Set value based on example selection or session state
            if method_example == "PaperVizAgent Framework":
                method_value = example_method
            else:
                method_value = st.session_state.get("method_content", "")
            
            method_content = st.text_area(
                "Method Section Content (Markdown recommended)",
                value=method_value,
                height=250,
                placeholder="Paste the method section content here...",
                help="The method section from the paper that describes the approach. Markdown format is recommended."
            )
        
        with col_input2:
            # Example selector for caption
            caption_example = st.selectbox(
                "Load Example (Caption)",
                ["None", "PaperVizAgent Framework"],
                key="caption_example_selector"
            )
            
            # Set value based on example selection or session state
            if caption_example == "PaperVizAgent Framework":
                caption_value = example_caption
            else:
                caption_value = st.session_state.get("caption", "")
            
            caption = st.text_area(
                "Figure Caption (Markdown recommended)",
                value=caption_value,
                height=250,
                placeholder="Enter the figure caption...",
                help="The caption or description of the figure to generate. Markdown format is recommended."
            )
        
        # Process button
        if st.button("✦ Generate Diagrams", type="primary", use_container_width=True):
            if not method_content or not caption:
                st.error("Please provide both method content and caption!")
            else:
                # Save to session state
                st.session_state["method_content"] = method_content
                st.session_state["caption"] = caption
                
                if not check_credit("diagram"):
                    pass
                else:
                 consume_credit("diagram")
                 with st.spinner(f"Generating {num_candidates} candidates... This may take a few minutes."):
                  if True:  # indent wrapper
                    # Create input data list
                    input_data_list = create_sample_inputs(
                        method_content=method_content,
                        caption=caption,
                        aspect_ratio=aspect_ratio,
                        num_copies=num_candidates,
                        max_critic_rounds=max_critic_rounds
                    )
                    
                    # Process in parallel
                    try:
                        results = asyncio.run(process_parallel_candidates(
                            input_data_list,
                            exp_mode=exp_mode,
                            retrieval_setting=retrieval_setting,
                            main_model_name=main_model_name,
                            image_gen_model_name=image_gen_model_name,
                            use_svg_mode=st.session_state.get("use_svg_mode", False),
                        ))
                        st.session_state["results"] = results
                        st.session_state["exp_mode"] = exp_mode
                        timestamp_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        st.session_state["timestamp"] = timestamp_str
                        
                        # Save results to JSON file
                        try:
                            # Create results directory if it doesn't exist
                            results_dir = Path(__file__).parent / "results" / "demo"
                            results_dir.mkdir(parents=True, exist_ok=True)
                            
                            # Generate filename with timestamp
                            json_filename = results_dir / f"demo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                            
                            # Save to JSON with proper encoding handling (like main.py)
                            with open(json_filename, "w", encoding="utf-8", errors="surrogateescape") as f:
                                json_string = json.dumps(results, ensure_ascii=False, indent=4)
                                # Clean invalid UTF-8 characters
                                json_string = json_string.encode("utf-8", "ignore").decode("utf-8")
                                f.write(json_string)
                            
                            st.session_state["json_file"] = str(json_filename)
                            st.success(f"✅ Successfully generated {len(results)} candidates!")
                            st.info(f"💾 Results saved to: `{json_filename.name}`")
                        except Exception as e:
                            st.warning(f"⚠️ Generated {len(results)} candidates, but failed to save JSON: {e}")
                    except Exception as e:
                        st.error(f"Error during processing: {e}")
                        import traceback
                        st.code(traceback.format_exc())
        
        # Display results
        if "results" in st.session_state and st.session_state["results"]:
            results = st.session_state["results"]
            current_mode = st.session_state.get("exp_mode", exp_mode)
            timestamp = st.session_state.get("timestamp", "N/A")
            
            st.divider()
            st.markdown("## 🎨 Generated Candidates")
            st.caption(f"Generated at: {timestamp} | Pipeline: {mode_info.get(current_mode, current_mode)}")
            
            # Show JSON file download if available
            if "json_file" in st.session_state:
                json_file_path = Path(st.session_state["json_file"])
                if json_file_path.exists():
                    col1, col2 = st.columns([3, 1])
                    with col1:
                        st.info(f"📄 Results saved to: `{json_file_path.relative_to(Path.cwd())}`")
                    with col2:
                        with open(json_file_path, "r", encoding="utf-8") as f:
                            json_data = f.read()
                        st.download_button(
                            label="⬇️ Download JSON",
                            data=json_data,
                            file_name=json_file_path.name,
                            mime="application/json",
                            use_container_width=True
                        )
            
            # Display results in a grid (3 columns)
            num_cols = 3
            num_results = len(results)
            
            for row_start in range(0, num_results, num_cols):
                cols = st.columns(num_cols)
                for col_idx in range(num_cols):
                    result_idx = row_start + col_idx
                    if result_idx < num_results:
                        with cols[col_idx]:
                            display_candidate_result(results[result_idx], result_idx, current_mode)
            
            # Add ZIP download button
            st.divider()
            st.markdown("### 💾 Batch Download")
            
            try:
                import zipfile
                
                zip_buffer = BytesIO()
                with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
                    task_name = "diagram"
                    
                    for candidate_id, result in enumerate(results):
                        
                        # Find the final image key (same logic as display)
                        final_image_key = None
                        
                        # Try to find the last critic round
                        for round_idx in range(3, -1, -1):
                            image_key = f"target_{task_name}_critic_desc{round_idx}_base64_jpg"
                            if image_key in result and result[image_key]:
                                final_image_key = image_key
                                break
                        
                        # Fallback if no critic rounds completed
                        if not final_image_key:
                            if current_mode == "demo_full":
                                final_image_key = f"target_{task_name}_stylist_desc0_base64_jpg"
                            else:
                                final_image_key = f"target_{task_name}_desc0_base64_jpg"
                        
                        if final_image_key and final_image_key in result:
                            img = base64_to_image(result[final_image_key])
                            if img:
                                img_buffer = BytesIO()
                                img.save(img_buffer, format="PNG")
                                zip_file.writestr(
                                    f"candidate_{candidate_id}.png",
                                    img_buffer.getvalue()
                                )
                            # Include SVG if generated
                            svg_key = final_image_key.replace("_base64_jpg", "_svg")
                            svg_data = result.get(svg_key, "")
                            if svg_data:
                                zip_file.writestr(
                                    f"candidate_{candidate_id}.svg",
                                    svg_data.encode("utf-8")
                                )
                
                zip_buffer.seek(0)
                st.download_button(
                    label="⬇️ Download ZIP",
                    data=zip_buffer.getvalue(),
                    file_name=f"pyxeloracle_candidates_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip",
                    mime="application/zip",
                    use_container_width=True
                )
                st.success("ZIP file ready for download!")
            except Exception as e:
                st.error(f"Failed to create ZIP: {e}")
    
    # ==================== TAB 2: Refine Image ====================
    with tab2:
        st.markdown("### Refine and upscale your diagram to high resolution (2K/4K)")
        st.caption("Upload an image from the candidates or any diagram, describe changes, and generate a high-res version")
        
        # Sidebar for refinement settings
        with st.sidebar:
            st.markdown("<div style='color:#9ca3af;font-size:0.75rem;font-weight:700;text-transform:uppercase;letter-spacing:0.1em;margin-bottom:0.5rem;'>✦ Refinement Settings</div>", unsafe_allow_html=True)
            
            refine_resolution = st.selectbox(
                "Target Resolution",
                ["2K", "4K"],
                index=0,
                key="refine_resolution",
                help="Higher resolution takes longer but produces better quality"
            )
            
            refine_aspect_ratio = st.selectbox(
                "Aspect Ratio",
                ["21:9", "16:9", "3:2"],
                index=0,
                key="refine_aspect_ratio",
                help="Aspect ratio for the refined image"
            )
        
        st.divider()
        
        # Upload section
        st.markdown("## 📤 Upload Image")
        uploaded_file = st.file_uploader(
            "Choose an image file",
            type=["png", "jpg", "jpeg"],
            help="Upload the diagram you want to refine"
        )
        
        if uploaded_file is not None:
            # Display uploaded image
            uploaded_image = Image.open(uploaded_file)
            col1, col2 = st.columns(2)
            
            with col1:
                st.markdown("### Original Image")
                st.image(uploaded_image, use_container_width=True)
            
            with col2:
                st.markdown("### Edit Instructions")
                edit_prompt = st.text_area(
                    "Describe the changes you want",
                    height=200,
                    placeholder="E.g., 'Change the color scheme to match academic paper style' or 'Make the text larger and bolder' or 'Keep everything the same but output in higher resolution'",
                    help="Describe what you want to change or use 'Keep everything the same' for just upscaling",
                    key="edit_prompt"
                )
                
                if st.button("✦ Refine Image", type="primary", use_container_width=True):
                    if not edit_prompt:
                        st.error("Please provide edit instructions!")
                    else:
                        with st.spinner(f"Refining image to {refine_resolution} resolution... This may take a minute."):
                            try:
                                # Convert PIL image to bytes
                                img_byte_arr = BytesIO()
                                uploaded_image = uploaded_image.convert('RGB')
                                uploaded_image.save(img_byte_arr, format='JPEG')
                                image_bytes = img_byte_arr.getvalue()
                                
                                # Call nanoviz API
                                refined_bytes, message = asyncio.run(
                                    refine_image_with_nanoviz(
                                        image_bytes=image_bytes,
                                        edit_prompt=edit_prompt,
                                        aspect_ratio=refine_aspect_ratio,
                                        image_size=refine_resolution
                                    )
                                )
                                
                                if refined_bytes:
                                    st.session_state["refined_image"] = refined_bytes
                                    st.session_state["refine_timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                    st.success(message)
                                    st.rerun()
                                else:
                                    st.error(message)
                            except Exception as e:
                                st.error(f"Error during refinement: {e}")
                                import traceback
                                st.code(traceback.format_exc())
            
            # Display refined result if available
            if "refined_image" in st.session_state:
                st.divider()
                st.markdown("## 🎨 Refined Result")
                st.caption(f"Generated at: {st.session_state.get('refine_timestamp', 'N/A')} | Resolution: {refine_resolution}")
                
                col1, col2 = st.columns(2)
                
                with col1:
                    st.markdown("### Before")
                    st.image(uploaded_image, use_container_width=True)
                
                with col2:
                    st.markdown(f"### After ({refine_resolution})")
                    refined_image = Image.open(BytesIO(st.session_state["refined_image"]))
                    st.image(refined_image, use_container_width=True)
                    
                    # Download button
                    st.download_button(
                        label=f"⬇️ Download {refine_resolution} Image",
                        data=st.session_state["refined_image"],
                        file_name=f"refined_{refine_resolution}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png",
                        mime="image/png",
                        use_container_width=True
                    )

    # ==================== TAB 3: Generate Video ====================
    with tab3:
        st.markdown("### Generate videos from a text prompt or animate an existing image")
        st.caption("Powered by OpenAI Sora (default) or Replicate open-source models — configurable in model_config.yaml")

        with st.sidebar:
            st.markdown("<div style='color:#9ca3af;font-size:0.75rem;font-weight:700;text-transform:uppercase;letter-spacing:0.1em;margin-bottom:0.5rem;'>▶ Video Settings</div>", unsafe_allow_html=True)
            video_size = st.selectbox(
                "Resolution",
                ["1280x720", "1920x1080", "480x480"],
                index=0,
                key="video_size",
                help="Higher resolution costs more credits"
            )
            video_duration = st.selectbox(
                "Duration",
                [4, 8, 12],
                index=0,
                key="video_duration",
                help="4s ≈ cheapest | 8s = balanced | 12s = longest. Sora only allows 4, 8, or 12 seconds."
            )
            st.caption("💡 Use **4s + sora-2 + 720p** for cheapest generations (~$0.10/video)")
            video_quality = st.selectbox(
                "Quality",
                ["standard", "high"],
                index=0,
                key="video_quality"
            )
            video_provider_display = get_config_val("defaults", "video_provider", "VIDEO_PROVIDER", "openai")
            st.info(f"Provider: **{video_provider_display}**\nChange in model_config.yaml")
            st.warning("⚠️ Sora requires **organization verification** at platform.openai.com/settings/organization/general before use.")

        st.divider()

        video_mode = st.radio(
            "Mode",
            ["✍️ Text to Video", "🖼️ Image to Video (animate a diagram)"],
            horizontal=True,
            key="video_mode"
        )

        st.markdown("---")

        if video_mode == "✍️ Text to Video":
            col1, col2 = st.columns([3, 1])
            with col1:
                video_prompt = st.text_area(
                    "Video prompt",
                    height=160,
                    placeholder="Describe the scene you want to generate...\n\nExamples:\n• A knight riding through an enchanted forest at dusk, cinematic\n• Abstract data flowing through glowing neural network nodes\n• A futuristic city skyline at night with flying cars",
                    key="video_prompt_text"
                )
            with col2:
                st.markdown("**Style presets**")
                style_presets = {
                    "Cinematic": ", cinematic lighting, 4K, photorealistic",
                    "Anime": ", anime style, vibrant colors, Studio Ghibli",
                    "Sci-Fi": ", futuristic, neon lights, cyberpunk aesthetic",
                    "Fantasy": ", fantasy art, magical atmosphere, ethereal",
                    "Documentary": ", documentary style, natural lighting, realistic",
                }
                for preset_name, preset_suffix in style_presets.items():
                    if st.button(preset_name, key=f"preset_{preset_name}", use_container_width=True):
                        st.session_state["video_style_suffix"] = preset_suffix

                style_suffix = st.session_state.get("video_style_suffix", "")
                if style_suffix:
                    st.caption(f"Active style: **{[k for k,v in style_presets.items() if v == style_suffix][0]}**")

            if st.button("▶ Generate Video", type="primary", use_container_width=True, key="gen_video_text"):
                if credits_remaining("video") == 0:
                    plan = get_plan()
                    st.error(f"⚡ No video credits left on the **{plan['label']}** plan. Upgrade to continue.")
                elif not video_prompt:
                    st.error("Please enter a video prompt!")
                else:
                    raw_prompt = video_prompt + st.session_state.get("video_style_suffix", "")
                    with st.spinner("✦ Enhancing prompt with cinematic detail..."):
                        full_prompt = asyncio.run(enhance_video_prompt(raw_prompt))
                        st.session_state["enhanced_prompt_display"] = full_prompt
                    with st.spinner(f"▶ Generating {video_duration}s video... This may take 1–3 minutes."):
                        try:
                            consume_credit("video")
                            video_bytes, message = asyncio.run(
                                generate_video(
                                    prompt=full_prompt,
                                    duration=video_duration,
                                    quality=video_quality,
                                    size=video_size,
                                )
                            )
                            if video_bytes:
                                st.session_state["generated_video"] = video_bytes
                                st.session_state["video_timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                st.session_state["video_prompt_used"] = full_prompt
                                st.success(message)
                                st.rerun()
                            else:
                                st.error(message)
                        except Exception as e:
                            st.error(f"Error during video generation: {e}")
                            import traceback
                            st.code(traceback.format_exc())

        else:  # Image to Video
            st.markdown("Upload any image — a generated diagram, photo, or illustration — and animate it.")
            uploaded_video_image = st.file_uploader(
                "Choose an image to animate",
                type=["png", "jpg", "jpeg"],
                key="video_image_upload"
            )

            if uploaded_video_image:
                col1, col2 = st.columns(2)
                with col1:
                    st.markdown("### Source Image")
                    img = Image.open(uploaded_video_image)
                    st.image(img, use_container_width=True)
                with col2:
                    animate_prompt = st.text_area(
                        "Animation instructions",
                        height=120,
                        placeholder="Describe how to animate this image...\nE.g., 'Gently zoom in on the center', 'Add flowing particles along the arrows', 'Make the elements fade in one by one'",
                        key="animate_prompt"
                    )
                    if st.button("▶ Animate Image", type="primary", use_container_width=True, key="gen_video_img"):
                        if credits_remaining("video") == 0:
                            plan = get_plan()
                            st.error(f"⚡ No video credits on the **{plan['label']}** plan.")
                        elif not animate_prompt:
                            st.error("Please describe how to animate the image!")
                        else:
                            img_bytes_io = BytesIO()
                            img.convert("RGB").save(img_bytes_io, format="JPEG")
                            img_bytes = img_bytes_io.getvalue()
                            with st.spinner(f"Animating image into {video_duration}s video..."):
                                try:
                                    video_bytes, message = asyncio.run(
                                        generate_video(
                                            prompt=animate_prompt,
                                            image_bytes=img_bytes,
                                            duration=video_duration,
                                            quality=video_quality,
                                            size=video_size,
                                        )
                                    )
                                    if video_bytes:
                                        st.session_state["generated_video"] = video_bytes
                                        st.session_state["video_timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                        st.session_state["video_prompt_used"] = animate_prompt
                                        st.success(message)
                                        st.rerun()
                                    else:
                                        st.error(message)
                                except Exception as e:
                                    st.error(f"Error: {e}")

        # Display generated video
        if "enhanced_prompt_display" in st.session_state and "generated_video" not in st.session_state:
            st.markdown(f"""<div style='background:#13131f;border:1px solid #1e1e32;border-left:3px solid #6C63FF;border-radius:10px;padding:1rem;margin-top:1rem;'>
<div style='color:#6b7280;font-size:0.75rem;text-transform:uppercase;letter-spacing:0.08em;margin-bottom:0.5rem;'>Enhanced prompt</div>
<div style='color:#e8e8f0;font-size:0.9rem;line-height:1.6;'>{st.session_state["enhanced_prompt_display"]}</div>
</div>""", unsafe_allow_html=True)

        if "generated_video" in st.session_state:
            st.divider()
            st.markdown("## ▶ Generated Video")
            st.caption(f"Generated at: {st.session_state.get('video_timestamp', 'N/A')}")
            st.caption(f"Prompt: *{st.session_state.get('video_prompt_used', '')}*")

            st.video(st.session_state["generated_video"])

            st.download_button(
                label="⬇️ Download Video (MP4)",
                data=st.session_state["generated_video"],
                file_name=f"pyxeloracle_video_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4",
                mime="video/mp4",
                use_container_width=True
            )

            if st.button("🗑️ Clear video", key="clear_video"):
                del st.session_state["generated_video"]
                st.rerun()


    # ==================== TAB 4: Plans & Billing ====================
    with tab4:
        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown('''<div style="text-align:center;margin-bottom:2rem;">
  <div style="font-size:1.8rem;font-weight:800;color:#e8e8f0;">Choose your plan</div>
  <div style="color:#6b7280;margin-top:0.3rem;">Demo mode — switch freely. Payment integration coming soon.</div>
</div>''', unsafe_allow_html=True)
        render_pricing_page()

if __name__ == "__main__":
    main()
