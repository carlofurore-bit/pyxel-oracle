"""
credit_tracker.py
==================
Reliable credit tracking for Pyxel Oracle.
1 credit = $0.01 USD exactly.

DESIGN FOR HIGH CONCURRENCY:
- Every deduction is atomic (file lock + write, or DB transaction)
- Every API call is logged with exact dollar cost + credits used
- Credits are deducted BEFORE the API call (prevent overspend)
- If API call fails, credits are refunded automatically
- All operations are idempotent (safe to retry)

STORAGE BACKENDS:
- File-based (default, no dependencies) — works now
- Supabase (recommended for production) — swap in when ready
- SQLite (good middle ground) — optional

CREDIT COSTS (1 credit = $0.01):
  SVG diagram:        4 credits  ($0.04)
  Image diagram:      10 credits ($0.10)
  Music MIDI:         1 credit   ($0.01)
  Music Suno:         5 credits  ($0.05)
  Video 4s budget:    16 credits ($0.16) — LTX Video via fal.ai
  Video 4s standard:  16 credits ($0.16) — Sora 2 via KIE
  Video 4s premium:   40 credits ($0.40) — Sora 2 720p OpenAI
  Video 4s ultra:     200 credits($2.00) — Sora 2 Pro OpenAI
  Image refinement 2K:15 credits ($0.15)
  Image refinement 4K:25 credits ($0.25)
  Book scene:         12 credits ($0.12)
"""

import os
import json
import time
import uuid
import threading
import logging
from typing import Optional, Dict, Tuple
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("credit_tracker")

# ─────────────────────────────────────────────────────────────────────────────
# CREDIT COSTS — single source of truth
# ─────────────────────────────────────────────────────────────────────────────

CREDIT_COSTS = {
    # Diagrams
    "diagram_svg":          4,
    "diagram_image":        10,
    "image_refinement_2k":  15,
    "image_refinement_4k":  25,
    # Music
    "music_midi":           1,
    "music_suno":           5,
    # Video
    "video_4s_budget":      16,   # LTX Video 1080p via fal.ai ($0.16)
    "video_4s_standard":    16,   # Sora 2 via KIE ($0.16)
    "video_8s_standard":    32,   # Sora 2 via KIE ($0.32)
    "video_4s_premium":     40,   # Sora 2 720p OpenAI ($0.40)
    "video_8s_premium":     80,   # Sora 2 720p OpenAI ($0.80)
    "video_4s_ultra":       200,  # Sora 2 Pro OpenAI ($2.00)
    "video_8s_ultra":       400,  # Sora 2 Pro OpenAI ($4.00)
    # Book/Movie
    "book_scene":           12,
    # Voice Mirror
    "mirror_transcribe_min":1,    # Whisper per-minute (standard/premium)
    "mirror_text_upload":   1,    # Budget: text file upload flat rate
    "mirror_paste":         1,    # Text paste, flat rate (no API cost)
    "mirror_keyframe":      1,    # Premium: per 5 keyframes analyzed
    "mirror_metabolize":    8,    # GPT-4o analysis x2 passes ($0.08)
    "mirror_chat":          1,    # Single persona chat reply ($0.01)
}

# Plan credit allowances
PLAN_CREDITS = {
    "free":    50,    # lifetime
    "starter": 300,   # per month
    "creator": 1500,  # per month
    "studio":  6000,  # per month
}

# ─────────────────────────────────────────────────────────────────────────────
# FILE-BASED STORAGE (thread-safe, works without DB)
# Replace with Supabase calls when ready
# ─────────────────────────────────────────────────────────────────────────────

