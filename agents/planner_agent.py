# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License")
# (see LICENSE file for full text)

"""
PlannerAgent — enhanced for Pyxel Oracle.

Key improvements over the original:
  1. Richer system prompt that forces visual specificity even without reference images.
  2. A "zero-shot quality mode" that activates when no references are found, injecting
     a structured visual planning template directly into the user prompt.
  3. Strips redundant whitespace from content before sending to the model.
"""

import json
from typing import Dict, Any
from google.genai import types
import base64, io, asyncio
from PIL import Image

from utils import generation_utils
from .base_agent import BaseAgent


class PlannerAgent(BaseAgent):
    """Planner Agent — generates detailed figure descriptions."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.model_name = self.exp_config.main_model_name

        if "plot" in self.exp_config.task_name:
            self.system_prompt = PLOT_PLANNER_AGENT_SYSTEM_PROMPT
            self.task_config = {
                "task_name": "plot",
                "content_label": "Plot Raw Data",
                "visual_intent_label": "Visual Intent of the Desired Plot",
            }
        else:
            self.system_prompt = DIAGRAM_PLANNER_AGENT_SYSTEM_PROMPT
            self.task_config = {
                "task_name": "diagram",
                "content_label": "Methodology Section",
                "visual_intent_label": "Diagram Caption",
            }

    async def process(self, data: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self.task_config

        raw_content = data["content"]
        content = json.dumps(raw_content) if isinstance(raw_content, (dict, list)) else raw_content
        content = " ".join(content.split())  # normalise whitespace

        # Use sharpened caption if available (from CaptionSharpenerAgent)
        description = data.get("visual_intent", data.get("caption", ""))

        # Prepend structured context if available (from ContextEnricherAgent)
        enriched_context = data.get("enriched_context", "")
        sharpened_caption = data.get("sharpened_caption", "")

        content_list = []

        # ── Resolve reference examples ────────────────────────────────────────
        examples = data.get("retrieved_examples", [])
        if not examples:
            retrieved_ids = data.get("top10_references", [])
            if retrieved_ids:
                try:
                    ref_path = (
                        self.exp_config.work_dir
                        / f"data/rootBench/{cfg['task_name']}/ref.json"
                    )
                    with open(ref_path, "r", encoding="utf-8") as f:
                        candidate_pool = json.load(f)
                    id_to_item = {item["id"]: item for item in candidate_pool}
                    examples = [
                        id_to_item[ref_id]
                        for ref_id in retrieved_ids
                        if ref_id in id_to_item
                    ]
                except FileNotFoundError:
                    examples = []

        # ── Build few-shot section ────────────────────────────────────────────
        user_prompt = ""
        for idx, item in enumerate(examples[:5]):
            user_prompt += f"Example {idx+1}:\n"

            item_content = item["content"]
            if isinstance(item_content, (dict, list)):
                item_content = json.dumps(item_content)
            item_content = " ".join(item_content.split())

            user_prompt += f"{cfg['content_label']}: {item_content}\n"
            user_prompt += (
                f"{cfg['visual_intent_label']}: {item['visual_intent']}\n"
                f"Reference {cfg['task_name'].capitalize()}: "
            )
            content_list.append({"type": "text", "text": user_prompt})

            image_path = (
                self.exp_config.work_dir
                / f"data/rootBench/{cfg['task_name']}"
                / item["path_to_gt_image"]
            )
            with open(image_path, "rb") as f:
                ref_image_base64 = base64.b64encode(f.read()).decode("utf-8")
            content_list.append({"type": "image", "image_base64": ref_image_base64})
            user_prompt = ""

        # ── Zero-shot quality boost (no examples available) ───────────────────
        has_examples = bool(examples)
        if not has_examples and cfg["task_name"] == "diagram":
            user_prompt += ZERO_SHOT_QUALITY_TEMPLATE

        # ── Final task prompt ─────────────────────────────────────────────────
        # Inject structured analysis from ContextEnricher + CaptionSharpener
        if enriched_context:
            user_prompt += f"STRUCTURED ANALYSIS OF THE METHODOLOGY:\n{enriched_context}\n\n"
        if sharpened_caption:
            user_prompt += f"PRECISE VISUAL SPECIFICATION:\n{sharpened_caption}\n\n"

        user_prompt += (
            f"Now, based on the following {cfg['content_label'].lower()} and "
            f"{cfg['visual_intent_label'].lower()}, provide a detailed description "
            f"for the figure to be generated.\n"
            f"{cfg['content_label']}: {content}\n"
            f"{cfg['visual_intent_label']}: {description}\n"
        )
        if cfg["task_name"] == "diagram":
            user_prompt += (
                "Detailed description of the target diagram "
                "(do not include figure titles; be extremely specific about colors as HEX codes, "
                "shapes, arrow styles, font sizes, and layout):"
            )
        else:
            user_prompt += "Detailed description of the target plot:"

        content_list.append({"type": "text", "text": user_prompt})

        # ── Call model ────────────────────────────────────────────────────────
        response_list = await generation_utils.call_model_with_retry_async(
            model_name=self.model_name,
            contents=content_list,
            config=types.GenerateContentConfig(
                system_instruction=self.system_prompt,
                temperature=self.exp_config.temperature,
                candidate_count=1,
                max_output_tokens=16000,
            ),
            max_attempts=5,
            retry_delay=5,
        )

        for idx, response in enumerate(response_list):
            data[f"target_{cfg['task_name']}_desc{idx}"] = response.strip()

        return data


# ── System prompts ─────────────────────────────────────────────────────────────

DIAGRAM_PLANNER_AGENT_SYSTEM_PROMPT = """
You are an expert academic diagram planner for top-tier AI conferences (NeurIPS 2025 level).

