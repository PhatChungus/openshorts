"""Finished clips to the user's YouTube channel through Zernio, always PRIVATE.

Self-host only, with the user's own Zernio key. A job that asked for it uploads
every clip once it is rendered, with the title, description and tags the model
wrote, so the user reviews them in YouTube Studio and publishes the good ones
there. Nothing here can make a video public: ``VISIBILITY`` is a constant, not
an option.

API v2 (v1 is only kept until March 2027). One clip is:
``POST /media/uploads`` -> PUT the file to ``uploadUrl`` ->
``POST /media/uploads/{id}/complete`` -> ``POST /posts`` -> poll ``GET /posts/{id}``.

``STATE_FILE`` in the job's directory records each clip's step, so a restart or
a second click goes on from there and never posts a clip twice. It never holds
the key.
"""
import asyncio
import datetime
import hashlib
import json
import os
import re

import httpx

from social_platforms import youtube_title

BASE_URL = "https://api.zernio.com/v2"
VISIBILITY = "private"
STATE_FILE = ".zernio.json"
ATTEMPTS = 4
POLL_SECONDS = 10.0
POLL_MAX_SECONDS = 900.0
DESCRIPTION_MAX_BYTES = 4900   # YouTube takes 5000 bytes
TAGS_MAX_CHARS = 400           # YouTube takes 500 in all
# A clip over the channel's daily upload limit is handed to Zernio with a time
# to post it, so it no longer needs this machine.
SCHEDULE_AFTER_HOURS = 25
SCHEDULE_PER_DAY = 10
SCHEDULE_GAP_MINUTES = 10
SCHEDULE_CHECK_SECONDS = 30.0

ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_sleep = asyncio.sleep


class ZernioError(Exception):
    """``status`` 0: no answer. ``fatal``: every other clip would fail the same."""

    def __init__(self, message, status=0, code="", fatal=False):
        super().__init__(message)
        self.status, self.code, self.fatal = status, code, fatal


def _client(**kwargs):
    """Factory so tests can swap in ``httpx.MockTransport``."""
    return httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0),
                             follow_redirects=False, **kwargs)


def _error(resp) -> ZernioError:
    try:
        err = resp.json().get("error")
    except Exception:
        err = None
    err = err if isinstance(err, dict) else {"message": err if isinstance(err, str) else ""}
    code = str(err.get("code") or "")
    message = str(err.get("message") or f"HTTP {resp.status_code}")[:300]
    fatal = resp.status_code in (401, 402, 403) or code.startswith("account_")
    if code == "invalid_credentials":
        message = "Zernio refused the API key. Check it in Settings."
    return ZernioError(message, resp.status_code, code, fatal)


def _retry_after(resp, attempt):
    try:
        asked = float(resp.headers.get("retry-after", ""))
    except ValueError:
        asked = 0.0
    return min(120.0, max(asked, 2.0 * 2 ** attempt))


async def _call(client, key, method, path, *, body=None, params=None, idempotency=None):
    """One API call. Repeated on a busy or lost answer: every call made here is
    a read, carries an idempotency key, or (complete) can be said twice."""
    headers = {"Authorization": f"Bearer {key}"}
    if idempotency:
        headers["Idempotency-Key"] = idempotency
    for attempt in range(ATTEMPTS):
        last = attempt == ATTEMPTS - 1
        try:
            resp = await client.request(method, BASE_URL + path, headers=headers,
                                        json=body, params=params)
        except httpx.HTTPError as e:
            if last:
                raise ZernioError(f"Could not reach Zernio ({type(e).__name__}).") from None
            await _sleep(2.0 * 2 ** attempt)
            continue
        if resp.status_code < 300:
            try:
                return resp.json()
            except ValueError:
                raise ZernioError("Zernio sent an answer that is not JSON.") from None
        err = _error(resp)
        busy = (resp.status_code == 429 or resp.status_code >= 500
                or err.code == "idempotency_conflict")
        if last or not busy:
            raise err
        await _sleep(_retry_after(resp, attempt))


