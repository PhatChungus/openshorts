"""The Colab runtime goes only when no clip would be lost with it."""
import os
import sys
import types

import pytest
from fastapi.testclient import TestClient

import app as app_module
import colab_shutdown as cs
from colab import launcher

DONE = {"status": "completed", "colab_off": True}


def _v(jobs, busy=False, left=0):
    return cs.verdict(jobs, busy, lambda jid, j: left if j["status"] == "completed" else 0)


def test_verdict():
    assert _v({"a": {"status": "completed"}}) == (None, 0)           # nobody asked
    assert _v({"a": DONE}) == ("ready", 0)
    assert _v({"a": DONE}, busy=True)[0] == "busy"
    assert _v({"a": DONE, "b": {"status": "queued"}})[0] == "busy"   # another video waits
    assert _v({"a": DONE}, left=2) == ("blocked", 2)
    # Another job's clips that were never uploaded would be lost as well.
    assert _v({"a": {**DONE, "status": "failed"}, "b": {"status": "completed"}}, left=3) == ("blocked", 3)
    assert _v({"a": {**DONE, "status": "failed"}}) == ("ready_failed", 0)


def test_countdown_restarts_and_fires_once():
    c = cs.Countdown()
    assert not c.tick("ready", 0, 0, True)
    assert c.public(60)["seconds_left"] == cs.GRACE_SECONDS - 60
    assert not c.tick("busy", 0, 100, True) and c.public(100)["seconds_left"] is None
    assert not c.tick("ready", 0, 200, True)
    assert not c.tick("ready", 0, 199 + cs.GRACE_SECONDS, True)
    assert c.tick("ready", 0, 200 + cs.GRACE_SECONDS, True)
    assert not c.tick("ready", 0, 900 + cs.GRACE_SECONDS, True)
    assert c.public(0)["state"] == "off"


def test_no_countdown_when_the_notebook_is_not_watching():
    c = cs.Countdown()
    c.tick("ready", 0, 0, False)
    assert not c.tick("ready", 0, 10 ** 6, False)


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("COLAB_WATCH_DIR", str(tmp_path))
    monkeypatch.setattr(app_module, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(app_module, "jobs", {})
    for name in ("saas_jobs", "publish_jobs", "_dirs_in_flight"):
        monkeypatch.setattr(app_module, name, {})
    for name in ("_running_jobs", "_delivering_jobs", "_zernio_active"):
        monkeypatch.setattr(app_module, name, set())
    monkeypatch.setattr(app_module, "_colab_countdown", cs.Countdown())
    (tmp_path / cs.WATCHING).touch()
    return tmp_path


def _finished(api, clip):
    d = api / "output" / "j"
    d.mkdir(parents=True)
    app_module.jobs["j"] = {**DONE, "result": {"clips": [{}]}}
    app_module.zernio._save(str(d), {"clips": {"0": {"status": clip}}, "error": None})


def test_the_request_is_written_after_the_countdown(api, monkeypatch):
    _finished(api, "scheduled")
    monkeypatch.setattr(cs, "available", lambda now=None: True)
    assert not app_module._colab_look(0)
    assert not (api / cs.REQUEST).exists()
    assert app_module._colab_look(cs.GRACE_SECONDS)
    assert (api / cs.REQUEST).exists()


def test_a_failed_clip_keeps_it_on(api):
    _finished(api, "failed")
    app_module._colab_look(0)
    assert not app_module._colab_look(10 ** 6)
    got = TestClient(app_module.app).get("/api/colab").json()
    assert (got["state"], got["clips_left"], got["seconds_left"]) == ("blocked", 1, None)


def test_keep_it_running(api, monkeypatch):
    _finished(api, "done")
    monkeypatch.setattr(cs, "available", lambda now=None: True)
    app_module._colab_look(0)
    assert TestClient(app_module.app).post("/api/colab/keep").json() == {"kept": True}
    assert not app_module._colab_look(10 ** 6)


def test_nothing_of_it_outside_colab(monkeypatch):
    monkeypatch.delenv("COLAB_WATCH_DIR", raising=False)
    c = TestClient(app_module.app)
    assert c.get("/api/colab").status_code == 404
    assert c.post("/api/colab/keep").status_code == 404
    assert c.get("/api/config").json()["colab"] is False
    assert not cs.available()


# --- the notebook side --------------------------------------------------------

@pytest.fixture()
def nb(tmp_path, monkeypatch):
    gone = []
    colab = types.ModuleType("google.colab")
    colab.runtime = types.SimpleNamespace(unassign=lambda: gone.append(1))
    monkeypatch.setitem(sys.modules, "google.colab", colab)
    monkeypatch.setattr(launcher, "in_colab", lambda: True)
    monkeypatch.setattr(launcher, "_running_pid", lambda: 1)
    monkeypatch.setattr(launcher, "WATCHING", tmp_path / cs.WATCHING)
    monkeypatch.setattr(launcher, "SHUTDOWN", tmp_path / cs.REQUEST)
    monkeypatch.setattr(launcher, "LOG", tmp_path / "log")
    monkeypatch.setenv("COLAB_WATCH_DIR", str(tmp_path))
    return tmp_path, gone


def test_wait_deletes_the_runtime_when_asked(nb, monkeypatch):
    folder, gone = nb
    cs.write_request("ready")          # one left from before is not an order
    looks = []

    def sleep(_):
        looks.append(cs.available())
        assert len(looks) < 5
        if len(looks) == 2:
            assert not gone
            cs.write_request("ready")
    monkeypatch.setattr(launcher.time, "sleep", sleep)
    launcher.wait()
    assert gone == [1] and looks[:2] == [True, True]
    assert not cs.available()


def test_stopping_the_cell_deletes_nothing(nb, monkeypatch):
    _, gone = nb

    def sleep(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(launcher.time, "sleep", sleep)
    launcher.wait()
    assert not gone and not cs.available()


def test_both_sides_agree_on_the_files():
    env = launcher.server_env({}, {}, gpu=False)
    assert os.path.join(env["COLAB_WATCH_DIR"], cs.WATCHING) == str(launcher.WATCHING)
    assert os.path.join(env["COLAB_WATCH_DIR"], cs.REQUEST) == str(launcher.SHUTDOWN)
