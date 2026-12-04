# Update the current branch and install the Windows desktop build for this user.
[CmdletBinding()]
param([switch]$SkipUpdate)

$ErrorActionPreference = 'Stop'
$previousEnvironment = $env:UV_PROJECT_ENVIRONMENT
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    Get-Command git, uv -ErrorAction Stop | Out-Null
    if (-not $SkipUpdate) {
        $changes = git status --porcelain --untracked-files=normal
        if ($LASTEXITCODE -ne 0) { throw 'Could not inspect the Git checkout.' }
        if ($changes) { throw 'The checkout contains local changes. Use -SkipUpdate to install them, or start from a clean checkout.' }

        git pull --ff-only
        if ($LASTEXITCODE -ne 0) { throw 'Could not fast-forward the current branch to its upstream.' }
        $ahead = git rev-list --count '@{upstream}..HEAD'
        if ($LASTEXITCODE -ne 0 -or $ahead -ne '0') { throw 'The branch has no matching upstream commit. Use -SkipUpdate to install local commits.' }
    }

    $env:UV_PROJECT_ENVIRONMENT = 'build/windows-venv'
    uv run --frozen --extra gui --extra analyze --group desktop-build --python 3.12 python packaging/windows/build.py --install
    if ($LASTEXITCODE -ne 0) { throw "Windows build or installation failed (exit $LASTEXITCODE)." }
} finally {
    $env:UV_PROJECT_ENVIRONMENT = $previousEnvironment
    Pop-Location
}
