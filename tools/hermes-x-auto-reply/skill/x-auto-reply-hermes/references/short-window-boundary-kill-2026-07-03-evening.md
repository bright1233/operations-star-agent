# Short-window boundary kill — 2026-07-03 evening

Context: Cron-style x-auto-reply-hermes run for `--window-start 17:40 --window-end 18:00` from the skill `scripts/` directory.

Observed run:
- Started: 17:40:59
- Active window selected: `17:40-18:00` (full outer window)
- Cycle count: 1
- Scan: 10 tweets scanned, 10 candidates
- LLM selection: 4 targets
- Drafts saved: 4 to `drafts.json`
- Posted:
  - 17:44:30 `@ESPNFC` — `Published! (toast)`
  - 17:59:47 `@FabrizioRomano` — `Published! (toast)`
- Photo state:
  - One unreached draft had `attachPhoto: true` and `photoPath: C:\Users\tangyk\Desktop\comment_photo\fig_6.png`.
  - Because the draft was not reached before the window boundary, no upload was attempted. Report as `N/A / not attempted`, not success/failure.

Boundary behavior:
- After posting at 17:59:47, the runner still entered an accelerated interval sleep: `Waiting 774s...`.
- This confirms again that the runner does not interrupt between-reply sleep at `window-end`.
- The supervising Hermes job killed the background process around 18:03 to prevent out-of-window posting.
- After `process.kill`, verified no orphaned `auto_reply_runner.py`, `msedgedriver`, or `python` process remained with:
  `ps aux | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep || true`

Operational lesson:
- For short windows, poll near the boundary. If the runner is sleeping after `window-end`, kill it and immediately verify no orphaned Python or msedgedriver remains.
- When reporting, distinguish: selected-but-unposted drafts, unreached photo drafts, photo upload not attempted, and actual photo upload failure.
