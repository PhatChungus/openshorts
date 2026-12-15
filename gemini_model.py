"""The Gemini model the pipeline's calls use: ``GEMINI_MODEL`` when set, else
``DEFAULT``. Every module that talks to Gemini without a model of its own
reads it from here, so the default changes in one place (it was copied into
nine modules, which is how they drifted apart).

Image generation (``thumbnail``), search-grounded and stage-specific
overrides (``GEMINI_MODEL_EDITOR``, ``GEMINI_MODEL_SAAS``) keep their own.

Daily-cap fallback: Google counts each model's quota on its own, so when the
pipeline's model says its *daily* quota is spent (a 429 whose quota id is a
per-day one, or a model with no quota at all on the key's tier), ``generate``
answers the call with ``fallback()`` (``GEMINI_FALLBACK_MODEL``, default
Gemini 3.5 Flash-Lite) and keeps using it in this process until Google's
daily reset (midnight Pacific). A per-minute 429 is not a reason to switch:
it propagates to the caller's usual wait-and-retry on the same model.
``GEMINI_FALLBACK_MODEL=none`` turns the fallback off.
"""
import datetime
import os
import threading

DEFAULT = "gemini-4-hydrogen"
DEFAULT_FALLBACK = "gemini-3.5-flash-lite"

# Google resets the Gemini API's daily quotas at midnight Pacific time.
_RESET_TZ = "America/Los_Angeles"

_lock = threading.Lock()
_spent_until = {}  # model -> epoch seconds when its daily quota comes back


def name() -> str:
    return (os.environ.get("GEMINI_MODEL") or "").strip() or DEFAULT


def fallback() -> str:
    """The model that answers once ``name()`` has spent its daily quota, or
    "" when the fallback is off (or would be the same model)."""
    raw = os.environ.get("GEMINI_FALLBACK_MODEL")
    model = DEFAULT_FALLBACK if raw is None else raw.strip()
    if model.lower() in ("", "none", "off", "0", "false"):
        return ""
    return "" if model == name() else model


def is_daily_quota_error(exc) -> bool:
    """A 429 that waiting a minute cannot fix: the model's per-day quota is
    spent, or the key's tier gives this model none at all (``limit: 0``)."""
    msg = str(exc)
    if "429" not in msg and "RESOURCE_EXHAUSTED" not in msg:
        return False
    low = msg.lower()
    return "perday" in low or "per day" in low or "limit: 0," in low or "limit: 0 " in low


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


def reset():
    """Forget every spent model (tests)."""
    with _lock:
        _spent_until.clear()


def generate(client, *, model, **kwargs):
    """``client.models.generate_content(model=model, **kwargs)``, with the
    daily-cap fallback when ``model`` is the pipeline's model. Any other model
    (an explicit stage override, an image model) is called as it is."""
    backup = fallback() if model == name() else ""
    if backup and is_spent(model):
        return client.models.generate_content(model=backup, **kwargs)
    try:
        return client.models.generate_content(model=model, **kwargs)
    except Exception as e:
        if not backup or not is_daily_quota_error(e):
            raise
        mark_spent(model)
        print(f"⚠️ {model} has used its daily Gemini quota; switching to {backup} "
              "until the quota resets (midnight Pacific).", flush=True)
        return client.models.generate_content(model=backup, **kwargs)
