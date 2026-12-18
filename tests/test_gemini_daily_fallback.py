"""Helium first, Flash-Lite once Helium's daily quota is spent.

Google counts each model's quota on its own, so a spent daily cap on the
pipeline's model is answered by GEMINI_FALLBACK_MODEL until the daily reset;
a per-minute 429 stays on the same model for the caller's own retries."""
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


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_MODEL", raising=False)
    gemini_model.reset()
    yield
    gemini_model.reset()


def test_helium_answers_while_it_has_quota():
    c = FakeClient()
    assert gemini_model.generate(c, model="gemini-helium", contents="x") == "answer from gemini-helium"
    assert c.calls == ["gemini-helium"]


def test_daily_cap_switches_to_flash_lite_and_stays_there():
    c = FakeClient(fail={"gemini-helium": DAILY})
    assert gemini_model.generate(c, model="gemini-helium", contents="x") == "answer from gemini-3.5-flash-lite"
    # The next call goes straight to Flash-Lite: no knocking on a shut door.
    assert gemini_model.generate(c, model="gemini-helium", contents="y") == "answer from gemini-3.5-flash-lite"
    assert c.calls == ["gemini-helium", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]


def test_a_model_with_no_quota_on_the_tier_also_falls_back():
    c = FakeClient(fail={"gemini-helium": "429 RESOURCE_EXHAUSTED ... limit: 0, model: gemini-helium"})
    assert gemini_model.generate(c, model="gemini-helium") == "answer from gemini-3.5-flash-lite"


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


def test_flash_lite_spent_too_reports_the_error():
    c = FakeClient(fail={"gemini-helium": DAILY, "gemini-3.5-flash-lite": DAILY})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-helium")


def test_quota_comes_back_at_midnight_pacific():
    # 2026-12-15 10:00 UTC = 02:00 PST; reset at 2026-12-16 00:00 PST = 08:00 UTC.
    now = datetime.datetime(2026, 12, 15, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
    gemini_model.mark_spent("gemini-helium", now=now)
    reset = datetime.datetime(2026, 12, 16, 8, 0, tzinfo=datetime.timezone.utc).timestamp()
    assert gemini_model.is_spent("gemini-helium", now=reset - 1)
    assert not gemini_model.is_spent("gemini-helium", now=reset)
