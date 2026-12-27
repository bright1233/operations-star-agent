# Cron Job Auth Failure & Lingering Process Workflow

## Scenario: "Cron job didn't post" / "No visible output"

When a cron job's scheduled time passes but nothing seems to happen:

### 0. 🔴 Quick check: credential pool may be blocking with stale exhausted credentials

Even after updating `config.yaml > model.api_key` with a valid key, the gateway's **credential pool** (`auth.json`) may still have an old exhausted credential that blocks requests. The pool tries credentials in priority order — if a stale `funToken` credential at priority 0 is marked `exhausted` (401), it must be removed so the pool falls through to the `model_config` credential (which reads dynamically from `config.yaml`).

```bash
# Check credential pool
cat ~/AppData/Local/hermes/auth.json
```

Look for `credential_pool → custom:<provider> → [ ]` entries where `last_status: "exhausted"` and `source: "config:funToken"` (named auth entry) — these block `model_config` (reads from config.yaml) behind them.

**Fix**:
```bash
# Remove the exhausted credential (index is 1-based — the first element shown in `hermes auth list` has index 1)
hermes auth remove <provider> <1-based-index>

# Reset the provider to clear residual exhaustion flags
hermes auth reset <provider>

# Then restart gateway to flush in-memory cache
hermes gateway restart
```

**Real case (2026-07-02)**: `custom:funtoken` pool had `funToken` (priority 0, exhausted 401) blocking `model_config` (priority 1, healthy). Removing `funToken` with `hermes auth remove funtoken 1` allowed `model_config` to serve requests from the fresh config.yaml key.

After cleanup, verify the pool:
```bash
# Should show only model_config credential, last_status: null
cat ~/AppData/Local/hermes/auth.json | python -m json.tool
```

### 1. Check actual execution (don't trust `last_status` alone)

```bash
# Check the scheduler log
grep "Running job '<job-name>'" /c/Users/tangyk/AppData/Local/hermes/logs/agent.log
grep "'<job_id>'\\|'<job-name>'" /c/Users/tangyk/AppData/Local/hermes/logs/agent.log | tail -20
```

If `Running job` appears, the scheduler dispatched it. Check further.

### 2. Diagnose the failure

Look for the cron session ID in the log (e.g. `cron_11a7812fc749_20260702_020053`):

```bash
# Authentication errors (401)
grep "API call failed\\|Non-retryable\\|401\\|AuthenticationError" \
  /c/Users/tangyk/AppData/Local/hermes/logs/agent.log | grep "<session-id>"

# Generic errors
grep "failed\\|ERROR" /c/Users/tangyk/AppData/Local/hermes/logs/agent.log | grep "<session-id>"
```

**Common 401 auth errors**:
- `HTTP 401: 无效的令牌` — API key expired.
- Check both sources — see #2a below for the env var trap.

#### 2a. 🔴 The LLM_API_KEY env var trap (critical)

**The most common root cause of "works in chat but fails in cron" is an API key mismatch between the interactive session and the cron job.**

```
Interactive session → uses $LLM_API_KEY env var (overrides config.yaml)
Cron job            → uses config.yaml > model.api_key ONLY (no env var)
```

**Diagnosis**:
```bash
python -c "
import yaml, os
with open(r'C:\Users\tangyk\AppData\Local\hermes\config.yaml') as f:
    cfg = yaml.safe_load(f)
config_key = cfg['model']['api_key']
env_key = os.environ.get('LLM_API_KEY', '')
print('Config key (cron uses this): ', config_key[:20] if config_key else 'NONE')
print('Env var key (chat uses this): ', env_key[:20] if env_key else 'not set')
print('Same?', config_key == env_key)
"
```

If they differ:
- The cron job will **always get 401** if config key is expired
- The interactive session will **always work** because env var overrides config
- **Fix**: update `config.yaml`'s `model.api_key` to match the env var value

**Fix script** (key is auto-redacted in output, so write directly via Python):
```python
import os, re
env_key = os.environ['LLM_API_KEY']
path = r'C:\Users\tangyk\AppData\Local\hermes\config.yaml'
with open(path, 'r', encoding='utf-8') as f:
    content = f.read()
content = re.sub(
    r'^(  api_key: ).*', r'\1' + env_key,
    content, count=1, flags=re.MULTILINE
)
with open(path, 'w', encoding='utf-8') as f:
    f.write(content)
```

