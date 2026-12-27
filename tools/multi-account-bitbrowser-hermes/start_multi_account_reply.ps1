param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')]
    [string]$WindowStart,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')]
    [string]$WindowEnd,

    [string[]]$Account,
    [switch]$Live,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$ModuleRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$HermesHome = Join-Path $env:LOCALAPPDATA 'hermes'
$Python = Join-Path $HermesHome 'hermes-agent\venv\Scripts\python.exe'
$BaseConfig = Join-Path $HermesHome 'skills\x-auto-reply-hermes\config.json'
$Runner = Join-Path (Split-Path -Parent $ModuleRoot) 'hermes-x-auto-reply-morning-migration\skill\x-auto-reply-hermes\scripts\auto_reply_runner.py'
$Launcher = Join-Path $ModuleRoot 'multi_account_launcher.py'
$Accounts = Join-Path $ModuleRoot 'accounts.json'

foreach ($path in @($Python, $BaseConfig, $Runner, $Launcher, $Accounts)) {
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Required path is missing: $path"
    }
}

$arguments = @(
    '-u', $Launcher,
    '--accounts', $Accounts,
    '--base-config', $BaseConfig,
    '--runner', $Runner,
    '--window-start', $WindowStart,
    '--window-end', $WindowEnd
)
foreach ($accountId in $Account) {
    $arguments += '--account'
    $arguments += $accountId
}
if ($Live) { $arguments += '--live' }
if ($Force) { $arguments += '--force' }

$mode = if ($Live) { 'LIVE: replies can be published' } else { 'DRY RUN: no replies will be published' }
Write-Output "Starting multi-account Hermes task ($mode)"
Write-Output "Window: $WindowStart-$WindowEnd"
if ($Account) { Write-Output "Accounts: $($Account -join ', ')" } else { Write-Output 'Accounts: all configured accounts' }
if ($Force) { Write-Warning 'Force mode ignores existing runner PID files. Use only when no account task is actually running.' }

& $Python @arguments
exit $LASTEXITCODE
