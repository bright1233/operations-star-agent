$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ConfigPath = Join-Path $ScriptDir "x_multi_account_reply_nightly.config.json"

function Write-JsonFile {
    param([string]$Path, [hashtable]$Value)
    $Value["timestamp"] = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
    $Value | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $Path -Encoding UTF8
}

if (-not (Test-Path -LiteralPath $ConfigPath)) {
    throw "Cron configuration is missing: $ConfigPath"
}

$Config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
$RuntimeDir = [string]$Config.cronRuntimeDir
$StatusPath = [string]$Config.launcherStatusPath
$PidPath = Join-Path $RuntimeDir "launcher.pid"
$OutLog = Join-Path $RuntimeDir "launcher_output.log"
$ErrLog = Join-Path $RuntimeDir "launcher_error.log"
New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null

if (Test-Path -LiteralPath $PidPath) {
    $existingPid = 0
    [void][int]::TryParse((Get-Content -LiteralPath $PidPath -Raw -Encoding UTF8).Trim(), [ref]$existingPid)
    if ($existingPid -gt 0 -and (Get-Process -Id $existingPid -ErrorAction SilentlyContinue)) {
        Write-JsonFile -Path $StatusPath -Value @{
            ok = $true; action = "already_running"; pid = $existingPid
        }
        Write-Output "Multi-account runner is already running as PID $existingPid"
        exit 0
    }
}

$python = [string]$Config.pythonExe
if (-not $python -or -not (Test-Path -LiteralPath $python)) {
    $candidate = Get-Command python.exe -ErrorAction SilentlyContinue
    if (-not $candidate) { throw "Python executable was not found." }
    $python = $candidate.Source
}

$arguments = @(
    "-u", [string]$Config.multiAccountLauncherPath,
    "--accounts", [string]$Config.accountsPath,
    "--base-config", [string]$Config.baseConfigPath,
    "--runner", [string]$Config.runnerPath,
    "--window-start", [string]$Config.windowStart,
    "--window-end", [string]$Config.windowEnd
)
if ([bool]$Config.live) { $arguments += "--live" }

$process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory ([string]$Config.projectRoot) -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -WindowStyle Hidden -PassThru
[System.IO.File]::WriteAllText($PidPath, [string]$process.Id, [System.Text.UTF8Encoding]::new($false))
Write-JsonFile -Path $StatusPath -Value @{
    ok = $true; action = "started"; pid = [int]$process.Id; python = $python
    windowStart = [string]$Config.windowStart; windowEnd = [string]$Config.windowEnd
    stdout = $OutLog; stderr = $ErrLog
}
Write-Output "Started multi-account runner as detached PID $($process.Id)"
