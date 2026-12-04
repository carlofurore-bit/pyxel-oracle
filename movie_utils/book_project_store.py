"""
Pyxel Oracle — Book Movie Project Store
Handles all persistence for book-to-movie projects.
Each user gets their own directory. Projects survive server restarts,
browser closes, and crashes. Users can resume at any point.
"""

import json
import shutil
from pathlib import Path
from datetime import datetime
from typing import Optional
import uuid

# Base directory for all movie projects
PROJECTS_ROOT = Path(__file__).parent.parent / "movie_projects"


def _user_dir(user_id: str) -> Path:
    d = PROJECTS_ROOT / user_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _project_dir(user_id: str, project_id: str) -> Path:
    d = _user_dir(user_id) / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── Project lifecycle ─────────────────────────────────────────────────────────

def create_project(user_id: str, title: str, book_text: str,
                   scenes: list, cost_estimate: float) -> dict:
    """
    Create a new movie project. Saves the full book split into scene files
    and initialises project.json with all scene statuses as 'pending'.
    """
    project_id = str(uuid.uuid4())[:8]
    pdir = _project_dir(user_id, project_id)

    # Save individual scene files
    chunks_dir = pdir / "book_chunks"
    chunks_dir.mkdir(exist_ok=True)
    for i, scene in enumerate(scenes):
        scene_file = chunks_dir / f"scene_{i+1:03d}.txt"
        scene_file.write_text(scene["text"], encoding="utf-8")

    # Create memory directories
    (pdir / "memory").mkdir(exist_ok=True)
    (pdir / "approved_scenes").mkdir(exist_ok=True)
    (pdir / "thumbnails").mkdir(exist_ok=True)
    (pdir / "previews").mkdir(exist_ok=True)

    # Build project state
    project = {
        "project_id": project_id,
        "user_id": user_id,
        "title": title,
        "created_at": datetime.utcnow().isoformat(),
        "updated_at": datetime.utcnow().isoformat(),
        "status": "ready",  # ready / generating / paused / completed
        "cost_estimate_usd": cost_estimate,
        "cost_spent_usd": 0.0,
        "current_scene_idx": 0,
        "total_scenes": len(scenes),
        "scenes": [
            {
                "idx": i,
                "title": s.get("title", f"Scene {i+1}"),
                "type": s.get("type", "unknown"),
                "word_count": len(s["text"].split()),
                "estimated_duration_s": s.get("duration_s", 8),
                "estimated_cost_usd": s.get("cost_usd", 0.30),
                "status": "pending",
                # pending / generating / awaiting_approval / approved / rejected
                "generation_attempts": 0,
                "approved_at": None,
                "video_path": None,
                "thumbnail_path": None,
                "prompt_used": None,
                "error": None,
            }
            for i, s in enumerate(scenes)
        ],
        "global_memory": None,   # set after memory build step
        "rolling_memory": None,
    }

    save_project(user_id, project_id, project)
    return project


