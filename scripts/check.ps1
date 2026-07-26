param(
    [string]$Python = "C:\Users\cyk\AppData\Local\Programs\Python\Python39\python.exe"
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path

if (-not (Test-Path -LiteralPath $Python)) {
    $command = Get-Command python -ErrorAction Stop
    $Python = $command.Source
}

$env:PYTHONPATH = Join-Path $projectRoot "src"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"

Push-Location $projectRoot
try {
    & $Python -m compileall -q src tests
    if ($LASTEXITCODE -ne 0) { throw "compileall failed" }

    & $Python -m unittest discover -s tests -t . -v
    if ($LASTEXITCODE -ne 0) { throw "unittest failed" }

    & $Python -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('ruff') else 1)"
    if ($LASTEXITCODE -eq 0) {
        & $Python -m ruff check src tests
        if ($LASTEXITCODE -ne 0) { throw "ruff failed" }
    }

    & $Python -m ashare_quant --help
    if ($LASTEXITCODE -ne 0) { throw "CLI smoke check failed" }
}
finally {
    Pop-Location
}
