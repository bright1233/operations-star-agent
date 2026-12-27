$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendRoot = Join-Path $ProjectRoot "backend"
. (Join-Path $PSScriptRoot "conda-env.ps1")

$CondaPython = Get-CondaPythonPath
Assert-CondaPython -PythonPath $CondaPython

$EnvPath = Join-Path $BackendRoot ".env"
if (-not (Test-Path -LiteralPath $EnvPath)) {
    throw "backend\.env is missing. Run scripts\install.ps1 first."
}

$env:ALLOW_EXISTING_TOOL_EXECUTION = "true"
$env:AUTO_START_WORKER = "false"
Push-Location $BackendRoot
try {
    & $CondaPython -m celery -A app.worker.celery_app:celery_app worker --loglevel=INFO --pool=solo --concurrency=1 --queues=browser
} finally {
    Pop-Location
}
