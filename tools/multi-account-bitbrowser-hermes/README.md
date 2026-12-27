# Multi-Account BitBrowser Hermes

This module starts one isolated Hermes runner for each BitBrowser profile.
It keeps the stable `profileId` per account, while obtaining the dynamic CDP
address from BitBrowser at every launch.

## Operator Console

Operations staff should double-click `运营控制台.cmd` and approve the Windows
administrator prompt. The console provides one place to set the daily window
and reply interval, install or update Hermes Cron, keep Hermes Gateway running
after Windows login, inspect system status, and open account logs.

`Save, Install and Start` enables live replies for every account in
`accounts.json`. Keep the computer awake, the Windows user signed in, the
network available, and the BitBrowser main program running. Do not manually
open the individual account windows: the launcher opens them through their
stable profile IDs and waits for their CDP connections to be ready.

## Account Registry

`accounts.json` maps the two current BitBrowser profiles to Hermes account IDs.
Add future accounts by adding another object with a unique `accountId` and
`profileId`. Do not store a fixed CDP port in this file.

## Prerequisites

- The BitBrowser main program is running and its local API is available.
- Each BitBrowser profile is logged in to its own X account.
- Hermes is installed locally.
- The source runner supports `browserProvider: bitbrowser`.

The base config and Python runtime normally come from the installed Hermes
location. Use the updated runner in this project so each account writes drafts
to its own state directory:

```text
%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes\config.json
<project root>\hermes-x-auto-reply-morning-migration\skill\x-auto-reply-hermes\scripts\auto_reply_runner.py
%LOCALAPPDATA%\hermes\hermes-agent\venv\Scripts\python.exe
```

## Dry Run

The default is a dry run and cannot publish replies:

```powershell
$project = 'D:\tyk文件交接\推特工具'
$root = "$project\multi-account-bitbrowser-hermes"
$python = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"
$baseConfig = "$env:LOCALAPPDATA\hermes\skills\x-auto-reply-hermes\config.json"
$runner = "$project\hermes-x-auto-reply-morning-migration\skill\x-auto-reply-hermes\scripts\auto_reply_runner.py"

& $python "$root\multi_account_launcher.py" `
  --base-config $baseConfig --runner $runner `
  --window-start 09:00 --window-end 09:20
```

Use `--account X-Tessa-01` to test one account only. Repeat `--account` to
select several accounts.

## Live Run

Publishing requires the explicit `--live` switch:

```powershell
& $python "$root\multi_account_launcher.py" `
  --base-config $baseConfig --runner $runner `
  --window-start 09:00 --window-end 09:20 --live
```

The supervisor terminates every child runner at `--window-end`, preventing the
runner's between-reply sleep from extending the task beyond its time window.

## One-Command Start

Use `start_multi_account_reply.ps1` instead of assembling the Python command
manually. The script defaults to dry-run mode. Add `-Live` only when replies
should be published:

```powershell
# Test one account without publishing.
.\start_multi_account_reply.ps1 -WindowStart 20:00 -WindowEnd 20:15 -Account X-Tessa-01

# Run all configured accounts and allow publishing.
.\start_multi_account_reply.ps1 -WindowStart 23:00 -WindowEnd 07:00 -Live
```

If a previous task was interrupted and left stale `runner.pid` files, rerun
only after confirming no account task is active, then add `-Force`.

## Runtime Files

Each account gets separate files under `runtime/<accountId>/`:

- `config.json`: materialized runtime configuration
- `cdp.json`: CDP address observed for this launch
- `runner.pid`: child process ID
- `runner_output.log` and `runner_error.log`
- `state/`: reply history and runner events

`runtime/` is generated data and should not be committed.

## Hermes Cron

The module can be scheduled through Hermes without a Codex agent. This uses a
Hermes `--no-agent` Cron entry that preflights BitBrowser and starts the
multi-account launcher as a detached process.

Install the Cron scripts and register the nightly job:

```powershell
.\install_hermes_cron.ps1 -RegisterCron
```

The registered task is named `x-multi-account-reply-nightly` and runs daily at
23:00. It starts the two-account live task for the 23:00-07:00 window. Before
that time, keep BitBrowser open and both X profiles logged in. The Cron entry,
wrapper, and installer are in `cron/`, `hermes_cron/`, and
`install_hermes_cron.ps1` respectively.
