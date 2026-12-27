$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendRoot = Join-Path $ProjectRoot "backend"
$FrontendRoot = Join-Path $ProjectRoot "frontend"
. (Join-Path $PSScriptRoot "conda-env.ps1")

function Stop-WithMessage([string]$Message) {
    throw $Message
}

$CondaCommand = Get-Command conda -ErrorAction SilentlyContinue
if (-not $CondaCommand) {
    Stop-WithMessage "Conda was not found in PATH. Install Miniconda/Anaconda first."
}
$CondaBase = (& $CondaCommand.Source info --base 2>$null | Select-Object -Last 1).Trim()
if (-not $CondaBase) {
    Stop-WithMessage "Could not determine the Conda base directory."
}
$CondaEnvironmentRoot = Join-Path $CondaBase "envs\$CondaEnvironmentName"
$CondaPython = Join-Path $CondaEnvironmentRoot "python.exe"
if (-not (Test-Path -LiteralPath $CondaPython)) {
    & $CondaCommand.Source env create -f (Join-Path $ProjectRoot "environment.yml")
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage "Could not create the Conda environment '$CondaEnvironmentName'."
    }
}
$CondaPython = Get-CondaPythonPath
Assert-CondaPython -PythonPath $CondaPython

& $CondaPython -m pip install --upgrade pip
& $CondaPython -m pip install -e "${BackendRoot}[dev]"

foreach ($Requirements in @(
    (Join-Path $ProjectRoot "tools\x-auto-post\requirements.txt"),
    (Join-Path $ProjectRoot "tools\x-auto-engagement\requirements.txt")
)) {
    if (Test-Path -LiteralPath $Requirements) {
        & $CondaPython -m pip install -r $Requirements
    }
}

$EnvPath = Join-Path $BackendRoot ".env"
if (-not (Test-Path -LiteralPath $EnvPath)) {
    Copy-Item -LiteralPath (Join-Path $BackendRoot ".env.example") -Destination $EnvPath
    Write-Warning "Created backend\.env from the example. Inject LLM_API_KEY securely or configure the model key in the Web settings page before using model features."
}

New-Item -ItemType Directory -Force -Path (Join-Path $BackendRoot "data\media") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $BackendRoot "data\runtime\web") | Out-Null

$NodeCommand = Get-Command node -ErrorAction SilentlyContinue
$NpmCommand = Get-Command npm -ErrorAction SilentlyContinue
if ($NodeCommand -and $NpmCommand) {
    Push-Location $FrontendRoot
    try {
        npm ci
        npm run build
    } finally {
        Pop-Location
    }
} elseif (-not (Test-Path -LiteralPath (Join-Path $FrontendRoot "dist\index.html"))) {
    Stop-WithMessage "Node.js/npm are required to build the frontend, or provide frontend\dist\index.html."
} else {
    Write-Warning "Node.js/npm not found. Existing frontend\dist will be used."
}

Push-Location $BackendRoot
try {
& $CondaPython -m alembic upgrade head
} finally {
    Pop-Location
}

Write-Host "Installation completed. Run scripts\preflight.ps1, then scripts\start.ps1."
