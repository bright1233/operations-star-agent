param(
    [string]$WindowStart = '00:00',
    [string]$WindowEnd = '23:59',
    [string]$Account = '',
    [switch]$SingleSession,
    [switch]$GeneratePlan,
    [switch]$RunDue,
    [switch]$ReplacePlan,
    [switch]$Standalone,
    [switch]$Live
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Get-Command python -ErrorAction Stop
$arguments = @('-m', 'app.runner', '--window-start', $WindowStart, '--window-end', $WindowEnd)
if ($Account) { $arguments += @('--account', $Account) }
if ($SingleSession) { $arguments += '--single-session' }
if ($GeneratePlan) { $arguments += '--generate-plan' }
if ($RunDue) { $arguments += '--run-due' }
if ($ReplacePlan) { $arguments += '--replace-plan' }
if ($Standalone) { $arguments += '--standalone' }
if ($Live) { $arguments += '--live' }
Push-Location $root
try {
    & $python.Source @arguments
} finally {
    Pop-Location
}
