$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$RuntimeRoot = Join-Path $ProjectRoot "runtime"

foreach ($PidFile in @("api.pid", "frontend.pid")) {
    $Path = Join-Path $RuntimeRoot $PidFile
    if (-not (Test-Path -LiteralPath $Path)) { continue }
    $RawPid = (Get-Content -LiteralPath $Path -Raw).Trim()
    if ($RawPid -match '^\d+$') {
        $Process = Get-Process -Id ([int]$RawPid) -ErrorAction SilentlyContinue
        if ($Process) { Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue }
    }
    Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
}

Write-Host "Web API and frontend stopped. Redis and BitBrowser were left running."
