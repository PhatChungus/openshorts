"""Finished clips to YouTube through Zernio: private always, once each, and the
user's key nowhere on disk."""
import asyncio
import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app as app_module
import security_utils
import zernio

KEY = "sk_very_secret"
JOB = "11111111-2222-3333-4444-555555555555"
CLIP = {"video_title_for_youtube_short": "Big <moment> " + "x" * 120,
        "video_description_for_instagram": "He did it #gta #RP #gta",
        "video_url": f"/videos/{JOB}/a_clip_1.mp4"}


class Fake:
    """Zernio v2 as its SDK types describe it."""

    def __init__(self):
        self.posts, self.by_key, self.puts, self.calls = {}, {}, [], []
        self.accounts = [{"id": "acc1", "platform": "youtube", "username": "me", "displayName": "Me",
                          "needsReconnection": False}]
        self.lose_first_answer = False
        self.refuse = {}        # title -> (status, error)
        self.leg = {"status": "published", "platformPostId": "abcDEF12345"}

    def __call__(self, req):
        path = req.url.path
        self.calls.append((req.method, path))
        if req.url.host == "bucket.example.com":
            assert "authorization" not in req.headers
            assert req.headers["content-length"] == str(len(req.content))
            self.puts.append(req.content)
            return httpx.Response(200)
        assert req.url.host == "api.zernio.com"
        if req.headers["authorization"] != f"Bearer {KEY}":
            return httpx.Response(401, json={"error": {"code": "invalid_credentials", "message": "no"}})
        if path == "/v2/accounts":
            assert req.url.params["platform"] == "youtube"
            return httpx.Response(200, json={"data": self.accounts,
                                             "pagination": {"nextCursor": None, "hasMore": False}})
        if path == "/v2/media/uploads":
            assert req.headers["idempotency-key"]
            return httpx.Response(201, json={"id": "up1", "uploadUrl": "https://bucket.example.com/x?sig=1",
                                             "url": "https://media.example.com/x.mp4", "expiresIn": 3600})
        if path == "/v2/media/uploads/up1/complete":
            return httpx.Response(200, json={"id": "up1", "url": "https://media.example.com/x.mp4",
                                             "status": "completed"})
        if path == "/v2/posts":
            body, k = json.loads(req.content), req.headers["idempotency-key"]
            if body["title"] in self.refuse:
                status, err = self.refuse[body["title"]]
                return httpx.Response(status, json={"error": err})
            if k in self.by_key:
                assert self.posts[self.by_key[k]] == body
            else:
                self.by_key[k] = f"post{len(self.posts) + 1}"
                self.posts[self.by_key[k]] = body
            if self.lose_first_answer:
                self.lose_first_answer = False
                raise httpx.ReadTimeout("lost")
            return httpx.Response(202, json={"id": self.by_key[k], "status": "publishing"})
        if path.startswith("/v2/posts/"):
            return httpx.Response(200, json={"id": path.rsplit("/", 1)[1], "visibility": "private",
                                             "platforms": [{"platform": "youtube", **self.leg}]})
        raise AssertionError(path)


@pytest.fixture()
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(zernio, "_client",
                        lambda **k: httpx.AsyncClient(transport=httpx.MockTransport(f)))
    monkeypatch.setattr(security_utils, "assert_public_url", lambda u: None)

    async def no_sleep(_):
        await asyncio.sleep(0)
    monkeypatch.setattr(zernio, "_sleep", no_sleep)
    return f


@pytest.fixture()
def clip_files(tmp_path):
    out = []
    for i in range(3):
        p = tmp_path / f"a_clip_{i + 1}.mp4"
        p.write_bytes(b"video" * (i + 1))
        out.append(({**CLIP, "video_title_for_youtube_short": f"Clip {i + 1}"}, str(p)))
    return out


def _upload(d, clips, key=KEY, account=None):
    return asyncio.run(zernio.upload_job(str(d), JOB, clips, key, account))


