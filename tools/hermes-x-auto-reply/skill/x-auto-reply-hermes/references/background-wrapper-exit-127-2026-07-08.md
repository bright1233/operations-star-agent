# Background wrapper exited early during scheduled X auto-reply run (2026-07-08)

## Context
A cron-delivered run requested:

```bash
python -u auto_reply_runner.py --window-start 09:35 --window-end 12:00 > runner_output.log 2>&1
```

Hermes launched it with `background=True, notify_on_complete=True` from `scripts/`.

## Observed behavior
- First launch selected active window `09:36-11:36`, scanned 13 candidates, selected 4 targets, posted 1 toast-confirmed reply, then entered accelerated wait `664s`.
- Hermes background process later reported `exit_code=127`; `ps` showed no remaining `auto_reply_runner.py`, `python`, or `msedgedriver` automation process.
- A manual restart in the same outer window selected a *different* active window (`09:50-11:50`), scanned 11 candidates, selected 4, failed 1 before fill due to unverified reply composer, posted 1 toast-confirmed reply, then entered normal wait `2502s` and again the wrapper exited early with `exit_code=127` and no automation process remained.

## Durable lessons
1. If the background wrapper exits early while `runner_output.log` ends during a `Waiting Ns...` line, do **not** assume the runner continued. Verify with:
   ```bash
   ps -ef | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep || true
   ```
2. If no matching process remains, report the run as interrupted/ended early, including the last log line and posted count up to that point.
3. Restarting `auto_reply_runner.py` inside the same outer window chooses a fresh random accelerated window. Treat the restart as a separate attempt in the report; do not merge it as one continuous run or claim it honored the original active window.
4. When summarizing interrupted runs, distinguish:
   - `posted`: toast/composer-closed confirmed
   - `failed`: attempted and returned false/error
   - `unreached`: selected drafts not attempted because the runner stopped or was killed
   - photo upload `N/A / not attempted` when an `attachPhoto: true` draft was selected but never reached

## Report shape used
- Active windows selected: list each attempt separately
- Cycle starts: count from `cycle_start` events or log headers
- Candidate count: sum `Scanned N tweets` / `scan_result.total`
- Selected target count: sum `Selected N targets` / `selection_result.selected_ids`
- Posted count: count `Published! (toast)` or `publish_confirmed`
- Photo upload success/failure: count explicit `photo_upload_success` / `photo_upload_failed`; do not infer failure from an unreached photo draft
