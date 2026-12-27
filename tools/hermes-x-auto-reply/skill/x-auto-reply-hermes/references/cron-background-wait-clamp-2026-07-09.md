# Cron background wait clamp — 2026-07-09

## Situation
A scheduled cron prompt started `auto_reply_runner.py` with `background=True, notify_on_complete=True` for the full 02:00-12:00 window and requested a report after completion.

The agent then called `process.wait(timeout=36000)`, but Hermes clamped the wait to 60 seconds. After a few short polls it killed the background process around 02:09, even though the selected accelerated window was 04:57-06:57 and the outer window was 02:00-12:00. The run had posted 3 replies and was in a normal 1909s between-reply sleep. Killing it early prevented the intended full-window operation.

## Lesson
For long x-auto-reply cron windows, `background=True, notify_on_complete=True` means the runner should be allowed to continue after the current agent turn. Do **not** treat `process.wait` clamp/timeouts as a reason to kill the process.

Only kill the runner when there is a real safety or window-boundary reason, such as:
- the short-window boundary has passed and the runner is sleeping past `window-end`,
- the user explicitly asked to stop it,
- logs show systemic submit failures, account prompts, browser/session failure, runaway posting, or another dangerous state.

## Recommended handling
1. Start the runner in background with `notify_on_complete=True` and redirect stdout/stderr to `runner_output.log`.
2. Confirm startup and read the initial log lines: outer window, active accelerated window, first scan status.
3. If the process is still running normally, leave it running. Final response should say it was started and will report via completion notification if the platform supports follow-up; do not fabricate a completion summary.
4. When a completion notification is delivered, inspect `runner_output.log`, `drafts.json`, and process state, then report cycle count, candidates, selections, posts, photo upload outcomes, and any failures.
5. If manual intervention is required, kill the shell wrapper and then verify/kill orphaned Python/msedgedriver processes as documented in the main skill.
