# Hermes X Auto Reply Morning Migration

This package migrates the `x-auto-reply-morning` Hermes cron job to another Windows computer.

## What It Installs

- Hermes skill: `%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes`
- Cron wrapper: `%LOCALAPPDATA%\hermes\scripts\x_auto_reply_morning_launch.py`
- Daily cron job: `x-auto-reply-morning`
- Schedule: `0 2 * * *`
- Runner window: `02:00-12:00`
- Runner mode: Hermes `--no-agent`, so the cron launch does not depend on the Hermes LLM agent model.

## Install

1. Install Hermes on the target Windows computer.
2. Extract this zip.
3. Open PowerShell in the extracted folder.
4. Run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Optional flags:

```powershell
.\install.ps1 -SkipCron
.\install.ps1 -SkipPipInstall
```

## Browser Setup

The cron wrapper checks `http://127.0.0.1:9224/json/version` before starting the runner. If the port is not available, it starts Microsoft Edge with remote debugging and opens `https://x.com/home`.

Login cannot be automated by this package. Before unattended runs, open Edge once on the target machine and log into X with the same Edge profile.

If you need to start Edge manually:

```powershell
Get-Process msedge* -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Process msedge.exe '--remote-debugging-port=9224 https://x.com/home'
```

If Edge is already running without remote debugging, Windows/Edge may keep the existing process and the wrapper may not be able to bind port `9224`. Close Edge once and rerun the wrapper.

## Machine-Specific Config

The packaged `config.json` does not include the LLM API key. During install, `install.ps1` prompts for the key and writes it only to the target machine's local Hermes config.

For unattended install, set this environment variable before running `install.ps1`:

```powershell
$env:HERMES_X_REPLY_API_KEY = "your-key"
```

Check this field after install:

- `replyPhotoDir`: currently points to the source machine's photo folder. Copy the photos to the same path on the target computer, or edit `%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes\config.json`.

## Manual Test

After install, launch the detached morning runner once:

```powershell
python "%LOCALAPPDATA%\hermes\scripts\x_auto_reply_morning_launch.py"
```

Check:

- `%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes\scripts\launcher_status.json`
- `%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes\scripts\runner.pid`
- `%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes\scripts\runner_output.log`
- `%LOCALAPPDATA%\hermes\skills\x-auto-reply-hermes\scripts\runner_error.log`

## Notes

- The installer backs up an existing target skill directory before replacing it.
- The cron job is intentionally registered with `--no-agent`.
- The runner still needs Edge CDP on port `9224` and an active X login.
