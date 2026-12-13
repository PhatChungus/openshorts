"""Text-only LLM backend for the moment picker: any OpenAI-compatible server.

Ollama, LM Studio, vLLM, llama.cpp's server, LocalAI and OpenRouter all speak
``POST {base}/chat/completions``. When ``LLM_BASE_URL`` is set (or
``LLM_PROVIDER=openai``), the transcript scoring and detail passes in
``main.get_viral_clips`` go here instead of Gemini, so a self-hosted install
can run the whole pipeline without a Google key.

What stays on Gemini, because it needs a model that can look at frames or a
video file: the layout picker (``layout_picker.py``), the on-screen content
detector (``screencast_layout.py``) and the silent-video path
(``main.get_visual_clips``). Without a Gemini key those degrade the way they
already did: the first two return "none", the third fails the job with a clear
message. Nothing in this module is imported by them.

Structured output: the prompts already spell out the exact JSON shape, so a
plain ``json_object`` mode is enough for most models. The request first asks
for ``json_schema`` (Ollama, vLLM, llama.cpp and LM Studio enforce it); a
server that rejects that field gets the same request again with
``json_object``, then with no ``response_format`` at all. Whatever comes back
is validated with the same pydantic model Gemini's ``response_schema`` uses,
so ``main.py`` sees one shape regardless of provider.
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
from typing import Optional, Tuple, Type

import httpx
from pydantic import BaseModel

DEFAULT_MODEL = "llama3.1:8b"
DEFAULT_TIMEOUT = 600.0  # local models on CPU are slow; a scoring batch can take minutes
# OpenRouter's free models allow 20 requests a minute per key: stay under it,
# with room for the format retries a model may need on one call.
DEFAULT_OPENROUTER_RPM = 15.0


class LLMServerError(RuntimeError):
    """An HTTP error from the server. ``retry_after``: seconds it asked us to
    wait (a 429/503 ``Retry-After`` header), when it said."""
    def __init__(self, message: str, status: int, retry_after: Optional[float] = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class RateLimiter:
    """Spaces requests at least ``60 / rpm`` seconds apart, across every
    thread of the process (the clip passes run batches in parallel). ``hold``
    pushes the next slot out when the server says to wait. One job is one
    process, so this is a per-job pace; Colab runs one job at a time."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def acquire(self, rpm: float) -> float:
        """Wait for this request's slot; returns the seconds waited."""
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


def provider() -> str:
    """``"openai"`` when a compatible endpoint is configured, else ``"gemini"``."""
    explicit = (os.environ.get("LLM_PROVIDER") or "").strip().lower()
    if explicit in ("openai", "ollama", "local", "openai-compatible"):
        return "openai"
    if explicit == "gemini":
        return "gemini"
    return "openai" if base_url() else "gemini"


def base_url() -> str:
    return (os.environ.get("LLM_BASE_URL") or "").strip().rstrip("/")


def model_name() -> str:
    return (os.environ.get("LLM_MODEL") or "").strip() or DEFAULT_MODEL


def is_openrouter(url: Optional[str] = None) -> bool:
    return "openrouter.ai" in (base_url() if url is None else url)


def label() -> str:
    """Who answers the clip passes, for log lines."""
    return "OpenRouter" if is_openrouter() else "LLM server"


def _env_float(name: str) -> Optional[float]:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def requests_per_minute(url: Optional[str] = None) -> float:
    """``LLM_RPM`` if set (0 = no limit), else 15 for OpenRouter (its free
    models allow 20 a minute) and no limit for a local server."""
    rpm = _env_float("LLM_RPM")
    if rpm is not None:
        return max(0.0, rpm)
    return DEFAULT_OPENROUTER_RPM if is_openrouter(url) else 0.0


def max_attempts() -> int:
    """Tries per call: ``LLM_MAX_ATTEMPTS``, else 6 for OpenRouter (a busy
    free model usually answers on a later try) and 3 for a local server."""
    n = _env_float("LLM_MAX_ATTEMPTS")
    if n is not None:
        return max(1, int(n))
    return 6 if is_openrouter() else 3


def retry_wait(attempt: int, retry_after: Optional[float] = None) -> float:
    """Seconds before try ``attempt + 1``. OpenRouter: 10, 20, 40, 60, 60 s
    with up to 25 % jitter, so parallel batches do not come back in step; at
    least what the server asked for. A local server: 5, 10, 20 s."""
    if is_openrouter():
        base = min(60.0, 10.0 * (2 ** (attempt - 1)))
        wait = base + random.uniform(0, base * 0.25)
    else:
        wait = 5.0 * (2 ** (attempt - 1))
    if retry_after:
        wait = max(wait, min(float(retry_after), 300.0))
    return wait


def _retry_after(resp: httpx.Response) -> Optional[float]:
    try:
        value = float(resp.headers.get("retry-after", ""))
    except ValueError:
        return None
    return value if value > 0 else None