async def youtube_accounts(key):
    """The connected YouTube channels of the key's owner."""
    out, cursor = [], None
    async with _client() as client:
        while True:
            params = {"platform": "youtube", "status": "connected",
                      "excludeHidden": "true", "limit": "100"}
            if cursor:
                params["cursor"] = cursor
            page = await _call(client, key, "GET", "/accounts", params=params)
            for a in page.get("data") or []:
                if a.get("platform") == "youtube" and a.get("id"):
                    out.append({"id": str(a["id"]),
                                "name": a.get("displayName") or a.get("username") or str(a["id"]),
                                "needs_reconnection": bool(a.get("needsReconnection"))})
            cursor = (page.get("pagination") or {}).get("nextCursor")
            if not cursor or len(out) >= 500:
                return out


async def pick_account(key, wanted=None):
    """``wanted`` if given, else the only channel there is."""
    if wanted:
        return wanted
    accounts = await youtube_accounts(key)
    if not accounts:
        raise ZernioError("No YouTube channel is connected in your Zernio account.", fatal=True)
    if len(accounts) > 1:
        raise ZernioError("Several YouTube channels are connected in Zernio: choose one in "
                          "Settings.", fatal=True)
    return accounts[0]["id"]


def _plain(text):
    # YouTube refuses titles and descriptions with angle brackets.
    return str(text or "").replace("<", "").replace(">", "").strip()


def clip_texts(clip):
    """(title, description, tags) for YouTube from what the model wrote."""
    title = youtube_title(_plain(clip.get("video_title_for_youtube_short")
                                 or clip.get("title"))) or "Short"
    description = _plain(clip.get("video_description_for_instagram")
                         or clip.get("video_description_for_tiktok")) or title
    description = description.encode()[:DESCRIPTION_MAX_BYTES].decode(errors="ignore")
    tags, used = [], 0
    for tag in re.findall(r"#(\w+)", description):
        if tag.lower() in (t.lower() for t in tags):
            continue
        used += len(tag) + 1
        if used > TAGS_MAX_CHARS:
            break
        tags.append(tag)
    return title, description, tags


def post_body(clip, account_id, media_url, filename, size, external_id):
    title, description, tags = clip_texts(clip)
    options = {"title": title, "visibility": VISIBILITY, "notifySubscribers": False}
    if tags:
        options["tags"] = tags
    return {
        "title": title,
        "content": description,
        "mediaItems": [{"type": "video", "url": media_url, "filename": filename,
                        "size": size, "mimeType": "video/mp4"}],
        "platforms": [{"platform": "youtube", "accountId": account_id,
                       "platformOptions": options}],
        # Said for the post too: a destination without its own falls back to
        # this one, and with neither YouTube gets a PUBLIC video.
        "visibility": VISIBILITY,
        "publishNow": True,
        "externalId": external_id,
    }


# --- state --------------------------------------------------------------------

def load_state(job_dir):
    try:
        with open(os.path.join(job_dir, STATE_FILE), encoding="utf-8") as f:
            state = json.load(f)
        if isinstance(state, dict) and isinstance(state.get("clips"), dict):
            return state
    except (OSError, ValueError):
        pass
    return {"clips": {}, "error": None}


