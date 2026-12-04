"""
Pyxel Oracle — Manga Router
v3 — Per-page streaming: plans whole chapter, renders + outputs page by page.
     4 styles: manga | manhwa | comic_book | childrens_book
     B&W mode: color_mode = "color" | "bw"
     PanelDirector routes OpenAI defaults plus explicit renderer overrides.
"""

import asyncio
import base64
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Response, UploadFile

router = APIRouter(prefix="/api/manga", tags=["manga"])

VALID_STYLES = {"manga", "manhwa", "comic_book", "childrens_book"}
ROOT = Path(__file__).resolve().parent
GLOBAL_STOP_FILE = ROOT / "STOP_MANGA_GENERATION.flag"

def _get_jobs():
    import api as _api
    return _api.jobs


def _ensure_manga_job_registry(jobs: dict):
    if "_manga_active_by_chapter" not in jobs:
        jobs["_manga_active_by_chapter"] = {}
    return jobs["_manga_active_by_chapter"]


def _cancel_requested(jobs: dict, job_id: str) -> bool:
    j = jobs.get(job_id) or {}
    env_stop = (os.getenv("MANGA_STOP_GENERATION") or "").strip().lower() in {
        "1", "true", "yes", "on", "stop"
    }
    return bool(j.get("cancel_requested")) or env_stop or GLOBAL_STOP_FILE.exists()


MANGA_WORKFLOW_NODES = [
    {"id": "start", "label": "Start", "group": "Setup", "detail": "Create job and reset chapter outputs"},
    {"id": "load_context", "label": "Load context", "group": "Setup", "detail": "Project, chapter text, corrections, adjacent chapters"},
    {"id": "character_assets", "label": "Character assets", "group": "Assets", "detail": "Bible, character sheets, location sheets"},
    {"id": "plan_cache", "label": "Plan cache", "group": "Planning", "detail": "Reuse chapter plan when source, bible, profile, and models match"},
    {"id": "provider_router", "label": "Provider router", "group": "Planning", "detail": "Choose planning profile and provider/model per AI pass"},
    {"id": "chapter_comprehension", "label": "Chapter read", "group": "Planning", "detail": "Whole-chapter scene map, reference resolution, continuity contracts"},
    {"id": "sentence_units", "label": "Beat split", "group": "Planning", "detail": "Sentence units, clauses, location transitions, local context"},
    {"id": "spatial_ledger", "label": "Spatial ledger", "group": "Planning", "detail": "Who is where, entrances/exits, room/outdoor state"},
    {"id": "panel_compile", "label": "Panel compile", "group": "Planning", "detail": "Clause beats become panel intents, camera, staging, captions"},
    {"id": "dialogue_attribution", "label": "Dialogue pass", "group": "Planning", "detail": "Assign spoken lines to speakers; keep narrator captions separate"},
    {"id": "panel_context", "label": "Context pass", "group": "Planning", "detail": "Full-chapter contextualizer repairs vague or wrong panel intent"},
    {"id": "contract_gate", "label": "Contract gate", "group": "Planning", "detail": "Authoritative body/camera/cast contracts repair contradictions before prompts"},
    {"id": "risk_scorer", "label": "Risk scorer", "group": "Planning", "detail": "Mark ambiguous/high-motion panels for focused specialist audit"},
    {"id": "planning_specialists", "label": "Specialists", "group": "Planning", "detail": "Environment, character, action, and dialogue agents audit and patch the plan"},
    {"id": "chapter_master_planner", "label": "GPT-5.4 master", "group": "Planning", "detail": "Whole-chapter authoritative contracts for cast, speaker, location, time, and action"},
    {"id": "wide_context_packet", "label": "Wide packet", "group": "Planning", "detail": "DeepSeek shared chapter evidence packet with bible, quote ledger, scene map, and panel neighbors"},
    {"id": "deepseek_council", "label": "DeepSeek council", "group": "Planning", "detail": "Macro, dialogue, spatial, action, prompt, and verifier agents produce evidence-backed contracts"},
    {"id": "adjudicator_gate", "label": "Adjudicator gate", "group": "Planning", "detail": "Retry or escalate unresolved speaker, cast, location, action, and cutaway blockers"},
    {"id": "deterministic_repairs", "label": "Repair gates", "group": "Planning", "detail": "Source alignment, speaker presence, staging guards, caption cleanup"},
    {"id": "chronology_guard", "label": "Chronology guard", "group": "Planning", "detail": "Repair cached/fresh panel order using source offsets before layout"},
    {"id": "visual_state_ledger", "label": "Visual state ledger", "group": "Planning", "detail": "Carry current forms, wounds, and battle damage until the source explicitly clears them"},
    {"id": "scene_object_ledger", "label": "Object ledger", "group": "Planning", "detail": "Carry persistent non-character objects across adjacent panels"},
    {"id": "cast_presence_guard", "label": "Cast presence", "group": "Planning", "detail": "Separate physical visibility from letters, memories, and passive offscreen companions"},
    {"id": "location_persistence_guard", "label": "Location persistence", "group": "Planning", "detail": "Keep each character where they were until explicit source movement relocates them"},
    {"id": "rolling_plan_window", "label": "Rolling window", "group": "Planning", "detail": "Cover the chapter with overlapping page planning windows"},
    {"id": "semantic_qa", "label": "Semantic QA", "group": "QA", "detail": "Block wrong speaker, location, time, quote, caption, and prompt-contract semantics before rendering"},
    {"id": "prompt_audit", "label": "Prompt audit", "group": "QA", "detail": "Build image-free low prompts and block render if cast/action/speaker/location are unsafe"},
    {"id": "cinematic_director", "label": "Cinematic director", "group": "Layout", "detail": "Visual-only camera, motion, emotion, and spectacle direction"},
    {"id": "page_grouping", "label": "Page grouping", "group": "Layout", "detail": "Pack planned panels into page templates"},
    {"id": "geometry_director", "label": "Geometry director", "group": "Layout", "detail": "Assign polygon slots, diagonal/trapezoid masks, and render aspect hints"},
    {"id": "sfx_planner", "label": "SFX planner", "group": "Lettering", "detail": "Infer structured Japanese SFX for clear impact/action beats"},
    {"id": "prompt_build", "label": "Prompt build", "group": "Render", "detail": "Panel prompt, identity locks, environment locks, transformation locks"},
    {"id": "reference_select", "label": "Reference select", "group": "Render", "detail": "Attach relevant character and location sheets"},
    {"id": "image_render", "label": "Image render", "group": "Render", "detail": "Call GPT Image 2 or explicit override renderer"},
    {"id": "panel_save", "label": "Save panel", "group": "Render", "detail": "Persist raw panel artwork"},
    {"id": "continuity_check", "label": "Vision check", "group": "QA", "detail": "Optional visual continuity check and correction buffer"},
    {"id": "page_compose", "label": "Compose page", "group": "Lettering", "detail": "Place panels into page layout"},
    {"id": "lettering", "label": "Word windows", "group": "Lettering", "detail": "Insert captions/dialogue windows after art generation"},
    {"id": "page_save", "label": "Save page", "group": "Output", "detail": "Persist composited page image"},
    {"id": "stream_results", "label": "Stream result", "group": "Output", "detail": "Send partial pages and counters to frontend"},
    {"id": "finalise", "label": "Finalise", "group": "Output", "detail": "Project status, costs, chapter result"},
]

