# Clips to YouTube as private, through Zernio (`zernio.py`)

Self-host only (the Cloud edition ignores the request fields and answers 404 on
the routes). The user puts their Zernio key in Settings › YouTube auto-upload,
or `ZERNIO_API_KEY` on the server (a Colab secret). With "upload automatically"
on, `/api/process` gets `zernio_upload=1`, `zernio_account_id` and
`X-Zernio-Key`, and the job's last delivery step uploads its clips with the
title, description and hashtags (as tags) the model wrote.

- **Always private.** `zernio.VISIBILITY` is a constant, sent for the post and
  for the YouTube destination: Zernio's default is public. YouTube only: other
  networks have no equivalent private upload.
- **API v2** (`api.zernio.com/v2`; v1 is only kept until March 2027): media
  upload → PUT → complete → post → poll until YouTube has the video. The shapes
  come from the types of the official SDK (`@zernio/node`, `V2`).
- **Never twice.** `.zernio.json` in the job directory holds each clip's step.
  The post request is written there before it is sent and repeated with the same
  `Idempotency-Key` when its answer is lost. The file never holds the key.
- **The key** lives in the job's memory only. The resume manifest carries the
  channel, not the key: after a restart the server's own key is used, or the
  user presses the button on the results page.
- **Channel**: chosen per video on the clip generator (or "don't upload"), or
  the only one connected; the results page can pick another for the clips that
  are not up yet. With several and none
  chosen nothing is uploaded and the results page says so.
- **Errors**: a refused clip keeps its reason and the others go on; a refused
  key, plan or account stops the run. An upload never fails the job.
- **Routes**: `GET /api/zernio/accounts`, `GET /api/zernio/status/{job_id}`,
  `POST /api/zernio/upload/{job_id}` (uploads what is not there yet).
- **Full day**: a clip YouTube refuses for the channel's daily upload limit is
  posted again with `scheduledFor` from 25 hours later, 10 a day, from the file
  Zernio already has. A private video stays private at its time; only a public
  one is released by a schedule.

## Colab: shutting the machine down (`colab_shutdown.py`)

`/api/process` takes `colab_off=1` next to `zernio_upload`. `launcher.wait()`
(end of cell 3) touches `colab.watching` while the cell runs. The API looks
every 3 s: with nothing running and no clip of any job left only on this
machine (not `done`, not `scheduled`), it counts down 3 minutes (10 when the
job made nothing), then writes `colab.shutdown`, and the launcher calls
`google.colab.runtime.unassign()` from the kernel. The dashboard shows the
countdown with "keep it running" (`POST /api/colab/keep`). A clip that could
not be uploaded gets two more goes, then keeps the machine on. The flag is not
in the resume manifest: after a restart of the API Colab stays on.
