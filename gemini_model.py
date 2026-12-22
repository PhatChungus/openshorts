"""The Gemini model the pipeline's calls use: ``GEMINI_MODEL`` when set, else
``DEFAULT``. Every module that talks to Gemini without a model of its own
reads it from here, so the default changes in one place (it was copied into
nine modules, which is how they drifted apart).

Image generation (``thumbnail``), search-grounded and stage-specific
overrides (``GEMINI_MODEL_EDITOR``, ``GEMINI_MODEL_SAAS``) keep their own.

Daily-cap fallback chain: Google counts each model's quota on its own, so when
the pipeline's model says its *daily* quota is spent (a 429 whose quota id is a
per-day one, or a model with no quota at all on the key's tier), ``generate``
steps through ``fallbacks()`` (``GEMINI_FALLBACK_MODEL``, default
``gemini-4-hydrogen,gemini-3.5-flash-lite``) and remembers each spent model in
this process until Google's daily reset (midnight Pacific). A per-minute 429 or
503 overload is not a reason to switch models: it holds the shared rate limiter
and propagates to the caller's usual wait-and-retry on the same model. Only a
caller's last try (``switch_when_busy``) passes that one call to the next model.
A model the key cannot see at all (404) is skipped like a spent one.
``GEMINI_FALLBACK_MODEL=none`` turns the fallback off.

Per-minute pacing: ``GEMINI_RPM`` (default 6 requests/minute, 0 = unlimited)
spaces Gemini calls across all threads of the process so parallel scoring
batches do not burst and overload Google's free-tier RPM limits.
"""
import datetime
import os
import re
import threading
import time

DEFAULT = "gemini-helium"
DEFAULT_FALLBACK = "gemini-4-hydrogen,gemini-3.5-flash-lite"
DEFAULT_RPM = 6.0  # 1 request every 10 s; keeps parallel batches from overloading

# Google resets the Gemini API's daily quotas at midnight Pacific time.
_RESET_TZ = "America/Los_Angeles"

_lock = threading.Lock()
_spent_until = {}  # model -> epoch seconds when its daily quota comes back


class RateLimiter:
    """Spaces Gemini requests at least ``60 / rpm`` seconds apart across every
    thread of the process. ``hold`` pushes the next slot out when the API
    answers 429 (per-minute) or 503 (overloaded)."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def acquire(self, rpm: float) -> float:
        if rpm <= 0:
            return 0.0
        with self._lock:
            now = self._clock()
            start = max(now, self._next)
            self._next = start + 60.0 / rpm
        wait = start - now
        if wait > 0:
            self._sleep(wait)
        return wait

    def hold(self, seconds: float) -> None:
        if seconds and seconds > 0:
            with self._lock:
                self._next = max(self._next, self._clock() + float(seconds))


limiter = RateLimiter()


def name() -> str:
    return (os.environ.get("GEMINI_MODEL") or "").strip() or DEFAULT


def fallbacks() -> list[str]:
    """Ordered backup models once ``name()`` spends its daily quota.

    Reads comma-separated ``GEMINI_FALLBACK_MODEL`` (default:
    ``gemini-4-hydrogen,gemini-3.5-flash-lite``). ``none``/``off``/``0``/``false``
    disables fallback. Any entry equal to ``name()`` or duplicated is dropped.
    """
    raw = os.environ.get("GEMINI_FALLBACK_MODEL")
    text = DEFAULT_FALLBACK if raw is None else raw.strip()
    if text.lower() in ("", "none", "off", "0", "false"):
        return []
    primary = name()
    out: list[str] = []
    for part in text.split(","):
        m = part.strip()
        if m and m != primary and m not in out:
            out.append(m)
    return out


def fallback() -> str:
    """First backup model, or "" when fallback is off (backwards-compatible helper)."""
    chain = fallbacks()
    return chain[0] if chain else ""


def requests_per_minute() -> float:
    """``GEMINI_RPM`` if set (0 = no limit), else ``DEFAULT_RPM`` (6/min)."""
    raw = (os.environ.get("GEMINI_RPM") or "").strip()
    if not raw:
        return DEFAULT_RPM
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_RPM


def is_daily_quota_error(exc) -> bool:
    """A 429 that waiting a minute cannot fix: the model's per-day quota is
    spent, or the key's tier gives this model none at all (``limit: 0``)."""
    msg = str(exc)
    if "429" not in msg and "RESOURCE_EXHAUSTED" not in msg:
        return False
    low = msg.lower()
    return "perday" in low or "per day" in low or "limit: 0," in low or "limit: 0 " in low


