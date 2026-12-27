# Short-window boundary kill — 2026-07-07 evening

## Context

Scheduled/cron-style X auto-reply run:

```bash
python -u auto_reply_runner.py --window-start 17:40 --window-end 18:00 > runner_output.log 2>&1
```

The configured active/accelerated window was the full short outer window: **17:40-18:00**.

## Observed results

- Start: 17:40:26
- Cycle count: 1
- Candidates scanned: 11 tweets / 11 candidates
- Vision: enabled; 11 image descriptions attempted and logged
- LLM selected: 8 targets
- Drafts saved: 8 to `scripts/drafts.json`
- Posted: 2 / 8
  - 17:44:26 — `@StakeKingio`, confirmed by X toast
  - 17:57:31 — `@ishowspeedsui`, confirmed by X toast
- Photo upload:
  - 0 attempted
  - 0 failed
  - All 8 drafts had `attachPhoto: false`, so photo upload was **N/A / not attempted**.

## Boundary behavior

After the second toast-confirmed post at 17:57:31, the runner entered accelerated sleep:

```text
Using accelerated reply interval (600-900s).
Waiting 895s...
```

Because this would continue posting well beyond the 18:00 outer window, the Hermes background process and orphaned Python child were killed shortly after the boundary.

Cleanup verification used:

```bash
ps aux | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep || true
```

Result: no lingering `auto_reply_runner.py`, `msedgedriver`, or Python automation process remained.

## Reusable lesson

For short windows, do not assume `--window-end` stops an in-progress between-reply sleep. If the runner is sleeping near the boundary, kill the shell wrapper and verify/kill any orphaned Python automation process directly. Report unreached drafts separately from failures; if `attachPhoto` is false for all unreached drafts, photo upload is N/A rather than failed.
