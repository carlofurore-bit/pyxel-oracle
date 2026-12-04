"""
FastAPI router for the Virtual Environment feature.

Endpoints:
  POST /api/virtualenv/launch  — Start a new simulation (returns job_id for polling)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException

from .schemas import LaunchRequest, SimulationResult
from .engine import run_simulation

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/virtualenv", tags=["virtualenv"])

# ── In-memory job store (swap for Redis/DB in production) ─────────────────────
# Maps job_id → SimulationResult (partial during run, final when done)
_jobs: dict[str, dict] = {}


@router.post("/launch")
async def launch_simulation(request: LaunchRequest):
    """
    Launch a virtual environment simulation.

    The simulation runs asynchronously. Returns a job_id that can be
    polled via GET /api/job/{job_id} (the app's existing polling endpoint).
    """
    # Validate agent count
    if len(request.agents) < 3 or len(request.agents) > 7:
        raise HTTPException(400, "Must have between 3 and 7 agents.")

    if request.params.max_ticks < 1 or request.params.max_ticks > 500:
        raise HTTPException(400, "max_ticks must be between 1 and 500.")

    job_id = str(uuid.uuid4())
    _jobs[job_id] = {
        "status": "running",
        "progress": 0,
        "results": None,
        "error": None,
    }

    # Fire and forget — the poll endpoint will serve partial results
    asyncio.create_task(_run_job(job_id, request))

    return {"job_id": job_id}


async def _run_job(job_id: str, request: LaunchRequest):
    """Background task that runs the simulation and updates the job store."""
    max_ticks = request.params.max_ticks or 52

    def on_tick(partial: SimulationResult):
        """Called after each tick with partial results."""
        _jobs[job_id]["progress"] = int((partial.tick / max_ticks) * 100)
        _jobs[job_id]["results"] = {
            "logs": [l.model_dump() for l in partial.logs],
            "metrics": partial.metrics,
            "tick": partial.tick,
        }

    try:
        result = await run_simulation(request, on_tick=on_tick)
        _jobs[job_id]["status"] = "completed"
        _jobs[job_id]["progress"] = 100
        _jobs[job_id]["results"] = {
            "logs": [l.model_dump() for l in result.logs],
            "metrics": result.metrics,
            "tick": result.tick,
        }
    except Exception as e:
        logger.exception(f"Simulation failed for job {job_id}")
        _jobs[job_id]["status"] = "failed"
        _jobs[job_id]["error"] = str(e)


@router.get("/job/{job_id}")
async def get_job_status(job_id: str):
    """
    Poll simulation progress.

    Note: This mirrors the pattern of your existing /api/job/{job_id}
    endpoint. If you already have a unified job system, you can merge
    this into it and remove this endpoint.
    """
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found.")
    return job


@router.delete("/job/{job_id}")
async def cancel_job(job_id: str):
    """Mark a job as cancelled (the engine checks on next tick)."""
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found.")
    job["status"] = "failed"
    job["error"] = "Cancelled by user."
    return {"ok": True}
