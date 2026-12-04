"""
Pyxel Oracle — Manga Project Store
Handles all persistence for manga/manhwa generation projects.
Mirrors the structure of book_project_store.py so the codebase stays consistent.

Directory layout:
  manga_projects/
    {user_id}/
      {project_id}/
        project.json          ← full project state
        character_bible.json  ← locked visual descriptions
        book_chunks/
          chapter_001.txt
          chapter_002.txt
        panels/
          ch01_p001.jpg       ← raw artwork (no bubbles)
        pages/
          ch01_page_001.jpg   ← composited final page
        memory/
          corrections.json    ← continuity corrections buffer
"""

import json
import shutil
from pathlib import Path
from datetime import datetime
from typing import Optional
import uuid

PROJECTS_ROOT = Path(__file__).parent.parent / "manga_projects"


def _user_dir(user_id: str) -> Path:
    d = PROJECTS_ROOT / user_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _project_dir(user_id: str, project_id: str) -> Path:
    d = _user_dir(user_id) / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── Project lifecycle ──────────────────────────────────────────────────────────

def create_project(
    user_id: str,
    title: str,
    book_text: str,
    chapters: list[dict],
    style: str,
    tier: str,
    cost_estimate: float,
    color_mode: str = "color",
) -> dict:
    """
    Create a new manga project. Saves chapter texts and initialises project.json.
    Each chapter has a list of panels which start as empty (filled after planning).
    """
    project_id = str(uuid.uuid4())[:8]
    pdir       = _project_dir(user_id, project_id)

    # Sub-directories
    (pdir / "book_chunks").mkdir(exist_ok=True)
    (pdir / "panels").mkdir(exist_ok=True)
    (pdir / "pages").mkdir(exist_ok=True)
    (pdir / "memory").mkdir(exist_ok=True)

    # Save chapter text files
    for ch in chapters:
        n    = ch["chapter_number"]
        path = pdir / "book_chunks" / f"chapter_{n:03d}.txt"
        path.write_text(ch["text"], encoding="utf-8")

    project = {
        "project_id":       project_id,
        "user_id":          user_id,
        "title":            title,
        "style":            style,            # manga | manhwa | comic_book | childrens_book
        "tier":             tier,
        "color_mode":       color_mode,       # color | bw
        "created_at":       datetime.utcnow().isoformat(),
        "updated_at":       datetime.utcnow().isoformat(),
        "status":           "ready",
        "cost_estimate_usd": cost_estimate,
        "cost_spent_usd":   0.0,
        "total_chapters":   len(chapters),
        "current_chapter":  0,
        "character_bible":  None,            # populated after bible build
        "chapters": [
            {
                "chapter_number":  ch["chapter_number"],
                "title":           ch.get("title", f"Chapter {ch['chapter_number']}"),
                "word_count":      ch.get("word_count", len(ch["text"].split())),
                "status":          "pending",
                # pending | planning | generating | compositing | completed | failed
                "planned_panels":  0,
                "generated_panels": 0,
                "total_pages":     0,
                "cost_usd":        0.0,
                "error":           None,
                "panels":          [],        # populated after planning step
                "pages":           [],        # [{page_number, path, b64}] after compositing
            }
            for ch in chapters
        ],
    }

    save_project(user_id, project_id, project)
    return project