def save_project(user_id: str, project_id: str, project: dict):
    """Atomically save project state."""
    pdir = _project_dir(user_id, project_id)
    project["updated_at"] = datetime.utcnow().isoformat()
    tmp = pdir / "project.json.tmp"
    tmp.write_text(json.dumps(project, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(pdir / "project.json")  # atomic replace


def load_project(user_id: str, project_id: str) -> Optional[dict]:
    """Load project state. Returns None if not found."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "project.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_user_projects(user_id: str) -> list:
    """List all projects for a user, sorted by most recent."""
    udir = _user_dir(user_id)
    projects = []
    for project_path in udir.iterdir():
        state_file = project_path / "project.json"
        if state_file.exists():
            try:
                p = json.loads(state_file.read_text(encoding="utf-8"))
                projects.append({
                    "project_id": p["project_id"],
                    "title": p["title"],
                    "status": p["status"],
                    "total_scenes": p["total_scenes"],
                    "current_scene_idx": p["current_scene_idx"],
                    "cost_spent_usd": p["cost_spent_usd"],
                    "cost_estimate_usd": p["cost_estimate_usd"],
                    "created_at": p["created_at"],
                    "updated_at": p["updated_at"],
                    "progress_pct": int(
                        sum(1 for s in p["scenes"] if s["status"] == "approved")
                        / max(p["total_scenes"], 1) * 100
                    ),
                })
            except Exception:
                pass
    return sorted(projects, key=lambda x: x["updated_at"], reverse=True)


def delete_project(user_id: str, project_id: str):
    """Delete project and all associated files."""
    pdir = _project_dir(user_id, project_id)
    if pdir.exists():
        shutil.rmtree(pdir)


# ── Scene state management ────────────────────────────────────────────────────

def update_scene_status(user_id: str, project_id: str, scene_idx: int,
                         status: str, **kwargs):
    """Update a single scene's status and any extra fields."""
    project = load_project(user_id, project_id)
    if not project:
        return
    scene = project["scenes"][scene_idx]
    scene["status"] = status
    for k, v in kwargs.items():
        scene[k] = v
    if status == "generating":
        scene["generation_attempts"] = scene.get("generation_attempts", 0) + 1
    if status == "approved":
        scene["approved_at"] = datetime.utcnow().isoformat()
        project["current_scene_idx"] = scene_idx + 1
        project["cost_spent_usd"] += scene.get("estimated_cost_usd", 0.30)
    save_project(user_id, project_id, project)
    return project


def save_scene_video(user_id: str, project_id: str,
                     scene_idx: int, video_bytes: bytes) -> str:
    """Save scene video bytes to disk. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "approved_scenes" / f"scene_{scene_idx+1:03d}.mp4"
    path.write_bytes(video_bytes)
    return str(path)


def save_scene_thumbnail(user_id: str, project_id: str,
                          scene_idx: int, img_bytes: bytes) -> str:
    """Save scene thumbnail. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "thumbnails" / f"scene_{scene_idx+1:03d}.jpg"
    path.write_bytes(img_bytes)
    return str(path)


def save_preview_video(user_id: str, project_id: str,
                        scene_idx: int, video_bytes: bytes) -> str:
    """Save an unapproved preview. Returns relative path."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "previews" / f"scene_{scene_idx+1:03d}_preview.mp4"
    path.write_bytes(video_bytes)
    return str(path)


def load_scene_text(user_id: str, project_id: str, scene_idx: int) -> str:
    """Load raw scene text from disk."""
    pdir = _project_dir(user_id, project_id)
    path = pdir / "book_chunks" / f"scene_{scene_idx+1:03d}.txt"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ── Memory management ─────────────────────────────────────────────────────────

def save_global_memory(user_id: str, project_id: str, memory: dict):
    pdir = _project_dir(user_id, project_id)
    (pdir / "memory" / "global_memory.json").write_text(
        json.dumps(memory, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    # Also store in project.json for quick access
    project = load_project(user_id, project_id)
    if project:
        project["global_memory"] = memory
        save_project(user_id, project_id, project)


def load_global_memory(user_id: str, project_id: str) -> dict:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / "global_memory.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_rolling_memory(user_id: str, project_id: str, memory: dict):
    pdir = _project_dir(user_id, project_id)
    (pdir / "memory" / "rolling_memory.json").write_text(
        json.dumps(memory, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def load_rolling_memory(user_id: str, project_id: str) -> dict:
    pdir = _project_dir(user_id, project_id)
    path = pdir / "memory" / "rolling_memory.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def update_rolling_memory(user_id: str, project_id: str,
                           completed_scene_idx: int, scene_summary: str,
                           project: dict):
    """
    After a scene is approved, update rolling memory:
    - Add to past_scenes (keep last 5)
    - Update current emotional state
    - Preview next 3 scene titles
    """
    memory = load_rolling_memory(user_id, project_id)
    past = memory.get("past_scenes", [])
    past.append({
        "idx": completed_scene_idx,
        "summary": scene_summary,
    })
    memory["past_scenes"] = past[-5:]  # keep only last 5

    # Preview next 3 scenes
    scenes = project.get("scenes", [])
    next_scenes = []
    for i in range(completed_scene_idx + 1, min(completed_scene_idx + 4, len(scenes))):
        next_scenes.append({
            "idx": i,
            "title": scenes[i].get("title", f"Scene {i+1}"),
            "type": scenes[i].get("type", "unknown"),
        })
    memory["next_scenes"] = next_scenes
    save_rolling_memory(user_id, project_id, memory)
    return memory