def active() -> bool:
    """True when the moment picker should call the OpenAI-compatible server."""
    return provider() == "openai" and bool(base_url())


def describe() -> Optional[dict]:
    """What ``/api/config`` tells the dashboard, or ``None`` when inactive."""
    if not active():
        return None
    return {"provider": "openai", "model": model_name(), "baseUrl": base_url()}


def _timeout() -> float:
    try:
        return float(os.environ.get("LLM_TIMEOUT") or DEFAULT_TIMEOUT)
    except ValueError:
        return DEFAULT_TIMEOUT


def _headers() -> dict:
    # Ollama ignores the key but the OpenAI client convention (and vLLM with
    # --api-key) wants the header present; "ollama" is the documented placeholder.
    key = (os.environ.get("LLM_API_KEY") or "ollama").strip()
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _client(**kwargs) -> httpx.Client:
    """Factory so tests can swap in ``httpx.MockTransport``."""
    return httpx.Client(timeout=_timeout(), **kwargs)


def _response_formats(schema: Type[BaseModel]):
    name = getattr(schema, "__name__", "response").lower()
    yield {"type": "json_schema",
           "json_schema": {"name": name, "schema": schema.model_json_schema()}}
    yield {"type": "json_object"}
    yield None


def _is_format_rejection(resp: httpx.Response) -> bool:
    if resp.status_code not in (400, 422):
        return False
    body = resp.text.lower()
    return "response_format" in body or "json_schema" in body or "json_object" in body \
        or "format" in body


def generate_json(prompt: str, schema: Type[BaseModel], model: Optional[str] = None,
                  ) -> Tuple[dict, Optional[dict]]:
    """One chat completion that must come back as JSON matching ``schema``.

    Returns ``(parsed_dict, cost_analysis)`` in the exact shape
    ``main._run_gemini_stage`` returns, so the caller does not branch on the
    provider. Raises on HTTP errors, empty bodies and schema violations; the
    retry policy lives in the caller, same as for Gemini.
    """
    import gemini_worker  # local import: keeps this module free of the google SDK

    url = f"{base_url()}/chat/completions"
    model = model or model_name()
    messages = [
        {"role": "system", "content": "You answer with a single JSON object and nothing else."},
        {"role": "user", "content": prompt},
    ]
    last_rejection: Optional[str] = None
    with _client() as client:
        for fmt in _response_formats(schema):
            body = {"model": model, "messages": messages, "temperature": 0.2, "stream": False}
            if fmt is not None:
                body["response_format"] = fmt
            limiter.acquire(requests_per_minute(url))
            resp = client.post(url, json=body, headers=_headers())
            if fmt is not None and _is_format_rejection(resp):
                # The server does not know this response_format flavour; the
                # next loop iteration asks for a looser one.
                last_rejection = resp.text[:200]
                continue
            if resp.status_code >= 400:
                retry_after = _retry_after(resp)
                if resp.status_code == 429:
                    # Over the key's rate: every thread waits, not just this one.
                    limiter.hold(retry_after or 60.0 / max(1.0, requests_per_minute(url) or 1.0))
                raise LLMServerError(
                    f"LLM server {resp.status_code} from {url}: {resp.text[:300]}",
                    resp.status_code, retry_after)
            data = resp.json()
            break
        else:
            raise RuntimeError(
                f"LLM server rejected every response_format variant: {last_rejection}")

    choices = data.get("choices") or []
    text = ""
    if choices:
        msg = choices[0].get("message") or {}
        text = msg.get("content") or ""
        if isinstance(text, list):  # some servers return content parts
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
    parsed = gemini_worker._parse_json_response_text(text)
    # Validate against the same schema Gemini enforces server-side, so a
    # local model that drops a field fails here with a readable error
    # (retried by the caller) instead of deep inside the clip pipeline.
    validated = schema.model_validate(parsed).model_dump()

    usage = data.get("usage") or {}
    # A hosted endpoint may report what the call cost: xAI as
    # ``cost_in_usd_ticks`` (1e-10 USD), OpenRouter as ``cost`` (USD). A local
    # server reports nothing and costs nothing.
    billed = None
    if usage.get("cost_in_usd_ticks") is not None:
        billed = float(usage["cost_in_usd_ticks"]) * 1e-10
    elif isinstance(usage.get("cost"), (int, float)):
        billed = float(usage["cost"])
    cost = {
        "input_tokens": int(usage.get("prompt_tokens") or 0),
        "cached_tokens": int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
        "output_tokens": int(usage.get("completion_tokens") or 0),
        "thinking_tokens": 0,
        "input_cost": 0.0,
        "output_cost": 0.0,
        "total_cost": billed or 0.0,
        "model": model,
        "provider": "openai",
        "price_estimated": False,
        "local": billed is None,
    }
    return validated, cost
