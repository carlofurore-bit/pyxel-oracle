"""
request_queue.py
=================
Production-grade request queue for Pyxel Oracle.
Handles high concurrent traffic without hitting OpenAI/KIE rate limits.

FEATURES:
- Global semaphore per provider (max N concurrent requests)
- Per-user rate limiting (max M requests per minute per user)
- Automatic failover: OpenAI → KIE → fal.ai based on availability
- Exponential backoff on 429 errors
- Queue position reporting to frontend (user sees "position 3 in queue")
- Request timeout and cancellation

CONCURRENCY LIMITS (tunable via env vars):
  OPENAI_MAX_CONCURRENT=5   (max simultaneous OpenAI API calls)
  KIE_MAX_CONCURRENT=10     (KIE handles more concurrent)
  FAL_MAX_CONCURRENT=15     (fal.ai fastest/most concurrent)
  USER_RPM=3                (max 3 requests per user per minute)
"""

import asyncio
import time
import os
import logging
from typing import Callable, Any, Optional
from collections import defaultdict, deque

logger = logging.getLogger("request_queue")

# ─────────────────────────────────────────────────────────────────────────────
# PROVIDER SEMAPHORES
# ─────────────────────────────────────────────────────────────────────────────

_semaphores = {}

def _get_semaphore(provider: str) -> asyncio.Semaphore:
    limits = {
        "openai": int(os.environ.get("OPENAI_MAX_CONCURRENT", "5")),
        "kie":    int(os.environ.get("KIE_MAX_CONCURRENT", "10")),
        "fal":    int(os.environ.get("FAL_MAX_CONCURRENT", "15")),
    }
    if provider not in _semaphores:
        _semaphores[provider] = asyncio.Semaphore(limits.get(provider, 5))
    return _semaphores[provider]


# ─────────────────────────────────────────────────────────────────────────────
# PER-USER RATE LIMITER
# ─────────────────────────────────────────────────────────────────────────────

_user_requests: dict = defaultdict(deque)  # user_id -> deque of timestamps
_USER_RPM = int(os.environ.get("USER_RPM", "3"))


def _check_user_rate(user_id: str) -> tuple[bool, float]:
    """
    Check if user is within rate limit.
    Returns (allowed, wait_seconds).
    """
    now = time.time()
    window = 60.0  # 1 minute window
    requests = _user_requests[user_id]

    # Remove requests older than 1 minute
    while requests and now - requests[0] > window:
        requests.popleft()

    if len(requests) >= _USER_RPM:
        # Rate limited — tell user how long to wait
        oldest = requests[0]
        wait = window - (now - oldest) + 0.1
        return False, wait

    requests.append(now)
    return True, 0.0


# ─────────────────────────────────────────────────────────────────────────────
# EXPONENTIAL BACKOFF
# ─────────────────────────────────────────────────────────────────────────────

async def _with_backoff(func: Callable, max_retries: int = 3,
                         base_delay: float = 1.0) -> Any:
    """Run async function with exponential backoff on rate limit errors."""
    for attempt in range(max_retries + 1):
        try:
            return await func()
        except Exception as e:
            err_str = str(e).lower()
            is_rate_limit = "429" in err_str or "rate limit" in err_str or "quota" in err_str
            is_last = attempt == max_retries

            if is_rate_limit and not is_last:
                delay = base_delay * (2 ** attempt) + (0.1 * attempt)
                logger.warning(f"Rate limit hit, retrying in {delay:.1f}s (attempt {attempt+1})")
                await asyncio.sleep(delay)
            else:
                raise
    return None


# ─────────────────────────────────────────────────────────────────────────────
# QUEUE MANAGER
# ─────────────────────────────────────────────────────────────────────────────

class QueueManager:
    """
    Manages concurrent requests to all AI providers.
    Use as a singleton — one instance per server process.
    """

    def __init__(self):
        self._queue_sizes: dict = defaultdict(int)  # provider -> current queue size

    def queue_position(self, provider: str) -> int:
        """How many requests are currently waiting for this provider."""
        return self._queue_sizes.get(provider, 0)

    async def run(
        self,
        provider: str,
        user_id: str,
        func: Callable,
        timeout: float = 300.0,
    ) -> Any:
        """
        Run an API call through the queue.

        Args:
            provider: "openai" | "kie" | "fal"
            user_id: for per-user rate limiting
            func: async callable that makes the API call
            timeout: max seconds to wait for completion

        Raises:
            ValueError: if user is rate limited
            TimeoutError: if request exceeds timeout
            Exception: if API call fails after retries
        """
        # Per-user rate check
        allowed, wait = _check_user_rate(user_id)
        if not allowed:
            raise ValueError(f"Rate limited. Try again in {wait:.0f}s.")

        sem = _get_semaphore(provider)
        self._queue_sizes[provider] += 1

        try:
            # Wait for semaphore slot with timeout
            try:
                await asyncio.wait_for(sem.acquire(), timeout=timeout)
            except asyncio.TimeoutError:
                raise TimeoutError(f"Queue timeout for {provider} after {timeout}s")

            try:
                return await asyncio.wait_for(
                    _with_backoff(func),
                    timeout=timeout
                )
            finally:
                sem.release()
        finally:
            self._queue_sizes[provider] = max(0, self._queue_sizes[provider] - 1)


# Global singleton
queue_manager = QueueManager()


# ─────────────────────────────────────────────────────────────────────────────
# PROVIDER FAILOVER
# ─────────────────────────────────────────────────────────────────────────────

async def run_with_failover(
    primary_provider: str,
    primary_func: Callable,
    fallback_provider: Optional[str],
    fallback_func: Optional[Callable],
    user_id: str,
    timeout: float = 300.0,
) -> tuple[Any, str]:
    """
    Try primary provider, fall back to secondary on failure.
    Returns (result, provider_used).
    """
    try:
        result = await queue_manager.run(primary_provider, user_id, primary_func, timeout)
        if result is not None:
            return result, primary_provider
    except Exception as e:
        logger.warning(f"Primary provider {primary_provider} failed: {e}")
        if not fallback_func or not fallback_provider:
            raise

    logger.info(f"Falling back to {fallback_provider}")
    result = await queue_manager.run(fallback_provider, user_id, fallback_func, timeout)
    return result, fallback_provider
