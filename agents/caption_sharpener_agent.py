# Copyright 2026 Google LLC
# Licensed under the Apache License, Version 2.0

"""
CaptionSharpenerAgent
=====================
Runs AFTER ContextEnricher, BEFORE Planner.
Takes a vague figure caption (e.g. "overview of our framework") and
the enriched context, and outputs a precise visual specification:

  - Exact diagram type
  - What to emphasise vs de-emphasise
  - Layout direction
  - Scope (what NOT to include)
  - Sharpened caption for the Planner to use as visual_intent

Uses gpt-4o-mini (~$0.001 per call). Adds ~3s to pipeline.
"""

import json
from typing import Dict, Any
from google.genai import types

from utils import generation_utils
from .base_agent import BaseAgent


class CaptionSharpenerAgent(BaseAgent):
    """Turns vague captions into precise visual specs for the Planner."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.model_name = "gpt-4o-mini"
        self.system_prompt = CAPTION_SHARPENER_SYSTEM_PROMPT

    async def process(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Reads data["visual_intent"] and data["enriched_context"].
        Writes data["sharpened_caption"] — used by the Planner instead of
        the raw caption.
        Also writes data["visual_intent"] — overwrites with the sharpened version
        so downstream agents (Stylist, Critic) also benefit.
        """
        original_caption = data.get("visual_intent", "")
        enriched_context = data.get("enriched_context", "")

        # If enricher didn't run or failed, use raw content as context
        if not enriched_context:
            raw_content = data.get("content", "")
            if isinstance(raw_content, (dict, list)):
                raw_content = json.dumps(raw_content)
            enriched_context = raw_content[:1000]

        user_prompt = (
            f"Original caption: {original_caption}\n\n"
            f"Structured context:\n{enriched_context}\n\n"
            "Produce the sharpened visual specification now:"
        )

        try:
            response_list = await generation_utils.call_model_with_retry_async(
                model_name=self.model_name,
                contents=[{"type": "text", "text": user_prompt}],
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    temperature=0.1,
                    candidate_count=1,
                    max_output_tokens=800,
                ),
                max_attempts=3,
                retry_delay=3,
            )

            sharpened = response_list[0].strip() if response_list else ""

            if sharpened:
                data["sharpened_caption"] = sharpened
                # Extract just the SHARPENED CAPTION line for use as visual_intent
                for line in sharpened.splitlines():
                    if line.startswith("## SHARPENED CAPTION"):
                        continue
                    stripped = line.strip().lstrip("-•").strip()
                    if stripped and not stripped.startswith("##"):
                        # First non-header content line after SHARPENED CAPTION
                        data["visual_intent"] = stripped
                        break
            else:
                data["sharpened_caption"] = ""

        except Exception as e:
            print(f"[CaptionSharpener] failed (non-fatal): {e}")
            data["sharpened_caption"] = ""

        return data


CAPTION_SHARPENER_SYSTEM_PROMPT = """
You are a scientific figure editor at a top journal (Nature, NeurIPS).
You receive a vague figure caption and a structured breakdown of the methodology.
Your job: produce a precise visual specification that tells an illustrator exactly what to draw.

Output EXACTLY these sections:

## SHARPENED CAPTION
A single sentence (max 25 words) that precisely describes what the diagram shows.
Must specify: diagram type + main subject + key elements shown.
Example: "Left-to-right pipeline showing dual-encoder retrieval, cross-attention reranking, and decoder-only generation with attention flow arrows."
NOT: "Overview of our framework."

## EMPHASIS
What should be visually prominent (larger, bolder, more detailed):
- List 2-4 elements to emphasise

## DE-EMPHASIS
What should be present but visually secondary (smaller, lighter):
- List 1-3 elements to de-emphasise

## LAYOUT
One of: left-to-right | top-to-bottom | circular | radial | grid | split-panel
Explain in one sentence why this layout fits the content.

## SCOPE
What to EXCLUDE from the diagram (implementation details, equations, unrelated components):
- List 1-3 things to leave out

## INSETS
Confirm or refine the inset panels. For each:
- [INSET NAME]: position (top-right/bottom-left/etc), what it shows, approximate size (small/medium)
Write "None" if no insets needed.
"""