def save_project(user_id: str, project_id: str, project: dict):
    """Atomically write project state (same pattern as book store)."""
    pdir = _project_dir(user_id, project_id)
    project["updated_at"] = datetime.utcnow().isoformat()
    tmp = pdir / "project.json.tmp"
    tmp.write_text(json.dumps(project, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(pdir / "project.json")


def load_project(user_id: str, project_id: str) -> Optional[dict]:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "project.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_user_projects(user_id: str) -> list:
    udir     = _user_dir(user_id)
    projects = []
    for ppath in udir.iterdir():
        state = ppath / "project.json"
        if state.exists():
            try:
                p = json.loads(state.read_text(encoding="utf-8"))
                completed = sum(
                    1 for ch in p["chapters"] if ch["status"] == "completed"
                )
                projects.append({
                    "project_id":       p["project_id"],
                    "title":            p["title"],
                    "style":            p["style"],
                    "tier":             p["tier"],
                    "status":           p["status"],
                    "total_chapters":   p["total_chapters"],
                    "completed_chapters": completed,
                    "cost_spent_usd":   p["cost_spent_usd"],
                    "cost_estimate_usd": p["cost_estimate_usd"],
                    "created_at":       p["created_at"],
                    "updated_at":       p["updated_at"],
                    "progress_pct":     int(completed / max(p["total_chapters"], 1) * 100),
                })
            except Exception:
                pass
    return sorted(projects, key=lambda x: x["updated_at"], reverse=True)


def delete_project(user_id: str, project_id: str):
    pdir = _project_dir(user_id, project_id)
    if pdir.exists():
        shutil.rmtree(pdir)


# ── Chapter & panel state management ──────────────────────────────────────────

def update_chapter_status(
    user_id: str, project_id: str, chapter_idx: int,
    status: str, **kwargs,
) -> dict:
    project = load_project(user_id, project_id)
    if not project:
        return {}
    ch = project["chapters"][chapter_idx]
    ch["status"] = status
    for k, v in kwargs.items():
        ch[k] = v
    if status == "completed":
        project["current_chapter"] = chapter_idx + 1
        project["cost_spent_usd"] += ch.get("cost_usd", 0.0)
    save_project(user_id, project_id, project)
    return project


def save_panel_artwork(
    user_id: str, project_id: str,
    chapter_number: int, panel_id: str,
    artwork_bytes: bytes,
) -> str:
    """Save raw panel artwork (pre-bubble) to disk. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    panels_dir = pdir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    # Sanitize panel_id for filesystem (no slashes, colons, etc.)
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in panel_id)
    path = panels_dir / f"{safe_id}.jpg"
    try:
        path.write_bytes(artwork_bytes)
    except OSError as e:
        print(f"[manga_project_store] Failed to save panel {panel_id}: {e}")
        return ""
    return str(path.relative_to(PROJECTS_ROOT))


def save_page(
    user_id: str, project_id: str,
    chapter_number: int, page_number: int,
    page_bytes: bytes,
) -> str:
    """Save a composited page image. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    pages_dir = pdir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    name = f"ch{chapter_number:02d}_page_{page_number:03d}.jpg"
    path = pages_dir / name
    try:
        path.write_bytes(page_bytes)
    except OSError as e:
        print(f"[manga_project_store] Failed to save page {page_number}: {e}")
        return ""
    return str(path.relative_to(PROJECTS_ROOT))


def load_panel_artwork(
    user_id: str,
    project_id: str,
    panel_id: str,
) -> bytes:
    """Load raw panel artwork saved before lettering/composition."""
    pdir = _project_dir(user_id, project_id)
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in panel_id)
    for ext in (".jpg", ".jpeg", ".png"):
        path = pdir / "panels" / f"{safe_id}{ext}"
        if path.exists():
            return path.read_bytes()
    return b""


def load_page(
    user_id: str,
    project_id: str,
    chapter_number: int,
    page_number: int,
) -> bytes:
    pdir = _project_dir(user_id, project_id)
    pages_dir = pdir / "pages"
    candidates = [
        pages_dir / f"ch{chapter_number:02d}_page_{page_number:03d}.jpg",
        pages_dir / f"ch{chapter_number:02d}_page_{page_number:02d}.jpg",
        pages_dir / f"page_{page_number:03d}.jpg",
        pages_dir / f"page_{page_number:02d}.jpg",
        pages_dir / f"page_{page_number}.jpg",
    ]
    for path in candidates:
        if path.exists():
            return path.read_bytes()
    return b""


def load_lettering_overrides(
    user_id: str,
    project_id: str,
    chapter_number: int,
) -> dict:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / f"ch{chapter_number:02d}_lettering_overrides.json"
    if not path.exists():
        return {"version": 1, "panels": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "panels": {}}
    if not isinstance(data, dict):
        return {"version": 1, "panels": {}}
    data.setdefault("version", 1)
    data.setdefault("panels", {})
    return data


def save_lettering_overrides(
    user_id: str,
    project_id: str,
    chapter_number: int,
    overrides: dict,
) -> dict:
    pdir = _project_dir(user_id, project_id)
    memory_dir = pdir / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    data = overrides if isinstance(overrides, dict) else {}
    data.setdefault("version", 1)
    data.setdefault("panels", {})
    path = memory_dir / f"ch{chapter_number:02d}_lettering_overrides.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return data


def load_layout_overrides(
    user_id: str,
    project_id: str,
    chapter_number: int,
) -> dict:
    """Load post-production panel/vignette slot overrides for a chapter."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / f"ch{chapter_number:02d}_layout_overrides.json"
    if not path.exists():
        return {"version": 1, "panels": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "panels": {}}
    if not isinstance(data, dict):
        return {"version": 1, "panels": {}}
    data.setdefault("version", 1)
    panels = data.get("panels")
    data["panels"] = panels if isinstance(panels, dict) else {}
    return data


def save_layout_overrides(
    user_id: str,
    project_id: str,
    chapter_number: int,
    overrides: dict,
) -> dict:
    """Persist post-production panel/vignette slot overrides for a chapter."""
    pdir = _project_dir(user_id, project_id)
    memory_dir = pdir / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    data = overrides if isinstance(overrides, dict) else {}
    data.setdefault("version", 1)
    panels = data.get("panels")
    data["panels"] = panels if isinstance(panels, dict) else {}
    path = memory_dir / f"ch{chapter_number:02d}_layout_overrides.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return data


def load_panel_corrections(
    user_id: str,
    project_id: str,
    chapter_number: int,
) -> dict:
    """Load visual-only panel repair history for a chapter."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / f"ch{chapter_number:02d}_panel_corrections.json"
    if not path.exists():
        return {"version": 1, "panels": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "panels": {}}
    if not isinstance(data, dict):
        return {"version": 1, "panels": {}}
    data.setdefault("version", 1)
    panels = data.get("panels")
    data["panels"] = panels if isinstance(panels, dict) else {}
    return data


def save_panel_corrections(
    user_id: str,
    project_id: str,
    chapter_number: int,
    corrections: dict,
) -> dict:
    """Persist visual-only panel repair history for a chapter."""
    pdir = _project_dir(user_id, project_id)
    memory_dir = pdir / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    data = corrections if isinstance(corrections, dict) else {}
    data.setdefault("version", 1)
    panels = data.get("panels")
    data["panels"] = panels if isinstance(panels, dict) else {}
    path = memory_dir / f"ch{chapter_number:02d}_panel_corrections.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return data


def append_panel_correction(
    user_id: str,
    project_id: str,
    chapter_number: int,
    panel_id: str,
    correction: dict,
) -> dict:
    """Append one visual repair record and return the saved correction file."""
    data = load_panel_corrections(user_id, project_id, chapter_number)
    panels = data.setdefault("panels", {})
    key = str(panel_id)
    history = panels.get(key)
    if not isinstance(history, list):
        history = []
    history.append(correction if isinstance(correction, dict) else {"note": str(correction)})
    panels[key] = history[-50:]
    return save_panel_corrections(user_id, project_id, chapter_number, data)


def load_chapter_text(user_id: str, project_id: str, chapter_number: int) -> str:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "book_chunks" / f"chapter_{chapter_number:03d}.txt"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ── Character bible persistence ────────────────────────────────────────────────

def save_character_bible(user_id: str, project_id: str, bible: dict):
    pdir = _project_dir(user_id, project_id)
    (pdir / "character_bible.json").write_text(
        json.dumps(bible, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    project = load_project(user_id, project_id)
    if project:
        project["character_bible"] = bible
        project["book_language"] = bible.get("book_language", "en")
        save_project(user_id, project_id, project)


def save_character_sheet(
    user_id: str, project_id: str,
    character_name: str, img_bytes: bytes,
) -> str:
    """Save a character reference portrait. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    sheets_dir = pdir / "character_sheets"
    sheets_dir.mkdir(exist_ok=True)
    # Sanitise name for filename
    safe_name = "".join(c if c.isalnum() or c in "_-" else "_" for c in character_name)
    path = sheets_dir / f"{safe_name}.png"
    path.write_bytes(img_bytes)
    return str(path.relative_to(PROJECTS_ROOT))


def load_character_sheets(
    user_id: str, project_id: str,
) -> dict[str, bytes]:
    """Load all character reference sheets. Returns {name: bytes}."""
    pdir = _project_dir(user_id, project_id)
    sheets_dir = pdir / "character_sheets"
    if not sheets_dir.exists():
        return {}

    # Map filenames back to character names via the bible
    bible = load_character_bible(user_id, project_id)
    char_names = list(bible.get("characters", {}).keys())

    sheets = {}
    for path in sheets_dir.glob("*.png"):
        stem = path.stem
        # Try to match stem back to a character name
        matched = None
        for name in char_names:
            safe = "".join(c if c.isalnum() or c in "_-" else "_" for c in name)
            if safe == stem:
                matched = name
                break
        if matched:
            sheets[matched] = path.read_bytes()
        else:
            # Use stem as-is
            sheets[stem] = path.read_bytes()

    return sheets


def load_character_bible(user_id: str, project_id: str) -> dict:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "character_bible.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    project = load_project(user_id, project_id)
    return (project or {}).get("character_bible") or {}


# ── Location sheets (Phase 3a) ────────────────────────────────────────────────
def save_location_sheet(
    user_id: str, project_id: str,
    location_name: str, img_bytes: bytes,
) -> str:
    """Save a location reference background. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    sheets_dir = pdir / "location_sheets"
    sheets_dir.mkdir(exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in "_-" else "_" for c in location_name)
    path = sheets_dir / f"{safe_name}.png"
    path.write_bytes(img_bytes)
    return str(path.relative_to(PROJECTS_ROOT))


def load_location_sheets(
    user_id: str, project_id: str,
) -> dict[str, bytes]:
    """Load all location reference sheets. Returns {name: bytes}."""
    pdir = _project_dir(user_id, project_id)
    sheets_dir = pdir / "location_sheets"
    if not sheets_dir.exists():
        return {}

    bible = load_character_bible(user_id, project_id)
    loc_names = list((bible.get("locations") or {}).keys())

    sheets: dict[str, bytes] = {}
    for path in sheets_dir.glob("*.png"):
        stem = path.stem
        matched = None
        for name in loc_names:
            safe = "".join(c if c.isalnum() or c in "_-" else "_" for c in name)
            if safe == stem:
                matched = name
                break
        if matched:
            sheets[matched] = path.read_bytes()
        else:
            sheets[stem] = path.read_bytes()

    return sheets


# ── Continuity corrections buffer ─────────────────────────────────────────────

def load_corrections(user_id: str, project_id: str) -> list[str]:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / "corrections.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return []


def append_corrections(user_id: str, project_id: str, new_corrections: list[str]):
    """Add new corrections to the rolling buffer (keep last 10)."""
    pdir = _project_dir(user_id, project_id)
    existing = load_corrections(user_id, project_id)
    combined = (existing + new_corrections)[-10:]
    (pdir / "memory" / "corrections.json").write_text(
        json.dumps(combined, ensure_ascii=False), encoding="utf-8"
    )


def clear_corrections(user_id: str, project_id: str):
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / "corrections.json"
    if path.exists():
        path.write_text("[]", encoding="utf-8")


def reset_chapter_outputs(user_id: str, project_id: str, chapter_idx: int):
    """
    Remove previously generated panel/page artifacts for a chapter so a
    regeneration starts from a clean output state.
    """
    project = load_project(user_id, project_id)
    if not project:
        return
    if chapter_idx < 0 or chapter_idx >= len(project.get("chapters", [])):
        return

    chapter_number = project["chapters"][chapter_idx]["chapter_number"]
    pdir = _project_dir(user_id, project_id)
    panels_dir = pdir / "panels"
    pages_dir = pdir / "pages"

    for path in panels_dir.glob(f"ch{chapter_number:02d}_*.jpg"):
        try:
            path.unlink()
        except OSError:
            pass
    for path in pages_dir.glob(f"ch{chapter_number:02d}_page_*.jpg"):
        try:
            path.unlink()
        except OSError:
            pass

    ch = project["chapters"][chapter_idx]
    ch["generated_panels"] = 0
    ch["total_pages"] = 0
    ch["pages"] = []
    ch["error"] = None
    save_project(user_id, project_id, project)
