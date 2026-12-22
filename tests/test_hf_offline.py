"""``_hf_offline`` must hand the process back online.

huggingface_hub turns HF_HUB_OFFLINE into a constant when it is imported. On a
fresh machine (a new Colab VM) nothing has imported it when the first speech
model loads: the offline attempt misses, and the retry has to go online to
download it. If the block itself triggers that import with the variable set,
the process stays offline and every job fails on its first transcription.
"""
import os
import sys

import pytest

import transcribe_backends as tb


@pytest.fixture()
def fresh_hub(tmp_path, monkeypatch):
    """A stand-in huggingface_hub, not imported yet, that reads the variable
    the way the real one does."""
    pkg = tmp_path / "huggingface_hub"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "constants.py").write_text(
        "import os\nHF_HUB_OFFLINE = os.environ.get('HF_HUB_OFFLINE') == '1'\n")
    saved = {n: m for n, m in sys.modules.items() if n.split(".")[0] == "huggingface_hub"}
    for name in saved:
        del sys.modules[name]
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    yield
    for name in [n for n in sys.modules if n.split(".")[0] == "huggingface_hub"]:
        del sys.modules[name]
    sys.modules.update(saved)


def _offline():
    import huggingface_hub.constants as c
    return c.HF_HUB_OFFLINE


def test_first_import_inside_the_block_does_not_stick_offline(fresh_hub):
    with tb._hf_offline():
        assert _offline() is True
    assert _offline() is False
    assert "HF_HUB_OFFLINE" not in os.environ


def test_whisper_downloads_when_the_cache_is_empty(fresh_hub, monkeypatch):
    import types
    tries = []

    class WhisperModel:
        def __init__(self, *a, **k):
            tries.append(_offline())
            if _offline():
                raise RuntimeError("not cached, offline mode is enabled")

    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(WhisperModel=WhisperModel))
    monkeypatch.setattr(tb, "_whisper_model", None)
    monkeypatch.setattr(tb, "_whisper_key", None)
    model, _ = tb._get_whisper_model()
    assert isinstance(model, WhisperModel)
    assert tries == [True, False]


def test_a_user_who_set_offline_stays_offline(fresh_hub, monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    with tb._hf_offline():
        pass
    assert _offline() is True and os.environ["HF_HUB_OFFLINE"] == "1"
