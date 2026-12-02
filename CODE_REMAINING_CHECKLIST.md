# Remaining Project Code Checklist

This checklist tracks implementation work only. Deliverables such as the paper,
video, screenshots, and presentation are intentionally excluded.

## ML integration

- [x] Identify the supplied glass-break model: tracked `accident_model.pth`, trained
      by `accident_baseline.py` with classes glass break, traffic, and car crash.
- [x] Confirm the checkpoint matches `AccidentAudioModel` and restore its Compose mount.
- [x] Verify the real model against `edge/samples/glass_break.wav`: glass-break
      confidence 0.9997968 on this local run.
- [x] Enable `CLASSIFIER=model` for the Compose model worker.
- [x] Verify the supplied checkpoint through the model worker and alert policy
      with a queued message and sample WAV (`alert_created`, one alert, message deleted).
- [x] Verify the complete live S3/SQS/real-model/PostgreSQL/Mongo flow in Docker:
      event `4` produced glass-break alert `3`; the inference log records
      `accident-audio-crnn` and `alert_created`.
- [x] Preserve the model's traffic and car-crash labels so these classes cannot
      masquerade as animal alerts.

## Automated verification

- [x] Run the complete backend test suite (`134 passed, 1 skipped`).
- [x] Run the skipped edge contract suite with `PYTHONPATH=..\edge` (`4 passed`).
- [x] Run the complete frontend Vitest suite (`39 passed`).
- [x] Run the frontend production build.
- [x] Run the Playwright suite (`18 passed`) after installing Chromium.
- [x] Fix the backend unit-test lifespan setup so tests do not start a real PostgreSQL event listener.

## Security and integration coverage

- [x] Complete cross-house REST isolation tests for alert operations, exports, stats,
      preferences, thresholds, and signed clip URLs.
- [x] Complete cross-house WebSocket isolation tests.
- [x] Verify owner responses and UI never expose confidence, threshold, model, or
      internal identifiers.

## Infrastructure validation

- [x] Run Terraform formatting and validation (`terraform fmt -check`, `terraform init -backend=false`,
      and `terraform validate` all passed).
- [x] Resolve any Terraform validation issues found.

## Model correction

- The earlier claim that the supplied glass-break model was missing was wrong.
  `accident_model.pth` is tracked and works with the existing three-class adapter.
  The local worker/policy test and live Docker integration check both pass.

## Live integration fixes

- [x] Keep shell scripts LF on Windows so LocalStack initializes its bucket and queues.
- [x] Record the actual model name and version in worker inference logs.
- [x] Add a repeatable live integration check under `backend/scripts`.

## Status

- Last reviewed commit: `b8f4646`
- Checklist started: 2026-12-01

## End-to-end run fixes (Dec 1, `sakshat/e2e-fixes`)

Full live run: admin registers house/room/device → edge agent heartbeats online →
glass-break clip → ingest → S3 → SQS → supplied model → alert in ~2 s → WebSocket push
to admin and owner → acknowledge/resolve with notes → owner dismiss → capture
disable/enable → 3 clips buffered through an API outage replayed exactly once.

- [x] Commit the DB session before the response is sent (`Depends(get_db, scope="function")`).
      FastAPI's default committed after the 201 went out, so a fast follow-up request
      (house → room) hit a foreign-key error and commit failures were reported as success.
- [x] Accept the seeded `*@smarthome.local` emails when linking a house owner and saving a
      profile (`app/core/emails.py`); `EmailStr` rejected them as a reserved domain.
- [x] Alert detail returns a signed `clip_url` (PLAN 8.4); added recording playback to the
      admin panel (A5) and a new owner alert detail (H4) opened from owner history.
      `S3_PUBLIC_ENDPOINT_URL` signs local URLs for `localhost:4566`.
- [x] Owner house selector for owners linked to more than one house (PLAN H1).
- [x] `alertSocket` catch-up sent an empty `updated_since` (400), leaked a socket per retry,
      and was not house-scoped.
- [x] Timestamps no longer end in `+00:00Z` (state-conflict details, backup status).
- Verification: backend 150 passed, edge 33 passed, frontend 40 passed, Playwright 18 passed.
