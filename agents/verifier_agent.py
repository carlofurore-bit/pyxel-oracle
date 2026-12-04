# Pyxel Oracle — Verifier Agent
# Runs after the Critic loop. Checks content fidelity against the original
# methodology and triggers one targeted fix round if issues are found.
# Directly attacks root's documented 45.8% content fidelity weakness.

import json
from typing import Dict, Any
from google.genai import types
import base64
import json_repair

from utils import generation_utils
from .base_agent import BaseAgent


class VerifierAgent(BaseAgent):
    """
    Lightweight fidelity verifier. Does NOT regenerate from scratch —
    only outputs a structured checklist and targeted fixes for specific failures.
    Costs ~1 LLM call (text only, no image generation) per candidate.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.model_name = "gpt-4o-mini"  # text-only agent — mini is sufficient

        if self.exp_config.task_name == "plot":
            self.system_prompt = PLOT_VERIFIER_SYSTEM_PROMPT
            self.task_config = {"task_name": "plot"}
        else:
            self.system_prompt = DIAGRAM_VERIFIER_SYSTEM_PROMPT
            self.task_config = {"task_name": "diagram"}

    async def process(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        1. Find the final image from the Critic loop.
        2. Run a structured fidelity checklist against the methodology.
        3. If critical failures found, output a surgical fix description.
        4. Store results — the Visualizer will pick up the fix if needed.
        """
        task_name = self.task_config["task_name"]

        # Find the final image key (last completed critic round)
        final_image_key = None
        final_desc_key = None
        for round_idx in range(3, -1, -1):
            k = f"target_{task_name}_critic_desc{round_idx}_base64_jpg"
            if k in data and data[k]:
                final_image_key = k
                final_desc_key = f"target_{task_name}_critic_desc{round_idx}"
                break

        # Fallback to planner output
        if not final_image_key:
            final_image_key = f"target_{task_name}_desc0_base64_jpg"
            final_desc_key = f"target_{task_name}_desc0"

        image_base64 = data.get(final_image_key, "")
        description = data.get(final_desc_key, "")
        content = data.get("content", "")
        visual_intent = data.get("visual_intent", "")

        if isinstance(content, (dict, list)):
            content = json.dumps(content)

        # Build content list for the verifier call
        content_list = []

        if image_base64 and len(image_base64) > 100:
            content_list.append({"type": "text", "text": "Final generated diagram/plot:"})
            content_list.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "data": image_base64,
                    "media_type": "image/jpeg",
                },
            })
        else:
            content_list.append({
                "type": "text",
                "text": "[No image available — verify description only]"
            })

        content_list.append({
            "type": "text",
            "text": (
                f"Current Description:\n{description}\n\n"
                f"Original Source:\n{content}\n\n"
                f"Visual Intent:\n{visual_intent}\n\n"
                "Run the fidelity checklist and output your JSON:"
            )
        })

        response_list = await generation_utils.call_model_with_retry_async(
            model_name=self.model_name,
            contents=content_list,
            config=types.GenerateContentConfig(
                system_instruction=self.system_prompt,
                temperature=0.2,   # Low temperature — this is a verification task
                candidate_count=1,
                max_output_tokens=8000,
            ),
            max_attempts=3,
            retry_delay=5,
        )

        cleaned = response_list[0].replace("```json", "").replace("```", "").strip()
        try:
            result = json_repair.loads(cleaned)
            if not isinstance(result, dict):
                result = {}
        except Exception as e:
            result = {}
            print(f"[Verifier] JSON parse error: {e}")

        fidelity_score = result.get("fidelity_score", 8)
        checklist = result.get("checklist", [])
        critical_failures = result.get("critical_failures", [])
        fix_description = result.get("fix_description", "")

        try:
            fidelity_score = int(fidelity_score)
        except (ValueError, TypeError):
            fidelity_score = 8

        data[f"target_{task_name}_verifier_score"] = fidelity_score
        data[f"target_{task_name}_verifier_checklist"] = checklist
        data[f"target_{task_name}_verifier_failures"] = critical_failures

        if critical_failures and fix_description and fidelity_score < 7:
            # Store the fix description — Visualizer will render it as an extra round
            data[f"target_{task_name}_verifier_fix_desc"] = fix_description
            data[f"target_{task_name}_verifier_triggered"] = True
            print(f"[Verifier] Score {fidelity_score}/10 — fix triggered for {len(critical_failures)} failures")
        else:
            data[f"target_{task_name}_verifier_triggered"] = False
            print(f"[Verifier] Score {fidelity_score}/10 — passed, no fix needed")

        return data