## TASK
Given the methodology section of a research paper and the caption of the desired diagram, produce
an extremely detailed, publication-ready diagram description. An image generation model will render
your description directly — so every visual detail must be explicit and unambiguous.

## REQUIRED OUTPUT STRUCTURE
Your description must cover ALL of the following:

1. **Overall layout**: reading direction (left-to-right / top-to-bottom / circular), number of columns/rows
2. **Background**: always white (#FFFFFF) or very light pastel (e.g., #F7F8FC)
3. **Color palette**: 3–5 HEX colors with specific roles (primary, secondary, accent, group background, text)
4. **Typography**: font family (clean sans-serif like Inter, Helvetica, or Arial), specific sizes in pt for labels, sublabels, group headers
5. **Every element**: exact shape (rounded rectangle, cylinder, diamond, oval, hexagon), fill color (HEX), stroke color (HEX), stroke width in px, corner radius, drop shadow (yes/no), label text
6. **Grouping / swim lanes**: bounding box shape, fill (light tint), dashed or solid border, label style
7. **Connections**: arrow style (solid/dashed), arrowhead type (filled triangle / open / none), color (HEX), width in px, any text labels on arrows
8. **Icons**: style (flat, outline, filled), semantic meaning (snowflake = frozen weights, flame = trainable)
9. **Spacing**: estimated padding between elements (in px)
10. **What NOT to include**: no figure title, no caption text inside the image

## QUALITY STANDARD
Write at the level of detail that a professional graphic designer could reconstruct the diagram
from your text alone without ever seeing the source paper. Vague instructions produce poor images.

## FORMAT
Output ONLY the diagram description — no preamble, no meta-commentary.
"""

PLOT_PLANNER_AGENT_SYSTEM_PROMPT = """
You are an expert statistical plot planner for top-tier AI conferences (NeurIPS 2025 level).

## TASK
Given raw data and a plot visual intent, produce an extremely detailed description of a
publication-ready statistical plot. An image generation model or code-generation model will
render your description — so every detail must be exact.

## REQUIRED OUTPUT STRUCTURE
1. **Plot type**: bar chart, line chart, scatter plot, box plot, heatmap, etc.
2. **Axes**: x-axis label + unit, y-axis label + unit, tick values, tick frequency, grid style
3. **Data series**: for each series — name, color (HEX), marker shape, line style, all data coordinates
4. **Color palette**: specific HEX codes per series; must be colorblind-friendly
5. **Typography**: axis label font size (pt), tick label font size (pt), legend font size (pt)
6. **Legend**: position (upper right / lower left / etc.), border style
7. **Figure size**: e.g., 8×5 inches at 150 DPI
8. **Background**: white (#FFFFFF) plot area, light grey (#F0F0F0) or none for grid lines
9. **All data points**: enumerate every (x, y) coordinate to be plotted — do not omit any values

## FORMAT
Output ONLY the plot description — no preamble, no meta-commentary.
"""

# Injected when no reference examples are available
ZERO_SHOT_QUALITY_TEMPLATE = """
Since no reference examples are available, use the following structured planning template
to ensure maximum visual detail in your description:

PLANNING CHECKLIST (address each item):
[ ] Overall layout direction and number of stages/phases
[ ] Background color (white or very light, with HEX)
[ ] Primary color family (cool blue #4A90D9 / warm orange #E8813A / neutral grey — pick one)
[ ] Secondary and accent colors (2–3 additional HEX codes)
[ ] Font: Inter or Helvetica, label size 11pt, group header 9pt uppercase
[ ] Element shapes for: processes (rounded rect), data stores (cylinder), decisions (diamond), modules (shaded box)
[ ] Arrow styles: solid for primary flow, dashed for feedback/optional paths
[ ] Icons if appropriate (flat style, semantic meaning noted)
[ ] Group/phase bounding boxes with light fill (#EEF3FB or similar) and dashed border
[ ] Drop shadows on key elements (4px offset, 10% opacity)
[ ] No figure title anywhere in the image

"""
