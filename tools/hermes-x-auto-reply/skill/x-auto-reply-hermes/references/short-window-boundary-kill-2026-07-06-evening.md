# Short-window boundary kill — 2026-07-06 evening

## Context
- Command: `python -u auto_reply_runner.py --window-start 17:40 --window-end 18:00`
- Outer window: 17:40-18:00
- Active / accelerated window: full 17:40-18:00
- Hermes background session: started with `background=True, notify_on_complete=True`

## Observed runtime
- Cycle count: 1
- Timeline scan: 12 tweets scanned, 12 candidates
- Vision analysis: enabled for 9 image candidates
- Target selection: 6 selected targets
- Draft generation: 6 drafts saved to `drafts.json`
- Posting:
  - 17:43:59 — posted 1/6 to `@amandajuliiiia`, confirmed by X toast
  - 17:58:50 — posted 2/6 to `@amandajuliiiia`, confirmed by X toast
- Pacing:
  - Accelerated interval was 600-900s
  - First between-reply wait: 862s
  - After the second post, runner entered another 804s wait at 17:58:50, which would have crossed the 18:00 boundary

## Boundary handling
- At exactly 18:00:00, killed the Hermes background process to prevent out-of-window posting.
- Verified no lingering automation processes with:
  ```bash
  ps aux | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep || true
  ```
- Result: no lingering `auto_reply_runner.py`, `msedgedriver`, or Python automation processes.

## Photo upload
- All 6 drafts had `attachPhoto: false` and empty `photoPath`.
- Photo upload was not attempted / N/A.
- No photo upload failures occurred.

## Vision note
- One vision API call timed out:
  `HTTPSConnectionPool(host='token.fun.tv', port=443): Read timed out. (read timeout=30)`
- The run continued and generated drafts; this was non-fatal.

## Reporting pattern
For short-window runs, report unreached drafts as not reached before boundary kill, not as failures. If all drafts have `attachPhoto: false`, report photo upload as `not attempted / N/A`, not success or failure.