def is_overloaded_or_rpm_error(exc) -> bool:
    """A transient per-minute 429 or 503 overload where all threads should pause."""
    if is_daily_quota_error(exc):
        return False
    low = str(exc).lower()
    return any(tok in low for tok in ("429", "resource_exhausted", "503", "unavailable", "overloaded"))


def parse_retry_delay(exc, default: float = 10.0) -> float:
    """Extract retry delay seconds from a Gemini 429/503 error, else ``default``."""
    msg = str(exc)
    m = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", msg, re.IGNORECASE)
    if not m:
        m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", msg, re.IGNORECASE)
    if m:
        try:
            return min(120.0, max(1.0, float(m.group(1))))
        except ValueError:
            pass
    return default


def _next_reset(now=None) -> float:
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(_RESET_TZ)
    except Exception:  # no tz database: a fixed UTC-8 is near enough
        tz = datetime.timezone(datetime.timedelta(hours=-8))
    now_dt = datetime.datetime.fromtimestamp(
        now if now is not None else datetime.datetime.now().timestamp(), tz)
    nxt = (now_dt + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.timestamp()


def mark_spent(model, now=None):
    with _lock:
        _spent_until[model] = _next_reset(now)


def is_spent(model, now=None) -> bool:
    t = now if now is not None else datetime.datetime.now().timestamp()
    with _lock:
        until = _spent_until.get(model)
        if until is None:
            return False
        if t >= until:
            del _spent_until[model]
            return False
        return True


def is_missing_model_error(exc) -> bool:
    """A 404: Google does not offer this model to this key. No wait fixes it."""
    msg = str(exc)
    return "404" in msg and "NOT_FOUND" in msg and "model" in msg.lower()


def reset():
    """Forget every spent model (tests)."""
    with _lock:
        _spent_until.clear()


def generate(client, *, model, switch_when_busy=False, **kwargs):
    """``client.models.generate_content(model=model, **kwargs)``, with shared
    RPM pacing and the daily-cap fallback chain when ``model`` is the pipeline's
    model. Any other model (an explicit stage override, an image model) is
    paced and called as it is.

    ``switch_when_busy``: for a caller's LAST try. A model still overloaded or
    rate-limited after the caller's waits passes this one call to the next
    model; nothing is remembered, the next call starts at ``model`` again."""
    chain = [model, *fallbacks()] if model == name() else [model]
    candidates = [m for m in chain if not is_spent(m)] or [chain[-1]]
    rpm = requests_per_minute()

    for idx, candidate in enumerate(candidates):
        limiter.acquire(rpm)
        try:
            return client.models.generate_content(model=candidate, **kwargs)
        except Exception as e:
            has_next = idx + 1 < len(candidates)
            if has_next and is_daily_quota_error(e):
                mark_spent(candidate)
                nxt = candidates[idx + 1]
                print(
                    f"⚠️ {candidate} has used its daily Gemini quota; switching to {nxt} "
                    "until the quota resets (midnight Pacific).",
                    flush=True,
                )
                continue
            if has_next and is_missing_model_error(e):
                mark_spent(candidate)
                print(f"⚠️ {candidate} is not available to this key; using "
                      f"{candidates[idx + 1]} instead.", flush=True)
                continue
            if has_next and switch_when_busy and is_overloaded_or_rpm_error(e):
                print(f"⚠️ {candidate} is still busy; asking {candidates[idx + 1]} "
                      "for this call.", flush=True)
                continue
            if is_overloaded_or_rpm_error(e):
                limiter.hold(parse_retry_delay(e))
            raise
