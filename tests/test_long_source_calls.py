"""A long source (a whole stream) makes many model calls: few enough for a free
daily allowance, and one that fails must not lose the job."""
import pytest

pytest.importorskip("scenedetect")  # main.py needs the video stack

import gemini_model  # noqa: E402
import gemini_worker  # noqa: E402
import main  # noqa: E402


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("LLM_BASE_URL", "LLM_PROVIDER", "LLM_SCORE_BATCH", "GEMINI_MODEL",
              "GEMINI_FALLBACK_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_RPM", "0")
    gemini_model.reset()
    yield
    gemini_model.reset()


def test_long_sources_get_bigger_batches_not_more_calls(monkeypatch):
    assert main.score_batch_for(30) == 8
    assert main.score_batch_for(360) == 30
    monkeypatch.setenv("LLM_SCORE_BATCH", "5")          # pinned for Gemini
    assert main.score_batch_for(360) == 5
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("LLM_SCORE_BATCH", "8")          # what app.py sets
    assert main.score_batch_for(360) == 30
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_SCORE_BATCH", "3")          # a local context
    assert main.score_batch_for(360) == 3


@pytest.mark.parametrize("workers", [1, 4])
def test_one_failed_batch_keeps_the_rest(workers, capsys):
    def run(job):
        if job == 2:
            raise RuntimeError("503 overloaded")
        return [job], [{"c": job}]
    assert main._run_batches([1, 2, 3], run, workers, "scoring") == ([1, 3], [{"c": 1}, {"c": 3}])
    assert "1 of 3 scoring calls failed" in capsys.readouterr().out


def test_every_batch_failing_or_a_block_still_raises():
    def down(job):
        raise RuntimeError("503")
    with pytest.raises(RuntimeError):
        main._run_batches([1, 2], down, 2, "scoring")

    def blocked(job):
        if job == 1:
            raise gemini_worker.GeminiBlockedError("blocked")
        return [job], []
    with pytest.raises(gemini_worker.GeminiBlockedError):
        main._run_batches([1, 2], blocked, 2, "scoring")


class _Client:
    def __init__(self, errors):
        self.errors, self.asked = errors, []
        self.models = self

    def generate_content(self, model, **_):
        self.asked.append(model)
        if model in self.errors:
            raise RuntimeError(self.errors[model])
        return model


MISSING = "404 NOT_FOUND. {'message': 'models/gemini-helium is not found for API version v1beta'}"
BUSY = "503 UNAVAILABLE. The model is overloaded."


def test_a_model_the_key_cannot_see_is_skipped_from_then_on():
    c = _Client({"gemini-helium": MISSING})
    assert gemini_model.generate(c, model="gemini-helium") == "gemini-4-hydrogen"
    gemini_model.generate(c, model="gemini-helium")
    assert c.asked == ["gemini-helium", "gemini-4-hydrogen", "gemini-4-hydrogen"]


def test_a_busy_model_is_switched_only_on_the_last_try():
    c = _Client({"gemini-helium": BUSY})
    with pytest.raises(RuntimeError):
        gemini_model.generate(c, model="gemini-helium")
    assert c.asked == ["gemini-helium"]
    assert gemini_model.generate(c, model="gemini-helium",
                                 switch_when_busy=True) == "gemini-4-hydrogen"
    assert not gemini_model.is_spent("gemini-helium")


def test_a_spent_daily_allowance_is_not_retried(monkeypatch):
    calls = []

    def spent(*a, **k):
        calls.append(1)
        raise RuntimeError("LLM server 429: Rate limit exceeded: free-models-per-day")
    monkeypatch.setenv("LLM_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(main.llm_backend, "generate_json", spent)
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError):
        main._model_stage_call(None, "openrouter/free", "p", None)
    assert len(calls) == 1