def test_every_clip_goes_up_private_with_its_texts(fake, tmp_path, clip_files):
    clip_files[0] = (CLIP, clip_files[0][1])
    state = _upload(tmp_path, clip_files)
    assert [c["status"] for c in state["clips"].values()] == ["done"] * 3
    assert fake.puts == [b"video", b"video" * 2, b"video" * 3]
    for body in fake.posts.values():
        assert body["visibility"] == "private"
        (leg,) = body["platforms"]
        assert leg["platform"] == "youtube" and leg["accountId"] == "acc1"
        assert leg["platformOptions"]["visibility"] == "private"
        assert body["publishNow"] is True
    first = fake.posts["post1"]
    assert len(first["title"]) <= 100 and "<" not in first["title"]
    assert first["content"] == "He did it #gta #RP #gta"
    assert first["platforms"][0]["platformOptions"]["tags"] == ["gta", "RP"]
    seen = zernio.public_state(str(tmp_path), 3)
    assert seen["clips"][0]["url"] == "https://studio.youtube.com/video/abcDEF12345/edit"
    assert KEY not in (tmp_path / zernio.STATE_FILE).read_text()


def test_a_second_run_uploads_nothing_again(fake, tmp_path, clip_files):
    _upload(tmp_path, clip_files)
    _upload(tmp_path, clip_files)
    assert len(fake.posts) == len(fake.puts) == 3


def test_a_lost_answer_never_posts_twice(fake, tmp_path, clip_files, monkeypatch):
    # Lost with no tries left: the NEXT run sends the same request again.
    monkeypatch.setattr(zernio, "ATTEMPTS", 1)
    fake.lose_first_answer = True
    state = _upload(tmp_path, clip_files[:1])
    assert state["clips"]["0"]["status"] == "failed" and len(fake.posts) == 1
    state = _upload(tmp_path, clip_files[:1])
    assert state["clips"]["0"]["status"] == "done"
    assert len(fake.posts) == 1 and len(fake.puts) == 1


def test_a_refused_clip_does_not_stop_the_others(fake, tmp_path, clip_files):
    fake.refuse["Clip 2"] = (409, {"code": "duplicate_content", "message": "Already posted"})
    state = _upload(tmp_path, clip_files)
    assert [state["clips"][k]["status"] for k in "012"] == ["done", "failed", "done"]
    assert state["clips"]["1"]["error"] == "Already posted"
    fake.refuse.clear()
    assert _upload(tmp_path, clip_files)["clips"]["1"]["status"] == "done"


def test_a_bad_key_stops_at_once(fake, tmp_path, clip_files):
    state = _upload(tmp_path, clip_files, key="sk_wrong", account="acc1")
    assert "refused the API key" in state["error"]
    assert fake.calls == [("POST", "/v2/media/uploads")]


def test_several_channels_need_a_choice(fake, tmp_path, clip_files):
    fake.accounts.append({**fake.accounts[0], "id": "acc2"})
    assert "choose one" in _upload(tmp_path, clip_files)["error"]
    assert not fake.posts
    _upload(tmp_path, clip_files, account="acc2")
    assert {b["platforms"][0]["accountId"] for b in fake.posts.values()} == {"acc2"}
    assert zernio.public_state(str(tmp_path), 3)["account_id"] == "acc2"


def test_a_video_youtube_refused_says_why_and_can_be_retried(fake, tmp_path, clip_files):
    fake.leg = {"status": "failed", "error": {"message": "Daily upload limit"}}
    state = _upload(tmp_path, clip_files[:1])
    assert state["clips"]["0"]["error"] == "Daily upload limit"
    fake.leg = {"status": "published", "platformPostId": "abcDEF12345"}
    assert _upload(tmp_path, clip_files[:1])["clips"]["0"]["status"] == "done"


def test_a_video_that_did_not_come_out_private_is_flagged(fake, tmp_path, clip_files):
    fake.leg["platformOptions"] = {"visibility": "public"}
    assert "public" in _upload(tmp_path, clip_files[:1])["clips"]["0"]["error"]


# --- the API ------------------------------------------------------------------

