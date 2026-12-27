$ErrorActionPreference = "Stop"
$configName = "redis-native.conf"
$processes = Get-CimInstance Win32_Process -Filter "Name = 'redis-server.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*$configName*" }

foreach ($process in $processes) {
    Stop-Process -Id $process.ProcessId -Force
    Write-Host "Stopped native Redis process $($process.ProcessId)."
}

if (-not $processes) {
    Write-Host "No project native Redis process was running."
}
