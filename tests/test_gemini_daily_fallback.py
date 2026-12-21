"""Helium first, then Hydrogen, then Flash-Lite once each model's daily quota is spent.

Google counts each model's quota on its own, so a spent daily cap on the
pipeline's model steps through GEMINI_FALLBACK_MODEL
(default: gemini-4-hydrogen,gemini-3.5-flash-lite) until the daily reset;
a per-minute 429 or 503 overload stays on the same model and holds the shared
rate limiter (GEMINI_RPM, default 6/min) so parallel threads back off together."""
import datetime

import pytest

import gemini_model

DAILY = ("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current "
         "quota. Quota exceeded for metric: generativelanguage.googleapis.com/"
         "generate_content_free_tier_requests, limit: 250, model: gemini-helium', "
         "'details': [{'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier'}]}}")
MINUTE = ("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'details': "
          "[{'quotaId': 'GenerateRequestsPerMinutePerProjectPerModel-FreeTier'}, "
          "{'retryDelay': '31s'}]}}")
OVERLOADED = "503 UNAVAILABLE. The model is overloaded. Please try again later."


class FakeClient:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail or {}
        self.models = self

    def generate_content(self, *, model, **kw):
        self.calls.append(model)
        if model in self.fail:
            raise RuntimeError(self.fail[model])
        return f"answer from {model}"


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def clock(self):
        return self.now

    def sleep(self, s):
        self.slept.append(round(s, 3))
        self.now += s


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_RPM", raising=False)
    gemini_model.reset()
    yield
    gemini_model.reset()


def test_helium_answers_while_it_has_quota():
    c = FakeClient()
    assert gemini_model.generate(c, model="gemini-helium", contents="x") == "answer from gemini-helium"
    assert c.calls == ["gemini-helium"]


def test_daily_cap_switches_helium_to_hydrogen_then_flash_lite():
    # Step 1: Helium spent -> Hydrogen answers and subsequent calls go straight to Hydrogen.
    c1 = FakeClient(fail={"gemini-helium": DAILY})
    assert gemini_model.generate(c1, model="gemini-helium", contents="x") == "answer from gemini-4-hydrogen"
    assert gemini_model.generate(c1, model="gemini-helium", contents="y") == "answer from gemini-4-hydrogen"
    assert c1.calls == ["gemini-helium", "gemini-4-hydrogen", "gemini-4-hydrogen"]

    # Step 2: Hydrogen also spends its daily quota -> falls through to Flash-Lite and stays there.
    c2 = FakeClient(fail={"gemini-helium": DAILY, "gemini-4-hydrogen": DAILY})
    assert gemini_model.generate(c2, model="gemini-helium", contents="z") == "answer from gemini-3.5-flash-lite"
    assert gemini_model.generate(c2, model="gemini-helium", contents="w") == "answer from gemini-3.5-flash-lite"
    assert c2.calls == ["gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]


def test_a_model_with_no_quota_on_the_tier_also_falls_back():
    c = FakeClient(fail={"gemini-helium": "429 RESOURCE_EXHAUSTED ... limit: 0, model: gemini-helium"})
    assert gemini_model.generate(c, model="gemini-helium") == "answer from gemini-4-hydrogen"


def test_per_minute_limit_is_left_to_the_callers_retry():
    c = FakeClient(fail={"gemini-helium": MINUTE})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-helium")
    assert c.calls == ["gemini-helium"]
    assert not gemini_model.is_spent("gemini-helium")


def test_other_errors_and_other_models_never_fall_back():
    c = FakeClient(fail={"gemini-helium": "500 INTERNAL", "gemini-3.7-flash": DAILY})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-helium")
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-3.7-flash")  # a stage's own override
    assert c.calls == ["gemini-helium", "gemini-3.7-flash"]


def test_fallback_can_be_turned_off_or_renamed(monkeypatch):
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "none")
    c = FakeClient(fail={"gemini-helium": DAILY})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-helium")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")
    assert gemini_model.generate(c, model="gemini-helium") == "answer from gemini-3.1-flash-lite"


def test_all_models_spent_reports_the_error():
    c = FakeClient(fail={
        "gemini-helium": DAILY,
        "gemini-4-hydrogen": DAILY,
        "gemini-3.5-flash-lite": DAILY,
    })
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-helium")
    assert c.calls == ["gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite"]


def test_quota_comes_back_at_midnight_pacific():
    # 2026-12-15 10:00 UTC = 02:00 PST; reset at 2026-12-16 00:00 PST = 08:00 UTC.
    now = datetime.datetime(2026, 12, 15, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
    gemini_model.mark_spent("gemini-helium", now=now)
    reset = datetime.datetime(2026, 12, 16, 8, 0, tzinfo=datetime.timezone.utc).timestamp()
    assert gemini_model.is_spent("gemini-helium", now=reset - 1)
    assert not gemini_model.is_spent("gemini-helium", now=reset)


def test_gemini_rpm_spaces_requests_and_holds_on_overload(monkeypatch):
    clk = FakeClock()
    monkeypatch.setattr(gemini_model, "limiter", gemini_model.RateLimiter(clock=clk.clock, sleep=clk.sleep))
    assert gemini_model.requests_per_minute() == 6.0  # 10 s between requests

    c = FakeClient()
    for _ in range(3):
        gemini_model.generate(c, model="gemini-helium")
    assert clk.slept == [10.0, 10.0]

    # A per-minute 429 with retryDelay holds the limiter for 31 s.
    c_rpm = FakeClient(fail={"gemini-helium": MINUTE})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c_rpm, model="gemini-helium")
    gemini_model.generate(c, model="gemini-helium")
    assert clk.slept[-1] == 31.0

    # A 503 overload holds the limiter for the default 10 s backoff.
    c_503 = FakeClient(fail={"gemini-helium": OVERLOADED})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c_503, model="gemini-helium")
    gemini_model.generate(c, model="gemini-helium")
    assert clk.slept[-1] == 10.0