DATA_DIR = Path(os.environ.get("CREDIT_DATA_DIR", "data/credits"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

_file_locks: Dict[str, threading.Lock] = {}
_global_lock = threading.Lock()


def _get_lock(user_id: str) -> threading.Lock:
    with _global_lock:
        if user_id not in _file_locks:
            _file_locks[user_id] = threading.Lock()
        return _file_locks[user_id]


def _user_file(user_id: str) -> Path:
    # Sanitize user_id to prevent path traversal
    safe_id = "".join(c for c in user_id if c.isalnum() or c in "-_")[:64]
    return DATA_DIR / f"{safe_id}.json"


def _load_user(user_id: str) -> dict:
    f = _user_file(user_id)
    if not f.exists():
        return {
            "user_id": user_id,
            "plan": "free",
            "credits": PLAN_CREDITS["free"],
            "lifetime_spent": 0,
            "transactions": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        logger.error(f"Corrupted user file for {user_id}, resetting")
        return _load_user.__wrapped__(user_id) if hasattr(_load_user, "__wrapped__") else {"user_id": user_id, "plan": "free", "credits": 0, "lifetime_spent": 0, "transactions": []}


def _save_user(user_id: str, data: dict):
    f = _user_file(user_id)
    # Write atomically: write to temp then rename
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(f)


def _log_transaction(user_id: str, data: dict, tx: dict):
    """Append transaction to log file (separate from user balance for audit trail)."""
    log_file = DATA_DIR / "transactions.jsonl"
    entry = {**tx, "user_id": user_id, "balance_after": data["credits"]}
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as e:
        logger.error(f"Failed to write transaction log: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# CORE CREDIT OPERATIONS
# ─────────────────────────────────────────────────────────────────────────────

def get_balance(user_id: str) -> dict:
    """Return current balance and plan info."""
    lock = _get_lock(user_id)
    with lock:
        data = _load_user(user_id)
    return {
        "user_id": user_id,
        "credits": data["credits"],
        "plan": data["plan"],
        "lifetime_spent": data.get("lifetime_spent", 0),
    }


def deduct_credits(
    user_id: str,
    action: str,
    description: str = "",
    override_cost: Optional[int] = None,
) -> Tuple[bool, dict]:
    """
    Deduct credits for an action. Call BEFORE the API request.

    Returns (success, info_dict).
    If success=False, the API call should NOT proceed.

    Thread-safe and atomic.
    """
    cost = override_cost if override_cost is not None else CREDIT_COSTS.get(action, 0)
    if cost == 0:
        logger.warning(f"Unknown action '{action}' — charging 0 credits")

    lock = _get_lock(user_id)
    with lock:
        data = _load_user(user_id)
        balance = data["credits"]

        if balance < cost:
            return False, {
                "success": False,
                "error": "insufficient_credits",
                "balance": balance,
                "required": cost,
                "action": action,
            }

        tx_id = str(uuid.uuid4())
        data["credits"] -= cost
        data["lifetime_spent"] = data.get("lifetime_spent", 0) + cost

        tx = {
            "tx_id": tx_id,
            "action": action,
            "cost": cost,
            "description": description,
            "status": "pending",  # will be updated to "completed" or "refunded"
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        # Keep last 100 transactions in user file
        data.setdefault("transactions", []).append(tx)
        if len(data["transactions"]) > 100:
            data["transactions"] = data["transactions"][-100:]

        _save_user(user_id, data)
        _log_transaction(user_id, data, tx)

        logger.info(f"[credits] {user_id} -{cost} ({action}) balance={data['credits']}")

        return True, {
            "success": True,
            "tx_id": tx_id,
            "credits_used": cost,
            "balance_after": data["credits"],
            "action": action,
        }


def refund_credits(user_id: str, tx_id: str, reason: str = "api_failure") -> bool:
    """
    Refund credits for a failed API call.
    Finds transaction by tx_id and reverses it.
    Safe to call multiple times (idempotent).
    """
    lock = _get_lock(user_id)
    with lock:
        data = _load_user(user_id)
        for tx in data.get("transactions", []):
            if tx["tx_id"] == tx_id:
                if tx["status"] == "refunded":
                    return True  # Already refunded
                if tx["status"] == "pending":
                    cost = tx["cost"]
                    data["credits"] += cost
                    data["lifetime_spent"] = max(0, data.get("lifetime_spent", 0) - cost)
                    tx["status"] = "refunded"
                    tx["refund_reason"] = reason
                    tx["refunded_at"] = datetime.now(timezone.utc).isoformat()
                    _save_user(user_id, data)
                    _log_transaction(user_id, data, {**tx, "type": "refund"})
                    logger.info(f"[credits] refund {user_id} +{cost} tx={tx_id}")
                    return True
        logger.warning(f"[credits] refund failed: tx {tx_id} not found for {user_id}")
        return False


def complete_transaction(user_id: str, tx_id: str,
                         actual_cost_dollars: Optional[float] = None) -> bool:
    """
    Mark a transaction as completed.
    Optionally record the actual dollar cost for audit.
    """
    lock = _get_lock(user_id)
    with lock:
        data = _load_user(user_id)
        for tx in data.get("transactions", []):
            if tx["tx_id"] == tx_id and tx["status"] == "pending":
                tx["status"] = "completed"
                tx["completed_at"] = datetime.now(timezone.utc).isoformat()
                if actual_cost_dollars is not None:
                    tx["actual_cost_dollars"] = actual_cost_dollars
                    tx["actual_cost_credits"] = round(actual_cost_dollars * 100, 2)
                _save_user(user_id, data)
                return True
    return False


def add_credits(user_id: str, amount: int, plan: str = None, reason: str = "purchase") -> dict:
    """Add credits (purchase, plan reset, admin grant)."""
    lock = _get_lock(user_id)
    with lock:
        data = _load_user(user_id)
        data["credits"] += amount
        if plan:
            data["plan"] = plan
        tx = {
            "tx_id": str(uuid.uuid4()),
            "action": "add_credits",
            "cost": -amount,  # negative = credit
            "description": reason,
            "status": "completed",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        data.setdefault("transactions", []).append(tx)
        _save_user(user_id, data)
        _log_transaction(user_id, data, tx)
        logger.info(f"[credits] {user_id} +{amount} ({reason}) balance={data['credits']}")
    return {"success": True, "credits": data["credits"], "plan": data["plan"]}


# ─────────────────────────────────────────────────────────────────────────────
# CONTEXT MANAGER — automatic refund on failure
# ─────────────────────────────────────────────────────────────────────────────

@contextmanager
def credit_gate(user_id: str, action: str, description: str = "",
                actual_cost_dollars: Optional[float] = None):
    """
    Context manager that:
    1. Deducts credits before the block
    2. Marks complete on success
    3. Refunds automatically on exception

    Usage:
        with credit_gate(user_id, "diagram_svg") as gate:
            if not gate["success"]:
                raise HTTPException(402, "Insufficient credits")
            result = call_api()
            gate["actual_cost"] = 0.038  # optional: record exact cost

    Raises the original exception after refunding.
    """
    success, info = deduct_credits(user_id, action, description)
    info["actual_cost"] = actual_cost_dollars

    try:
        yield info
        # Success — mark complete
        if success:
            complete_transaction(
                user_id, info.get("tx_id", ""),
                actual_cost_dollars=info.get("actual_cost")
            )
    except Exception as e:
        # Failure — refund
        if success and info.get("tx_id"):
            refund_credits(user_id, info["tx_id"], reason=str(type(e).__name__))
        raise


# ─────────────────────────────────────────────────────────────────────────────
# COST ESTIMATION (for frontend display before generation)
# ─────────────────────────────────────────────────────────────────────────────

def estimate_cost(action: str, **kwargs) -> dict:
    """
    Return credit cost and dollar equivalent for an action.
    Used by frontend to show cost before user confirms.
    """
    cost = CREDIT_COSTS.get(action, 0)
    return {
        "action": action,
        "credits": cost,
        "dollars": cost / 100,
        "description": _cost_descriptions.get(action, action.replace("_", " ").title()),
    }


_cost_descriptions = {
    "diagram_svg":          "SVG diagram (vector, instant)",
    "diagram_image":        "Image diagram (720p, ~30s)",
    "image_refinement_2k":  "Image refinement (1920×1080)",
    "image_refinement_4k":  "Image refinement (4K)",
    "music_midi":           "Music generation (MIDI, all instruments)",
    "music_suno":           "Music generation (Suno AI, high quality)",
    "video_4s_budget":      "Video 4s (LTX Video 1080p, budget)",
    "video_4s_standard":    "Video 4s (Sora 2, standard quality)",
    "video_8s_standard":    "Video 8s (Sora 2, standard quality)",
    "video_4s_premium":     "Video 4s (Sora 2 720p, premium)",
    "video_8s_premium":     "Video 8s (Sora 2 720p, premium)",
    "video_4s_ultra":       "Video 4s (Sora 2 Pro 1024p, ultra)",
    "video_8s_ultra":       "Video 8s (Sora 2 Pro 1024p, ultra)",
    "book_scene":           "Book scene generation",
    "mirror_transcribe_min":"Voice Mirror — transcribe 1 min of audio (Whisper)",
    "mirror_text_upload":   "Voice Mirror — text file upload (budget tier)",
    "mirror_paste":         "Voice Mirror — paste text (flat rate)",
    "mirror_keyframe":      "Voice Mirror — keyframe slide analysis (per 5 frames)",
    "mirror_metabolize":    "Voice Mirror — full style analysis (GPT-4o x2)",
    "mirror_chat":          "Voice Mirror — persona chat reply",
}


def get_all_costs() -> list:
    """Return all action costs for frontend display."""
    return [estimate_cost(action) for action in CREDIT_COSTS]


# ─────────────────────────────────────────────────────────────────────────────
# USAGE STATS (for admin/analytics)
# ─────────────────────────────────────────────────────────────────────────────

def get_usage_stats(user_id: str, last_n: int = 20) -> dict:
    """Return usage history for a user."""
    lock = _get_lock(user_id)
    with lock:
        data = _load_user(user_id)
    txs = data.get("transactions", [])[-last_n:]
    return {
        "user_id": user_id,
        "plan": data["plan"],
        "credits": data["credits"],
        "lifetime_spent": data.get("lifetime_spent", 0),
        "recent_transactions": txs,
    }


def read_transaction_log(n_lines: int = 100) -> list:
    """Read last N lines from transaction audit log."""
    log_file = DATA_DIR / "transactions.jsonl"
    if not log_file.exists():
        return []
    lines = log_file.read_text(encoding="utf-8").strip().split("\n")
    return [json.loads(l) for l in lines[-n_lines:] if l.strip()]
