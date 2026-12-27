# Short-window boundary kill — 2026-07-05 evening

## Scenario

Scheduled cron-style run for the X auto-reply workflow:

```bash
python -u auto_reply_runner.py --window-start 17:40 --window-end 18:00
```

The requested behavior was a short outer window where the active/accelerated window is the full `17:40-18:00` interval, with accelerated reply spacing of 10-15 minutes during that active window.

## Observed run

- Start: 17:40
- Active window selected by runner: `17:40-18:00`
- Cycle count before boundary: 1
- Timeline scan: 12 tweets scanned
- Candidates: 10
- Selected targets/drafts: 6
- Posted successfully before boundary: 2
  - `@brfootball` at 17:44:20, confirmation `toast`
  - `@giraltpablo` at 17:56:15, confirmation `toast`
- Remaining selected drafts not reached before boundary: 4 (`@FabrizioRomano`, `@CrewsMat10`, `@TouchPulse`, `@ESPNFC`)
- Photo attachments: model set `attachPhoto: false` for all 6 drafts, so no photo upload was attempted; report upload as `N/A`, not failure.

## Boundary behavior

After the second post at 17:56:15, the runner entered an accelerated wait:

```text
Using accelerated reply interval (600-900s).
Waiting 678s...
```

Because `--window-end` does not interrupt between-reply sleep, this wait would cross 18:00 and then continue posting the next draft out of window. The correct operator action was to kill the background Hermes process at/after 18:00.

## Cleanup verification

After `process(action='kill')`, verify there are no lingering automation children:

```bash
ps aux | grep -E 'auto_reply_runner.py|msedgedriver|python' | grep -v grep
```

For this run, the verification returned no matches. This is the desired clean boundary-kill outcome.

## Reporting guidance

For short-window runs that are killed at the boundary, report:

- selected accelerated window
- cycle count
- candidate count
- selected target count
- posted count
- unreached selected drafts separately from failures
- photo upload as `N/A / not attempted` when `attachPhoto: false` or the draft was unreached
- explicit orphan-process verification result
