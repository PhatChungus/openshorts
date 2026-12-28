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
