// What the dashboard does when a /api/status poll fails.
//
// A session restored from localStorage can point at a job the server no longer
// has: the Cloud sweep drops finished jobs after JOB_RETENTION_SECONDS (its
// clips live on in History), and a job the caller does not own answers 404 by
// design. Retrying those forever left the screen on "processing" with empty
// logs, so a gone job ends the poll at once. Any other failure (network drop,
// 5xx during a deploy) is retried, up to a ceiling of consecutive misses.

// 404 = purged or not yours (app.py returns 404, never 403), 410 = gone.
// A 403 comes from a reverse proxy (e.g. Colab's iframe session expiring),
// not from OpenShorts clearing the job.
//
// Only OpenShorts' own answer counts: a FastAPI JSON body with a ``detail``.
// A 404 from something in front of it (Colab's port proxy while the API is
// down or restarting, a tunnel, a CDN page) says nothing about the job, which
// may still be running; wiping the project on one of those dropped Colab
// users back to the start mid-job ("That project is no longer open").
export const JOB_GONE_STATUSES = [404, 410];

// Consecutive non-"gone" failures before pausing polls and asking the user to
// reconnect: ~2 minutes at 2 s a poll, longer than a deploy handover takes.
export const MAX_POLL_FAILURES = 60;

export class JobPollError extends Error {
  // fromServer: the body was OpenShorts' own JSON error, not a proxy's page.
  constructor(status, fromServer = false) {
    super(`Status check failed (${status})`);
    this.name = 'JobPollError';
    this.status = status;
    this.fromServer = fromServer;
  }
}

// The JobPollError for a failed /api/status response: reads the body to tell
// the API's own "Job not found" from a proxy's 404 page.
export async function jobPollError(res) {
  let fromServer = false;
  try {
    const body = await res.json();
    fromServer = !!body && typeof body === 'object' && typeof body.detail === 'string';
  } catch {
    fromServer = false;   // HTML or empty: not the API
  }
  return new JobPollError(res.status, fromServer);
}

// 'gone'         → stop polling, clear the saved session, point the user at History.
// 'disconnected' → pause polling without wiping the project; offer a Retry button.
// 'retry'        → keep polling.
export function pollFailureAction(error, consecutiveFailures) {
  const status = error && typeof error.status === 'number' ? error.status : null;
  if (status !== null && JOB_GONE_STATUSES.includes(status) && error.fromServer) return 'gone';
  if (status === 403 || consecutiveFailures >= MAX_POLL_FAILURES) return 'disconnected';
  return 'retry';
}