MANGA_WORKFLOW_EDGES = [
    ("start", "load_context"),
    ("load_context", "character_assets"),
    ("load_context", "plan_cache"),
    ("plan_cache", "provider_router"),
    ("provider_router", "chapter_comprehension"),
    ("chapter_comprehension", "sentence_units"),
    ("sentence_units", "spatial_ledger"),
    ("spatial_ledger", "panel_compile"),
    ("panel_compile", "dialogue_attribution"),
    ("dialogue_attribution", "panel_context"),
    ("panel_context", "contract_gate"),
    ("contract_gate", "risk_scorer"),
    ("risk_scorer", "planning_specialists"),
    ("planning_specialists", "chapter_master_planner"),
    ("chapter_master_planner", "wide_context_packet"),
    ("wide_context_packet", "deepseek_council"),
    ("deepseek_council", "adjudicator_gate"),
    ("adjudicator_gate", "deterministic_repairs"),
    ("deterministic_repairs", "chronology_guard"),
    ("chronology_guard", "visual_state_ledger"),
    ("visual_state_ledger", "scene_object_ledger"),
    ("scene_object_ledger", "cast_presence_guard"),
    ("cast_presence_guard", "location_persistence_guard"),
    ("location_persistence_guard", "cinematic_director"),
    ("cinematic_director", "rolling_plan_window"),
    ("rolling_plan_window", "semantic_qa"),
    ("semantic_qa", "prompt_audit"),
    ("prompt_audit", "page_grouping"),
    ("character_assets", "reference_select"),
    ("page_grouping", "geometry_director"),
    ("geometry_director", "prompt_build"),
    ("geometry_director", "sfx_planner"),
    ("sfx_planner", "lettering"),
    ("prompt_build", "reference_select"),
    ("reference_select", "image_render"),
    ("image_render", "panel_save"),
    ("image_render", "continuity_check"),
    ("continuity_check", "prompt_build"),
    ("panel_save", "page_compose"),
    ("page_compose", "lettering"),
    ("lettering", "page_save"),
    ("page_save", "stream_results"),
    ("stream_results", "prompt_build"),
    ("stream_results", "finalise"),
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _init_manga_workflow(job: dict) -> None:
    now = _utc_now_iso()
    job["_workflow_perf"] = {"job": time.perf_counter()}
    job["workflow"] = {
        "started_at": now,
        "updated_at": now,
        "current": None,
        "nodes": [
            {
                **node,
                "status": "pending",
                "started_at": None,
                "ended_at": None,
                "duration_ms": None,
                "metrics": {},
            }
            for node in MANGA_WORKFLOW_NODES
        ],
        "edges": [
            {"from": src, "to": dst}
            for src, dst in MANGA_WORKFLOW_EDGES
        ],
    }


def _workflow_node(job: dict, node_id: str) -> dict | None:
    workflow = job.get("workflow") or {}
    for node in workflow.get("nodes") or []:
        if node.get("id") == node_id:
            return node
    return None


def _workflow_mark(
    job: dict,
    node_id: str,
    status: str,
    *,
    metrics: dict | None = None,
    detail: str | None = None,
) -> None:
    if "workflow" not in job:
        _init_manga_workflow(job)
    workflow = job["workflow"]
    node = _workflow_node(job, node_id)
    if not node:
        return
    now = _utc_now_iso()
    perf = job.setdefault("_workflow_perf", {})
    prev = node.get("status")
    if detail:
        node["detail"] = detail
    if metrics:
        node.setdefault("metrics", {}).update(metrics)
    if status == "running" and prev != "running":
        node["started_at"] = now
        perf[node_id] = time.perf_counter()
    if status in {"done", "failed", "skipped"}:
        if not node.get("started_at"):
            node["started_at"] = now
            perf.setdefault(node_id, time.perf_counter())
        node["ended_at"] = now
        start = perf.get(node_id)
        if start:
            node["duration_ms"] = int((time.perf_counter() - start) * 1000)
    node["status"] = status
    workflow["current"] = node_id
    workflow["updated_at"] = now

def _get_text_extractor():
    from api import extract_text_from_upload
    return extract_text_from_upload

def _get_api_keys():
    openai_key     = os.getenv("OPENAI_API_KEY", "")
    replicate_key  = os.getenv("REPLICATE_API_TOKEN") or os.getenv("REPLICATE_TOKEN")
    return openai_key, replicate_key


# ── Endpoint 1: Analyse ───────────────────────────────────────────────────────

@router.post("/analyse")
async def analyse_manga(
    file:       UploadFile = File(...),
    title:      str        = Form("Untitled"),
    style:      str        = Form("manga"),
    tier:       str        = Form("standard"),
    color_mode: str        = Form("color"),
):
    try:
        extract = _get_text_extractor()
        raw     = await file.read()
        text    = extract(raw, file.filename or "book.txt")

        if not text.strip():
            raise HTTPException(400, "Could not extract text from file.")
        if style not in VALID_STYLES:
            style = "manga"

        from manga_agents.manga_planner import (
            split_book_into_chapters, estimate_manga_cost,
            estimate_panels_for_chapter, estimate_pages_for_chapter,
        )

        chapters    = split_book_into_chapters(text)
        chapter_data = [
            {"chapter_number": ch["chapter_number"],
             "word_count": len(ch["text"].split()),
             "text": ch["text"]}
            for ch in chapters
        ]
        cost_info = estimate_manga_cost(chapter_data, style, tier)

        return {
            "success":          True,
            "title":            title,
            "style":            style,
            "tier":             tier,
            "color_mode":       color_mode,
            "total_chapters":   len(chapters),
            "total_words":      len(text.split()),
            "estimated_panels": cost_info["total_panels"],
            "estimated_pages":  cost_info["total_pages"],
            "cost_usd":         cost_info["cost_usd"],
            "credits":          cost_info["credits"],
            "cost_breakdown":   cost_info["breakdown"],
            "per_chapter":      cost_info.get("per_chapter", []),
            "chapter_previews": [
                {
                    "chapter_number":   ch["chapter_number"],
                    "word_count":       len(ch["text"].split()),
                    "estimated_panels": estimate_panels_for_chapter(len(ch["text"].split()), style, ch["text"]),
                    "estimated_pages":  estimate_pages_for_chapter(len(ch["text"].split()), style, ch["text"]),
                    "preview":          ch["text"][:120].replace("\n", " ") + "...",
                }
                for ch in chapters
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(500, traceback.format_exc())


# ── Endpoint 2: Create project ────────────────────────────────────────────────

@router.post("/create_project")
async def create_manga_project(
    file:       UploadFile = File(...),
    title:      str        = Form("Untitled"),
    user_id:    str        = Form("default_user"),
    style:      str        = Form("manga"),
    tier:       str        = Form("standard"),
    color_mode: str        = Form("color"),
):
    try:
        extract = _get_text_extractor()
        raw     = await file.read()
        text    = extract(raw, file.filename or "book.txt")

        if not text.strip():
            raise HTTPException(400, "Could not extract text from file.")
        if style not in VALID_STYLES:
            style = "manga"

        openai_key, _ = _get_api_keys()
        if not openai_key:
            raise HTTPException(500, "OPENAI_API_KEY not configured.")

        from manga_agents.manga_planner   import (
            split_book_into_chapters, estimate_manga_cost,
            estimate_panels_for_chapter, estimate_pages_for_chapter,
        )
        from manga_agents.character_bible  import build_character_bible, generate_character_sheets
        from manga_utils.manga_project_store import (
            create_project, save_character_bible, save_character_sheet,
        )

        chapters = split_book_into_chapters(text)
        chapter_data = [
            {"chapter_number": ch["chapter_number"],
             "text": ch["text"],
             "word_count": len(ch["text"].split())}
            for ch in chapters
        ]
        cost_info = estimate_manga_cost(chapter_data, style, tier)
        bible     = await build_character_bible(text, title, tier, openai_key)

        project = create_project(
            user_id=user_id, title=title, book_text=text,
            chapters=chapter_data, style=style, tier=tier,
            cost_estimate=cost_info["cost_usd"],
            color_mode=color_mode,
        )
        save_character_bible(user_id, project["project_id"], bible)

        # Sheets NOT generated here. Generated ONCE after user customizes characters.
        print(f"[manga] Bible created: {len(bible.get('characters', {}))} characters. Awaiting customization.")

        return {
            "project_id":        project["project_id"],
            "total_chapters":    project["total_chapters"],
            "cost_estimate_usd": project["cost_estimate_usd"],
            "credits":           cost_info["credits"],
            "estimated_panels":  cost_info["total_panels"],
            "estimated_pages":   cost_info["total_pages"],
            "style":             style,
            "tier":              tier,
            "color_mode":        color_mode,
            "character_count":   len(bible.get("characters", {})),
            "characters":        list(bible.get("characters", {}).keys()),
            "characters_needing_customization": {
                name: {
                    "presence": desc.get("presence", "active"),
                    "vague_fields": desc.get("vague_fields", []),
                    "based_on": desc.get("based_on"),
                    "aliases": desc.get("aliases", []),
                    "current": {f: desc.get(f, "") for f in [
                        "hair", "eyes", "build", "skin", "signature_outfit", "distinctive_features"
                    ]},
                    "generate_sheet": desc.get("presence") == "active",
                }
                for name, desc in bible.get("characters", {}).items()
            },
            "chapter_list": [
                {"chapter_number": ch["chapter_number"],
                 "title": ch["title"],
                 "word_count": ch["word_count"],
                 "estimated_panels": estimate_panels_for_chapter(ch["word_count"], style),
                 "estimated_pages":  estimate_pages_for_chapter(ch["word_count"], style)}
                for ch in project["chapters"]
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(500, traceback.format_exc())


# ── Endpoint 2b: Customize characters ─────────────────────────────────────────

@router.post("/customize_characters/{user_id}/{project_id}")
async def customize_characters(
    user_id:    str,
    project_id: str,
    customizations: dict = {},
):
    """
    Apply user customizations to vague character descriptions.
    Then regenerate character reference sheets.
    Body: {"CharacterName": {"hair": "...", "eyes": "...", ...}, ...}
    """
    try:
        openai_key, _ = _get_api_keys()
        from manga_agents.character_bible import merge_user_customizations, generate_character_sheets
        from manga_utils.manga_project_store import (
            load_character_bible, save_character_bible,
            save_character_sheet, load_project,
        )

        bible = load_character_bible(user_id, project_id)
        if not bible:
            raise HTTPException(404, "Character bible not found")

        bible = merge_user_customizations(bible, customizations)
        save_character_bible(user_id, project_id, bible)

        # Sheets NOT generated here — generated via generate_sheets endpoint
        # This prevents the double-generation problem
        print(f"[manga] Bible updated with customizations for: {list(customizations.keys())}")

        return {
            "status": "updated",
            "characters_updated": list(customizations.keys()),
            "total_characters": len(bible.get("characters", {})),
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(500, traceback.format_exc())


# ── Endpoint 2e: Export character bible (for backup/copy-paste) ──────────────

@router.get("/export_bible/{user_id}/{project_id}")
async def export_character_bible(user_id: str, project_id: str):
    """Return the full character bible as JSON for user to copy/save."""
    try:
        from manga_utils.manga_project_store import load_character_bible
        bible = load_character_bible(user_id, project_id)
        if not bible:
            raise HTTPException(404, "Bible not found")
        return bible
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Endpoint 2f: Import character bible (paste saved bible into new project) ─

@router.post("/import_bible/{user_id}/{project_id}")
async def import_character_bible(user_id: str, project_id: str, bible: dict):
    """
    Replace the project's character bible with user-provided JSON.
    Useful for dev: regenerate project, paste previous bible, skip re-typing.
    """
    try:
        from manga_utils.manga_project_store import (
            load_character_bible, save_character_bible, load_project,
        )
        existing = load_character_bible(user_id, project_id)
        if not existing:
            raise HTTPException(404, "Project not found")

        # Merge: keep book_language from existing if not provided
        if "book_language" not in bible and existing.get("book_language"):
            bible["book_language"] = existing["book_language"]
        bible.setdefault("characters", {})
        bible.setdefault("color_palette_notes", existing.get("color_palette_notes", ""))
        bible.setdefault("world_visual_notes", existing.get("world_visual_notes", ""))

        # Mark all characters as customized (user explicitly provided them)
        for name, desc in bible["characters"].items():
            desc["needs_customization"] = False
            desc["vague_fields"] = []
            desc.setdefault("aliases", [])
            desc.setdefault("based_on", None)
            desc.setdefault("presence", "active")
            desc.setdefault("transformations", {})

        save_character_bible(user_id, project_id, bible)
        return {
            "status": "imported",
            "characters_count": len(bible.get("characters", {})),
            "character_names": list(bible.get("characters", {}).keys()),
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(500, traceback.format_exc())


# ── Endpoint 2c: Upload face photo for character ─────────────────────────────

@router.post("/upload_face/{user_id}/{project_id}/{character_name}")
async def upload_character_face(
    user_id:        str,
    project_id:     str,
    character_name: str,
    file:           UploadFile = File(...),
):
    """
    Upload a photo for a character. Converts to anime/manga style and saves
    as the character's reference sheet.
    """
    try:
        openai_key, _ = _get_api_keys()
        if not openai_key:
            raise HTTPException(500, "OPENAI_API_KEY not configured.")

        from manga_agents.character_bible import convert_photo_to_character_sheet
        from manga_utils.manga_project_store import (
            load_character_bible, load_project, save_character_sheet,
        )

        bible = load_character_bible(user_id, project_id)
        project = load_project(user_id, project_id)
        style = project.get("style", "manga") if project else "manga"

        photo_bytes = await file.read()
        sheet_bytes = await convert_photo_to_character_sheet(
            photo_bytes, character_name, bible, style, openai_key,
        )
        save_character_sheet(user_id, project_id, character_name, sheet_bytes)

        return {
            "status": "generated",
            "character": character_name,
            "sheet_size": len(sheet_bytes),
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(500, traceback.format_exc())


# ── Endpoint 2d: Generate sheets for selected characters ────────────────────

@router.post("/generate_sheets/{user_id}/{project_id}")
async def generate_selected_sheets(
    user_id:    str,
    project_id: str,
    characters: list[str] = [],
):
    """
    Generate reference sheets for specific characters (user-selected).
    Allows generating sheets for background/mentioned characters too.
    Body: ["CharacterName1", "CharacterName2", ...]
    """
    try:
        openai_key, _ = _get_api_keys()
        if not openai_key:
            raise HTTPException(500, "OPENAI_API_KEY not configured.")

        from manga_agents.character_bible import generate_character_sheets
        from manga_utils.manga_project_store import (
            load_character_bible, load_project, save_character_sheet,
        )

        bible = load_character_bible(user_id, project_id)
        project = load_project(user_id, project_id)
        style = project.get("style", "manga") if project else "manga"

        selected = {n for n in characters if n in (bible.get("characters", {}) or {})}
        sheets = await generate_character_sheets(
            bible=bible,
            style=style,
            openai_api_key=openai_key,
            only_names=selected,
        )

        for char_name, img_bytes in sheets.items():
            if char_name in selected:
                save_character_sheet(user_id, project_id, char_name, img_bytes)

        return {
            "status": "generated",
            "sheets_created": [n for n in selected if n in sheets],
            "sheets_failed": [n for n in selected if n not in sheets],
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        raise HTTPException(500, traceback.format_exc())


# ── Endpoint 3: Generate chapter (per-page streaming) ────────────────────────

@router.post("/generate_chapter/{user_id}/{project_id}/{chapter_idx}")
async def generate_manga_chapter(
    user_id:     str,
    project_id:  str,
    chapter_idx: int,
    planning_profile: str | None = Query(None),
    planning_budget_usd: float | None = Query(None, ge=0),
):
    """
    Plans whole chapter, then renders PAGE BY PAGE.
    After each page is composited, job.results.pages is updated
    so the frontend can show pages as they arrive.
    """
    import uuid as _uuid
    job_id = str(_uuid.uuid4())
    jobs   = _get_jobs()
    chapter_key = f"{user_id}:{project_id}:{chapter_idx}"
    registry = _ensure_manga_job_registry(jobs)
    old_job_id = registry.get(chapter_key)
    if old_job_id and old_job_id in jobs and jobs[old_job_id].get("status") in {"queued", "running"}:
        jobs[old_job_id]["cancel_requested"] = True
        jobs[old_job_id]["status"] = "cancelling"
        jobs[old_job_id]["phase"] = "Cancellation requested by new run"
    jobs[job_id] = {
        "status": "queued", "progress": 0,
        "results": None, "error": None,
        "partial_results": None,
        "cancel_requested": False,
        "user_id": user_id,
        "project_id": project_id,
        "chapter_idx": chapter_idx,
        "planning_profile": planning_profile,
        "planning_budget_usd": planning_budget_usd,
    }
    _init_manga_workflow(jobs[job_id])
    _workflow_mark(jobs[job_id], "start", "running", metrics={"job_id": job_id[:8]})
    registry[chapter_key] = job_id

    async def _run():
        # Pre-initialize for partial save on failure
        all_page_b64 = []
        cost_usd = 0.0
        chapter_num = 0
        total_panels = 0
        plan = {}
        style = "manga"

        try:
            from manga_utils.manga_project_store import (
                load_project, load_character_bible, load_chapter_text,
                load_corrections, append_corrections, clear_corrections,
                update_chapter_status, save_panel_artwork, save_page,
                load_character_sheets, load_location_sheets, reset_chapter_outputs,
            )
            from manga_agents.manga_planner     import plan_manga
            from manga_agents.panel_director import (
                RendererPromptSafetyError,
                estimate_cost_per_panel,
                generate_panel_artwork,
                manga_panel_rendering_enabled,
                reset_introduced_chars,
            )
            from manga_agents.continuity_checker import check_panel_continuity, should_check
            from manga_agents.page_compositor   import compose_manga_page, group_panels_into_pages

            openai_key, replicate_key = _get_api_keys()
            if not openai_key:
                raise RuntimeError("OPENAI_API_KEY not configured.")
            if planning_profile:
                os.environ["MANGA_PLANNING_PROFILE"] = planning_profile
                os.environ["MANGA_PLANNING_PROFILE_FORCE"] = "1"
            if planning_budget_usd is not None:
                os.environ["MANGA_PLANNING_BUDGET_USD"] = str(planning_budget_usd)

            # Reset character tracking for this chapter
            reset_introduced_chars()

            jobs[job_id]["status"]   = "running"
            jobs[job_id]["progress"] = 5
            _workflow_mark(jobs[job_id], "start", "done")
            _workflow_mark(jobs[job_id], "load_context", "running")
            if _cancel_requested(jobs, job_id):
                raise asyncio.CancelledError("Job cancelled before loading project")

            project = load_project(user_id, project_id)
            if not project:
                raise RuntimeError("Project not found.")
            if chapter_idx >= project["total_chapters"]:
                raise RuntimeError(f"Chapter index {chapter_idx} out of range.")

            ch_meta      = project["chapters"][chapter_idx]
            chapter_num  = ch_meta["chapter_number"]
            style        = project["style"]
            tier         = project["tier"]
            color_mode   = project.get("color_mode", "color")
            bible        = load_character_bible(user_id, project_id)
            char_sheets  = load_character_sheets(user_id, project_id)
            loc_sheets   = load_location_sheets(user_id, project_id)
            chapter_text = load_chapter_text(user_id, project_id, chapter_num)
            adjacent_chapter_texts = []
            if chapter_idx > 0:
                try:
                    prev_num = project["chapters"][chapter_idx - 1]["chapter_number"]
                    adjacent_chapter_texts.append(load_chapter_text(user_id, project_id, prev_num))
                except Exception:
                    pass
            if chapter_idx + 1 < project["total_chapters"]:
                try:
                    next_num = project["chapters"][chapter_idx + 1]["chapter_number"]
                    adjacent_chapter_texts.append(load_chapter_text(user_id, project_id, next_num))
                except Exception:
                    pass
            corrections  = load_corrections(user_id, project_id)
            _workflow_mark(
                jobs[job_id],
                "load_context",
                "done",
                metrics={
                    "chapter": chapter_num,
                    "words": len(chapter_text.split()),
                    "tier": tier,
                    "style": style,
                },
            )
            _workflow_mark(
                jobs[job_id],
                "character_assets",
                "done",
                metrics={
                    "characters": len((bible or {}).get("characters") or {}),
                    "character_sheets": len(char_sheets or {}),
                    "location_sheets": len(loc_sheets or {}),
                },
            )
            from manga_agents.planning_profile import get_profile
            planning_profile_meta = get_profile(os.getenv("MANGA_PLANNING_PROFILE"), tier=tier)
            _workflow_mark(
                jobs[job_id],
                "provider_router",
                "done",
                metrics={
                    "planning_profile": planning_profile_meta.name,
                    "macro_model": planning_profile_meta.macro_model,
                    "specialist_model": planning_profile_meta.specialist_model,
                    "budget_cap_usd": os.getenv("MANGA_PLANNING_BUDGET_USD") or "uncapped",
                },
            )

            # Reset old generated outputs so regeneration starts cleanly.
            reset_chapter_outputs(user_id, project_id, chapter_idx)
            if _cancel_requested(jobs, job_id):
                raise asyncio.CancelledError("Job cancelled before planning")

            # ── Step 1: Plan all panels ──────────────────────────────────
            update_chapter_status(user_id, project_id, chapter_idx, "planning")
            jobs[job_id]["progress"] = 8
            jobs[job_id]["phase"]    = f"Planning chapter {chapter_num}…"
            _workflow_mark(jobs[job_id], "chapter_comprehension", "running")

            def _planner_workflow(node_id: str, status: str, metrics: dict | None = None, detail: str | None = None):
                _workflow_mark(
                    jobs[job_id],
                    node_id,
                    status,
                    metrics=metrics,
                    detail=detail,
                )

            # Optional: SPATIAL_LEDGER=0 skips one extra chapter-wide spatial LLM pass (default on).
            plan = await plan_manga(
                text=chapter_text, title=project["title"],
                chapter_number=chapter_num, style=style, tier=tier,
                openai_api_key=openai_key,
                book_language=project.get("book_language", "en"),
                bible=bible,
                adjacent_chapter_texts=adjacent_chapter_texts,
                workflow_callback=_planner_workflow,
            )
            if _cancel_requested(jobs, job_id):
                raise asyncio.CancelledError("Job cancelled after planning")
            panels = plan.get("panels", [])
            from manga_agents.chronology_guard import enforce_panel_chronology
            from manga_agents.visual_state_ledger import apply_visual_state_ledger
            from manga_agents.impact_event_guard import apply_impact_event_guard
            from manga_agents.scene_object_ledger import apply_scene_object_ledger
            from manga_agents.cast_presence_guard import apply_cast_presence_guard
            from manga_agents.location_persistence_guard import apply_location_persistence_guard
            panels, chronology_meta = enforce_panel_chronology(panels, source_text=chapter_text)
            plan["panels"] = panels
            plan["chronology_guard_meta"] = chronology_meta
            _workflow_mark(
                jobs[job_id],
                "chronology_guard",
                "done" if chronology_meta.get("enabled") else "skipped",
                metrics={
                    "inversions_before": chronology_meta.get("inversions_before"),
                    "inversions_after": chronology_meta.get("inversions_after"),
                    "moved_panels": chronology_meta.get("moved_panels"),
                    "max_index_shift": chronology_meta.get("max_index_shift"),
                    "unknown_source_offsets": chronology_meta.get("unknown_source_offsets"),
                    "source_realigned_count": chronology_meta.get("source_realigned_count"),
                },
            )
            panels, visual_state_meta = apply_visual_state_ledger(panels, chapter_text, bible)
            panels, impact_event_meta = apply_impact_event_guard(panels, chapter_text, bible)
            panels, scene_object_meta = apply_scene_object_ledger(panels, chapter_text, bible)
            panels, cast_presence_meta = apply_cast_presence_guard(panels, chapter_text, bible)
            panels, location_persistence_meta = apply_location_persistence_guard(panels, chapter_text, bible)
            panels, late_visual_state_meta = apply_visual_state_ledger(panels, chapter_text, bible)
            plan["panels"] = panels
            plan["visual_state_ledger_meta"] = visual_state_meta
            plan["late_visual_state_ledger_meta"] = late_visual_state_meta
            plan["impact_event_guard_meta"] = impact_event_meta
            plan["scene_object_ledger_meta"] = scene_object_meta
            plan["cast_presence_guard_meta"] = cast_presence_meta
            plan["location_persistence_guard_meta"] = location_persistence_meta
            _workflow_mark(
                jobs[job_id],
                "visual_state_ledger",
                "done",
                metrics={
                    "forms_started": visual_state_meta.get("forms_started"),
                    "forms_carried": visual_state_meta.get("forms_carried"),
                    "injuries_started": visual_state_meta.get("injuries_started"),
                    "injuries_carried": visual_state_meta.get("injuries_carried"),
                    "states_cleared": visual_state_meta.get("states_cleared"),
                    "late_forms_carried": late_visual_state_meta.get("forms_carried"),
                    "late_injuries_carried": late_visual_state_meta.get("injuries_carried"),
                    "mega_events_detected": impact_event_meta.get("mega_events_detected"),
                    "impact_target_locks": impact_event_meta.get("target_locks_applied"),
                    "violent_events_detected": impact_event_meta.get("violent_events_detected"),
                    "violent_event_locks": impact_event_meta.get("violent_event_locks_applied"),
                },
            )
            _workflow_mark(
                jobs[job_id],
                "scene_object_ledger",
                "done",
                metrics={
                    "object_locks_started": scene_object_meta.get("object_locks_started"),
                    "object_locks_carried": scene_object_meta.get("object_locks_carried"),
                },
            )
            _workflow_mark(
                jobs[job_id],
                "cast_presence_guard",
                "done",
                metrics={
                    "nonphysical_refs_removed": cast_presence_meta.get("nonphysical_references_removed"),
                    "offscreen_companions_pruned": cast_presence_meta.get("offscreen_companions_pruned"),
                },
            )
            _workflow_mark(
                jobs[job_id],
                "location_persistence_guard",
                "done",
                metrics={
                    "ungrounded_location_jumps_repaired": location_persistence_meta.get("ungrounded_location_jumps_repaired"),
                    "missing_locations_inherited": location_persistence_meta.get("missing_locations_inherited"),
                    "repaired_panels": location_persistence_meta.get("repaired_panels"),
                },
            )
            spatial_ledger_meta = plan.get("spatial_ledger_meta")
            _workflow_mark(
                jobs[job_id],
                "deterministic_repairs",
                "done",
                metrics={
                    "target_panels": plan.get("target_panels"),
                    "actual_panels": len(panels),
                    "clause_units": plan.get("clause_units"),
                },
            )
            from manga_agents.cinematic_director import apply_cinematic_direction
            _workflow_mark(jobs[job_id], "cinematic_director", "running")
            panels, cinematic_meta = apply_cinematic_direction(panels)
            plan["panels"] = panels
            _workflow_mark(
                jobs[job_id],
                "cinematic_director",
                "done",
                metrics=cinematic_meta,
            )
            from manga_agents.planning_windows import build_chapter_windows, default_overlap_pages, default_window_pages
            planning_window_groups = group_panels_into_pages(panels, style)
            rolling_windows_meta = {
                "enabled": (os.getenv("MANGA_ROLLING_PLAN_WINDOWS", "1") or "1").strip().lower() not in {"0", "false", "off", "no"},
                "configured_window_pages": default_window_pages(),
                "configured_overlap_pages": default_overlap_pages(),
                "total_pages": len(planning_window_groups),
                "windows": build_chapter_windows(len(planning_window_groups)),
            }
            plan["rolling_plan_windows_meta"] = rolling_windows_meta
            _workflow_mark(
                jobs[job_id],
                "rolling_plan_window",
                "done" if rolling_windows_meta["enabled"] else "skipped",
                metrics={
                    "window_count": len(rolling_windows_meta["windows"]),
                    "configured_window_pages": rolling_windows_meta["configured_window_pages"],
                    "configured_overlap_pages": rolling_windows_meta["configured_overlap_pages"],
                    "total_pages": rolling_windows_meta["total_pages"],
                },
            )
            from manga_agents.deepseek_wide_planner import audit_panel_prompts, validate_prompt_audit_or_raise
            prompt_audit = audit_panel_prompts(
                panels,
                bible=bible,
                source_text=chapter_text,
                style=style,
                color_mode=color_mode,
                available_reference_sheets=set((char_sheets or {}).keys()),
            )
            if prompt_audit.get("render_blockers") and (os.getenv("MANGA_PREFLIGHT_AUTOFIX") or "1").strip().lower() not in {"0", "false", "off", "no"}:
                from manga_agents.preflight_autofix import autofix_prompt_audit_blockers
                _workflow_mark(
                    jobs[job_id],
                    "adjudicator_gate",
                    "running",
                    metrics={
                        "phase": "preflight_autofix",
                        "blocker_panels": len(prompt_audit.get("render_blockers") or []),
                        "blockers": (prompt_audit.get("summary") or {}).get("blocker_count"),
                    },
                )
                panels, prompt_audit, autofix_meta = await autofix_prompt_audit_blockers(
                    panels=panels,
                    prompt_audit=prompt_audit,
                    source_text=chapter_text,
                    bible=bible,
                    openai_api_key=openai_key,
                    style=style,
                    color_mode=color_mode,
                    spatial_meta=spatial_ledger_meta,
                    comprehension=plan.get("comprehension"),
                    adjacent_chapter_texts=adjacent_chapter_texts,
                    available_reference_sheets=set((char_sheets or {}).keys()),
                )
                from manga_agents.impact_event_guard import apply_impact_event_guard
                from manga_agents.scene_object_ledger import apply_scene_object_ledger
                from manga_agents.cast_presence_guard import apply_cast_presence_guard
                from manga_agents.location_persistence_guard import apply_location_persistence_guard
                from manga_agents.visual_state_ledger import apply_visual_state_ledger
                panels, impact_event_meta = apply_impact_event_guard(panels, chapter_text, bible)
                panels, scene_object_meta = apply_scene_object_ledger(panels, chapter_text, bible)
                panels, cast_presence_meta = apply_cast_presence_guard(panels, chapter_text, bible)
                panels, location_persistence_meta = apply_location_persistence_guard(panels, chapter_text, bible)
                panels, late_visual_state_meta = apply_visual_state_ledger(panels, chapter_text, bible)
                from manga_agents.cinematic_director import apply_cinematic_direction
                panels, late_cinematic_meta = apply_cinematic_direction(panels)
                prompt_audit = audit_panel_prompts(
                    panels,
                    bible=bible,
                    source_text=chapter_text,
                    style=style,
                    color_mode=color_mode,
                    available_reference_sheets=set((char_sheets or {}).keys()),
                )
                plan["panels"] = panels
                _workflow_mark(
                    jobs[job_id],
                    "adjudicator_gate",
                    "done",
                    metrics={
                        "phase": "preflight_autofix",
                        **autofix_meta,
                        "impact_target_locks": impact_event_meta.get("target_locks_applied"),
                        "violent_event_locks": impact_event_meta.get("violent_event_locks_applied"),
                        "object_locks_carried": scene_object_meta.get("object_locks_carried"),
                        "nonphysical_refs_removed": cast_presence_meta.get("nonphysical_references_removed"),
                        "offscreen_companions_pruned": cast_presence_meta.get("offscreen_companions_pruned"),
                        "ungrounded_location_jumps_repaired": location_persistence_meta.get("ungrounded_location_jumps_repaired"),
                        "missing_locations_inherited": location_persistence_meta.get("missing_locations_inherited"),
                        "late_visual_forms_carried": late_visual_state_meta.get("forms_carried"),
                        "late_visual_injuries_carried": late_visual_state_meta.get("injuries_carried"),
                        "late_cinematic_reapplied": True,
                        "late_catastrophe_perspective_shifts": late_cinematic_meta.get("catastrophe_perspective_shifts"),
                    },
                )
            prompt_audit_summary = prompt_audit.get("summary") or {}
            _workflow_mark(
                jobs[job_id],
                "semantic_qa",
                "failed" if prompt_audit_summary.get("semantic_failure_count", 0) else "done",
                metrics={
                    "render_failures": prompt_audit_summary.get("render_failures", 0),
                    "semantic_failures": prompt_audit_summary.get("semantic_failure_count", 0),
                    "semantic_failed_panels": prompt_audit_summary.get("semantic_failed_panels", 0),
                    "dialogue_failures": prompt_audit_summary.get("dialogue_failures", 0),
                    "location_failures": prompt_audit_summary.get("location_failures", 0),
                    "time_failures": prompt_audit_summary.get("time_failures", 0),
                    "caption_failures": prompt_audit_summary.get("caption_failures", 0),
                    "prompt_contract_failures": prompt_audit_summary.get("prompt_contract_failures", 0),
                },
            )
            _workflow_mark(
                jobs[job_id],
                "prompt_audit",
                "failed" if prompt_audit.get("render_blockers") else "done",
                metrics={
                    **prompt_audit_summary,
                    "block_on_failure": (os.getenv("MANGA_RENDER_BLOCK_ON_PROMPT_AUDIT") or "1").strip().lower() not in {"0", "false", "off", "no"},
                },
            )
            jobs[job_id]["prompt_audit"] = prompt_audit
            block_on_prompt_audit = (os.getenv("MANGA_RENDER_BLOCK_ON_PROMPT_AUDIT") or "1").strip().lower() not in {
                "0", "false", "off", "no"
            }
            if manga_panel_rendering_enabled() and block_on_prompt_audit:
                validate_prompt_audit_or_raise(prompt_audit)

            if not manga_panel_rendering_enabled():
                update_chapter_status(
                    user_id,
                    project_id,
                    chapter_idx,
                    "planned",
                    planned_panels=len(panels),
                    generated_panels=0,
                    total_pages=0,
                    title=plan.get("chapter_title", ch_meta["title"]),
                    panels=panels,
                    spatial_ledger_meta=spatial_ledger_meta,
                    cost_usd=0.0,
                    error=None,
                )
                jobs[job_id]["progress"] = 100
                jobs[job_id]["phase"] = (
                    "Planning finished; panel image generation disabled "
                    "(set MANGA_GENERATE_PANELS=1 to render)."
                )
                jobs[job_id]["status"] = "completed"
                jobs[job_id]["results"] = {
                    "chapter_number": chapter_num,
                    "chapter_title": plan.get("chapter_title", ""),
                    "total_panels": len(panels),
                    "total_pages": 0,
                    "cost_usd": 0.0,
                    "pages": [],
                    "streaming": False,
                    "planned_only": True,
                    "spatial_ledger_meta": spatial_ledger_meta,
                    "prompt_audit": prompt_audit,
                }
                if registry.get(chapter_key) == job_id:
                    registry.pop(chapter_key, None)
                return

            update_chapter_status(
                user_id, project_id, chapter_idx, "generating",
                planned_panels=len(panels),
                title=plan.get("chapter_title", ch_meta["title"]),
                panels=panels,
                spatial_ledger_meta=spatial_ledger_meta,
            )

            # Group into pages BEFORE rendering
            _workflow_mark(jobs[job_id], "page_grouping", "running")
            page_groups = group_panels_into_pages(panels, style)
            total_pages  = len(page_groups)
            total_panels = len(panels)
            _workflow_mark(
                jobs[job_id],
                "page_grouping",
                "done",
                metrics={"pages": total_pages, "panels": total_panels},
            )
            from manga_agents.lettering_payload import validate_lettering_payload_or_raise
            lettering_qa = validate_lettering_payload_or_raise(panels)
            _workflow_mark(
                jobs[job_id],
                "lettering",
                "running",
                metrics={"phase": "pre_render_payload_qa", **lettering_qa},
            )
            shapes = {}
            for page_specs in page_groups:
                for p in page_specs:
                    shp = p.get("_layout_slot_shape") or "rect"
                    shapes[shp] = shapes.get(shp, 0) + 1
            _workflow_mark(
                jobs[job_id],
                "geometry_director",
                "done",
                metrics={"slot_shapes": shapes, "pages": total_pages},
            )
            from manga_agents.sfx_engine import infer_sfx_for_panel, sfx_mode
            _workflow_mark(
                jobs[job_id],
                "sfx_planner",
                "done",
                metrics={
                    "mode": sfx_mode(),
                    "sfx_panels": sum(len(infer_sfx_for_panel(p)) for page_specs in page_groups for p in page_specs),
                },
            )

            jobs[job_id]["progress"]      = 12
            jobs[job_id]["total_panels"]  = total_panels
            jobs[job_id]["total_pages"]   = total_pages
            jobs[job_id]["done_panels"]   = 0
            jobs[job_id]["done_pages"]    = 0

            # ── Step 2: Render page by page ──────────────────────────────
            cost_usd     = 0.0
            cost_per     = estimate_cost_per_panel(tier, os.environ.get("MANGA_IMAGE_MODEL"))
            all_page_b64 = []
            global_panel = 0

            for page_idx, page_panel_specs in enumerate(page_groups):
                if not manga_panel_rendering_enabled():
                    update_chapter_status(
                        user_id,
                        project_id,
                        chapter_idx,
                        "planned",
                        planned_panels=total_panels,
                        generated_panels=global_panel,
                        total_pages=len(all_page_b64),
                        title=plan.get("chapter_title", ch_meta["title"]),
                        panels=panels,
                        spatial_ledger_meta=spatial_ledger_meta,
                        cost_usd=round(cost_usd, 4),
                        error=None,
                    )
                    jobs[job_id]["progress"] = 100
                    jobs[job_id]["phase"] = (
                        "MANGA_GENERATE_PANELS turned off — stopped before further panel renders."
                    )
                    jobs[job_id]["status"] = "completed"
                    jobs[job_id]["results"] = {
                        "chapter_number": chapter_num,
                        "chapter_title": plan.get("chapter_title", ""),
                        "total_panels": total_panels,
                        "total_pages": len(all_page_b64),
                        "cost_usd": round(cost_usd, 4),
                        "pages": all_page_b64,
                        "streaming": False,
                        "planned_only": True,
                        "render_stopped_mid_chapter": True,
                        "spatial_ledger_meta": spatial_ledger_meta,
                    }
                    if registry.get(chapter_key) == job_id:
                        registry.pop(chapter_key, None)
                    return
                if _cancel_requested(jobs, job_id):
                    raise asyncio.CancelledError("Job cancelled during page loop")
                jobs[job_id]["phase"] = (
                    f"Page {page_idx+1}/{total_pages} — "
                    f"generating {len(page_panel_specs)} panels…"
                )

                # Generate artwork for every panel on this page
                page_artwork = []
                for panel_spec in page_panel_specs:
                    if _cancel_requested(jobs, job_id):
                        raise asyncio.CancelledError("Job cancelled during panel loop")
                    if not manga_panel_rendering_enabled():
                        update_chapter_status(
                            user_id,
                            project_id,
                            chapter_idx,
                            "planned",
                            planned_panels=total_panels,
                            generated_panels=global_panel,
                            total_pages=len(all_page_b64),
                            title=plan.get("chapter_title", ch_meta["title"]),
                            panels=panels,
                            spatial_ledger_meta=spatial_ledger_meta,
                            cost_usd=round(cost_usd, 4),
                            error=None,
                        )
                        jobs[job_id]["progress"] = 100
                        jobs[job_id]["phase"] = (
                            "MANGA_GENERATE_PANELS turned off — stopped before next panel."
                        )
                        jobs[job_id]["status"] = "completed"
                        jobs[job_id]["results"] = {
                            "chapter_number": chapter_num,
                            "chapter_title": plan.get("chapter_title", ""),
                            "total_panels": total_panels,
                            "total_pages": len(all_page_b64),
                            "cost_usd": round(cost_usd, 4),
                            "pages": all_page_b64,
                            "streaming": False,
                            "planned_only": True,
                            "render_stopped_mid_chapter": True,
                            "spatial_ledger_meta": spatial_ledger_meta,
                        }
                        if registry.get(chapter_key) == job_id:
                            registry.pop(chapter_key, None)
                        return
                    global_panel += 1
                    jobs[job_id]["phase"] = (
                        f"Page {page_idx+1}/{total_pages} · "
                        f"panel {global_panel}/{total_panels}: "
                        f"{panel_spec.get('action','')[:35]}"
                    )
                    panel_metrics = {
                        "page": page_idx + 1,
                        "panel": global_panel,
                        "total_panels": total_panels,
                        "panel_id": panel_spec.get("panel_id"),
                        "fixed_renderer": (os.getenv("MANGA_FIXED_RENDERER_CANARY") or "1").strip().lower() not in {"0", "false", "off", "no"},
                    }
                    _workflow_mark(jobs[job_id], "prompt_build", "running", metrics=panel_metrics)
                    _workflow_mark(jobs[job_id], "prompt_build", "done", metrics=panel_metrics)
                    _workflow_mark(jobs[job_id], "reference_select", "running", metrics=panel_metrics)
                    _workflow_mark(jobs[job_id], "reference_select", "done", metrics=panel_metrics)
                    _workflow_mark(jobs[job_id], "image_render", "running", metrics=panel_metrics)

                    # Per-panel try/except — one failure doesn't kill the chapter
                    art_bytes = None
                    try:
                        art_bytes = await generate_panel_artwork(
                            panel=panel_spec, bible=bible,
                            style=style, tier=tier,
                            openai_api_key=openai_key,
                            replicate_token=replicate_key,
                            corrections_buffer=corrections,
                            color_mode=color_mode,
                            character_sheets=char_sheets,
                            location_sheets=loc_sheets,
                        )
                    except RendererPromptSafetyError as panel_err:
                        jobs[job_id]["renderer_prompt_safety_failures"] = int(jobs[job_id].get("renderer_prompt_safety_failures") or 0) + 1
                        jobs[job_id]["render_stopped_on_non_retryable_error"] = True
                        _workflow_mark(jobs[job_id], "image_render", "failed", metrics={
                            **panel_metrics,
                            "renderer_prompt_safety_failures": jobs[job_id]["renderer_prompt_safety_failures"],
                        })
                        raise RuntimeError(str(panel_err)) from panel_err
                    except Exception as panel_err:
                        print(f"[manga_router] Panel {panel_spec.get('panel_id','?')} failed after retries: {panel_err}")
                        # Generate a placeholder so the page still composites
                        try:
                            from PIL import Image as _PIL
                            import io as _io
                            placeholder = _PIL.new("RGB", (800, 1100), (40, 40, 60))
                            buf = _io.BytesIO()
                            placeholder.save(buf, format="JPEG")
                            art_bytes = buf.getvalue()
                        except Exception:
                            continue  # skip the panel entirely
                    _workflow_mark(jobs[job_id], "image_render", "done", metrics=panel_metrics)

                    if art_bytes is None:
                        update_chapter_status(
                            user_id,
                            project_id,
                            chapter_idx,
                            "planned",
                            planned_panels=total_panels,
                            generated_panels=max(0, global_panel - 1),
                            total_pages=len(all_page_b64),
                            title=plan.get("chapter_title", ch_meta["title"]),
                            panels=panels,
                            spatial_ledger_meta=spatial_ledger_meta,
                            cost_usd=round(cost_usd, 4),
                            error=None,
                        )
                        jobs[job_id]["progress"] = 100
                        jobs[job_id]["phase"] = (
                            "Panel rendering disabled (MANGA_GENERATE_PANELS=0); image API skipped."
                        )
                        jobs[job_id]["status"] = "completed"
                        jobs[job_id]["results"] = {
                            "chapter_number": chapter_num,
                            "chapter_title": plan.get("chapter_title", ""),
                            "total_panels": total_panels,
                            "total_pages": len(all_page_b64),
                            "cost_usd": round(cost_usd, 4),
                            "pages": all_page_b64,
                            "streaming": False,
                            "planned_only": True,
                            "render_stopped_mid_chapter": True,
                            "spatial_ledger_meta": spatial_ledger_meta,
                        }
                        if registry.get(chapter_key) == job_id:
                            registry.pop(chapter_key, None)
                        return

                    if not art_bytes:
                        continue

                    try:
                        _workflow_mark(jobs[job_id], "panel_save", "running", metrics=panel_metrics)
                        save_panel_artwork(
                            user_id, project_id, chapter_num,
                            panel_spec["panel_id"], art_bytes,
                        )
                        _workflow_mark(jobs[job_id], "panel_save", "done", metrics=panel_metrics)
                    except Exception as save_err:
                        _workflow_mark(jobs[job_id], "panel_save", "failed", metrics=panel_metrics)
                        print(f"[manga_router] Failed to save panel artwork: {save_err}")
                    cost_usd += cost_per

                    # Continuity check (non-fatal)
                    is_important = panel_spec.get("layout_importance") in ("splash", "wide")
                    if should_check(global_panel - 1, tier, is_important):
                        try:
                            _workflow_mark(jobs[job_id], "continuity_check", "running", metrics=panel_metrics)
                            check = await check_panel_continuity(
                                panel_bytes=art_bytes, panel=panel_spec,
                                bible=bible, openai_api_key=openai_key,
                                run_check=True,
                            )
                            if not check["consistent"] and check.get("prompt_corrections"):
                                append_corrections(user_id, project_id, check["prompt_corrections"])
                                corrections = load_corrections(user_id, project_id)
                            _workflow_mark(
                                jobs[job_id],
                                "continuity_check",
                                "done",
                                metrics={**panel_metrics, "consistent": bool(check.get("consistent"))},
                            )
                        except Exception as cont_err:
                            _workflow_mark(jobs[job_id], "continuity_check", "failed", metrics=panel_metrics)
                            print(f"[manga_router] Continuity check failed (non-fatal): {cont_err}")
                    else:
                        _workflow_mark(jobs[job_id], "continuity_check", "skipped", metrics=panel_metrics)

                    page_artwork.append({"spec": panel_spec, "artwork_bytes": art_bytes})
                    jobs[job_id]["done_panels"] = global_panel
                    jobs[job_id]["progress"] = 12 + int(83 * global_panel / total_panels)

                # ── Composite this page (non-fatal) ──────────────────────
                jobs[job_id]["phase"] = f"Compositing page {page_idx+1}/{total_pages}…"
                _workflow_mark(
                    jobs[job_id],
                    "page_compose",
                    "running",
                    metrics={"page": page_idx + 1, "total_pages": total_pages, "panels_on_page": len(page_artwork)},
                )
                if _cancel_requested(jobs, job_id):
                    raise asyncio.CancelledError("Job cancelled before page composition")
                if not page_artwork:
                    print(f"[manga_router] Page {page_idx+1} has no panels, skipping")
                    continue
                try:
                    page_bytes = compose_manga_page(page_artwork, style)
                    _workflow_mark(
                        jobs[job_id],
                        "page_compose",
                        "done",
                        metrics={"page": page_idx + 1, "total_pages": total_pages},
                    )
                    _workflow_mark(
                        jobs[job_id],
                        "lettering",
                        "done",
                        metrics={
                            "page": page_idx + 1,
                            "windows": sum(len((p.get("spec") or {}).get("dialog") or []) + (1 if (p.get("spec") or {}).get("caption") else 0) for p in page_artwork),
                            **lettering_qa,
                        },
                    )
                except Exception as comp_err:
                    _workflow_mark(jobs[job_id], "page_compose", "failed", metrics={"page": page_idx + 1})
                    print(f"[manga_router] Page composition failed: {comp_err}")
                    continue
                try:
                    _workflow_mark(jobs[job_id], "page_save", "running", metrics={"page": page_idx + 1})
                    save_page(user_id, project_id, chapter_num, page_idx + 1, page_bytes)
                    _workflow_mark(jobs[job_id], "page_save", "done", metrics={"page": page_idx + 1})
                except Exception as save_err:
                    _workflow_mark(jobs[job_id], "page_save", "failed", metrics={"page": page_idx + 1})
                    print(f"[manga_router] Page save failed (non-fatal): {save_err}")

                page_entry = {
                    "page_number": page_idx + 1,
                    "b64":         base64.b64encode(page_bytes).decode(),
                }
                all_page_b64.append(page_entry)
                jobs[job_id]["done_pages"] = page_idx + 1

                # ── Stream partial results so frontend can show this page ─
                jobs[job_id]["partial_results"] = {
                    "chapter_number": chapter_num,
                    "chapter_title":  plan.get("chapter_title", ""),
                    "total_panels":   total_panels,
                    "total_pages":    total_pages,
                    "done_panels":    global_panel,
                    "done_pages":     page_idx + 1,
                    "cost_usd":       round(cost_usd, 4),
                    "pages":          all_page_b64,
                    "streaming":      True,
                    "phase":          jobs[job_id].get("phase", ""),
                    "spatial_ledger_meta": spatial_ledger_meta,
                }
                _workflow_mark(
                    jobs[job_id],
                    "stream_results",
                    "done",
                    metrics={"done_pages": page_idx + 1, "total_pages": total_pages},
                )

            # ── Finalise ─────────────────────────────────────────────────
            _workflow_mark(jobs[job_id], "finalise", "running")
            update_chapter_status(
                user_id, project_id, chapter_idx, "completed",
                total_pages=len(all_page_b64),
                generated_panels=total_panels,
                cost_usd=round(cost_usd, 4),
                pages=[{"page_number": p["page_number"]} for p in all_page_b64],
                spatial_ledger_meta=spatial_ledger_meta,
            )
            clear_corrections(user_id, project_id)

            jobs[job_id]["status"]   = "completed"
            jobs[job_id]["progress"] = 100
            jobs[job_id]["results"]  = {
                "chapter_number": chapter_num,
                "chapter_title":  plan.get("chapter_title", ""),
                "total_panels":   total_panels,
                "total_pages":    len(all_page_b64),
                "cost_usd":       round(cost_usd, 4),
                "pages":          all_page_b64,
                "streaming":      False,
                "spatial_ledger_meta": spatial_ledger_meta,
            }
            _workflow_mark(
                jobs[job_id],
                "finalise",
                "done",
                metrics={"pages": len(all_page_b64), "panels": total_panels, "cost_usd": round(cost_usd, 4)},
            )
            if registry.get(chapter_key) == job_id:
                registry.pop(chapter_key, None)

        except asyncio.CancelledError as e:
            jobs[job_id]["status"] = "cancelled"
            jobs[job_id]["phase"] = str(e)
            jobs[job_id]["results"] = {
                "chapter_number": chapter_num,
                "chapter_title": plan.get("chapter_title", ""),
                "total_panels": total_panels,
                "total_pages": len(all_page_b64),
                "cost_usd": round(cost_usd, 4),
                "pages": all_page_b64,
                "streaming": False,
                "cancelled": True,
            }
            if registry.get(chapter_key) == job_id:
                registry.pop(chapter_key, None)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            print(f"[manga_router] Chapter generation failed:\n{tb}")

            # Save partial results so progress isn't lost
            partial = None
            try:
                if all_page_b64:
                    partial = {
                        "chapter_number": chapter_num,
                        "chapter_title":  plan.get("chapter_title", ""),
                        "total_panels":   total_panels,
                        "total_pages":    len(all_page_b64),
                        "cost_usd":       round(cost_usd, 4),
                        "pages":          all_page_b64,
                        "streaming":      False,
                        "partial":        True,
                        "error":          str(e),
                    }
                    update_chapter_status(
                        user_id, project_id, chapter_idx, "partial",
                        total_pages=len(all_page_b64),
                        generated_panels=len(all_page_b64) * 6,
                        cost_usd=round(cost_usd, 4),
                        pages=[{"page_number": p["page_number"]} for p in all_page_b64],
                        error=f"Failed after {len(all_page_b64)} pages: {str(e)[:200]}",
                    )
            except Exception:
                pass

            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"]  = tb
            # Include partial results so frontend can show completed pages
            if partial:
                jobs[job_id]["results"] = partial
                print(f"[manga_router] Saved {len(all_page_b64)} partial pages")
            try:
                if not partial:
                    from manga_utils.manga_project_store import update_chapter_status as _ucs
                    _ucs(user_id, project_id, chapter_idx, "failed", error=str(e))
            except Exception:
                pass
            if registry.get(chapter_key) == job_id:
                registry.pop(chapter_key, None)

    asyncio.create_task(_run())
    return {"job_id": job_id}


@router.post("/preview_chapter/{user_id}/{project_id}/{chapter_idx}")
async def preview_manga_chapter(
    user_id: str,
    project_id: str,
    chapter_idx: int,
    pages: int = Query(3, ge=1, le=12),
    start_page: int = Query(1, ge=1),
    use_cached_plan: bool = Query(False),
    planning_profile: str | None = Query(None),
    planning_budget_usd: float | None = Query(None, ge=0),
):
    """
    Cheap storyboard preview for planning QA.

    It runs the same chapter planning path, then renders local schematic panels
    and composites the normal word windows. No image-generation API is called,
    and chapter completion/cost state is left untouched.
    """
    import uuid as _uuid

    job_id = str(_uuid.uuid4())
    jobs = _get_jobs()
    chapter_key = f"preview:{user_id}:{project_id}:{chapter_idx}"
    registry = _ensure_manga_job_registry(jobs)
    old_job_id = registry.get(chapter_key)
    if old_job_id and old_job_id in jobs and jobs[old_job_id].get("status") in {"queued", "running"}:
        jobs[old_job_id]["cancel_requested"] = True
        jobs[old_job_id]["status"] = "cancelling"
        jobs[old_job_id]["phase"] = "Cancellation requested by new preview"

    jobs[job_id] = {
        "status": "queued",
        "progress": 0,
        "results": None,
        "error": None,
        "partial_results": None,
        "cancel_requested": False,
        "preview_mode": "storyboard",
        "user_id": user_id,
        "project_id": project_id,
        "chapter_idx": chapter_idx,
    }
    _init_manga_workflow(jobs[job_id])
    _workflow_mark(jobs[job_id], "start", "running", metrics={"job_id": job_id[:8], "preview": True})
    registry[chapter_key] = job_id

    async def _run():
        all_page_b64: list[dict] = []
        chapter_num = 0
        plan: dict = {}
        total_panels = 0
        style = "manga"
        try:
            from manga_utils.manga_project_store import (
                PROJECTS_ROOT,
                load_character_bible,
                load_chapter_text,
                load_project,
            )
            from manga_agents.manga_planner import plan_manga
            from manga_agents.page_compositor import group_panels_into_pages
            from manga_agents.storyboard_preview import compose_storyboard_pages

            openai_key, _ = _get_api_keys()
            if not openai_key and not use_cached_plan:
                raise RuntimeError("OPENAI_API_KEY not configured; cached-plan preview is still available.")
            if planning_profile:
                os.environ["MANGA_PLANNING_PROFILE"] = planning_profile
                os.environ["MANGA_PLANNING_PROFILE_FORCE"] = "1"
            if planning_budget_usd is not None:
                os.environ["MANGA_PLANNING_BUDGET_USD"] = str(planning_budget_usd)

            jobs[job_id]["status"] = "running"
            jobs[job_id]["progress"] = 4
            jobs[job_id]["phase"] = "Starting storyboard preview..."
            _workflow_mark(jobs[job_id], "start", "done")
            _workflow_mark(jobs[job_id], "load_context", "running")

            project = load_project(user_id, project_id)
            if not project:
                raise RuntimeError("Project not found.")
            if chapter_idx >= project["total_chapters"]:
                raise RuntimeError(f"Chapter index {chapter_idx} out of range.")

            ch_meta = project["chapters"][chapter_idx]
            chapter_num = ch_meta["chapter_number"]
            style = project.get("style", "manga")
            tier = project.get("tier", "standard")
            bible = load_character_bible(user_id, project_id)
            chapter_text = load_chapter_text(user_id, project_id, chapter_num)
            adjacent_chapter_texts = []
            if chapter_idx > 0:
                try:
                    prev_num = project["chapters"][chapter_idx - 1]["chapter_number"]
                    adjacent_chapter_texts.append(load_chapter_text(user_id, project_id, prev_num))
                except Exception:
                    pass
            if chapter_idx + 1 < project["total_chapters"]:
                try:
                    next_num = project["chapters"][chapter_idx + 1]["chapter_number"]
                    adjacent_chapter_texts.append(load_chapter_text(user_id, project_id, next_num))
                except Exception:
                    pass
            _workflow_mark(
                jobs[job_id],
                "load_context",
                "done",
                metrics={
                    "chapter": chapter_num,
                    "words": len(chapter_text.split()),
                    "style": style,
                    "tier": tier,
                    "preview_pages": pages,
                },
            )
            _workflow_mark(
                jobs[job_id],
                "character_assets",
                "done",
                metrics={"characters": len((bible or {}).get("characters") or {})},
            )
            from manga_agents.planning_profile import get_profile
            planning_profile_meta = get_profile(os.getenv("MANGA_PLANNING_PROFILE"), tier=tier)
            _workflow_mark(
                jobs[job_id],
                "provider_router",
                "done",
                metrics={
                    "planning_profile": planning_profile_meta.name,
                    "macro_model": planning_profile_meta.macro_model,
                    "specialist_model": planning_profile_meta.specialist_model,
                    "budget_cap_usd": os.getenv("MANGA_PLANNING_BUDGET_USD") or "uncapped",
                },
            )

            if _cancel_requested(jobs, job_id):
                raise asyncio.CancelledError("Preview cancelled before planning")

            jobs[job_id]["progress"] = 8
            spatial_ledger_meta = ch_meta.get("spatial_ledger_meta")
            if use_cached_plan and ch_meta.get("panels"):
                jobs[job_id]["phase"] = "Loading cached panel plan..."
                panels = list(ch_meta.get("panels") or [])
                plan = {
                    "chapter_title": ch_meta.get("title") or f"Chapter {chapter_num}",
                    "panels": panels,
                    "target_panels": ch_meta.get("planned_panels") or len(panels),
                    "spatial_ledger_meta": spatial_ledger_meta,
                }
                for node_id in (
                    "plan_cache",
                    "chapter_comprehension",
                    "sentence_units",
                    "spatial_ledger",
                    "panel_compile",
                    "dialogue_attribution",
                    "panel_context",
                    "risk_scorer",
                    "planning_specialists",
                    "deterministic_repairs",
                ):
                    _workflow_mark(
                        jobs[job_id],
                        node_id,
                        "skipped",
                        metrics={"reason": "cached_plan"},
                        detail="Using cached panel plan for quick preview.",
                    )
            else:
                jobs[job_id]["phase"] = f"Planning chapter {chapter_num} for storyboard preview..."
                _workflow_mark(jobs[job_id], "chapter_comprehension", "running")

                def _planner_workflow(node_id: str, status: str, metrics: dict | None = None, detail: str | None = None):
                    _workflow_mark(jobs[job_id], node_id, status, metrics=metrics, detail=detail)

                plan = await plan_manga(
                    text=chapter_text,
                    title=project["title"],
                    chapter_number=chapter_num,
                    style=style,
                    tier=tier,
                    openai_api_key=openai_key,
                    book_language=project.get("book_language", "en"),
                    bible=bible,
                    adjacent_chapter_texts=adjacent_chapter_texts,
                    workflow_callback=_planner_workflow,
                )
                panels = plan.get("panels", [])
                spatial_ledger_meta = plan.get("spatial_ledger_meta")

            if _cancel_requested(jobs, job_id):
                raise asyncio.CancelledError("Preview cancelled after planning")

            panels = plan.get("panels", [])
            try:
                from manga_agents.manga_planner import (
                    _drop_frontmatter_quote_windows,
                    validate_and_repair_panels_deterministically,
                )

                panels = validate_and_repair_panels_deterministically(panels, chapter_text, bible)
                panels = _drop_frontmatter_quote_windows(panels, chapter_text, bible)
                plan["panels"] = panels
            except Exception as repair_exc:
                print(f"[manga_router] cached preview deterministic repair skipped: {repair_exc}")
            try:
                from manga_agents.chronology_guard import enforce_panel_chronology
                from manga_agents.visual_state_ledger import apply_visual_state_ledger
                from manga_agents.impact_event_guard import apply_impact_event_guard
                from manga_agents.scene_object_ledger import apply_scene_object_ledger
                from manga_agents.cast_presence_guard import apply_cast_presence_guard
                from manga_agents.location_persistence_guard import apply_location_persistence_guard
                panels, chronology_meta = enforce_panel_chronology(panels, source_text=chapter_text)
                plan["panels"] = panels
                plan["chronology_guard_meta"] = chronology_meta
                _workflow_mark(
                    jobs[job_id],
                    "chronology_guard",
                    "done" if chronology_meta.get("enabled") else "skipped",
                    metrics={
                        "inversions_before": chronology_meta.get("inversions_before"),
                        "inversions_after": chronology_meta.get("inversions_after"),
                        "moved_panels": chronology_meta.get("moved_panels"),
                        "max_index_shift": chronology_meta.get("max_index_shift"),
                        "unknown_source_offsets": chronology_meta.get("unknown_source_offsets"),
                        "source_realigned_count": chronology_meta.get("source_realigned_count"),
                        "preview": True,
                    },
                )
                panels, visual_state_meta = apply_visual_state_ledger(panels, chapter_text, bible)
                panels, impact_event_meta = apply_impact_event_guard(panels, chapter_text, bible)
                panels, scene_object_meta = apply_scene_object_ledger(panels, chapter_text, bible)
                panels, cast_presence_meta = apply_cast_presence_guard(panels, chapter_text, bible)
                panels, location_persistence_meta = apply_location_persistence_guard(panels, chapter_text, bible)
                panels, late_visual_state_meta = apply_visual_state_ledger(panels, chapter_text, bible)
                plan["panels"] = panels
                plan["visual_state_ledger_meta"] = visual_state_meta
                plan["late_visual_state_ledger_meta"] = late_visual_state_meta
                plan["impact_event_guard_meta"] = impact_event_meta
                plan["scene_object_ledger_meta"] = scene_object_meta
                plan["cast_presence_guard_meta"] = cast_presence_meta
                plan["location_persistence_guard_meta"] = location_persistence_meta
                _workflow_mark(
                    jobs[job_id],
                    "visual_state_ledger",
                    "done",
                    metrics={
                        "forms_started": visual_state_meta.get("forms_started"),
                        "forms_carried": visual_state_meta.get("forms_carried"),
                        "injuries_started": visual_state_meta.get("injuries_started"),
                        "injuries_carried": visual_state_meta.get("injuries_carried"),
                        "states_cleared": visual_state_meta.get("states_cleared"),
                        "late_forms_carried": late_visual_state_meta.get("forms_carried"),
                        "late_injuries_carried": late_visual_state_meta.get("injuries_carried"),
                        "mega_events_detected": impact_event_meta.get("mega_events_detected"),
                        "impact_target_locks": impact_event_meta.get("target_locks_applied"),
                        "violent_events_detected": impact_event_meta.get("violent_events_detected"),
                        "violent_event_locks": impact_event_meta.get("violent_event_locks_applied"),
                        "preview": True,
                    },
                )
                _workflow_mark(
                    jobs[job_id],
                    "scene_object_ledger",
                    "done",
                    metrics={
                        "object_locks_started": scene_object_meta.get("object_locks_started"),
                        "object_locks_carried": scene_object_meta.get("object_locks_carried"),
                        "preview": True,
                    },
                )
                _workflow_mark(
                    jobs[job_id],
                    "cast_presence_guard",
                    "done",
                    metrics={
                        "nonphysical_refs_removed": cast_presence_meta.get("nonphysical_references_removed"),
                        "offscreen_companions_pruned": cast_presence_meta.get("offscreen_companions_pruned"),
                        "preview": True,
                    },
                )
                _workflow_mark(
                    jobs[job_id],
                    "location_persistence_guard",
                    "done",
                    metrics={
                        "ungrounded_location_jumps_repaired": location_persistence_meta.get("ungrounded_location_jumps_repaired"),
                        "missing_locations_inherited": location_persistence_meta.get("missing_locations_inherited"),
                        "repaired_panels": location_persistence_meta.get("repaired_panels"),
                        "preview": True,
                    },
                )
            except Exception as chronology_exc:
                print(f"[manga_router] preview chronology guard skipped: {chronology_exc}")
            total_panels = len(panels)
            _workflow_mark(
                jobs[job_id],
                "deterministic_repairs",
                "done",
                metrics={"actual_panels": total_panels, "preview": True},
            )
            from manga_agents.cinematic_director import apply_cinematic_direction
            _workflow_mark(jobs[job_id], "cinematic_director", "running", metrics={"preview": True})
            panels, cinematic_meta = apply_cinematic_direction(panels)
            plan["panels"] = panels
            _workflow_mark(
                jobs[job_id],
                "cinematic_director",
                "done",
                metrics={**cinematic_meta, "preview": True},
            )

            _workflow_mark(jobs[job_id], "page_grouping", "running")
            from manga_agents.visual_state_ledger import apply_visual_state_ledger
            panels, window_visual_state_meta = apply_visual_state_ledger(panels, chapter_text, bible)
            plan["panels"] = panels
            page_groups = group_panels_into_pages(panels, style)
            chapter_total_pages = len(page_groups)
            from manga_agents.planning_windows import (
                annotate_window_panels,
                flatten_page_infos,
                slice_page_groups_for_window,
            )
            window_infos, selected_infos, rolling_window_meta = slice_page_groups_for_window(
                page_groups,
                start_page=start_page,
                page_count=pages,
            )
            rolling_window_counts = annotate_window_panels(window_infos, selected_infos, rolling_window_meta)
            selected_groups = [group for _, group in selected_infos]
            start_idx = int(rolling_window_meta.get("target_start_page") or start_page) - 1 if page_groups else 0
            plan["rolling_plan_window_meta"] = rolling_window_meta
            _workflow_mark(
                jobs[job_id],
                "rolling_plan_window",
                "done" if rolling_window_meta.get("enabled") else "skipped",
                metrics={
                    **rolling_window_meta,
                    **rolling_window_counts,
                    "audit_panel_count": len(flatten_page_infos(window_infos)),
                    "window_visual_forms_carried": window_visual_state_meta.get("forms_carried"),
                    "window_visual_injuries_carried": window_visual_state_meta.get("injuries_carried"),
                    "preview": True,
                },
            )
            selected_panels = sum(len(group) for group in selected_groups)
            _workflow_mark(
                jobs[job_id],
                "page_grouping",
                "done",
                metrics={
                    "chapter_pages": chapter_total_pages,
                    "preview_pages": len(selected_groups),
                    "preview_panels": selected_panels,
                },
            )
            shapes = {}
            for group in selected_groups:
                for p in group:
                    shp = p.get("_layout_slot_shape") or "rect"
                    shapes[shp] = shapes.get(shp, 0) + 1
            _workflow_mark(
                jobs[job_id],
                "geometry_director",
                "done",
                metrics={"slot_shapes": shapes, "preview": True},
            )
            from manga_agents.sfx_engine import infer_sfx_for_panel, sfx_mode
            _workflow_mark(
                jobs[job_id],
                "sfx_planner",
                "done",
                metrics={
                    "mode": sfx_mode(),
                    "sfx_panels": sum(len(infer_sfx_for_panel(p)) for group in selected_groups for p in group),
                    "preview": True,
                },
            )

            jobs[job_id]["total_panels"] = selected_panels
            jobs[job_id]["total_pages"] = len(selected_groups)
            jobs[job_id]["done_panels"] = 0
            jobs[job_id]["done_pages"] = 0
            jobs[job_id]["progress"] = 45
            jobs[job_id]["phase"] = "Rendering local storyboard panels..."
            for node_id in ("prompt_build", "reference_select", "image_render", "panel_save"):
                _workflow_mark(
                    jobs[job_id],
                    node_id,
                    "skipped",
                    metrics={"reason": "storyboard_preview"},
                    detail="Storyboarding uses local schematic artwork; image API and reference uploads are skipped.",
                )

            _workflow_mark(jobs[job_id], "continuity_check", "running", metrics={"panels": selected_panels})
            rendered_pages, audit = compose_storyboard_pages(
                selected_groups,
                source_text=chapter_text,
                bible=bible,
                style=style,
                page_offset=start_idx,
            )
            _workflow_mark(
                jobs[job_id],
                "continuity_check",
                "done",
                metrics={
                    "qa_issues": (audit.get("summary") or {}).get("issues", 0),
                    "dialogue_issues": (audit.get("summary") or {}).get("dialogue_issues", 0),
                    "fight_issues": (audit.get("summary") or {}).get("fight_issues", 0),
                },
                detail="Preview QA checks speaker attribution, scene isolation, environment jumps, and dynamic staging.",
            )

            preview_dir = PROJECTS_ROOT / user_id / project_id / "previews"
            preview_dir.mkdir(parents=True, exist_ok=True)

            for idx, page in enumerate(rendered_pages, start=1):
                if _cancel_requested(jobs, job_id):
                    raise asyncio.CancelledError("Preview cancelled during composition")
                page_number = int(page["page_number"])
                jobs[job_id]["phase"] = f"Compositing preview page {idx}/{len(rendered_pages)}..."
                _workflow_mark(jobs[job_id], "page_compose", "running", metrics={"page": page_number})
                page_bytes = page["bytes"]
                _workflow_mark(jobs[job_id], "page_compose", "done", metrics={"page": page_number})
                _workflow_mark(
                    jobs[job_id],
                    "lettering",
                    "done",
                    metrics={
                        "page": page_number,
                        "panels": len(page.get("panel_ids") or []),
                    },
                    detail="Normal bubble/caption compositor applied to storyboard panels.",
                )
                _workflow_mark(jobs[job_id], "page_save", "running", metrics={"page": page_number})
                name = f"ch{chapter_num:02d}_preview_page_{page_number:03d}.jpg"
                out_path = preview_dir / name
                out_path.write_bytes(page_bytes)
                _workflow_mark(jobs[job_id], "page_save", "done", metrics={"page": page_number})

                entry = {
                    "page_number": page_number,
                    "b64": base64.b64encode(page_bytes).decode(),
                    "path": str(out_path.relative_to(PROJECTS_ROOT)).replace("\\", "/"),
                    "panel_ids": page.get("panel_ids") or [],
                    "issues": page.get("issues") or [],
                    "issue_count": page.get("issue_count") or 0,
                }
                all_page_b64.append(entry)
                jobs[job_id]["done_panels"] = sum(len(p.get("panel_ids") or []) for p in all_page_b64)
                jobs[job_id]["done_pages"] = len(all_page_b64)
                jobs[job_id]["progress"] = 50 + int(45 * len(all_page_b64) / max(1, len(rendered_pages)))
                jobs[job_id]["partial_results"] = {
                    "chapter_number": chapter_num,
                    "chapter_title": plan.get("chapter_title", ""),
                    "total_panels": selected_panels,
                    "chapter_total_panels": total_panels,
                    "total_pages": len(rendered_pages),
                    "chapter_total_pages": chapter_total_pages,
                    "done_panels": jobs[job_id]["done_panels"],
                    "done_pages": len(all_page_b64),
                    "cost_usd": 0.0,
                    "pages": all_page_b64,
                    "streaming": True,
                    "preview_mode": "storyboard",
                    "qa_summary": audit.get("summary") or {},
                    "qa_issues": audit.get("issues_by_panel") or {},
                    "phase": jobs[job_id].get("phase", ""),
                    "spatial_ledger_meta": spatial_ledger_meta,
                }
                _workflow_mark(
                    jobs[job_id],
                    "stream_results",
                    "done",
                    metrics={"done_pages": len(all_page_b64), "total_pages": len(rendered_pages)},
                )

            _workflow_mark(jobs[job_id], "finalise", "running")
            jobs[job_id]["status"] = "completed"
            jobs[job_id]["progress"] = 100
            jobs[job_id]["phase"] = "Storyboard preview complete."
            jobs[job_id]["results"] = {
                "chapter_number": chapter_num,
                "chapter_title": plan.get("chapter_title", ""),
                "total_panels": selected_panels,
                "chapter_total_panels": total_panels,
                "total_pages": len(all_page_b64),
                "chapter_total_pages": chapter_total_pages,
                "cost_usd": 0.0,
                "pages": all_page_b64,
                "streaming": False,
                "preview_mode": "storyboard",
                "planned_only": False,
                "page_range": {"start_page": start_idx + 1, "pages": len(all_page_b64)},
                "qa_summary": audit.get("summary") or {},
                "qa_issues": audit.get("issues_by_panel") or {},
                "spatial_ledger_meta": spatial_ledger_meta,
            }
            _workflow_mark(
                jobs[job_id],
                "finalise",
                "done",
                metrics={
                    "pages": len(all_page_b64),
                    "panels": selected_panels,
                    "cost_usd": 0.0,
                    "qa_issues": (audit.get("summary") or {}).get("issues", 0),
                },
            )
            if registry.get(chapter_key) == job_id:
                registry.pop(chapter_key, None)
        except asyncio.CancelledError as e:
            jobs[job_id]["status"] = "cancelled"
            jobs[job_id]["phase"] = str(e)
            jobs[job_id]["results"] = {
                "chapter_number": chapter_num,
                "chapter_title": plan.get("chapter_title", ""),
                "total_panels": total_panels,
                "total_pages": len(all_page_b64),
                "cost_usd": 0.0,
                "pages": all_page_b64,
                "streaming": False,
                "cancelled": True,
                "preview_mode": "storyboard",
            }
            if registry.get(chapter_key) == job_id:
                registry.pop(chapter_key, None)
        except Exception as e:
            import traceback

            tb = traceback.format_exc()
            print(f"[manga_router] Storyboard preview failed:\n{tb}")
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = tb
            if all_page_b64:
                jobs[job_id]["results"] = {
                    "chapter_number": chapter_num,
                    "chapter_title": plan.get("chapter_title", ""),
                    "total_panels": total_panels,
                    "total_pages": len(all_page_b64),
                    "cost_usd": 0.0,
                    "pages": all_page_b64,
                    "streaming": False,
                    "partial": True,
                    "preview_mode": "storyboard",
                    "error": str(e),
                }
            if registry.get(chapter_key) == job_id:
                registry.pop(chapter_key, None)

    asyncio.create_task(_run())
    return {"job_id": job_id, "preview_mode": "storyboard"}


@router.post("/cancel_job/{job_id}")
async def cancel_manga_job(job_id: str):
    jobs = _get_jobs()
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job.get("status") in {"completed", "failed", "cancelled"}:
        return {"job_id": job_id, "status": job.get("status"), "cancel_requested": False}
    job["cancel_requested"] = True
    job["status"] = "cancelling"
    job["phase"] = "Cancellation requested"
    return {"job_id": job_id, "status": "cancelling", "cancel_requested": True}


def _clamp_norm_rect(rect: dict | None, fallback: dict) -> dict:
    source = rect if isinstance(rect, dict) else fallback
    try:
        x = float(source.get("x", source.get("left", fallback["x"])))
        y = float(source.get("y", source.get("top", fallback["y"])))
        w = float(source.get("w", source.get("width", fallback["w"])))
        h = float(source.get("h", source.get("height", fallback["h"])))
    except (TypeError, ValueError):
        return dict(fallback)
    x = max(0.0, min(0.98, x))
    y = max(0.0, min(0.98, y))
    w = max(0.02, min(1.0 - x, w))
    h = max(0.02, min(1.0 - y, h))
    return {"x": x, "y": y, "w": w, "h": h}


def _override_box(override: dict | None, key: str, fallback: dict) -> dict:
    if not isinstance(override, dict):
        return dict(fallback)
    if isinstance(override.get(key), dict):
        return _clamp_norm_rect(override.get(key), fallback)
    if isinstance(override.get("box"), dict):
        return _clamp_norm_rect(override.get("box"), fallback)
    return _clamp_norm_rect(override, fallback)


def _layout_override_for_panel(layout_overrides: dict | None, panel_id: str) -> dict:
    if not isinstance(layout_overrides, dict):
        return {}
    panels = layout_overrides.get("panels") if isinstance(layout_overrides.get("panels"), dict) else {}
    item = panels.get(str(panel_id)) if isinstance(panels, dict) else {}
    return item if isinstance(item, dict) else {}


def _lettering_slot_from_panel(panel: dict, layout_overrides: dict | None = None) -> dict:
    from manga_agents.page_compositor import MANGA_PAGE_H, MANGA_PAGE_W

    rect = panel.get("_layout_slot_rect_frac")
    panel_id = str(panel.get("panel_id") or "")
    layout_override = _layout_override_for_panel(layout_overrides, panel_id)
    if layout_override:
        box = _override_box(layout_override, "box", {
            "x": rect[0] if isinstance(rect, (list, tuple)) and len(rect) == 4 else 0.0,
            "y": rect[1] if isinstance(rect, (list, tuple)) and len(rect) == 4 else 0.0,
            "w": rect[2] if isinstance(rect, (list, tuple)) and len(rect) == 4 else 1.0,
            "h": rect[3] if isinstance(rect, (list, tuple)) and len(rect) == 4 else 1.0,
        })
        rect = [box["x"], box["y"], box["w"], box["h"]]
    if isinstance(rect, (list, tuple)) and len(rect) == 4:
        try:
            xf, yf, wf, hf = (float(v) for v in rect)
            gutter_x = 3 / MANGA_PAGE_W
            gutter_y = 3 / MANGA_PAGE_H
            return {
                "x": max(0.0, xf + gutter_x),
                "y": max(0.0, yf + gutter_y),
                "w": max(0.02, wf - gutter_x * 2),
                "h": max(0.02, hf - gutter_y * 2),
            }
        except (TypeError, ValueError):
            pass
    return {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}


def _lettering_items_for_panel(panel: dict, overrides: dict | None = None) -> list[dict]:
    from manga_agents.sfx_engine import infer_sfx_for_panel, normalize_sfx_items, visible_sfx_text, sfx_mode

    panel_id = str(panel.get("panel_id") or "")
    panel_overrides = {}
    if isinstance(overrides, dict):
        panel_overrides = ((overrides.get("panels") or {}).get(panel_id) or {}) if isinstance(overrides.get("panels"), dict) else {}
    items: list[dict] = []
    caption = str(panel.get("caption") or "").strip()
    if caption:
        ov = panel_overrides.get("caption") if isinstance(panel_overrides.get("caption"), dict) else {}
        rect = _override_box(ov, "box", {"x": 0.04, "y": 0.02, "w": 0.68, "h": 0.16})
        items.append({
            "kind": "caption",
            "index": None,
            "panel_id": panel_id,
            "text": ov.get("text", caption) if isinstance(ov, dict) else caption,
            "hidden": bool(ov.get("hidden", False)) if isinstance(ov, dict) else False,
            "rect": rect,
            "box": rect,
        })
    dialogs = panel.get("dialog") or []
    dialog_ov = panel_overrides.get("dialog") or panel_overrides.get("dialogs") or []
    if not isinstance(dialog_ov, list):
        dialog_ov = []
    for idx, d in enumerate(dialogs):
        text = str((d or {}).get("text") or "").strip()
        if not text:
            continue
        ov = next((x for x in dialog_ov if isinstance(x, dict) and int(x.get("index", -1)) == idx), {})
        default_x = 0.05 if idx % 2 == 0 else 0.54
        default_y = 0.58 if idx < 2 else 0.74
        rect = _override_box(ov, "bubble", {"x": default_x, "y": default_y, "w": 0.40, "h": 0.18})
        default_tail = {
            "targetX": max(0.04, min(0.96, default_x + 0.20)),
            "targetY": max(0.04, min(0.96, default_y - 0.14)),
            "hidden": False,
        }
        tail_src = ov.get("tail") if isinstance(ov, dict) and isinstance(ov.get("tail"), dict) else {}
        tail = {
            "targetX": float(tail_src.get("targetX", tail_src.get("x", default_tail["targetX"]))) if isinstance(tail_src, dict) else default_tail["targetX"],
            "targetY": float(tail_src.get("targetY", tail_src.get("y", default_tail["targetY"]))) if isinstance(tail_src, dict) else default_tail["targetY"],
            "hidden": bool(tail_src.get("hidden", False)) if isinstance(tail_src, dict) else False,
        }
        tail["targetX"] = max(0.0, min(1.0, tail["targetX"]))
        tail["targetY"] = max(0.0, min(1.0, tail["targetY"]))
        tail["x"] = tail["targetX"]
        tail["y"] = tail["targetY"]
        items.append({
            "kind": "dialog",
            "index": idx,
            "panel_id": panel_id,
            "speaker": (d or {}).get("character") or (d or {}).get("speaker") or "",
            "dialog_type": (d or {}).get("type") or "speech",
            "text": ov.get("text", text) if isinstance(ov, dict) else text,
            "hidden": bool(ov.get("hidden", False)) if isinstance(ov, dict) else False,
            "rect": rect,
            "bubble": rect,
            "tail": tail,
        })
    mode = sfx_mode()
    if mode != "off":
        sfx_ov = panel_overrides.get("sfx") or []
        if not isinstance(sfx_ov, list):
            sfx_ov = []
        for idx, sfx in enumerate(normalize_sfx_items(infer_sfx_for_panel(panel))):
            text = visible_sfx_text(sfx, mode)
            if not text:
                continue
            ov = next((x for x in sfx_ov if isinstance(x, dict) and int(x.get("index", -1)) == idx), {})
            placement = str(sfx.get("placement") or "center").lower()
            defaults = {
                "center": (0.50, 0.48),
                "impact": (0.54, 0.50),
                "upper": (0.54, 0.24),
                "side": (0.24, 0.48),
                "lower": (0.54, 0.72),
            }
            dx, dy = defaults.get(placement, defaults["center"])
            rect = _override_box(ov, "box", {"x": dx - 0.12, "y": dy - 0.06, "w": 0.24, "h": 0.12})
            items.append({
                "kind": "sfx",
                "index": idx,
                "panel_id": panel_id,
                "text": ov.get("text", text) if isinstance(ov, dict) else text,
                "hidden": bool(ov.get("hidden", False)) if isinstance(ov, dict) else False,
                "rect": rect,
                "box": rect,
                "rotation": ov.get("rotation", sfx.get("rotation")) if isinstance(ov, dict) else sfx.get("rotation"),
                "scale": ov.get("scale", sfx.get("scale")) if isinstance(ov, dict) else sfx.get("scale"),
            })
    return items


def _panel_review_spec(panel: dict) -> dict:
    payload = panel.get("lettering_payload") if isinstance(panel.get("lettering_payload"), dict) else {}
    contract = panel.get("panel_contract") if isinstance(panel.get("panel_contract"), dict) else {}
    narrative = panel.get("narrative_contract") if isinstance(panel.get("narrative_contract"), dict) else {}
    return {
        "panel_id": panel.get("panel_id"),
        "visible_cast": payload.get("visible_cast") or contract.get("visible_cast") or narrative.get("visible_cast") or panel.get("characters_present") or [],
        "forbidden_cast": payload.get("forbidden_cast") or contract.get("forbidden_cast") or narrative.get("forbidden_cast") or [],
        "action": contract.get("primary_action") or panel.get("action") or "",
        "setting": panel.get("setting") or "",
        "shot_type": panel.get("shot_type") or "",
        "camera_angle": panel.get("camera_angle") or "",
        "camera_distance": panel.get("camera_distance") or "",
        "motion_type": panel.get("motion_type") or "",
        "layout_importance": panel.get("layout_importance") or "",
        "time_of_day": panel.get("time_of_day_lock") or "",
        "dialogue_owner_summary": payload.get("dialogue_owner_summary") or "",
        "narrator_caption": payload.get("narrator_caption") or panel.get("caption") or "",
        "source_excerpt": (panel.get("_source_excerpt") or panel.get("source_text") or "")[:420],
    }


def _find_panel_page(page_groups: list[list[dict]], panel_id: str) -> tuple[int, dict] | None:
    for page_idx, group in enumerate(page_groups, start=1):
        for panel in group:
            if str(panel.get("panel_id") or "") == panel_id:
                return page_idx, panel
    return None


def _merge_panel_override_dict(current: dict, incoming: dict, *, merge: bool) -> dict:
    if not isinstance(incoming, dict):
        return current if isinstance(current, dict) else {"version": 1, "panels": {}}
    if not merge:
        out = dict(incoming)
        out.setdefault("version", 1)
        out.setdefault("panels", {})
        return out
    out = dict(current) if isinstance(current, dict) else {"version": 1, "panels": {}}
    out.setdefault("version", 1)
    panels = dict(out.get("panels") or {})
    for panel_id, value in (incoming.get("panels") or {}).items():
        panels[str(panel_id)] = value
    out["panels"] = panels
    return out


def _page_filter_from_payload(payload: dict, max_pages: int) -> set[int]:
    raw = payload.get("pages")
    if not isinstance(raw, list):
        return set(range(1, max_pages + 1))
    out: set[int] = set()
    for value in raw:
        try:
            page_no = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= page_no <= max_pages:
            out.add(page_no)
    return out


def _safe_read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _panel_list_from_json(data) -> list[dict]:
    if isinstance(data, list):
        return [p for p in data if isinstance(p, dict)]
    if isinstance(data, dict):
        for key in ("panels", "planned_panels", "chapter_panels"):
            value = data.get(key)
            if isinstance(value, list):
                return [p for p in value if isinstance(p, dict)]
    return []


def _page_no_from_artifact(path: Path) -> int | None:
    stem = path.stem
    if "_" not in stem:
        return None
    try:
        return int(stem.rsplit("_", 1)[-1])
    except ValueError:
        return None


def _chapter_editor_external_artifacts(
    chapter_number: int,
    current_panel_ids: set[str] | None = None,
) -> dict:
    """Find newer local workflow artifacts produced by canary/range runs.

    The normal app path should save generated assets in the project folder.
    During iterative local tests, however, the newest rendered pages can live in
    tmp_workflow_*_live folders. This helper lets the editor prefer those newer
    assets without hard-coding a story title or project id.
    """
    current_panel_ids = {str(x) for x in (current_panel_ids or set()) if x}
    candidates: list[dict] = []
    prefix = f"ch{chapter_number:02d}_p"
    for folder in ROOT.glob("tmp_workflow*_live"):
        if not folder.is_dir():
            continue
        planned_path = folder / "planned_panels.json"
        planned_panels = _panel_list_from_json(_safe_read_json(planned_path)) if planned_path.exists() else []
        planned_ids = {str(panel.get("panel_id") or "") for panel in planned_panels if panel.get("panel_id")}
        if current_panel_ids:
            overlap = planned_ids & current_panel_ids
            if len(overlap) < min(5, max(1, len(current_panel_ids) // 10)):
                continue
        elif planned_ids and not any(pid.startswith(prefix) for pid in planned_ids):
            continue
        pages_dir = folder / "pages"
        panels_dir = folder / "panels"
        if not pages_dir.exists() and not panels_dir.exists():
            continue
        newest = max(
            [
                planned_path.stat().st_mtime if planned_path.exists() else 0,
                pages_dir.stat().st_mtime if pages_dir.exists() else 0,
                panels_dir.stat().st_mtime if panels_dir.exists() else 0,
            ]
        )
        candidates.append({
            "folder": folder,
            "planned_path": planned_path if planned_panels else None,
            "planned_panels": planned_panels,
            "mtime": newest,
        })
    if not candidates:
        return {}

    page_files: dict[int, Path] = {}
    panel_files: dict[str, Path] = {}
    for item in candidates:
        folder = item["folder"]
        for path in (folder / "pages").glob("page_*.jpg"):
            page_no = _page_no_from_artifact(path)
            if not page_no:
                continue
            current = page_files.get(page_no)
            if not current or path.stat().st_mtime >= current.stat().st_mtime:
                page_files[page_no] = path
        for ext in ("*.png", "*.jpg", "*.jpeg"):
            for path in (folder / "panels").glob(ext):
                panel_id = path.stem
                if not panel_id.startswith(prefix):
                    continue
                current = panel_files.get(panel_id)
                if not current or path.stat().st_mtime >= current.stat().st_mtime:
                    panel_files[panel_id] = path

    plan_candidates = [item for item in candidates if item.get("planned_panels")]
    latest_plan = max(plan_candidates, key=lambda x: x["mtime"]) if plan_candidates else None
    newest_asset_time = max(
        [item["mtime"] for item in candidates]
        + [p.stat().st_mtime for p in page_files.values()]
        + [p.stat().st_mtime for p in panel_files.values()]
    )
    return {
        "planned_panels": latest_plan.get("planned_panels") if latest_plan else [],
        "planned_path": str(latest_plan.get("planned_path")) if latest_plan and latest_plan.get("planned_path") else "",
        "page_files": page_files,
        "panel_files": panel_files,
        "folders": [str(item["folder"]) for item in sorted(candidates, key=lambda x: x["mtime"], reverse=True)],
        "mtime": newest_asset_time,
    }


def _read_external_artifact(path: Path | None) -> bytes:
    if not path:
        return b""
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _external_artifacts_for_project_chapter(user_id: str, project_id: str, chapter_idx: int) -> tuple[dict, int]:
    from manga_utils.manga_project_store import load_project

    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if chapter_idx < 0 or chapter_idx >= len(project.get("chapters", [])):
        raise HTTPException(404, "Chapter not found")
    chapter = project["chapters"][chapter_idx]
    chapter_number = int(chapter.get("chapter_number") or chapter_idx + 1)
    panels = list(chapter.get("panels") or [])
    project_panel_ids = {str(panel.get("panel_id") or "") for panel in panels if panel.get("panel_id")}
    project_dir = ROOT / "manga_projects" / user_id / project_id
    project_plan_mtime = 0.0
    try:
        project_plan_mtime = (project_dir / "project.json").stat().st_mtime
    except OSError:
        pass
    external = _chapter_editor_external_artifacts(chapter_number, project_panel_ids)
    if not (
        bool(external.get("page_files"))
        and bool(external.get("planned_panels"))
        and float(external.get("mtime") or 0) > project_plan_mtime + 1
    ):
        external = {}
    return external, chapter_number


def _final_editor_payload(user_id: str, project_id: str, chapter_idx: int) -> dict:
    from manga_utils.manga_project_store import (
        load_layout_overrides,
        load_lettering_overrides,
        load_page,
        load_panel_artwork,
        load_project,
    )
    from manga_agents.page_compositor import (
        MANGA_PAGE_H,
        MANGA_PAGE_W,
        apply_layout_overrides_to_page_groups,
        group_panels_into_pages,
    )

    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if chapter_idx < 0 or chapter_idx >= len(project.get("chapters", [])):
        raise HTTPException(404, "Chapter not found")
    chapter = project["chapters"][chapter_idx]
    chapter_number = int(chapter.get("chapter_number") or chapter_idx + 1)
    panels = list(chapter.get("panels") or [])
    if not panels:
        raise HTTPException(400, "No cached panel plan is available for this chapter yet.")
    project_panel_ids = {str(panel.get("panel_id") or "") for panel in panels if panel.get("panel_id")}
    project_dir = ROOT / "manga_projects" / user_id / project_id
    project_plan_mtime = 0.0
    try:
        project_plan_mtime = (project_dir / "project.json").stat().st_mtime
    except OSError:
        pass
    external = _chapter_editor_external_artifacts(chapter_number, project_panel_ids)
    use_external = (
        bool(external.get("page_files"))
        and bool(external.get("planned_panels"))
        and float(external.get("mtime") or 0) > project_plan_mtime + 1
    )
    if use_external and external.get("planned_panels"):
        panels = list(external["planned_panels"])
    project_panel_ids = {str(panel.get("panel_id") or "") for panel in panels if panel.get("panel_id")}
    project_dir = ROOT / "manga_projects" / user_id / project_id
    project_plan_mtime = 0.0
    try:
        project_plan_mtime = (project_dir / "project.json").stat().st_mtime
    except OSError:
        pass
    external = _chapter_editor_external_artifacts(chapter_number, project_panel_ids)
    use_external = (
        bool(external.get("page_files"))
        and bool(external.get("planned_panels"))
        and float(external.get("mtime") or 0) > project_plan_mtime + 1
    )
    if use_external and external.get("planned_panels"):
        panels = list(external["planned_panels"])

    lettering_overrides = load_lettering_overrides(user_id, project_id, chapter_number)
    layout_overrides = load_layout_overrides(user_id, project_id, chapter_number)
    page_groups = group_panels_into_pages(panels, project.get("style", "manga"))
    page_groups = apply_layout_overrides_to_page_groups(page_groups, layout_overrides)
    pages: list[dict] = []
    warnings: list[str] = []
    if use_external:
        warnings.append(
            "Loaded the newest local generated chapter assets instead of the older saved project pages."
        )
    for page_idx, group in enumerate(page_groups, start=1):
        page_bytes = _read_external_artifact((external.get("page_files") or {}).get(page_idx)) if use_external else b""
        if not page_bytes:
            page_bytes = load_page(user_id, project_id, chapter_number, page_idx)
        if not page_bytes:
            continue
        raw_art_by_panel: dict[str, bytes] = {}
        missing_raw: list[str] = []
        for panel in group:
            panel_id = str(panel.get("panel_id") or "")
            art = _read_external_artifact((external.get("panel_files") or {}).get(panel_id)) if use_external else b""
            if not art:
                art = load_panel_artwork(user_id, project_id, panel_id)
            if art:
                raw_art_by_panel[panel_id] = art
            else:
                missing_raw.append(panel_id)
        panels_meta = []
        for panel in group:
            panel_id = str(panel.get("panel_id") or "")
            raw_art = raw_art_by_panel.get(panel_id)
            panels_meta.append({
                "panel_id": panel.get("panel_id"),
                "slot": _lettering_slot_from_panel(panel, layout_overrides),
                "shape": panel.get("_layout_slot_shape") or "rect",
                "items": _lettering_items_for_panel(panel, lettering_overrides),
                "spec": _panel_review_spec(panel),
                "missing_raw_art": panel_id in missing_raw,
                "art_b64": None,
                "art_url": f"/api/manga/chapter_editor/{user_id}/{project_id}/{chapter_idx}/panel_art/{panel_id}" if raw_art else "",
                "art_mime": "image/png" if raw_art and raw_art.startswith(b"\x89PNG") else "image/jpeg",
            })
        if missing_raw:
            warnings.append(
                f"Page {page_idx} can be viewed but cannot be recomposed until raw artwork is restored for: "
                + ", ".join(missing_raw[:6])
            )
        pages.append({
            "page_number": page_idx,
            "b64": base64.b64encode(page_bytes).decode(),
            "panels": panels_meta,
            "missing_raw_art": missing_raw,
        })
    if not pages:
        warnings.append("No generated final pages available for this chapter. Use preview only for storyboard checks or generate pages first.")

    return {
        "version": 2,
        "mode": "final_editor",
        "page_size": {"w": MANGA_PAGE_W, "h": MANGA_PAGE_H},
        "chapter_number": chapter_number,
        "chapter_title": chapter.get("title") or f"Chapter {chapter_number}",
        "total_panels": len(panels),
        "total_pages": len(pages),
        "chapter_total_pages": len(page_groups),
        "lettering_overrides": lettering_overrides,
        "overrides": lettering_overrides,
        "layout_overrides": layout_overrides,
        "pages": pages,
        "warnings": warnings,
        "final_pages_available": len(pages),
        "render_source": {
            "kind": "latest_local_artifact" if use_external else "project_store",
            "planned_path": external.get("planned_path", "") if use_external else "",
            "folders": external.get("folders", [])[:6] if use_external else [],
        },
    }


def _save_chapter_editor_payload(
    user_id: str,
    project_id: str,
    chapter_idx: int,
    payload: dict,
) -> dict:
    from manga_utils.manga_project_store import (
        load_layout_overrides,
        load_lettering_overrides,
        load_panel_artwork,
        load_project,
        save_layout_overrides,
        save_lettering_overrides,
        save_page,
    )
    from manga_agents.page_compositor import (
        apply_layout_overrides_to_page_groups,
        compose_manga_page,
        group_panels_into_pages,
    )

    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if chapter_idx < 0 or chapter_idx >= len(project.get("chapters", [])):
        raise HTTPException(404, "Chapter not found")
    chapter = project["chapters"][chapter_idx]
    chapter_number = int(chapter.get("chapter_number") or chapter_idx + 1)
    panels = list(chapter.get("panels") or [])
    if not panels:
        raise HTTPException(400, "No cached panel plan is available for this chapter yet.")

    merge = bool(payload.get("merge", True))
    current_lettering = load_lettering_overrides(user_id, project_id, chapter_number)
    incoming_lettering = payload.get("lettering_overrides")
    if not isinstance(incoming_lettering, dict):
        incoming_lettering = payload.get("overrides") if isinstance(payload.get("overrides"), dict) else None
    next_lettering = current_lettering
    if isinstance(incoming_lettering, dict):
        next_lettering = _merge_panel_override_dict(current_lettering, incoming_lettering, merge=merge)

    current_layout = load_layout_overrides(user_id, project_id, chapter_number)
    incoming_layout = payload.get("layout_overrides") if isinstance(payload.get("layout_overrides"), dict) else None
    next_layout = current_layout
    if isinstance(incoming_layout, dict):
        next_layout = _merge_panel_override_dict(current_layout, incoming_layout, merge=merge)

    page_groups = group_panels_into_pages(panels, project.get("style", "manga"))
    page_groups = apply_layout_overrides_to_page_groups(page_groups, next_layout)
    page_filter = _page_filter_from_payload(payload, len(page_groups))
    if not page_filter:
        raise HTTPException(400, "No valid pages were selected for recomposition.")

    composed_pages: list[tuple[int, bytes]] = []
    warnings: list[str] = []
    for page_idx, group in enumerate(page_groups, start=1):
        if page_idx not in page_filter:
            continue
        page_artwork = []
        missing: list[str] = []
        for panel in group:
            panel_id = str(panel.get("panel_id") or "")
            art = _read_external_artifact((external.get("panel_files") or {}).get(panel_id)) if use_external else b""
            if not art:
                art = load_panel_artwork(user_id, project_id, panel_id)
            if not art:
                missing.append(panel_id)
                continue
            page_artwork.append({"spec": panel, "artwork_bytes": art})
        if missing:
            raise HTTPException(
                400,
                "Cannot recompose page; missing raw artwork for panels: " + ", ".join(missing[:8]),
            )
        if not page_artwork:
            raise HTTPException(400, f"Cannot recompose page {page_idx}; no raw panel artwork found.")
        page_bytes = compose_manga_page(
            page_artwork,
            project.get("style", "manga"),
            lettering_overrides=next_lettering,
            layout_overrides=next_layout,
        )
        composed_pages.append((page_idx, page_bytes))

    if not composed_pages:
        raise HTTPException(400, "No final page was recomposed; save was not applied to a visible page.")

    saved_lettering = current_lettering
    if isinstance(incoming_lettering, dict):
        saved_lettering = save_lettering_overrides(user_id, project_id, chapter_number, next_lettering)
    saved_layout = current_layout
    if isinstance(incoming_layout, dict):
        saved_layout = save_layout_overrides(user_id, project_id, chapter_number, next_layout)

    recomposed: list[dict] = []
    for page_idx, page_bytes in composed_pages:
        save_page(user_id, project_id, chapter_number, page_idx, page_bytes)
        recomposed.append({
            "page_number": page_idx,
            "b64": base64.b64encode(page_bytes).decode(),
        })

    return {
        "saved": True,
        "chapter_number": chapter_number,
        "overrides": saved_lettering,
        "lettering_overrides": saved_lettering,
        "layout_overrides": saved_layout,
        "recomposed_pages": recomposed,
        "warnings": warnings,
    }


@router.get("/chapter_editor/{user_id}/{project_id}/{chapter_idx}")
async def get_manga_chapter_editor(user_id: str, project_id: str, chapter_idx: int):
    return _final_editor_payload(user_id, project_id, chapter_idx)


@router.get("/chapter_editor/{user_id}/{project_id}/{chapter_idx}/panel_art/{panel_id}")
async def get_manga_chapter_editor_panel_art(user_id: str, project_id: str, chapter_idx: int, panel_id: str):
    from manga_utils.manga_project_store import load_panel_artwork

    external, _chapter_number = _external_artifacts_for_project_chapter(user_id, project_id, chapter_idx)
    art = _read_external_artifact((external.get("panel_files") or {}).get(str(panel_id))) if external else b""
    if not art:
        art = load_panel_artwork(user_id, project_id, str(panel_id))
    if not art:
        raise HTTPException(404, "Panel artwork not found")
    media_type = "image/png" if art.startswith(b"\x89PNG") else "image/jpeg"
    return Response(content=art, media_type=media_type)


@router.post("/chapter_editor/{user_id}/{project_id}/{chapter_idx}")
async def save_manga_chapter_editor(
    user_id: str,
    project_id: str,
    chapter_idx: int,
    payload: dict = Body(...),
):
    return _save_chapter_editor_payload(user_id, project_id, chapter_idx, payload)


@router.get("/panel_review/{user_id}/{project_id}/{chapter_idx}")
async def get_manga_panel_review(user_id: str, project_id: str, chapter_idx: int):
    from manga_utils.manga_project_store import (
        load_layout_overrides,
        load_page,
        load_panel_corrections,
        load_project,
    )
    from manga_agents.page_compositor import MANGA_PAGE_H, MANGA_PAGE_W, apply_layout_overrides_to_page_groups, group_panels_into_pages
    from manga_agents.panel_repair import ALLOWED_ERROR_TYPES

    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if chapter_idx < 0 or chapter_idx >= len(project.get("chapters", [])):
        raise HTTPException(404, "Chapter not found")
    chapter = project["chapters"][chapter_idx]
    chapter_number = int(chapter.get("chapter_number") or chapter_idx + 1)
    panels = list(chapter.get("panels") or [])
    if not panels:
        raise HTTPException(400, "No cached panel plan is available for this chapter yet.")

    layout_overrides = load_layout_overrides(user_id, project_id, chapter_number)
    page_groups = group_panels_into_pages(panels, project.get("style", "manga"))
    page_groups = apply_layout_overrides_to_page_groups(page_groups, layout_overrides)
    corrections = load_panel_corrections(user_id, project_id, chapter_number)
    history_by_panel = corrections.get("panels") if isinstance(corrections.get("panels"), dict) else {}
    pages: list[dict] = []
    for page_idx, group in enumerate(page_groups, start=1):
        page_bytes = load_page(user_id, project_id, chapter_number, page_idx)
        pages.append({
            "page_number": page_idx,
            "b64": base64.b64encode(page_bytes).decode() if page_bytes else None,
            "panels": [
                {
                    "panel_id": panel.get("panel_id"),
                    "slot": _lettering_slot_from_panel(panel, layout_overrides),
                    "spec": _panel_review_spec(panel),
                    "correction_history": history_by_panel.get(str(panel.get("panel_id") or ""), []),
                }
                for panel in group
            ],
        })
    return {
        "version": 1,
        "page_size": {"w": MANGA_PAGE_W, "h": MANGA_PAGE_H},
        "chapter_number": chapter_number,
        "repair_options": [
            {"value": key, "label": label}
            for key, label in ALLOWED_ERROR_TYPES.items()
        ],
        "corrections": corrections,
        "pages": pages,
    }


@router.post("/panel_repair/{user_id}/{project_id}/{chapter_idx}")
async def repair_manga_panel(
    user_id: str,
    project_id: str,
    chapter_idx: int,
    payload: dict = Body(...),
):
    from manga_utils.manga_project_store import (
        append_panel_correction,
        load_character_bible,
        load_character_sheets,
        load_corrections,
        load_layout_overrides,
        load_lettering_overrides,
        load_location_sheets,
        load_panel_artwork,
        load_project,
        save_page,
        save_panel_artwork,
        save_project,
    )
    from manga_agents.page_compositor import apply_layout_overrides_to_page_groups, compose_manga_page, group_panels_into_pages
    from manga_agents.panel_director import (
        RendererPromptSafetyError,
        estimate_cost_per_panel,
        generate_panel_artwork,
    )
    from manga_agents.panel_repair import (
        apply_repair_contract_to_panel,
        build_panel_repair_contract,
        estimate_repair_cost_usd,
        validate_panel_repair_payload,
    )

    try:
        normalized = validate_panel_repair_payload(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if chapter_idx < 0 or chapter_idx >= len(project.get("chapters", [])):
        raise HTTPException(404, "Chapter not found")
    chapter = project["chapters"][chapter_idx]
    chapter_number = int(chapter.get("chapter_number") or chapter_idx + 1)
    panels = list(chapter.get("panels") or [])
    if not panels:
        raise HTTPException(400, "No cached panel plan is available for this chapter yet.")

    layout_overrides = load_layout_overrides(user_id, project_id, chapter_number)
    page_groups = group_panels_into_pages(panels, project.get("style", "manga"))
    page_groups = apply_layout_overrides_to_page_groups(page_groups, layout_overrides)
    found = _find_panel_page(page_groups, normalized["panel_id"])
    if not found:
        raise HTTPException(404, "Panel not found in this chapter.")
    page_number, panel = found

    repair_contract = build_panel_repair_contract(panel, normalized)
    repaired_panel = apply_repair_contract_to_panel(panel, repair_contract)
    bible = load_character_bible(user_id, project_id)
    char_sheets = load_character_sheets(user_id, project_id)
    loc_sheets = load_location_sheets(user_id, project_id)
    corrections = load_corrections(user_id, project_id)
    openai_key, replicate_key = _get_api_keys()
    if not openai_key:
        raise HTTPException(500, "OPENAI_API_KEY not configured.")

    quality = normalized.get("renderer_quality") or "default"
    old_quality = os.environ.get("MANGA_IMAGE_QUALITY")
    old_generate = os.environ.get("MANGA_GENERATE_PANELS")
    try:
        if quality != "default":
            os.environ["MANGA_IMAGE_QUALITY"] = quality
        os.environ["MANGA_GENERATE_PANELS"] = "1"
        art_bytes = await generate_panel_artwork(
            panel=repaired_panel,
            bible=bible,
            style=project.get("style", "manga"),
            tier=project.get("tier", "budget"),
            openai_api_key=openai_key,
            replicate_token=replicate_key,
            corrections_buffer=corrections,
            color_mode=project.get("color_mode", "color"),
            character_sheets=char_sheets,
            location_sheets=loc_sheets,
        )
    except RendererPromptSafetyError as exc:
        raise HTTPException(400, f"Renderer safety blocked this repair prompt: {str(exc)[:500]}") from exc
    finally:
        if old_quality is None:
            os.environ.pop("MANGA_IMAGE_QUALITY", None)
        else:
            os.environ["MANGA_IMAGE_QUALITY"] = old_quality
        if old_generate is None:
            os.environ.pop("MANGA_GENERATE_PANELS", None)
        else:
            os.environ["MANGA_GENERATE_PANELS"] = old_generate

    if not art_bytes:
        raise HTTPException(500, "Panel repair renderer returned no artwork.")

    save_panel_artwork(user_id, project_id, chapter_number, normalized["panel_id"], art_bytes)
    estimated_cost = estimate_repair_cost_usd(
        quality,
        fallback_cost=estimate_cost_per_panel(project.get("tier", "budget"), os.environ.get("MANGA_IMAGE_MODEL")),
    )
    correction_record = {
        **repair_contract,
        "estimated_cost_usd": estimated_cost,
        "page_number": page_number,
    }
    saved_corrections = append_panel_correction(
        user_id,
        project_id,
        chapter_number,
        normalized["panel_id"],
        correction_record,
    )

    target_group = page_groups[page_number - 1]
    overrides = load_lettering_overrides(user_id, project_id, chapter_number)
    page_artwork: list[dict] = []
    missing: list[str] = []
    for spec in target_group:
        panel_id = str(spec.get("panel_id") or "")
        art = art_bytes if panel_id == normalized["panel_id"] else load_panel_artwork(user_id, project_id, panel_id)
        if not art:
            missing.append(panel_id)
            continue
        page_artwork.append({"spec": spec, "artwork_bytes": art})
    if missing:
        raise HTTPException(400, "Cannot recompose page; missing raw artwork for panels: " + ", ".join(missing[:6]))

    page_bytes = compose_manga_page(
        page_artwork,
        project.get("style", "manga"),
        lettering_overrides=overrides,
        layout_overrides=layout_overrides,
    )
    save_page(user_id, project_id, chapter_number, page_number, page_bytes)

    try:
        chapter["repair_cost_usd"] = round(float(chapter.get("repair_cost_usd") or 0.0) + estimated_cost, 4)
        project["cost_spent_usd"] = round(float(project.get("cost_spent_usd") or 0.0) + estimated_cost, 4)
        save_project(user_id, project_id, project)
    except Exception:
        pass

    return {
        "repaired": True,
        "chapter_number": chapter_number,
        "panel_id": normalized["panel_id"],
        "page_number": page_number,
        "b64": base64.b64encode(page_bytes).decode(),
        "estimated_cost_usd": round(estimated_cost, 4),
        "correction": correction_record,
        "corrections": saved_corrections,
    }


@router.get("/lettering/{user_id}/{project_id}/{chapter_idx}")
async def get_manga_lettering_overrides(user_id: str, project_id: str, chapter_idx: int):
    return _final_editor_payload(user_id, project_id, chapter_idx)


@router.post("/lettering/{user_id}/{project_id}/{chapter_idx}")
async def save_manga_lettering_overrides(
    user_id: str,
    project_id: str,
    chapter_idx: int,
    payload: dict = Body(...),
):
    return _save_chapter_editor_payload(user_id, project_id, chapter_idx, payload)


# ── Read endpoints (unchanged) ───────────────────────────────────────────────

@router.get("/project/{user_id}/{project_id}")
async def get_manga_project(user_id: str, project_id: str):
    from manga_utils.manga_project_store import load_project, load_character_bible
    project = load_project(user_id, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    bible = load_character_bible(user_id, project_id)
    project["character_bible"] = bible
    return project

@router.get("/projects/{user_id}")
async def list_manga_projects(user_id: str):
    from manga_utils.manga_project_store import list_user_projects
    return list_user_projects(user_id)

@router.delete("/project/{user_id}/{project_id}")
async def delete_manga_project(user_id: str, project_id: str):
    from manga_utils.manga_project_store import delete_project
    delete_project(user_id, project_id)
    return {"deleted": True}