After fixing, verify with the diagnosis script above — both keys should match.

**⚠️ Gateway restart required after config change**: The gateway caches `config.yaml` in memory at startup. Changing the file on disk does NOT take effect for cron jobs until the gateway is restarted. The interactive chat session works immediately because it picks up `$LLM_API_KEY` from the shell environment, but cron agents use the gateway's cached config.

```bash
# Restart gateway to pick up new config
hermes gateway restart
```

If `hermes gateway restart` prompts about service installation (Windows), use:
```bash
powershell "Start-Process -WindowStyle Hidden -FilePath 'C:\Users\tangyk\AppData\Local\hermes\hermes-agent\venv\Scripts\hermes.exe' -ArgumentList 'gateway','run','--replace','-v'"
```

**Verification after restart**:
```bash
# Check new gateway process started
powershell "Get-CimInstance Win32_Process -Filter \"Name='python.exe' and CommandLine like '%gateway%'\" | Format-Table ProcessId, CreationDate"
# CreationDate should be after the restart, not the original startup time
```

Then run the cron job to confirm: `cronjob(action='run', job_id='<id>')` — should succeed (no 401).

### 3. Check for stale running processes

Even after `cronjob remove`, the spawned agent session may be running:

```bash
# Python processes (Hermes agent + script runners)
powershell "Get-Process python*"

# msedgedriver (Selenium automation drivers)
powershell "Get-Process msedgedriver"

# Edge processes started around cron trigger time
powershell "Get-Process msedge* | Select Id, StartTime"

# Active CDP connections
powershell "netstat -ano | findstr 9224 | findstr ESTABLISHED"
```

### 4. Full cleanup of orphaned processes

Run in order:

```bash
# 1. Kill automation drivers
powershell "Get-Process msedgedriver | Stop-Process -Force"

# 2. Kill Edge windows started by automation (check StartTime)
powershell "Stop-Process -Id <PID> -Force"

# 3. Verify no more CDP connections
powershell "netstat -ano | findstr 9224 | findstr ESTABLISHED"
# Should return empty (only LISTENING allowed)
```

### 5. After recovery

- **If env var mismatch**: update config.yaml as in #2a
- **If 401 with matching keys**: the key itself is expired — replace both `config.yaml` and env var
- **If orphaned processes**: The cron job removal doesn't kill running children — see pitfall `cronjob remove does NOT stop an already-running job` in SKILL.md
- **If BOM corruption**: See `references/cron-diagnostics.md`

## Real-World Cases

### 2026-07-01 — Evening cron orphaned processes
- Evening cron job (`xreplyevening1`) removed at 21:37 but msedgedrivers kept posting via Edge CDP (PID 18264) for several minutes
- 8 msedgedriver processes had ESTABLISHED connections to port 9224
- Cleanup: killed all msedgedrivers + cron-launched Edge PID 11324

### 2026-07-02 — Morning cron 401 / env var mismatch + credential pool blocker
- Morning job (`11a7812fc749`) at 02:00 failed with `HTTP 401: 无效的令牌`
- Root cause (layer 1): `config.yaml` had expired key while `$LLM_API_KEY` had valid key
- Interactive chat worked fine because env var overrode config
- Updated `config.yaml > model.api_key` to match `$LLM_API_KEY`, restarted gateway
- **Even after config update + gateway restart, underlying requests still got 401**
- Root cause (layer 2): `auth.json` credential pool `custom:funtoken` had **two** credentials:
  - `funToken` (priority 0, source `config:funToken`) — marked `exhausted` with `last_error_code: 401`
  - `model_config` (priority 1, source `model_config`) — last_status null, reads from config.yaml
- The pool tried `funToken` first (exhausted, blocked) and never fell through to `model_config`
- **Fix**: `hermes auth remove funtoken 1` removed the exhausted credential; `hermes auth reset custom:funtoken` cleared residual flags
- `model_config` became priority 0 after removal → pool now reads fresh key from config.yaml
- After this, `auto_reply_runner.py` worked at 600-900s intervals with no 401s
