"""OpenRouter's free models allow 20 requests a minute per key, and a busy one
answers 503 "service_overloaded" for a while. A job on OpenRouter alone fired
its parallel scoring batches (and their retries) as fast as it could, then
gave up after 3 tries 5-10 s apart. Every request now waits for its slot
(15 a minute by default, ``LLM_RPM``), and a busy model is retried on the
same model, longer.
"""
import json

import httpx
import pytest
from pydantic import BaseModel

import llm_backend


class Pick(BaseModel):
    title: str


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def clock(self):
        return self.now

    def sleep(self, s):
        self.slept.append(round(s, 3))
        self.now += s


def test_requests_are_spaced_to_stay_under_the_rate():
    c = FakeClock()
    lim = llm_backend.RateLimiter(clock=c.clock, sleep=c.sleep)
    stamps = []
    for _ in range(20):
        lim.acquire(15)
        stamps.append(c.now)
    # Never more than 15 in any 60 s window, so never the 20 the key allows.
    for i, t in enumerate(stamps):
        assert sum(1 for u in stamps[i:] if u < t + 60) <= 15
    assert c.slept[0] == 4.0 and len(c.slept) == 19


def test_no_limit_means_no_wait():
    c = FakeClock()
    lim = llm_backend.RateLimiter(clock=c.clock, sleep=c.sleep)
    for _ in range(5):
        assert lim.acquire(0) == 0.0
    assert c.slept == []


def test_a_hold_pushes_the_next_slot_out():
    c = FakeClock()
    lim = llm_backend.RateLimiter(clock=c.clock, sleep=c.sleep)
    lim.acquire(15)
    lim.hold(30)
    lim.acquire(15)
    assert c.slept == [30.0]


def test_defaults_follow_the_server(monkeypatch):
    for name in ("LLM_RPM", "LLM_MAX_ATTEMPTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    assert llm_backend.requests_per_minute() == 15
    assert llm_backend.max_attempts() == 6
    assert llm_backend.label() == "OpenRouter"
    monkeypatch.setenv("LLM_RPM", "10")
    monkeypatch.setenv("LLM_MAX_ATTEMPTS", "4")
    assert llm_backend.requests_per_minute() == 10
    assert llm_backend.max_attempts() == 4
    monkeypatch.delenv("LLM_RPM")
    monkeypatch.delenv("LLM_MAX_ATTEMPTS")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    assert llm_backend.requests_per_minute() == 0
    assert llm_backend.max_attempts() == 3
    assert llm_backend.label() == "LLM server"


def test_openrouter_waits_longer_and_honours_retry_after(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    for attempt, base in ((1, 10), (2, 20), (3, 40), (4, 60), (5, 60)):
        w = llm_backend.retry_wait(attempt)
        assert base <= w <= base * 1.25
    assert llm_backend.retry_wait(1, retry_after=45) >= 45


def _serve(monkeypatch, responses, seen):
    def handler(request):
        seen.append(json.loads(request.content)["model"])
        return responses.pop(0)
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(llm_backend, "_client", lambda **kw: httpx.Client(transport=transport, **kw))


def test_every_request_takes_a_slot_and_a_429_holds_everyone(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("LLM_MODEL", "meta/muse-ember-1.1:free")
    monkeypatch.delenv("LLM_RPM", raising=False)
    c = FakeClock()
    monkeypatch.setattr(llm_backend, "limiter", llm_backend.RateLimiter(clock=c.clock, sleep=c.sleep))
    seen = []
    ok = httpx.Response(200, json={"choices": [{"message": {"content": '{"title": "t"}'}}]})
    _serve(monkeypatch, [httpx.Response(429, headers={"retry-after": "30"}, text="rate"), ok], seen)
    with pytest.raises(llm_backend.LLMServerError) as err:
        llm_backend.generate_json("p", Pick)
    assert err.value.status == 429 and err.value.retry_after == 30
    assert "429" in str(err.value)
    assert llm_backend.generate_json("p", Pick)[0] == {"title": "t"}
    assert c.slept == [30.0]          # the 429's wait, not another try at once
    assert seen == ["meta/muse-ember-1.1:free"] * 2   # always the model asked for


def test_a_busy_model_is_retried_on_the_same_model(monkeypatch):
    main = pytest.importorskip("main")
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "meta/muse-ember-1.1:free")
    monkeypatch.delenv("LLM_MAX_ATTEMPTS", raising=False)
    busy = '{"error":{"message":"Provider returned error","code":503}}'
    seen = []
    ok = httpx.Response(200, json={"choices": [{"message": {"content": '{"title": "t"}'}}]})
    _serve(monkeypatch, [httpx.Response(503, text=busy) for _ in range(4)] + [ok], seen)
    waits = []
    monkeypatch.setattr(main.time, "sleep", waits.append)
    parsed, _ = main._model_stage_call(None, "meta/muse-ember-1.1:free", "p", Pick)
    assert parsed == {"title": "t"}
    assert seen == ["meta/muse-ember-1.1:free"] * 5
    assert len(waits) == 4 and all(w >= 10 for w in waits)


def test_main_uses_the_backend_retry_policy_and_label():
    # main.py needs the ML stack to import; read its source instead.
    import os
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")).read()
    call = src[src.index("def _model_stage_call"):src.index("def _run_stage_split")]
    assert "llm_backend.max_attempts() if use_local else 3" in call
    assert 'llm_backend.retry_wait(attempt, getattr(e, "retry_after", None))' in call
    assert "llm_backend.label()" in call
    assert '"❌ Gemini Error' not in src and "❌ {who} Error" in src
