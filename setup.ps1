$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$runtimeRoot = Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies'
$pythonCommand = Get-Command python -ErrorAction SilentlyContinue
if ($pythonCommand) { $pythonPath = $pythonCommand.Source }
elseif (Test-Path -LiteralPath "$runtimeRoot/python/python.exe") { $pythonPath = "$runtimeRoot/python/python.exe" }
else { throw 'Install Python 3.11+ and enable Add Python to PATH.' }
$nodeCommand = Get-Command node -ErrorAction SilentlyContinue
if (-not $nodeCommand -and (Test-Path -LiteralPath "$runtimeRoot/node/bin/node.exe")) { $env:PATH = "$runtimeRoot/node/bin;$env:PATH" }
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Install Node.js 20+.' }
if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
    & $pythonPath -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create Python environment.' }
}
& ./.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Could not install Python dependencies.' }
Push-Location frontend
try {
    if (Get-Command npm.cmd -ErrorAction SilentlyContinue) { & npm.cmd install --cache (Join-Path $PSScriptRoot '.cache/npm') }
    elseif (Test-Path -LiteralPath "$runtimeRoot/bin/fallback/pnpm.cmd") { & "$runtimeRoot/bin/fallback/pnpm.cmd" install --frozen-lockfile }
    else { throw 'Install Node.js with npm.' }
    if ($LASTEXITCODE -ne 0) { throw 'Could not install frontend dependencies.' }
} finally { Pop-Location }
Write-Host 'Setup complete. Run start.cmd to open TaskFlow.' -ForegroundColor Green
