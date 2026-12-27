# Short-window boundary kill — 2026-07-08 evening

## Run shape

- Command: `python -u auto_reply_runner.py --window-start 17:40 --window-end 18:00 > runner_output.log 2>&1`
- Window: outer 17:40-18:00; active accelerated window was the full 17:40-18:00 window.
- Hermes background process was started with `notify_on_complete=True`, but the supervising agent also tailed `runner_output.log` because background stdout preview only showed the shell wrapper line.

## Observed result

- Cycle count: 1
- Candidate count: 12 scanned / 12 candidates
- Selected targets: 5
- Drafts generated: 5
- Posted: 2/5
  - 17:44:30 — posted to `@paulorenzano`, confirmation `toast`
  - 17:59:12 — posted to `@xkatekarsyn`, confirmation `toast`
- After the second post, runner entered accelerated sleep: `Waiting 777s...` at 17:59:12.
- Because that sleep would cross the 18:00 boundary, the agent killed the Hermes background process and then killed the orphaned Python subprocess directly.
- Final verification command showed no lingering `auto_reply_runner.py`, `msedgedriver`, or Python automation process.

## Photo/upload reporting

- The two posted drafts were text-only (`attachPhoto: false`), so photo upload was N/A for posted replies.
- One unreached draft (`@bellaxsterling`) had `attachPhoto: true` with `C:\Users\tangyk\Desktop\comment_photo\fig_28.png`, but it was never reached before boundary kill.
- Report unreached photo drafts as **photo upload not attempted / N/A**, not as failed upload.

## Vision/API notes

- Vision analysis was enabled.
- Several image descriptions succeeded.
- Some image calls failed with API 400 or timeout; the runner continued through selection and posting.

## Reusable lesson

For narrow 17:40-18:00 runs, do not trust `--window-end` to interrupt a between-reply sleep. If the runner posts near the boundary and logs a long accelerated sleep, kill both the Hermes background wrapper and any orphaned Python subprocess, then verify no `auto_reply_runner.py`, `msedgedriver`, or automation Python process remains before reporting completion.