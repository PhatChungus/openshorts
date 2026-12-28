"""Turn the Colab runtime off once everything it made is on YouTube.

A paid GPU runtime bills until it is deleted, and deleting it wipes every file
on it. So the rule is one-sided: the runtime goes only when nothing is running
and no finished clip exists here alone (each one is on YouTube, or Zernio holds
it with a time to post it). Anything else keeps it on, with the reason.

The API cannot delete the runtime: only the notebook's kernel can. The
launcher's ``wait()`` (cell 3) keeps ``WATCHING`` fresh while it watches, and
deletes the runtime when ``REQUEST`` appears. Without it nothing is offered.
"""
import json
import os
import time

WATCHING = "colab.watching"
REQUEST = "colab.shutdown"
STALE_SECONDS = 60
GRACE_SECONDS = 180            # time to press "keep it running"
GRACE_FAILED_SECONDS = 600     # nothing came out: more time to read why


def folder():
    return os.environ.get("COLAB_WATCH_DIR", "").strip()


def available(now=None) -> bool:
    """The notebook cell that can delete the runtime is watching."""
    try:
        seen = os.path.getmtime(os.path.join(folder() or "/nonexistent", WATCHING))
    except OSError:
        return False
    return (time.time() if now is None else now) - seen < STALE_SECONDS


def verdict(jobs, busy, clips_left):
    """What to do now, from every job this API knows.

    Returns ``(state, detail)``: ``None`` (nobody asked), ``"busy"``,
    ``"blocked"`` (detail: clips that exist only here), ``"ready"`` or
    ``"ready_failed"`` (the jobs that asked made nothing)."""
    asked = [j for j in jobs.values()
             if j.get("colab_off") and j.get("status") in
             ("queued", "processing", "completed", "failed")]
    if not asked:
        return None, 0
    if busy or any(j.get("status") in ("queued", "processing") for j in jobs.values()):
        return "busy", 0
    # Every job's clips count, also those of one that did not ask to shut down.
    left = sum(clips_left(jid, j) for jid, j in jobs.items())
    if left:
        return "blocked", left
    return ("ready" if any(j["status"] == "completed" for j in asked) else "ready_failed"), 0


class Countdown:
    def __init__(self):
        self.reset()

    def reset(self):
        self.state, self.left, self.deadline, self.sent = None, 0, None, False

    def tick(self, state, left, now, can):
        """One look; True when the request has to be written now."""
        if self.sent:
            return False
        self.state, self.left = state, left
        if not can or state not in ("ready", "ready_failed"):
            self.deadline = None
            return False
        if self.deadline is None:
            self.deadline = now + (GRACE_SECONDS if state == "ready" else GRACE_FAILED_SECONDS)
        if now < self.deadline:
            return False
        self.sent = True
        return True

    def public(self, now):
        return {"state": "off" if self.sent else self.state, "clips_left": self.left,
                "seconds_left": (max(0, int(self.deadline - now))
                                 if self.deadline is not None and not self.sent else None)}


def write_request(state):
    path = os.path.join(folder(), REQUEST)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"failed": state == "ready_failed"}, f)
    os.replace(path + ".tmp", path)
