"""
Pyxel Oracle — Manga Router
v3 — Per-page streaming: plans whole chapter, renders + outputs page by page.
     4 styles: manga | manhwa | comic_book | childrens_book
     B&W mode: color_mode = "color" | "bw"
     Image renderer routed by PanelDirector; OpenAI defaults plus explicit
     Replicate FLUX.2/Seedream experiments.
"""

import asyncio
import base64
import os
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

router = APIRouter(prefix="/api/manga", tags=["manga"])

VALID_STYLES = {"manga", "manhwa", "comic_book", "childrens_book"}

def _get_jobs():
    import api as _api
    return _api.jobs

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
        from manga_agents.character_bible  import (
            build_character_bible, generate_character_sheets,
            build_location_bible,
        )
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

        # Phase 3a: locations are extracted in parallel and merged into the
        # same bible. One extra ~$0.05 GPT-4o call per project.
        try:
            loc_bible = await build_location_bible(text, title, tier, openai_key)
            if loc_bible.get("locations"):
                bible["locations"] = loc_bible["locations"]
                print(f"[manga] Location bible: {len(bible['locations'])} locations.")
        except Exception as e:
            print(f"[manga] Location bible build failed (non-fatal): {e}")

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

        # Temporarily mark requested characters as "active" for sheet gen
        original_presence = {}
        for name in characters:
            if name in bible.get("characters", {}):
                original_presence[name] = bible["characters"][name].get("presence", "active")
                bible["characters"][name]["presence"] = "active"

        sheets = await generate_character_sheets(bible, style, openai_key)

        # Restore original presence
        for name, presence in original_presence.items():
            if name in bible.get("characters", {}):
                bible["characters"][name]["presence"] = presence

        for char_name, img_bytes in sheets.items():
            if char_name in characters:
                save_character_sheet(user_id, project_id, char_name, img_bytes)

        return {
            "status": "generated",
            "sheets_created": [n for n in characters if n in sheets],
            "sheets_failed": [n for n in characters if n not in sheets],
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
):
    """
    Plans whole chapter, then renders PAGE BY PAGE.
    After each page is composited, job.results.pages is updated
    so the frontend can show pages as they arrive.
    """
    import uuid as _uuid
    job_id = str(_uuid.uuid4())
    jobs   = _get_jobs()
    jobs[job_id] = {
        "status": "queued", "progress": 0,
        "results": None, "error": None,
        "partial_results": None,
    }

    async def _run():
        # Pre-initialize for partial save on failure
        all_page_b64  = []
        cost_usd      = 0.0
        chapter_num   = 0
        total_panels  = 0
        chapter_title = ""
        style         = "manga"
        global_panel  = 0

        try:
            from manga_utils.manga_project_store import (
                load_project, load_character_bible, load_chapter_text,
                clear_corrections,
                update_chapter_status, save_panel_artwork, save_page,
                load_character_sheets, load_location_sheets,
            )
            from manga_agents.manga_planner import (
                parse_text_to_clauses,
                apply_movement_intent_transition_gate,
                apply_local_continuity_window_to_clauses,
            )
            from manga_agents.manga_pipeline import MangaPipeline, GeneratedPanel
            from manga_agents.panel_geometry  import PageSpec
            from manga_agents.page_compositor import compose_manga_page
            from manga_agents.panel_director  import estimate_cost_per_panel

            openai_key, _ = _get_api_keys()
            if not openai_key:
                raise RuntimeError("OPENAI_API_KEY not configured.")

            jobs[job_id]["status"]   = "running"
            jobs[job_id]["progress"] = 5

            project = load_project(user_id, project_id)
            if not project:
                raise RuntimeError("Project not found.")
            if chapter_idx >= project["total_chapters"]:
                raise RuntimeError(f"Chapter index {chapter_idx} out of range.")

            ch_meta       = project["chapters"][chapter_idx]
            chapter_num   = ch_meta["chapter_number"]
            chapter_title = ch_meta.get("title", f"Chapter {chapter_num}")
            style         = project["style"]
            tier          = project["tier"]
            color_mode    = project.get("color_mode", "color")
            bible         = load_character_bible(user_id, project_id)
            char_sheets   = load_character_sheets(user_id, project_id)
            loc_sheets    = load_location_sheets(user_id, project_id)
            chapter_text  = load_chapter_text(user_id, project_id, chapter_num)

            # Phase 3a: lazy-generate location reference sheets the first time
            # a chapter runs, so projects created before locations existed in
            # the bible (or with empty location_sheets dir) get backdrops too.
            try:
                loc_meta = (bible.get("locations") or {})
                missing = [n for n, m in loc_meta.items()
                           if (m or {}).get("presence", "active") != "mentioned"
                           and n not in loc_sheets]
                if missing:
                    from manga_agents.character_bible import generate_location_sheets
                    from manga_utils.manga_project_store import save_location_sheet
                    print(f"[manga_router] Generating {len(missing)} missing location sheets…")
                    fresh = await generate_location_sheets(
                        bible, style, openai_key, only_names=set(missing),
                    )
                    for ln, lb in fresh.items():
                        try:
                            save_location_sheet(user_id, project_id, ln, lb)
                        except Exception as e:
                            print(f"[manga_router] Failed to save loc sheet {ln}: {e}")
                    loc_sheets = load_location_sheets(user_id, project_id)
            except Exception as e:
                print(f"[manga_router] Location-sheet pre-pass skipped: {e}")

            # ── Step 1: Parse text → clauses ──────────────────────────────
            update_chapter_status(user_id, project_id, chapter_idx, "planning")
            jobs[job_id]["progress"] = 6
            jobs[job_id]["phase"]    = f"Parsing chapter {chapter_num} into clauses…"

            clauses = parse_text_to_clauses(
                source_text=chapter_text,
                bible=bible,
            )
            # Apply movement-intent gate + continuity window (critical for
            # correct relocation tracking)
            try:
                clauses = apply_movement_intent_transition_gate(clauses)
            except Exception:
                pass
            try:
                clauses = apply_local_continuity_window_to_clauses(clauses)
            except Exception:
                pass

            total_panels = len(clauses)   # rough estimate pre-expansion

            update_chapter_status(
                user_id, project_id, chapter_idx, "generating",
                planned_panels=total_panels,
                title=chapter_title,
            )

            jobs[job_id]["progress"]     = 10
            jobs[job_id]["total_panels"] = total_panels
            jobs[job_id]["total_pages"]  = max(1, total_panels // 6)
            jobs[job_id]["done_panels"]  = 0
            jobs[job_id]["done_pages"]   = 0

            cost_per = estimate_cost_per_panel(tier)

            # ── Step 2: Build pipeline with streaming callbacks ────────────
            global_panel = 0

            def on_panel_done(gp: GeneratedPanel) -> None:
                nonlocal global_panel, cost_usd
                global_panel += 1
                if not gp.is_placeholder and gp.artwork_bytes:
                    cost_usd += cost_per
                    try:
                        save_panel_artwork(
                            user_id, project_id, chapter_num,
                            gp.panel_id, gp.artwork_bytes,
                        )
                    except Exception as e:
                        print(f"[manga_router] Panel save failed: {e}")
                estimated_total = jobs[job_id].get("total_panels", max(global_panel, 1))
                jobs[job_id]["done_panels"] = global_panel
                jobs[job_id]["progress"]    = 10 + int(80 * global_panel / max(estimated_total, 1))
                jobs[job_id]["phase"]       = (
                    f"Panel {global_panel} — "
                    f"{gp.panel_spec.get('action', '')[:40]}"
                )

            def on_page_done(page: PageSpec, pidx: int) -> None:
                # Composite page → save → stream
                panel_arts = [
                    {"spec": spec, "artwork_bytes": spec.get("_artwork_bytes")}
                    for spec in page.panel_specs
                    if spec.get("_artwork_bytes")
                ]
                if not panel_arts:
                    return
                try:
                    page_bytes = compose_manga_page(panel_arts, style)
                except Exception as e:
                    print(f"[manga_router] Page {pidx+1} composition failed: {e}")
                    return
                try:
                    save_page(user_id, project_id, chapter_num, pidx + 1, page_bytes)
                except Exception as e:
                    print(f"[manga_router] Page save failed (non-fatal): {e}")

                entry = {
                    "page_number": pidx + 1,
                    "b64":         base64.b64encode(page_bytes).decode(),
                }
                all_page_b64.append(entry)
                jobs[job_id]["done_pages"]     = pidx + 1
                jobs[job_id]["partial_results"] = {
                    "chapter_number": chapter_num,
                    "chapter_title":  chapter_title,
                    "total_panels":   total_panels,
                    "total_pages":    jobs[job_id].get("total_pages", 1),
                    "done_panels":    global_panel,
                    "done_pages":     pidx + 1,
                    "cost_usd":       round(cost_usd, 4),
                    "pages":          all_page_b64,
                    "streaming":      True,
                    "phase":          jobs[job_id].get("phase", ""),
                }

            def on_phase(msg: str) -> None:
                jobs[job_id]["phase"] = msg

            pipeline = MangaPipeline(
                bible            = bible,
                openai_api_key   = openai_key,
                style            = style,
                tier             = tier,
                color_mode       = color_mode,
                character_sheets = char_sheets,
                location_sheets  = loc_sheets,
                on_panel_done    = on_panel_done,
                on_page_done     = on_page_done,
                on_phase         = on_phase,
            )

            # ── Step 3: Generate — pipeline handles WorldState, emotion,
            #            fight choreography, layout diversity, continuity ─
            jobs[job_id]["phase"] = f"Generating chapter {chapter_num} panels…"
            pages = await pipeline.generate_chapter(clauses, chapter_number=chapter_num)

            total_panels = global_panel  # update with actual expanded count
            jobs[job_id]["total_panels"] = total_panels

            # ── Finalise ──────────────────────────────────────────────────
            update_chapter_status(
                user_id, project_id, chapter_idx, "completed",
                total_pages=len(all_page_b64),
                generated_panels=total_panels,
                cost_usd=round(cost_usd, 4),
                pages=[{"page_number": p["page_number"]} for p in all_page_b64],
            )
            clear_corrections(user_id, project_id)

            jobs[job_id]["status"]   = "completed"
            jobs[job_id]["progress"] = 100
            jobs[job_id]["results"]  = {
                "chapter_number": chapter_num,
                "chapter_title":  chapter_title,
                "total_panels":   total_panels,
                "total_pages":    len(all_page_b64),
                "cost_usd":       round(cost_usd, 4),
                "pages":          all_page_b64,
                "streaming":      False,
            }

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
                        "chapter_title":  chapter_title,
                        "total_panels":   total_panels,
                        "total_pages":    len(all_page_b64),
                        "cost_usd":       round(cost_usd, 4),
                        "pages":          all_page_b64,
                        "streaming":      False,
                        "partial":        True,
                        "error":          str(e),
                    }
                    from manga_utils.manga_project_store import update_chapter_status as _ucs2
                    _ucs2(
                        user_id, project_id, chapter_idx, "partial",
                        total_pages=len(all_page_b64),
                        generated_panels=global_panel,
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

    asyncio.create_task(_run())
    return {"job_id": job_id}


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
