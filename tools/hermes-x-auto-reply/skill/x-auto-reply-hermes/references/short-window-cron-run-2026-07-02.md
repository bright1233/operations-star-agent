# 2026-07-02 Short Window Cron Run Notes

Scenario: cron-triggered X auto-reply run requested `auto_reply_runner.py --window-start 17:20 --window-end 18:00` with the accelerated window equal to the full outer window.

Observed behavior:
- The runner correctly reported: `Starting window 17:20-18:00; active window 17:20-18:00`.
- One cycle began, scanning 11 tweets and collecting 10 candidates.
- LLM selected 6 targets and generated 6 drafts, saved to `scripts/drafts.json`.
- First reply posted successfully with toast confirmation.
- All drafts had `attachPhoto: false`, so there were no photo upload attempts; report photo success/failure as 0/0 rather than as an upload failure.
- The runner entered accelerated pacing with `Waiting 733s...` after the first post.
- The tracked background process later exited with code 127 while in the long wait; no orphaned `auto_reply_runner.py`, Python, or msedgedriver processes remained.

Reporting workflow lesson:
- For final cron reports, combine `process log`, `drafts.json`, and an orphan-process check.
- Hermes `process wait` may be clamped to 60s by runtime config even if a larger timeout is requested, so repeated waits may be needed.
- If the command was not redirected to a durable log file, `process log` may still be enough for the current tracked process, but future cron prompts should prefer `> runner_output.log 2>&1` for durable post-run inspection.