def _save(job_dir, state):
    path = os.path.join(job_dir, STATE_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def public_state(job_dir, total):
    """What the dashboard shows: a status, a title and a Studio link per clip."""
    state = load_state(job_dir)
    clips = []
    for i in range(total):
        rec = state["clips"].get(str(i)) or {}
        video_id = str(rec.get("video_id") or "")
        clips.append({
            "index": i,
            "status": rec.get("status") or "waiting",
            "scheduled_for": rec.get("scheduled_for"),
            "title": rec.get("title"),
            "error": rec.get("error"),
            "url": (f"https://studio.youtube.com/video/{video_id}/edit"
                    if _VIDEO_ID_RE.match(video_id) else None),
        })
    account = str(state.get("account_id") or "")
    return {"clips": clips, "error": state.get("error"),
            "account_id": account if ACCOUNT_ID_RE.match(account) else None}


def clips_left(job_dir, total):
    """How many of the job's clips exist only here: neither on YouTube nor held
    by Zernio with a time to post them."""
    clips = load_state(job_dir)["clips"]
    return sum(1 for i in range(total)
               if (clips.get(str(i)) or {}).get("status") not in ("done", "scheduled"))


# --- one clip -----------------------------------------------------------------

async def _put_file(client, url, path, size):
    from security_utils import assert_public_url
    if not str(url).startswith("https://"):
        raise ZernioError("Zernio gave an upload address that is not https.")
    await asyncio.to_thread(assert_public_url, url)

    async def chunks():
        with open(path, "rb") as f:
            while True:
                block = await asyncio.to_thread(f.read, 1024 * 1024)
                if not block:
                    return
                yield block

    for attempt in range(ATTEMPTS):
        try:
            # No Authorization: the address is signed, and it is not the API's.
            resp = await client.put(url, content=chunks(), timeout=600.0, headers={
                "Content-Type": "video/mp4", "Content-Length": str(size)})
            if resp.status_code < 300:
                return
            problem, again = f"HTTP {resp.status_code}", resp.status_code >= 500
        except httpx.HTTPError as e:
            problem, again = type(e).__name__, True
        if not again or attempt == ATTEMPTS - 1:
            raise ZernioError(f"The clip's file could not be uploaded ({problem}).")
        await _sleep(2.0 * 2 ** attempt)


async def _create(client, key, account_id, job_id, index, clip, path, rec, save):
    """Upload the file and create the post; ``rec['post_id']`` when done.

    The request is written down before it is sent. If its answer is lost, the
    next try sends the very same one under the same idempotency key, and Zernio
    answers with the post it already made instead of making another."""
    if not rec.get("body"):
        size = os.path.getsize(path)
        name = os.path.basename(path)
        tag = hashlib.sha256(f"{job_id}:{index}:{os.urandom(8).hex()}".encode()).hexdigest()[:32]
        up = await _call(client, key, "POST", "/media/uploads", idempotency=f"media-{tag}",
                         body={"filename": f"clip_{index + 1}.mp4",
                               "contentType": "video/mp4", "size": size})
        await _put_file(client, up["uploadUrl"], path, size)
        done = await _call(client, key, "POST", f"/media/uploads/{up['id']}/complete")
        rec["body"] = post_body(clip, account_id, done.get("url") or up["url"], name, size,
                                f"openshorts-{job_id}-{index + 1}")
        rec["key"] = f"post-{tag}"
        rec["sent"] = rec["body"]      # kept to schedule it if the day is full
        save()
    await _send(client, key, rec)


async def _send(client, key, rec):
    """Create the post written down in ``rec``."""
    try:
        post = await _call(client, key, "POST", "/posts", body=rec["body"],
                           idempotency=rec["key"])
    except ZernioError as e:
        if 400 <= e.status < 500 and e.status != 429 and e.code != "idempotency_conflict":
            rec.pop("body", None)      # refused for good: the next try starts over
            rec.pop("key", None)
        raise
    if not post.get("id"):
        raise ZernioError("Zernio did not say which post it created.")
    rec["post_id"] = str(post["id"])
    rec.pop("body", None)
    rec.pop("key", None)


def _read_leg(rec, post):
    """Bring ``rec`` up to date with the post; True when it is settled."""
    leg = next((p for p in post.get("platforms") or [] if p.get("platform") == "youtube"), {})
    status = leg.get("status")
    if status == "published":
        rec.pop("sent", None)
        rec.pop("scheduled_for", None)
        rec.update(status="done", video_id=leg.get("platformPostId"), error=None)
        seen = (leg.get("platformOptions") or {}).get("visibility") or post.get("visibility")
        if seen and seen != VISIBILITY:
            rec["error"] = f"Zernio reports this video as {seen}: check it in YouTube Studio."
        return True
    if status in ("failed", "cancelled"):
        why = (leg.get("error") or {}).get("message") or f"YouTube upload {status}"
        rec.update(status="failed", error=str(why)[:300])
        rec.pop("post_id", None)       # nothing on the channel: a retry posts anew
        rec.pop("scheduled_for", None)
        return True
    if status == "pending" and (rec.get("scheduled_for") or "") > _iso(_now()):
        rec.update(status="scheduled", error=None)
        return True
    return False


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _day_is_full(rec):
    why = str(rec.get("error") or "").lower()
    return rec.get("status") == "failed" and "limit" in why and ("daily" in why or "upload limit" in why)


async def _schedule_rest(client, key, state, save):
    """Clips refused because the channel's day is full: posted again by Zernio
    from tomorrow on, from the file it already has. Still private: Zernio keeps
    a private video private at its time (only a public one is released)."""
    full = [r for r in state["clips"].values() if _day_is_full(r) and r.get("sent")]
    start = _now() + datetime.timedelta(hours=SCHEDULE_AFTER_HOURS)
    booked = []
    for n, rec in enumerate(full):
        when = _iso(start + datetime.timedelta(days=n // SCHEDULE_PER_DAY,
                                               minutes=n % SCHEDULE_PER_DAY * SCHEDULE_GAP_MINUTES))
        tag = os.urandom(16).hex()
        body = {k: v for k, v in rec["sent"].items() if k != "publishNow"}
        body.update(scheduledFor=when, externalId=f"openshorts-later-{tag}")
        # Written down before it is sent, like any other post.
        rec.update(body=body, key=f"post-{tag}", scheduled_for=when)
        save()
        try:
            await _send(client, key, rec)
        except ZernioError as e:
            rec["error"] = f"{rec['error']} Zernio could not schedule it: {e}"
            if not rec.get("body"):
                rec.pop("scheduled_for", None)
            save()
            if e.fatal:
                break
            continue
        rec.update(status="scheduled", error=None)
        booked.append(rec)
        save()
    if not booked:
        return
    # A second look: one refused right away must not count as taken care of.
    await _sleep(SCHEDULE_CHECK_SECONDS)
    for rec in booked:
        try:
            _read_leg(rec, await _call(client, key, "GET", f"/posts/{rec['post_id']}"))
        except ZernioError:
            pass
    save()


async def upload_job(job_dir, job_id, clips, key, account_id=None):
    """Upload ``clips`` ([(clip dict, file path)]) that are not on the channel
    yet, then wait for YouTube to take them. Never raises for a refused clip:
    the reason goes in the state."""
    state = load_state(job_dir)
    state["error"] = None

    def save():
        _save(job_dir, state)

    try:
        save()
        waiting = {}
        async with _client() as client:
            try:
                account_id = await pick_account(key, account_id)
                state["account_id"] = account_id
                for i, (clip, path) in enumerate(clips):
                    rec = state["clips"].setdefault(str(i), {})
                    if rec.get("status") == "done":
                        continue
                    rec.update(title=clip_texts(clip)[0], error=None)
                    if not rec.get("post_id"):
                        rec["status"] = "uploading"
                        save()
                        try:
                            if not os.path.isfile(path):
                                raise ZernioError("The clip's file is gone.")
                            await _create(client, key, account_id, job_id, i, clip, path,
                                          rec, save)
                        except ZernioError as e:
                            rec.update(status="failed", error=str(e))
                            save()
                            if e.fatal:
                                raise
                            continue
                    rec["status"] = "publishing"
                    waiting[i] = rec
                    save()
            except ZernioError as e:
                state["error"] = str(e)
                save()
            waited = 0.0
            while waiting and waited < POLL_MAX_SECONDS:
                await _sleep(POLL_SECONDS)
                waited += POLL_SECONDS
                for i, rec in list(waiting.items()):
                    try:
                        post = await _call(client, key, "GET", f"/posts/{rec['post_id']}")
                    except ZernioError as e:
                        if e.status in (401, 403, 404):
                            rec["error"] = str(e)
                            del waiting[i]
                        continue
                    if _read_leg(rec, post):
                        del waiting[i]
                save()
            for rec in waiting.values():
                rec["error"] = "Zernio is still working on it: check again in a few minutes."
            if not state["error"]:
                await _schedule_rest(client, key, state, save)
        save()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        # The type only: a message could quote a signed address.
        state["error"] = f"The upload stopped on an unexpected error ({type(e).__name__})."
        save()
    done = sum(1 for r in state["clips"].values() if r.get("status") == "done")
    later = sum(1 for r in state["clips"].values() if r.get("status") == "scheduled")
    print(f"📺 [zernio] {job_id}: {done} of {len(clips)} clip(s) on YouTube as private"
          + (f", {later} scheduled" if later else "")
          + (f"; {state['error']}" if state["error"] else ""))
    return state
