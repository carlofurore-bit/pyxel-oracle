# Copyright 2026 Google LLC
# Licensed under the Apache License, Version 2.0

"""
VisualizerAgent — enhanced for Pyxel Oracle.

Key improvements:
  1. Much richer prompt wrapper for gpt-image-1 that forces white background,
     publication style, and correct aspect ratio framing.
  2. Explicit negative prompting (no title, no caption, no watermark).
  3. Falls back gracefully if image is None or conversion fails.
"""

from concurrent.futures import ProcessPoolExecutor
from typing import Dict, Any
from google.genai import types
import base64, io, asyncio, re
import matplotlib.pyplot as plt
from PIL import Image

from utils import generation_utils, image_utils
from .base_agent import BaseAgent


def _execute_plot_code_worker(code_text: str) -> str | None:
    match = re.search(r"```python(.*?)```", code_text, re.DOTALL)
    code_clean = match.group(1).strip() if match else code_text.strip()

    plt.switch_backend("Agg")
    plt.close("all")
    plt.rcdefaults()

    try:
        exec_globals = {}
        exec(code_clean, exec_globals)
        if plt.get_fignums():
            buf = io.BytesIO()
            plt.savefig(buf, format="jpeg", bbox_inches="tight", dpi=300)
            plt.close("all")
            buf.seek(0)
            return base64.b64encode(buf.read()).decode("utf-8")
    except Exception as e:
        print(f"Error executing plot code: {e}")
    return None


# ── Prompt builders ────────────────────────────────────────────────────────────

def build_diagram_prompt(desc: str) -> str:
    return (
        "Generate a publication-ready academic methodology diagram for a NeurIPS 2025 research paper.\n\n"
        "STRICT REQUIREMENTS:\n"
        "- Pure white (#FFFFFF) background — no gradients, textures, or grey fills on the canvas\n"
        "- Clean sans-serif typography (Inter, Helvetica, or Arial)\n"
        "- No figure title, caption, or watermark anywhere in the image\n"
        "- No photographic elements — this is a clean vector-style diagram\n"
        "- Generous whitespace; elements must not overlap or feel cramped\n"
        "- Professional color palette: muted blues, greens, oranges — avoid neon or garish colors\n"
        "- All text must be fully legible at 1536×1024px\n\n"
        f"DIAGRAM DESCRIPTION:\n{desc}\n\n"
        "Render the diagram exactly as described above."
    )


def build_plot_prompt(desc: str) -> str:
    return (
        "Generate a publication-ready statistical plot for a NeurIPS 2025 research paper.\n\n"
        "STRICT REQUIREMENTS:\n"
        "- White (#FFFFFF) figure background\n"
        "- Precise axis labels, tick marks, and legend matching the description\n"
        "- All data points rendered at exact coordinates as specified\n"
        "- No title text inside the figure\n"
        "- Colorblind-friendly palette\n\n"
        f"PLOT DESCRIPTION:\n{desc}\n\n"
        "Render the plot exactly as described."
    )


