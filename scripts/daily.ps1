# Run the daily job (score, pick today and the days ahead, export the site) and keep a log.
# Safe to call from Task Scheduler; this script does not register a task.
# Logs go to data\logs (or $env:NECRO_LOG_DIR). Extra options pass through, e.g.:  scripts\daily.ps1 --out C:\temp\site
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$logDir = if ($env:NECRO_LOG_DIR) { $env:NECRO_LOG_DIR } else { Join-Path $root 'data\logs' }
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("daily-{0}.log" -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd'))
$python = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
$env:PYTHONIOENCODING = 'utf-8'
$stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm:ss')
Add-Content -Path $log -Encoding utf8 -Value "=== $stamp UTC: necromancer daily $args"
# cmd does the redirection so stderr lines are not turned into PowerShell errors.
$quoted = ($args | ForEach-Object { '"' + $_ + '"' }) -join ' '
cmd /c "`"$python`" -m necromancer.cli daily $quoted >> `"$log`" 2>&1"
$code = $LASTEXITCODE
Add-Content -Path $log -Encoding utf8 -Value "=== exit $code"
Get-Content $log -Tail 20
exit $code
