$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$configName = "redis-native.conf"
$config = Join-Path $root $configName
$data = Join-Path $root "data"
$stdout = Join-Path $root "redis-native.stdout.log"
$stderr = Join-Path $root "redis-native.stderr.log"
New-Item -ItemType Directory -Force -Path $data | Out-Null

$existing = Get-NetTCPConnection -LocalPort 6379 -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    $ping = redis-cli -h 127.0.0.1 -p 6379 ping 2>$null
    if ($ping -eq "PONG") {
        Write-Host "Redis is already listening on 127.0.0.1:6379."
        exit 0
    }
    throw "Port 6379 is already occupied by another process."
}

$redisPath = $null
if ($env:ChocolateyInstall) {
    $chocoRedisPath = Join-Path $env:ChocolateyInstall "lib\redis\tools\redis-server.exe"
    if (Test-Path -LiteralPath $chocoRedisPath) {
        $redisPath = (Get-Item -LiteralPath $chocoRedisPath).FullName
    }
}
if (-not $redisPath) {
    $redisCommand = Get-Command redis-server -ErrorAction Stop
    $redisPath = $redisCommand.Source
}
if (-not $redisPath) {
    throw "redis-server executable could not be resolved."
}
Start-Process -FilePath $redisPath -ArgumentList $configName -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr

for ($attempt = 0; $attempt -lt 20; $attempt++) {
    Start-Sleep -Milliseconds 500
    if ((redis-cli -h 127.0.0.1 -p 6379 ping 2>$null) -eq "PONG") {
        Write-Host "Redis is ready on redis://127.0.0.1:6379/0"
        exit 0
    }
}

throw "Redis did not become ready. Check $root\redis-native.log"
