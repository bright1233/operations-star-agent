param(
    [string]$OutputPath = "",
    [switch]$IncludeData
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $OutputPath) {
    $OutputPath = Join-Path (Split-Path -Parent $ProjectRoot) "auto-muti-portable"
}
$OutputPath = [System.IO.Path]::GetFullPath($OutputPath)
$ProjectRoot = [System.IO.Path]::GetFullPath($ProjectRoot)
if ($OutputPath.TrimEnd('\') -eq $ProjectRoot.TrimEnd('\')) {
    throw "OutputPath must be different from the project root."
}
if (Test-Path -LiteralPath $OutputPath) {
    throw "OutputPath already exists. Choose a new directory to avoid overwriting a package."
}

$excludeDirectories = @(
    (Join-Path $ProjectRoot "backend\runtime"),
    (Join-Path $ProjectRoot "backend\.venv"),
    (Join-Path $ProjectRoot "backend\.pytest_cache"),
    (Join-Path $ProjectRoot "backend\.ruff_cache"),
    (Join-Path $ProjectRoot "frontend\node_modules"),
    (Join-Path $ProjectRoot "frontend\runtime"),
    (Join-Path $ProjectRoot "runtime"),
    (Join-Path $ProjectRoot "infra\local-services\data")
)
if (-not $IncludeData) {
    $excludeDirectories += (Join-Path $ProjectRoot "backend\data")
    $excludeDirectories += (Join-Path $ProjectRoot "data")
}

$arguments = @($ProjectRoot, $OutputPath, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
foreach ($directory in $excludeDirectories) { $arguments += @("/XD", $directory) }
& robocopy @arguments
if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE" }

# Never propagate a local model secret into a delivery package.  The endpoint
# configuration is useful for deployment, while the key must be injected on
# the receiving machine or entered through the Web settings page.
$packageEnvPath = Join-Path $OutputPath "backend\.env"
if (Test-Path -LiteralPath $packageEnvPath) {
    $sanitizedEnv = Get-Content -LiteralPath $packageEnvPath -ErrorAction Stop |
        ForEach-Object { $_ -replace '^LLM_API_KEY=.*$', 'LLM_API_KEY=' }
    Set-Content -LiteralPath $packageEnvPath -Value $sanitizedEnv -Encoding UTF8
}
$packageSecretPath = Join-Path $OutputPath "backend\data\model_config.secrets.json"
if (Test-Path -LiteralPath $packageSecretPath) {
    Remove-Item -LiteralPath $packageSecretPath -Force
}

New-Item -ItemType Directory -Force -Path (Join-Path $OutputPath "backend\data\media") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $OutputPath "backend\data\runtime\web") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $OutputPath "runtime") | Out-Null

if (-not (Test-Path -LiteralPath (Join-Path $OutputPath "backend\.env"))) {
    Write-Warning "The package has no backend\.env. Qwen configuration must be supplied separately."
}
if ($IncludeData) {
    Write-Host "Created data-preserving package: $OutputPath"
} else {
    Write-Host "Created clean package: $OutputPath"
    Write-Host "Run backend\app\cli.py create-admin on the receiving computer."
}
