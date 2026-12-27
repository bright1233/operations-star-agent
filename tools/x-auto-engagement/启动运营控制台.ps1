$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Get-Command python -ErrorAction Stop

Push-Location $root
try {
    & $python.Source .\app\control_panel.py
} finally {
    Pop-Location
}