@pytest.fixture()
def job(tmp_path, monkeypatch, clip_files):
    monkeypatch.setattr(app_module, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.delenv("ZERNIO_API_KEY", raising=False)
    d = tmp_path / JOB
    d.mkdir()
    (d / "a_clip_1.mp4").write_bytes(b"video")
    record = {"status": "completed", "logs": [], "result": {"clips": [dict(CLIP)]}}
    monkeypatch.setitem(app_module.jobs, JOB, record)
    return record


def test_the_delivery_uploads_only_when_asked(fake, job):
    asyncio.run(app_module._zernio_deliver(JOB, job))
    assert not fake.calls
    job["zernio"] = {"key": KEY, "account_id": None}
    job["status"] = "failed"
    asyncio.run(app_module._zernio_deliver(JOB, job))
    assert not fake.calls
    job["status"] = "completed"
    asyncio.run(app_module._zernio_deliver(JOB, job))
    assert len(fake.posts) == 1


def test_button_and_status(fake, job):
    with TestClient(app_module.app) as c:
        assert c.get(f"/api/zernio/status/{JOB}").json()["clips"][0]["status"] == "waiting"
        assert c.post(f"/api/zernio/upload/{JOB}", json={}).status_code == 400   # no key
        r = c.post(f"/api/zernio/upload/{JOB}", json={"account_id": "acc1"},
                   headers={"X-Zernio-Key": KEY})
        assert r.json() == {"started": True}
        for _ in range(100):
            s = c.get(f"/api/zernio/status/{JOB}").json()
            if not s["active"]:
                break
            time.sleep(0.02)
        assert s["clips"][0]["status"] == "done"


def test_accounts_route(fake, job):
    c = TestClient(app_module.app)
    r = c.get("/api/zernio/accounts", headers={"X-Zernio-Key": KEY})
    assert r.json() == {"accounts": [{"id": "acc1", "name": "Me", "needs_reconnection": False}]}
    r = c.get("/api/zernio/accounts", headers={"X-Zernio-Key": "sk_wrong"})
    assert r.status_code == 400 and "refused" in r.json()["detail"]


def test_choice_and_cloud(monkeypatch, job):
    from fastapi import HTTPException
    assert app_module.zernio_choice(None, None, KEY) is None
    assert app_module.zernio_choice("1", "", KEY) == {"key": KEY, "account_id": None}
    for args in (("1", None, ""), ("1", "../x", KEY)):
        with pytest.raises(HTTPException):
            app_module.zernio_choice(*args)
    monkeypatch.setattr(app_module, "BILLING_ENABLED", True)
    assert app_module.zernio_choice("1", "acc1", KEY) is None
    with pytest.raises(HTTPException) as e:
        app_module._zernio_self_host()
    assert e.value.status_code == 404


def test_the_manifest_keeps_the_channel_never_the_key(job):
    app_module._write_resume_manifest(JOB, ["x"], 0, None, None, False, zernio_account="acc1")
    text = open(os.path.join(app_module.OUTPUT_DIR, JOB, app_module._RESUME_FILE)).read()
    assert json.loads(text)["zernio_account"] == "acc1" and KEY not in text


# --- the channel's day is full ------------------------------------------------

LIMIT = {"status": "failed", "error": {"message": "YouTube daily upload limit reached for this channel. "
                                                  "Please try again tomorrow."}}


def test_clips_over_the_daily_limit_are_scheduled_private(fake, tmp_path, clip_files, monkeypatch):
    legs = {"post1": fake.leg, "post2": LIMIT, "post3": LIMIT}
    real = Fake.__call__

    def by_post(self, req):
        name = req.url.path.rsplit("/", 1)[1]
        if req.method == "GET" and name.startswith("post") and name != "posts":
            self.leg = legs.get(name, {"status": "pending"})
        return real(self, req)
    monkeypatch.setattr(Fake, "__call__", by_post)
    state = _upload(tmp_path, clip_files)
    assert [state["clips"][k]["status"] for k in "012"] == ["done", "scheduled", "scheduled"]
    assert len(fake.puts) == 3                    # the files are not sent again
    later = [fake.posts["post4"], fake.posts["post5"]]
    for body in later:
        assert "publishNow" not in body and body["scheduledFor"].endswith("Z")
        assert body["visibility"] == body["platforms"][0]["platformOptions"]["visibility"] == "private"
    assert later[0]["scheduledFor"] < later[1]["scheduledFor"]
    assert zernio.clips_left(str(tmp_path), 3) == 0
    _upload(tmp_path, clip_files)                 # looks again, posts nothing new
    assert len(fake.posts) == 5 and zernio.clips_left(str(tmp_path), 3) == 0


def test_a_schedule_that_is_refused_too_is_not_taken_care_of(fake, tmp_path, clip_files):
    fake.leg = LIMIT
    state = _upload(tmp_path, clip_files[:1])
    assert state["clips"]["0"]["status"] == "failed"
    assert zernio.clips_left(str(tmp_path), 1) == 1


def test_other_failures_are_not_scheduled(fake, tmp_path, clip_files):
    fake.leg = {"status": "failed", "error": {"message": "Video too long"}}
    _upload(tmp_path, clip_files[:1])
    assert len(fake.posts) == 1
