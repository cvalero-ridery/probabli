"""
pipeline.py — On-demand pipeline execution for the dashboard refresh action.
"""
from __future__ import annotations

import datetime as dt
import threading
from typing import Any

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])

_lock = threading.Lock()
_state: dict[str, Any] = {
    "running": False,
    "error": None,
    "started_at": None,
    "finished_at": None,
}


def _run_pipeline_job() -> None:
    """Execute the full prediction pipeline in a background thread."""
    global _state
    try:
        from application.run_pipeline import run_pipeline

        run_pipeline()
        _state["error"] = None
    except Exception as exc:
        _state["error"] = str(exc)
    finally:
        _state["running"] = False
        _state["finished_at"] = dt.datetime.now().isoformat(timespec="seconds")


@router.post("/run")
async def trigger_pipeline() -> dict[str, Any]:
    """Start the prediction pipeline to refresh all driver probabilities."""
    with _lock:
        if _state["running"]:
            raise HTTPException(status_code=409, detail="Pipeline already running")
        _state["running"] = True
        _state["error"] = None
        _state["started_at"] = dt.datetime.now().isoformat(timespec="seconds")
        _state["finished_at"] = None

    thread = threading.Thread(target=_run_pipeline_job, daemon=True)
    thread.start()

    return {"status": "started", "started_at": _state["started_at"]}


@router.get("/status")
async def pipeline_status() -> dict[str, Any]:
    """Return whether the pipeline is currently running and the last result."""
    return {
        "running": _state["running"],
        "error": _state["error"],
        "started_at": _state["started_at"],
        "finished_at": _state["finished_at"],
    }
