$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendRoot = Join-Path $ProjectRoot "backend"
. (Join-Path $PSScriptRoot "conda-env.ps1")
$errors = [System.Collections.Generic.List[string]]::new()
$warnings = [System.Collections.Generic.List[string]]::new()

function Require-Path([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path)) { $errors.Add("Missing $Label`: $Path") }
}
function Test-Port([int]$Port) {
    try { return [bool](Test-NetConnection 127.0.0.1 -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue) }
    catch { return $false }
}

$CondaPython = $null
try {
    $CondaPython = Get-CondaPythonPath
    Assert-CondaPython -PythonPath $CondaPython
} catch {
    $errors.Add($_.Exception.Message)
}
Require-Path (Join-Path $BackendRoot ".env") "backend environment file"
if (Test-Path -LiteralPath (Join-Path $BackendRoot ".venv")) {
    $errors.Add("Legacy backend\.venv detected; use the Conda environment only")
}
Require-Path (Join-Path $ProjectRoot "tools\shared\profile_lock.py") "shared tool module"
Require-Path (Join-Path $ProjectRoot "tools\x-auto-post\app\cli.py") "post tool"
Require-Path (Join-Path $ProjectRoot "tools\x-auto-engagement\app\runner.py") "engagement tool"
Require-Path (Join-Path $BackendRoot "app\tools\x_reply_runner.py") "Selenium/CDP reply runner"
Require-Path (Join-Path $ProjectRoot "tools\x-auto-post\config\roles.json") "role template"
Require-Path (Join-Path $ProjectRoot "tools\browser-accounts\accounts.json") "browser account template"
Require-Path (Join-Path $ProjectRoot "frontend\dist\index.html") "frontend build"

$EnvPath = Join-Path $BackendRoot ".env"
if (Test-Path -LiteralPath $EnvPath) {
    $EnvLines = Get-Content -LiteralPath $EnvPath -ErrorAction Stop
    $KeyLine = $EnvLines | Where-Object { $_ -match '^LLM_API_KEY=' } | Select-Object -First 1
    $SecretPath = Join-Path $BackendRoot "data\model_config.secrets.json"
    $SecretConfigured = Test-Path -LiteralPath $SecretPath
    if ((-not $KeyLine -or $KeyLine -match '^LLM_API_KEY=\s*$') -and -not $SecretConfigured) {
        $warnings.Add("LLM_API_KEY is empty and no model_config.secrets.json is present")
    }
    if ($EnvLines -match 'D:\\tyk文件交接') { $errors.Add("backend\.env still contains a legacy machine path") }
}

if ($CondaPython) {
    & $CondaPython -c "import fastapi, sqlalchemy, celery, redis, langgraph, selenium, pwdlib" 2>$null
    if ($LASTEXITCODE -ne 0) {
        $errors.Add("Conda environment dependencies are incomplete")
    }
    Push-Location $BackendRoot
    try {
        & $CondaPython -m pytest --collect-only -q 2>$null
        if ($LASTEXITCODE -ne 0) {
            $errors.Add("Backend tests could not be collected")
        }
    } finally {
        Pop-Location
    }
}

if (-not (Test-Port 6379)) { $warnings.Add("Redis is not listening on 127.0.0.1:6379") }
if (-not (Test-Port 54345)) { $warnings.Add("BitBrowser API is not listening on 127.0.0.1:54345") }

$CodeRoots = @(
    (Join-Path $BackendRoot "app")
)
$CodeFiles = Get-ChildItem -LiteralPath $CodeRoots -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -in @('.py', '.json') -and $_.FullName -notmatch '\\(data|runtime|__pycache__)\\' }
$LegacyMatches = $CodeFiles | Select-String -Pattern @('D:\tyk文件交接', '%LOCALAPPDATA%\hermes') -SimpleMatch -ErrorAction SilentlyContinue
if ($LegacyMatches) { $errors.Add("Legacy external tool paths remain in project source") }

Write-Host "Project root: $ProjectRoot"
if ($errors.Count -gt 0) {
    Write-Host "Preflight: FAILED" -ForegroundColor Red
    $errors | ForEach-Object { Write-Host "ERROR: $_" -ForegroundColor Red }
} else {
    Write-Host "Preflight: project files are ready" -ForegroundColor Green
}
if ($warnings.Count -gt 0) {
    $warnings | ForEach-Object { Write-Host "WARNING: $_" -ForegroundColor Yellow }
}
if ($errors.Count -gt 0) { exit 1 }
