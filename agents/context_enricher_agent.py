# Copyright 2026 Google LLC
# Licensed under the Apache License, Version 2.0

"""
ContextEnricherAgent
====================
Runs BEFORE the Planner. Takes raw methodology text and a caption,
and outputs a structured breakdown that makes the Planner's job
dramatically easier:

  - Named components with their roles
  - Data/information flows between components
  - Groupings / phases / stages
  - Inputs and outputs of the overall system
  - Key technical terms to preserve verbatim in labels

Uses gpt-4o-mini (~$0.001 per call). Adds ~5s to pipeline.
"""

import json
from typing import Dict, Any
from google.genai import types

from utils import generation_utils
from .base_agent import BaseAgent


class ContextEnricherAgent(BaseAgent):
    """Structures raw methodology text into a diagram-ready schema."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Always use the cheap text model — this is pure parsing, not generation
        self.model_name = "gpt-4o-mini"
        self.system_prompt = CONTEXT_ENRICHER_SYSTEM_PROMPT

    async def process(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Reads data["content"] and data["visual_intent"].
        Writes data["enriched_context"] — a structured dict/string
        that the Planner will prepend to its user prompt.
        """
        raw_content = data.get("content", "")
        if isinstance(raw_content, (dict, list)):
            raw_content = json.dumps(raw_content)
        raw_content = " ".join(raw_content.split())  # normalise whitespace

        caption = data.get("visual_intent", "")

        user_prompt = (
            f"Methodology text:\n{raw_content}\n\n"
            f"Figure caption: {caption}\n\n"
            "Produce the structured breakdown now:"
        )

        try:
            response_list = await generation_utils.call_model_with_retry_async(
                model_name=self.model_name,
                contents=[{"type": "text", "text": user_prompt}],
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    temperature=0.1,
                    candidate_count=1,
                    max_output_tokens=2000,
                ),
                max_attempts=3,
                retry_delay=3,
            )
            data["enriched_context"] = response_list[0].strip() if response_list else ""
        except Exception as e:
            print(f"[ContextEnricher] failed (non-fatal): {e}")
            data["enriched_context"] = ""

        return data


CONTEXT_ENRICHER_SYSTEM_PROMPT = """
You are a scientific diagram analyst. Your job is to read a methodology section and figure caption, then extract a structured breakdown that will be used to generate a publication-quality diagram.

Output a structured analysis with EXACTLY these sections:

## DIAGRAM TYPE
One of: pipeline | architecture | flowchart | cross-section | cycle | comparison | network | mechanism | schematic
Choose the type that best matches the caption and content.

## COMPONENTS
List every distinct element that should appear as a visual object in the diagram.
Format: - [NAME]: [role/function in 1 sentence] [shape hint: box/cylinder/diamond/circle/icon]

## DATA FLOWS
List every connection, arrow, or relationship between components.
Format: - [SOURCE] → [TARGET]: [what flows/happens, e.g. "encoded vectors", "gradient signal", "ethylene gas"]
Include direction. Include all feedback loops.

## GROUPINGS
List any phases, stages, modules, or swim lanes that group components together.
Format: - [GROUP NAME]: contains [component1, component2, ...]

## INPUTS & OUTPUTS
- Main input(s): what enters the system from outside
- Main output(s): what leaves the system

## KEY TERMS
List technical terms, chemical formulas, acronyms, and proper names that MUST appear verbatim as labels (do not paraphrase these).
Format: comma-separated list

## INSETS REQUESTED
List any zoomed-in detail panels, microstructure views, or exploded views explicitly mentioned in the methodology or implied by the caption.
Format: - [INSET NAME]: [what it should show]

## STYLE HINT
Based on the content domain, recommend one of:
  AI/ML pipeline | Materials chemistry | Mechanical engineering | Biology | Electronics | Physics | General scientific
"""
