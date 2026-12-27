$ErrorActionPreference = "Stop"

if (Get-Command docker -ErrorAction SilentlyContinue) {
    docker compose -f (Join-Path $PSScriptRoot "docker-compose.yml") ps
}

if (Get-Command redis-cli -ErrorAction SilentlyContinue) {
    redis-cli -h 127.0.0.1 -p 6379 ping
} else {
    Write-Host "redis-cli is not installed; use docker exec x-agent-ops-redis redis-cli ping"
}
