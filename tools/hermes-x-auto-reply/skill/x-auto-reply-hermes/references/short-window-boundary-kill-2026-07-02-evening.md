# Short-window boundary kill — 2026-07-02 evening

Context: scheduled X auto-reply run with `python -u auto_reply_runner.py --window-start 17:40 --window-end 18:00` from `scripts/`, with the entire outer window treated as the accelerated window. The user requested 10–15 minute spacing during the active window.

Observed behavior:
- Run began at 17:41 and entered Cycle 1.
- Timeline scan: 11 tweets scanned, 10 candidates collected.
- Vision analysis ran for 10 candidates; one image description timed out, the rest mostly succeeded.
- LLM selected 3 targets and generated 3 drafts.
- Post 1: `@CristianoXtra_`, submitted at 17:45:13 and confirmed by X toast at 17:45:14.
- Runner chose accelerated interval 734s (about 12m14s), then posted the second selected target.
- Post 2: `@TMathSports`, draft had `attachPhoto: true`; `fig_20.png` uploaded successfully, submitted at 17:57:52 and confirmed by X toast at 17:57:54.
- Runner then chose another accelerated interval of 726s, which would have carried the third draft past `18:00`.
- The background process was killed at the boundary to prevent an out-of-window third post.
- Verification with `ps aux | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep` showed no remaining matching process after kill.

Reporting pattern for future short windows:
- Report selected accelerated window, cycle count, candidate count, selected target count, posted count, and photo upload results.
- Distinguish selected-but-unposted drafts from submit failures. In this run, the third selected draft (`@Complex`) was not attempted because the next sleep crossed the window boundary; it was not a failed post.
- If killing a Hermes background process at window end, verify orphaned child processes directly with OS process listing. `process.kill` may only kill the shell wrapper in some cases.
