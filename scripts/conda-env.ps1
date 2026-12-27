$CondaEnvironmentName = "yunyinxing-ops"

function Get-CondaPythonPath {
    [CmdletBinding()]
    param()

    $condaCommand = Get-Command conda -ErrorAction SilentlyContinue
    if (-not $condaCommand) {
        throw "Conda was not found in PATH. Install Miniconda/Anaconda or initialize conda for PowerShell."
    }

    $condaBase = (& $condaCommand.Source info --base 2>$null | Select-Object -Last 1).Trim()
    if (-not $condaBase) {
        throw "Could not determine the Conda base directory."
    }

    $environmentRoot = Join-Path $condaBase "envs\$CondaEnvironmentName"
    $pythonPath = Join-Path $environmentRoot "python.exe"
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        throw "Conda environment '$CondaEnvironmentName' is not installed. Run scripts\install.ps1 first."
    }

    return $pythonPath
}

function Assert-CondaPython {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$PythonPath
    )

    $versionOutput = (& $PythonPath --version 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $versionOutput -notmatch "Python 3\.11\.") {
        throw "Conda environment '$CondaEnvironmentName' is not a usable Python 3.11 environment: $versionOutput"
    }
}
