"""A restored dashboard session whose job the server no longer has.

Cloud drops finished jobs after JOB_RETENTION_SECONDS (1 h) and keeps their
clips in History. A browser reopened later restored the saved "processing"
session and polled /api/status forever: every 404 was only logged, so the
screen sat on "waiting for clips..." with empty logs. The poll must give up on
a gone job and send the user to History.

Only the API's own 404 means gone. On Colab the dashboard is reached through
Colab's port proxy, which answers 404 with its own page while the API is down
or restarting; treating that as gone wiped a running job's project mid-run
("That project is no longer open"). A 404 that is not OpenShorts' JSON error
is retried like any other failure, then pauses the poll with a Retry button.
"""
import json
import os
import shutil
import subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE = os.path.join(REPO, "dashboard", "src", "lib", "jobPoll.js")
APP = os.path.join(REPO, "dashboard", "src", "App.jsx")


def _decide(cases, from_server=True):
    """Run pollFailureAction over [(status|None, failures), ...] in node.
    ``from_server``: the error body was the API's own JSON."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = (
        "const m = await import(process.argv[1]);"
        "const cases = JSON.parse(process.argv[2]);"
        "const api = process.argv[3] === '1';"
        "console.log(JSON.stringify(cases.map(([s, n]) => m.pollFailureAction("
        "  s === null ? new Error('network') : new m.JobPollError(s, api), n))));"
    )
    out = subprocess.run(
        [node, "--input-type=module", "-e", script, "file://" + MODULE, json.dumps(cases),
         "1" if from_server else "0"],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def test_purged_or_foreign_job_stops_the_poll_at_once():
    assert _decide([[404, 1], [410, 1]]) == ["gone", "gone"]
    # 403 comes from a reverse proxy (e.g. Colab iframe auth expiry), never app.py.
    assert _decide([[403, 1]]) == ["disconnected"]


def test_a_proxy_404_is_not_a_gone_job():
    # Colab's port proxy while the API is down: retried, then paused, never wiped.
    assert _decide([[404, 1], [410, 1], [404, 59]], from_server=False) == ["retry"] * 3
    assert _decide([[404, 60]], from_server=False) == ["disconnected"]


def _error_from(status, body, content_type):
    """jobPollError over a fetch Response built in node: [status, fromServer]."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = (
        "const m = await import(process.argv[1]);"
        "const res = new Response(process.argv[3], {status: Number(process.argv[2]),"
        "  headers: {'content-type': process.argv[4]}});"
        "const e = await m.jobPollError(res);"
        "console.log(JSON.stringify([e.status, e.fromServer]));"
    )
    out = subprocess.run(
        [node, "--input-type=module", "-e", script, "file://" + MODULE,
         str(status), body, content_type],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def test_only_the_apis_own_json_error_counts_as_from_server():
    assert _error_from(404, '{"detail": "Job not found"}', "application/json") == [404, True]
    assert _error_from(404, "<html><body>Not Found</body></html>", "text/html") == [404, False]
    assert _error_from(404, "", "text/plain") == [404, False]
    assert _error_from(404, '{"error": "nope"}', "application/json") == [404, False]


def test_transient_failures_keep_polling_until_the_ceiling():
    assert _decide([[502, 1], [500, 5], [None, 1], [None, 59]]) == ["retry"] * 4
    assert _decide([[502, 60], [None, 60]]) == ["disconnected", "disconnected"]


def test_app_ends_the_poll_and_drops_the_saved_session():
    src = open(APP).read()
    poll = src[src.index("const pollJob"):src.index("function App()")]
    assert "throw await jobPollError(res)" in poll
    effect = src[src.index("pollFailureAction(e, failures)") - 400:
                 src.index("pollFailureAction(e, failures)") + 800]
    assert "failures += 1" in effect
    assert "stop();" in effect     # ends the self-scheduling poll
    # handleReset sets status to idle, which removes the saved session.
    assert "handleResetRef.current()" in effect
    assert "setActiveTab('history')" in effect
    assert "setJobGone(true)" in effect
    assert "action === 'disconnected'" in effect
    assert "setPollDisconnected(true)" in effect
