# zmcpz-harness PowerShell entry: locate Python and forward to scripts\harness.py. No business logic.
# Resolution order: python from runtime.local.json -> fixed candidates (py -3, python, requiring 3.11+).
# ASCII only on purpose: PowerShell reads BOM-less scripts as ANSI, so Chinese text would be
# garbled in a GBK console (Python side keeps Chinese messages via UTF-8 output).
$ErrorActionPreference = 'Stop'

$selfDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$harnessPy = Join-Path $selfDir 'scripts\harness.py'
$runtimeFile = Join-Path $selfDir 'runtime.local.json'
$probe = 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'

if (-not (Test-Path -LiteralPath $harnessPy -PathType Leaf)) {
    [Console]::Error.WriteLine("zmcpz-harness: missing internal script $harnessPy, re-fetch the release package.")
    exit 1
}

function Test-PythonCandidate {
    param(
        [string]$Command,
        [string[]]$Prefix
    )
    if (-not (Get-Command $Command -ErrorAction SilentlyContinue)) { return $false }
    & $Command @Prefix -c $probe 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

$python = $null
$prefix = @()

if (Test-Path -LiteralPath $runtimeFile -PathType Leaf) {
    try {
        $runtime = Get-Content -LiteralPath $runtimeFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $recorded = [string]$runtime.python
        if ($recorded -and (Test-Path -LiteralPath $recorded -PathType Leaf)) {
            if (Test-PythonCandidate -Command $recorded -Prefix @()) { $python = $recorded }
        }
    }
    catch [System.Management.Automation.ErrorRecord] {
        $python = $null
    }
}

if (-not $python) {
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
    [Console]::Error.WriteLine('zmcpz-harness: no Python 3.11+ found; install one or record its absolute path in runtime.local.json.')
    exit 1
}

& $python @prefix '-X' 'utf8' $harnessPy @args
exit $LASTEXITCODE
