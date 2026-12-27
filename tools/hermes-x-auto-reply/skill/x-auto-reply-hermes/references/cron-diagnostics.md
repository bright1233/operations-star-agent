# Cron Job Diagnostics Reference

## Overview

This document covers troubleshooting Hermes cron jobs on this Windows system, specifically when the `cronjob` tool itself is broken (e.g., UTF-8 BOM corruption in `jobs.json`).

## The BOM Problem

**Symptom**: `cronjob list` returns:
```
Cron database corrupted and unrepairable: Unexpected UTF-8 BOM
(decode using utf-8-sig): line 1 column 1 (char 0)
```

**Root Cause**: The file `~/AppData/Local/hermes/cron/jobs.json` starts with UTF-8 BOM bytes (`ef bb bf`). The `cronjob` management tool's JSON parser doesn't accept BOM, so it can't read the file.

**Key insight**: The **scheduler itself** may still work — it reads the file differently than the management tool. Existing jobs registered before BOM corruption continue to fire on schedule. New jobs added after BOM corruption may never fire because the scheduler can't discover them.

## Offline Diagnosis (when `cronjob list` is broken)

### 1. Read jobs.json directly

Use `read_file` (which strips BOM automatically):
```
read_file(path='~/AppData/Local/hermes/cron/jobs.json')
```

Key fields to inspect:
- `last_run_at` — timestamp of most recent execution
- `last_status` — `"ok"` = success, `null` = never ran, error string = failed
- `next_run_at` — next scheduled fire time; if in the past, the job was skipped
- `state` — `"scheduled"` = active, others = paused/disabled
- `enabled` — `true` = active
- `schedule.expr` — cron expression (e.g. `"0 2 * * *"` = daily at 02:00)

### 2. Check execution logs

Output files live under:
```
~/AppData/Local/hermes/cron/output/<job_id>/
```

Each file is named `YYYY-MM-DD_HH-MM-SS.md` and contains:
- The full prompt/skill invoked
- The agent's full response (includes scan results, post counts, failures)

Look for:
- **Total candidates scanned**
- **Posted successfully count**
- **Failed posts** with reasons
- **Toast confirmation** vs `clicked-unconfirmed`

### 3. Check background processes

```
process(action='list')
```

If the cron job is currently running, it appears as an active Hermes session.

### 4. Verify Edge CDP

Ensure Edge is running with CDP enabled:
```
# Kill existing Edge
powershell "Get-Process msedge* | Stop-Process -Force"
# Launch with CDP
start msedge --remote-debugging-port=9224
# Navigate to X
start msedge https://x.com/home
```

## BOM Recovery Procedure

### Method A: Python (read with utf-8-sig, write with utf-8)

```python
import json

path = '/c/Users/tangyk/AppData/Local/hermes/cron/jobs.json'

# Read with BOM stripping
with open(path, 'r', encoding='utf-8-sig') as f:
    data = f.read()

# Write without BOM
with open(path, 'w', encoding='utf-8') as f:
    f.write(data)

# Verify
with open(path, 'rb') as f:
    first_bytes = f.read(3)
    if first_bytes == b'\xef\xbb\xbf':
        print('BOM STILL PRESENT — try deletion approach')
    else:
        print(f'BOM removed. File starts with: {first_bytes.hex()}')
```

### Method B: Delete and recreate (when write re-adds BOM)

On this Windows system, `write_file` may re-add BOM to `jobs.json` even when the content passed is clean. Workaround:

1. Delete the file: `rm /c/Users/tangyk/AppData/Local/hermes/cron/jobs.json`
2. Recreate with `write_file` using the exact same JSON content
3. Verify: `xxd -l 3 /c/Users/tangyk/AppData/Local/hermes/cron/jobs.json` should show `7b` (`{`) not `ef bb bf`

### Verification

After BOM removal:
```
cronjob list  # Should now work
cronjob action=list
```

If the scheduler had been running before, existing jobs continue normally. Newly created jobs now appear and will fire on schedule.

## Real-World Case (2026-07-01)

- **Morning job** (`x-auto-reply-morning`, 02:00 daily): Ran successfully despite BOM. Last run at 10:54, posted 2/4 drafts.
- **Evening job** (`x-auto-reply-evening-single-cycle`, 20:00 daily): Created at 15:36 but **never fired**. The BOM was introduced during creation, preventing the scheduler from discovering the new job.
- **Restoring**: removing BOM restored `cronjob list` functionality and let new jobs register.