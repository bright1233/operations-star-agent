$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendRoot = Join-Path $ProjectRoot "backend"
$FrontendRoot = Join-Path $ProjectRoot "frontend"
$RuntimeRoot = Join-Path $ProjectRoot "runtime"
. (Join-Path $PSScriptRoot "conda-env.ps1")
$CondaPython = $null
$ApiPidPath = Join-Path $RuntimeRoot "api.pid"
$FrontendPidPath = Join-Path $RuntimeRoot "frontend.pid"

New-Item -ItemType Directory -Force -Path $RuntimeRoot | Out-Null
try {
    $CondaPython = Get-CondaPythonPath
    Assert-CondaPython -PythonPath $CondaPython
} catch {
    & (Join-Path $PSScriptRoot "install.ps1")
    $CondaPython = Get-CondaPythonPath
    Assert-CondaPython -PythonPath $CondaPython
}

$RedisPing = ""
$RedisCli = Get-Command redis-cli -ErrorAction SilentlyContinue
if ($RedisCli) {
    $RedisPing = ((& $RedisCli.Source -h 127.0.0.1 -p 6379 ping 2>$null | Out-String).Trim())
}
if ($RedisPing -ne "PONG") {
    $RedisScript = Join-Path $ProjectRoot "infra\local-services\start-native-redis.ps1"
    if (Test-Path -LiteralPath $RedisScript) { & $RedisScript }
}

function Get-RunningPid([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $value = (Get-Content -LiteralPath $Path -Raw).Trim()
    if ($value -match '^\d+$') {
        $process = Get-Process -Id ([int]$value) -ErrorAction SilentlyContinue
        if ($process) { return [int]$value }
    }
    Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    return $null
}

function Get-ListeningPid([int]$Port) {
    $connection = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($connection) { return [int]$connection.OwningProcess }
    return $null
}

function Get-ProcessCommandLine([int]$ProcessId) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if ($process) { return [string]$process.CommandLine }
    return ""
}

$apiPid = Get-RunningPid $ApiPidPath
if (-not $apiPid) {
    $portPid = Get-ListeningPid 8010
    if ($portPid) {
        $commandLine = Get-ProcessCommandLine $portPid
        if ($commandLine -match "uvicorn.*app\.main:app") {
            $portPid | Set-Content -LiteralPath $ApiPidPath -Encoding ascii
            $apiPid = $portPid
        } else {
            throw "Port 8010 is already occupied by another process (PID $portPid)."
        }
    }
}
if (-not $apiPid) {
    $apiOut = Join-Path $RuntimeRoot "api.stdout.log"
    $apiErr = Join-Path $RuntimeRoot "api.stderr.log"
    $api = Start-Process -FilePath $CondaPython -WorkingDirectory $BackendRoot -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8010") -WindowStyle Hidden -RedirectStandardOutput $apiOut -RedirectStandardError $apiErr -PassThru
    $api.Id | Set-Content -LiteralPath $ApiPidPath -Encoding ascii
}

$Npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $Npm) {
    $Npm = Get-Command npm -ErrorAction SilentlyContinue
}
$frontendPid = Get-RunningPid $FrontendPidPath
if (-not $frontendPid -and $Npm) {
    $portPid = Get-ListeningPid 5173
    if ($portPid) {
        $commandLine = Get-ProcessCommandLine $portPid
        if ($commandLine -match "vite") {
            $portPid | Set-Content -LiteralPath $FrontendPidPath -Encoding ascii
            $frontendPid = $portPid
        } else {
            throw "Port 5173 is already occupied by another process (PID $portPid)."
        }
    }
}
if (-not $frontendPid -and $Npm) {
    $frontendOut = Join-Path $RuntimeRoot "frontend.stdout.log"
    $frontendErr = Join-Path $RuntimeRoot "frontend.stderr.log"
    $frontend = Start-Process -FilePath $Npm.Source -WorkingDirectory $FrontendRoot -ArgumentList @("run", "dev", "--", "--host", "127.0.0.1", "--port", "5173") -WindowStyle Hidden -RedirectStandardOutput $frontendOut -RedirectStandardError $frontendErr -PassThru
    $frontend.Id | Set-Content -LiteralPath $FrontendPidPath -Encoding ascii
} elseif (-not $Npm) {
    throw "npm is required to start the Vite frontend."
}

Start-Sleep -Seconds 2
Write-Host "Web system: http://127.0.0.1:5173"
Write-Host "API: http://127.0.0.1:8010"
Start-Process "http://127.0.0.1:5173"
