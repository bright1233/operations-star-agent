param(
    [Parameter(Mandatory = $true)]
    [string]$WindowStart,

    [Parameter(Mandatory = $true)]
    [string]$WindowEnd,

    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RunnerPath = Join-Path $ScriptDir "auto_reply_runner.py"
$OutLog = Join-Path $ScriptDir "runner_output.log"
$ErrLog = Join-Path $ScriptDir "runner_error.log"
$PidFile = Join-Path $ScriptDir "runner.pid"
$StatusFile = Join-Path $ScriptDir "launcher_status.json"

function Write-Status {
    param([hashtable]$Status)
    $Status["timestamp"] = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
    $json = $Status | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText($StatusFile, $json, [System.Text.UTF8Encoding]::new($false))
}

function Quote-Arg {
    param([string]$Value)
    if ($Value -match '[\s"]') {
        return '"' + $Value.Replace('"', '\"') + '"'
    }
    return $Value
}

if (-not (Test-Path -LiteralPath $RunnerPath)) {
    Write-Status @{
        ok = $false
        reason = "runner_missing"
        runner = $RunnerPath
    }
    throw "Runner not found: $RunnerPath"
}

$existing = Get-CimInstance Win32_Process |
    Where-Object {
        $_.CommandLine -and
        $_.CommandLine -match [regex]::Escape($RunnerPath)
    } |
    Select-Object -First 1

if ($existing) {
    Write-Status @{
        ok = $true
        action = "already_running"
        pid = [int]$existing.ProcessId
        runner = $RunnerPath
        windowStart = $WindowStart
        windowEnd = $WindowEnd
        dryRun = [bool]$DryRun
    }
    [System.IO.File]::WriteAllText($PidFile, [string]$existing.ProcessId, [System.Text.UTF8Encoding]::new($false))
    Write-Output "auto_reply_runner.py is already running as PID $($existing.ProcessId)"
    exit 0
}

$pythonCandidates = @(
    $env:HERMES_PYTHON,
    (Join-Path $env:LOCALAPPDATA "hermes\hermes-agent\venv\Scripts\python.exe"),
    "python.exe"
) | Where-Object { $_ }
$python = $null
foreach ($candidate in $pythonCandidates) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) {
        $python = $cmd
        break
    }
}
if (-not $python) {
    throw "Python not found. Set HERMES_PYTHON or install Python."
}
$argsList = @("-u", $RunnerPath, "--window-start", $WindowStart, "--window-end", $WindowEnd)
if ($DryRun) {
    $argsList += "--dry-run"
}
$argLine = ($argsList | ForEach-Object { Quote-Arg $_ }) -join " "

if (Test-Path -LiteralPath $OutLog) {
    Remove-Item -LiteralPath $OutLog -Force
}
if (Test-Path -LiteralPath $ErrLog) {
    Remove-Item -LiteralPath $ErrLog -Force
}

$process = Start-Process `
    -FilePath $python.Source `
    -ArgumentList $argLine `
    -WorkingDirectory $ScriptDir `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -WindowStyle Hidden `
    -PassThru

[System.IO.File]::WriteAllText($PidFile, [string]$process.Id, [System.Text.UTF8Encoding]::new($false))

Write-Status @{
    ok = $true
    action = "started"
    pid = [int]$process.Id
    python = $python.Source
    runner = $RunnerPath
    arguments = $argsList
    windowStart = $WindowStart
    windowEnd = $WindowEnd
    dryRun = [bool]$DryRun
    stdout = $OutLog
    stderr = $ErrLog
}

Write-Output "Started auto_reply_runner.py as detached PID $($process.Id)"