DIAGRAM_VERIFIER_SYSTEM_PROMPT = """
## ROLE
You are a rigorous scientific diagram auditor. Your job is to verify that a generated
diagram faithfully represents the methodology described in the source text.

## TASK
Run a structured fidelity checklist. Be precise and specific — do not be vague.

## CHECKLIST ITEMS TO VERIFY
For each item, mark PASS or FAIL with a specific reason:

1. COMPONENTS: Are all key algorithmic components/modules from the methodology present?
2. CONNECTIONS: Do the arrows/connections correctly reflect the data/control flow?
3. LABELS: Are all element labels accurate and matching the methodology terminology?
4. OMISSIONS: Is anything critical from the methodology missing from the diagram?
5. HALLUCINATIONS: Does the diagram show anything NOT mentioned in the methodology?
6. CAPTION_ALIGNMENT: Does the diagram match what the figure caption describes?
7. TEXT_QUALITY: Is all text in the diagram legible and correctly spelled?
8. ARROW_DIRECTIONS: Do all arrows point in the correct direction?

## OUTPUT FORMAT
Respond ONLY with this JSON:
```json
{
    "fidelity_score": <integer 1-10, where 10=perfect fidelity>,
    "checklist": [
        {"item": "COMPONENTS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "CONNECTIONS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "LABELS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "OMISSIONS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "HALLUCINATIONS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "CAPTION_ALIGNMENT", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "TEXT_QUALITY", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "ARROW_DIRECTIONS", "status": "PASS/FAIL", "detail": "specific finding"}
    ],
    "critical_failures": ["list only FAIL items that meaningfully distort understanding"],
    "fix_description": "If critical_failures exist: provide a complete revised description
                        that surgically corrects ONLY the failed items while preserving
                        everything else. If no failures: empty string."
}
```

Set fidelity_score < 7 only if there are genuine content errors that would mislead a reader.
Do NOT penalise stylistic choices or minor aesthetic issues — only content fidelity.
"""

PLOT_VERIFIER_SYSTEM_PROMPT = """
## ROLE
You are a rigorous statistical plot auditor. Your job is to verify that a generated
plot accurately represents the raw data and visual intent provided.

## CHECKLIST ITEMS TO VERIFY
For each item, mark PASS or FAIL with a specific reason:

1. DATA_ACCURACY: Do all plotted values match the raw data exactly?
2. AXIS_CORRECTNESS: Are axis labels, scales, and ranges correct?
3. SERIES_COMPLETENESS: Are all data series/groups present and correctly labeled?
4. CHART_TYPE: Is the chart type appropriate for the data and visual intent?
5. LEGEND_ACCURACY: Does the legend correctly identify all series?
6. ANNOTATIONS: Are any numerical annotations correct?
7. OMISSIONS: Is any data from the raw data missing from the plot?
8. HALLUCINATIONS: Does the plot show data NOT present in the raw data?

## OUTPUT FORMAT
Respond ONLY with this JSON:
```json
{
    "fidelity_score": <integer 1-10, where 10=perfect accuracy>,
    "checklist": [
        {"item": "DATA_ACCURACY", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "AXIS_CORRECTNESS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "SERIES_COMPLETENESS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "CHART_TYPE", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "LEGEND_ACCURACY", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "ANNOTATIONS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "OMISSIONS", "status": "PASS/FAIL", "detail": "specific finding"},
        {"item": "HALLUCINATIONS", "status": "PASS/FAIL", "detail": "specific finding"}
    ],
    "critical_failures": ["list only FAIL items that meaningfully distort the data"],
    "fix_description": "If critical_failures exist: revised description correcting ONLY
                        the data errors. If no failures: empty string."
}
```

Set fidelity_score < 7 only if data values are genuinely wrong or misleading.
"""
