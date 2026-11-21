# zmcpz-harness PowerShell entry: prefer the .venv interpreter, forward to scripts\harness.py.
# Resolution order: <home>\.zmcpz-harness\.venv\Scripts\python.exe (3.11+ with yaml/jsonschema;
# a half-broken venv falls through to bootstrap) -> py -3 / python + bootstrap.py.
# System interpreters only bootstrap, so their probe checks the version only.
# ASCII only on purpose: PowerShell reads BOM-less scripts as ANSI, so Chinese text would be
# garbled in a GBK console (Python side keeps Chinese messages via UTF-8 output).
$ErrorActionPreference = 'Stop'

$selfDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$scriptsDir = Join-Path $selfDir 'scripts'
$harnessPy = Join-Path $scriptsDir 'harness.py'
$bootstrapPy = Join-Path $scriptsDir 'bootstrap.py'
$probe = 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
$runtimeProbe = 'import sys, yaml, jsonschema; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'

if (-not (Test-Path -LiteralPath $harnessPy -PathType Leaf)) {
    [Console]::Error.WriteLine("zmcpz-harness: missing internal script $harnessPy, re-fetch the release package.")
    exit 1
}
if (-not (Test-Path -LiteralPath $bootstrapPy -PathType Leaf)) {
    [Console]::Error.WriteLine("zmcpz-harness: missing bootstrap script $bootstrapPy, re-fetch the release package.")
    exit 1
}

function Test-PythonCandidate {
    param(
        [string]$Command,
        [string[]]$Prefix,
        [string]$Code = $probe
    )
    if (-not (Get-Command $Command -ErrorAction SilentlyContinue)) { return $false }
    & $Command @Prefix -c $Code 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

$homeRoot = $env:ZMCPZ_HARNESS_HOME
if (-not $homeRoot) { $homeRoot = $env:USERPROFILE }
$baseDir = Join-Path $homeRoot '.zmcpz-harness'
$venvPy = Join-Path $baseDir '.venv\Scripts\python.exe'

$python = $null
$prefix = @()
$target = $harnessPy

if ($venvPy -and (Test-Path -LiteralPath $venvPy -PathType Leaf)) {
    if (Test-PythonCandidate -Command $venvPy -Prefix @() -Code $runtimeProbe) { $python = $venvPy }
}

if (-not $python) {
    $target = $bootstrapPy
    $candidates = @(
        @{ Command = 'py'; Prefix = @('-3') },
        @{ Command = 'python'; Prefix = @() }
    )
    foreach ($candidate in $candidates) {
        if (Test-PythonCandidate -Command $candidate.Command -Prefix $candidate.Prefix) {
            $python = $candidate.Command
            $prefix = $candidate.Prefix
            break
        }
    }
}

if (-not $python) {
    [Console]::Error.WriteLine('zmcpz-harness: no Python 3.11+ found; install one and run install to bootstrap.')
    exit 1
}

& $python @prefix '-X' 'utf8' $target @args
exit $LASTEXITCODE
