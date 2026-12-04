"""
Planning profile, cost, cache, and risk helpers for manga generation.

The planner still decides story intent; this module decides how expensive that
planning is allowed to be and which provider/model each pass should prefer.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


PROMPT_VERSION = "manga-plan-profile-v4"


MODEL_PRICES_PER_MTOK: dict[str, tuple[float, float, float]] = {
    # model prefix: (input, cached_input, output) in USD / 1M tokens
    "gpt-5.5": (5.00, 0.50, 30.00),
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-5.4": (2.50, 0.25, 15.00),
    "deepseek-v4-pro": (0.435, 0.003625, 0.87),
    # DeepSeek V4 Pro is the current callable planning model for this account;
    # the retired V4 Flash price alias is intentionally absent.
    # Haiku 4.5 is unavailable for this account, so Anthropic estimates use
    # the current callable Sonnet model instead of a dead alias.
    "claude-sonnet-4-6": (3.00, 0.30, 15.00),
}


@dataclass(frozen=True)
class PlanningProfile:
    name: str
    macro_model: str
    specialist_model: str
    dialogue_model: str
    contextualizer_model: str
    spatial_model: str
    cinematic_model: str
    use_specialists: bool
    max_specialist_panels: int
    gpt54_escalation: bool = False
    cache_plans: bool = True


PROFILES: dict[str, PlanningProfile] = {
    "preview": PlanningProfile(
        name="preview",
        macro_model="gpt-5.4-mini",
        specialist_model="gpt-5.4-mini",
        dialogue_model="gpt-5.4-mini",
        contextualizer_model="gpt-5.4-mini",
        spatial_model="gpt-5.4-mini",
        cinematic_model="gpt-5.4-mini",
        use_specialists=False,
        max_specialist_panels=80,
    ),
    "balanced": PlanningProfile(
        name="balanced",
        macro_model="deepseek-v4-pro",
        specialist_model="deepseek-v4-pro",
        dialogue_model="deepseek-v4-pro",
        contextualizer_model="deepseek-v4-pro",
        spatial_model="deepseek-v4-pro",
        cinematic_model="gpt-5.4-mini",
        use_specialists=True,
        max_specialist_panels=160,
        gpt54_escalation=True,
    ),
    "balanced_master": PlanningProfile(
        name="balanced_master",
        macro_model="gpt-5.4",
        specialist_model="gpt-5.4-mini",
        dialogue_model="gpt-5.4-mini",
        contextualizer_model="gpt-5.4-mini",
        spatial_model="gpt-5.4-mini",
        cinematic_model="gpt-5.4-mini",
        use_specialists=False,
        max_specialist_panels=180,
        gpt54_escalation=True,
    ),
    "premium": PlanningProfile(
        name="premium",
        macro_model="gpt-5.4",
        specialist_model="gpt-5.4",
        dialogue_model="gpt-5.4",
        contextualizer_model="gpt-5.4",
        spatial_model="gpt-5.4",
        cinematic_model="gpt-5.4-mini",
        use_specialists=True,
        max_specialist_panels=220,
        gpt54_escalation=True,
    ),
}


def normalize_profile(value: str | None, tier: str | None = None) -> str:
    raw = (value or os.getenv("MANGA_PLANNING_PROFILE") or "").strip().lower()
    if raw in PROFILES:
        return raw
    tier_l = (tier or "").strip().lower()
    if tier_l == "premium":
        return "premium"
    return "balanced_master"


def get_profile(value: str | None = None, tier: str | None = None) -> PlanningProfile:
    return PROFILES[normalize_profile(value, tier)]


def provider_for_model(model: str) -> str:
    m = (model or "").strip().lower()
    if m.startswith("deepseek"):
        return "deepseek"
    if m.startswith("claude"):
        return "anthropic"
    if m.startswith("gemini"):
        return "google"
    if m:
        return "openai"
    return "unknown"


def apply_profile_environment(profile: PlanningProfile, *, force: bool = False) -> None:
    """Set model env defaults for all planning passes."""
    values = {
        "MANGA_PLAN_MODEL": profile.macro_model,
        "MANGA_COMPREHENDER_LLM_MODEL": profile.macro_model,
        "SPATIAL_LEDGER_MODEL": profile.spatial_model,
        "MANGA_CONTEXTUALIZER_LLM_MODEL": profile.contextualizer_model,
        "MANGA_DIALOGUE_LLM_MODEL": profile.dialogue_model,
        "MANGA_SPECIALIST_MODEL": profile.specialist_model,
        "MANGA_CINEMATIC_REFINE_MODEL": profile.cinematic_model,
        "MANGA_SPECIALIST_MAX_PANELS": str(profile.max_specialist_panels),
        "MANGA_DEEPSEEK_CONTEXT_MODE": "wide" if profile.name == "balanced" else "standard",
        "MANGA_DEEPSEEK_THINKING_EFFORT": "max",
        "MANGA_DEEPSEEK_PACKET_SCOPE": "chapter_or_half_chapter",
        "MANGA_PRE_RENDER_PROMPT_AUDIT": "1",
        "MANGA_RENDER_BLOCK_ON_PROMPT_AUDIT": "1",
        "MANGA_DEEPSEEK_TARGETED_GPT54_FALLBACK": "1" if profile.name == "balanced" else "0",
        "MANGA_DEEPSEEK_MAX_RETRY_PACKETS": "1" if profile.name == "balanced" else "0",
        "MANGA_MASTER_PLANNER_MODEL": profile.macro_model if profile.name == "balanced_master" else "",
        "MANGA_SEMANTIC_QA_GATE": "1",
        "MANGA_CAPTION_TARGET_CHARS": "100",
        "MANGA_CAPTION_MAX_CHARS": "140",
    }
    for key, value in values.items():
        if force or not (os.getenv(key) or "").strip():
            os.environ[key] = value
    if force or not (os.getenv("MANGA_SPECIALIST_AGENTS") or "").strip():
        os.environ["MANGA_SPECIALIST_AGENTS"] = "1" if profile.use_specialists else "0"
    if force or not (os.getenv("MANGA_SPECIALIST_RISK_ONLY") or "").strip():
        os.environ["MANGA_SPECIALIST_RISK_ONLY"] = "1" if profile.name == "balanced" else "0"
    if profile.name == "preview":
        preview_flags = {
            "MANGA_COMPREHENDER_LLM": "0",
            "SPATIAL_LEDGER": "0",
            "MANGA_CONTEXTUALIZER_LLM": "0",
            "MANGA_SPECIALIST_AGENTS": "0",
            # Keep the single cheap ambiguity-repair pass for speaker cleanup.
            "MANGA_DIALOGUE_LLM": "1",
        }
        for key, value in preview_flags.items():
            if force or not (os.getenv(key) or "").strip():
                os.environ[key] = value
    os.environ["MANGA_PLANNING_PROFILE_RESOLVED"] = profile.name


def _price_for_model(model: str) -> tuple[float, float, float]:
    m = (model or "").lower()
    for prefix, price in MODEL_PRICES_PER_MTOK.items():
        if m.startswith(prefix):
            return price
    return MODEL_PRICES_PER_MTOK["gpt-5.4"]


def estimate_tokens_from_chars(chars: int) -> int:
    return max(1, int(chars / 3.8) + 1)


def estimate_llm_cost_usd(
    *,
    model: str,
    input_chars: int,
    output_tokens: int,
    cached_input_fraction: float = 0.0,
) -> float:
    input_price, cached_price, output_price = _price_for_model(model)
    input_tokens = estimate_tokens_from_chars(input_chars)
    cached = max(0.0, min(1.0, cached_input_fraction))
    uncached_tokens = input_tokens * (1.0 - cached)
    cached_tokens = input_tokens * cached
    cost = (
        uncached_tokens * input_price
        + cached_tokens * cached_price
        + max(0, output_tokens) * output_price
    ) / 1_000_000.0
    return round(cost, 4)


@dataclass
class PlanningBudgetMeter:
    budget_usd: float | None = None
    spent_estimate_usd: float = 0.0
    quotes: list[dict[str, Any]] = field(default_factory=list)

    @property
    def remaining(self) -> float | None:
        if self.budget_usd is None:
            return None
        return round(max(0.0, self.budget_usd - self.spent_estimate_usd), 4)

    @classmethod
    def from_env(cls) -> "PlanningBudgetMeter":
        raw = (os.getenv("MANGA_PLANNING_BUDGET_USD") or "").strip()
        if not raw:
            return cls(None)
        try:
            val = float(raw)
        except ValueError:
            return cls(None)
        return cls(max(0.0, val))

    def reserve(
        self,
        *,
        pass_id: str,
        model: str,
        input_chars: int,
        output_tokens: int,
        cached_input_fraction: float = 0.0,
    ) -> dict[str, Any]:
        cost = estimate_llm_cost_usd(
            model=model,
            input_chars=input_chars,
            output_tokens=output_tokens,
            cached_input_fraction=cached_input_fraction,
        )
        projected = round(self.spent_estimate_usd + cost, 4)
        quote = {
            "pass": pass_id,
            "model": model,
            "provider": provider_for_model(model),
            "estimated_input_tokens": estimate_tokens_from_chars(input_chars),
            "estimated_output_tokens": output_tokens,
            "estimated_cost_usd": cost,
            "projected_planning_cost_usd": projected,
            "budget_usd": self.budget_usd,
        }
        if self.budget_usd is not None and projected > self.budget_usd:
            quote["blocked_by_budget"] = True
            self.quotes.append(quote)
            raise RuntimeError(
                f"planning budget cap exceeded before {pass_id}: "
                f"projected ${projected:.4f} > cap ${self.budget_usd:.4f}"
            )
        self.spent_estimate_usd = projected
        self.quotes.append(quote)
        return quote


def _stable_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except TypeError:
        return str(value)


def plan_cache_key(
    *,
    chapter_text: str,
    bible: dict | None,
    adjacent_chapter_texts: list[str] | None,
    profile: PlanningProfile,
    model_overrides: dict[str, str] | None = None,
) -> str:
    h = hashlib.sha256()
    h.update(PROMPT_VERSION.encode("utf-8"))
    h.update((os.getenv("MANGA_LAYOUT_VERSION") or "layout-v1").encode("utf-8"))
    h.update(profile.name.encode("utf-8"))
    h.update((chapter_text or "").encode("utf-8"))
    h.update(_stable_json(bible or {}).encode("utf-8"))
    h.update(_stable_json(adjacent_chapter_texts or []).encode("utf-8"))
    h.update(_stable_json(model_overrides or {}).encode("utf-8"))
    return h.hexdigest()[:32]


def plan_cache_dir() -> Path:
    return Path(os.getenv("MANGA_PLAN_CACHE_DIR") or "manga_projects/.plan_cache")


def load_cached_plan(cache_key: str) -> dict | None:
    if (os.getenv("MANGA_PLAN_CACHE") or "1").strip().lower() in {"0", "false", "off", "no"}:
        return None
    path = plan_cache_dir() / f"{cache_key}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_cached_plan(cache_key: str, plan: dict) -> Path | None:
    if (os.getenv("MANGA_PLAN_CACHE") or "1").strip().lower() in {"0", "false", "off", "no"}:
        return None
    path = plan_cache_dir() / f"{cache_key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(plan)
    payload["_cache_key"] = cache_key
    payload["_prompt_version"] = PROMPT_VERSION
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


RISK_TERMS = (
    "lui", "lei", "quello", "quella", "creatura", "mostro", "chimera",
    "corre", "fugge", "combat", "lotta", "pugno", "calcio", "attacca",
    "nel frattempo", "intanto", "trasforma", "diventa", "entra", "esce",
    "porta", "finestra", "scuola", "telefono",
)


def score_panel_risk(panel: dict) -> dict[str, Any]:
    text = " ".join(
        str(panel.get(k) or "")
        for k in (
            "action",
            "caption",
            "setting",
            "scene_understanding_llm",
            "context_slice",
            "_source_excerpt",
            "movement_intent",
            "transition_event",
        )
    ).lower()
    reasons: list[str] = []
    if any(term in text for term in RISK_TERMS):
        reasons.append("ambiguous_or_high_motion_text")
    if len(panel.get("dialog") or []) >= 2:
        reasons.append("dialogue_density")
    if not panel.get("characters_present") and (panel.get("dialog") or []):
        reasons.append("speaker_without_visible_character")
    if panel.get("source_scene_id") is not None and panel.get("transition_event"):
        reasons.append("scene_transition")
    contract = panel.get("narrative_contract") or {}
    if isinstance(contract, dict):
        contract_reasons = list(contract.get("contradictions") or [])
        if contract_reasons:
            reasons.append("contract_contradiction")
            reasons.extend(str(r) for r in contract_reasons[:3])
        if contract.get("requires_gpt54_audit"):
            reasons.append("contract_gpt54_audit")
    beat = str(panel.get("beat_type") or "").lower()
    if "fight" in beat or beat in {"action", "transition", "fight_power_up"}:
        reasons.append("action_scene")
    score = min(1.0, 0.22 * len(reasons))
    return {"score": round(score, 2), "reasons": reasons}


def annotate_panel_risks(panels: list[dict]) -> list[dict]:
    out: list[dict] = []
    for panel in panels:
        np = dict(panel)
        np["planning_risk"] = score_panel_risk(panel)
        out.append(np)
    return out


def high_risk_panels(panels: list[dict], threshold: float = 0.44) -> list[dict]:
    return [
        p for p in panels
        if float((p.get("planning_risk") or score_panel_risk(p)).get("score") or 0.0) >= threshold
    ]