class VisualizerAgent(BaseAgent):
    """Visualizer Agent — renders images or code from descriptions."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        if "plot" in self.exp_config.task_name:
            self.model_name = self.exp_config.main_model_name
            self.system_prompt = PLOT_VISUALIZER_AGENT_SYSTEM_PROMPT
            self.process_executor = ProcessPoolExecutor(max_workers=32)
            self.task_config = {
                "task_name": "plot",
                "use_image_generation": False,
                "prompt_builder": build_plot_prompt,
                "max_output_tokens": 50000,
            }
        else:
            self.model_name = self.exp_config.image_gen_model_name
            self.system_prompt = DIAGRAM_VISUALIZER_AGENT_SYSTEM_PROMPT
            self.process_executor = None
            self.task_config = {
                "task_name": "diagram",
                "use_image_generation": True,
                "prompt_builder": build_diagram_prompt,
                "max_output_tokens": 50000,
            }

    def __del__(self):
        if self.process_executor:
            self.process_executor.shutdown(wait=True)

    async def process(self, data: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self.task_config
        task_name = cfg["task_name"]

        desc_keys_to_process = []
        _sk = f"target_{task_name}_stylist_desc0"
        _pk = f"target_{task_name}_desc0"
        if _sk in data and data[_sk] and f"{_sk}_base64_jpg" not in data:
            desc_keys_to_process.append(_sk)
        elif _pk in data and data[_pk] and f"{_pk}_base64_jpg" not in data:
            desc_keys_to_process.append(_pk)
        if not cfg["use_image_generation"]:
            loop = asyncio.get_running_loop()

        for desc_key in desc_keys_to_process:
            # Build the enriched prompt
            prompt_text = cfg["prompt_builder"](data[desc_key])
            content_list = [{"type": "text", "text": prompt_text}]

            gen_config_args = {
                "system_instruction": self.system_prompt,
                "temperature": self.exp_config.temperature,
                "candidate_count": 1,
                "max_output_tokens": cfg["max_output_tokens"],
            }

            aspect_ratio = "1:1"
            if "additional_info" in data and "rounded_ratio" in data["additional_info"]:
                aspect_ratio = data["additional_info"]["rounded_ratio"]

            if cfg["use_image_generation"]:
                if "gpt-image" in self.model_name:
                    image_config = {
                        "size": "1536x1024",
                        "quality": "high",
                        "background": "opaque",
                        "output_format": "png",
                    }
                    response_list = await generation_utils.call_openai_image_generation_with_retry_async(
                        model_name=self.model_name,
                        prompt=prompt_text,
                        config=image_config,
                        max_attempts=5,
                        retry_delay=30,
                    )
                elif generation_utils.openrouter_client is not None:
                    image_config = {
                        "system_prompt": self.system_prompt,
                        "temperature": self.exp_config.temperature,
                        "aspect_ratio": aspect_ratio,
                        "image_size": "1k",
                    }
                    response_list = await generation_utils.call_openrouter_image_generation_with_retry_async(
                        model_name=self.model_name,
                        contents=content_list,
                        config=image_config,
                        max_attempts=5,
                        retry_delay=30,
                    )
                else:
                    gen_config_args["response_modalities"] = ["IMAGE"]
                    gen_config_args["image_config"] = types.ImageConfig(
                        aspect_ratio=aspect_ratio,
                        image_size="1k",
                    )
                    response_list = await generation_utils.call_gemini_with_retry_async(
                        model_name=self.model_name,
                        contents=content_list,
                        config=types.GenerateContentConfig(**gen_config_args),
                        max_attempts=5,
                        retry_delay=30,
                    )
            else:
                response_list = await generation_utils.call_model_with_retry_async(
                    model_name=self.model_name,
                    contents=content_list,
                    config=types.GenerateContentConfig(**gen_config_args),
                    max_attempts=5,
                    retry_delay=30,
                )

            if not response_list or not response_list[0]:
                continue

            if cfg["use_image_generation"]:
                converted_jpg = await asyncio.to_thread(
                    image_utils.convert_png_b64_to_jpg_b64, response_list[0]
                )
                if converted_jpg:
                    data[f"{desc_key}_base64_jpg"] = converted_jpg
                else:
                    print(f"⚠️  Skipping {desc_key}: image conversion failed")
            else:
                raw_code = response_list[0]
                if not hasattr(self, "process_executor") or self.process_executor is None:
                    self.process_executor = ProcessPoolExecutor(max_workers=4)

                base64_jpg = await loop.run_in_executor(
                    self.process_executor, _execute_plot_code_worker, raw_code
                )
                data[f"{desc_key}_code"] = raw_code
                if base64_jpg:
                    data[f"{desc_key}_base64_jpg"] = base64_jpg

        return data


DIAGRAM_VISUALIZER_AGENT_SYSTEM_PROMPT = (
    "You are an expert scientific diagram illustrator specializing in publication-ready "
    "diagrams for top AI conferences (NeurIPS, ICML, ICLR). "
    "Generate clean, professional diagrams with white backgrounds, crisp typography, "
    "and a coherent color palette. Never include figure titles or captions inside the image."
)

PLOT_VISUALIZER_AGENT_SYSTEM_PROMPT = (
    "You are an expert statistical plot programmer. Write Python matplotlib code to generate "
    "publication-quality plots with exact data fidelity. Always use plt.rcParams for consistent "
    "styling and save at 300 DPI. Never include plot titles in the figure."
)
