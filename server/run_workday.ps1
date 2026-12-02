# Workday checker for Windows: fetch only the Workday sources, alert on new jobs, and push the results
# (state/workday.json) to GitHub so the main jobwatch run lists them and avoids duplicate alerts.
# Started every 15 minutes by the scheduled task that server/setup_windows.ps1 creates.
# Same job as run_workday.sh does on Linux. Output goes to %LOCALAPPDATA%\jobwatch\workday.log.
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$data = Join-Path $env:LOCALAPPDATA 'jobwatch'
$log = Join-Path $data 'workday.log'
New-Item -ItemType Directory -Force $data | Out-Null
$topicFile = Join-Path $data 'ntfy_topic.txt'
if (Test-Path $topicFile) { $env:NTFY_TOPIC = (Get-Content $topicFile -Raw).Trim() }
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
Set-Location $repo

& {
    "=== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    git pull -q --rebase --autostash
    if ($LASTEXITCODE -ne 0) { 'warning: git pull failed; using the local copy' }

    python jobwatch.py --only-types workday --no-rotate --state state/workday.json `
        --extra-state state/seen.json --state-only

    git add state/workday.json
    git diff --cached --quiet
    if ($LASTEXITCODE -ne 0) {
        git commit -q -m 'workday checker: update state'
        $pushed = $false
        foreach ($i in 1..3) {
            git pull -q --rebase
            if ($LASTEXITCODE -eq 0) {
                git push -q
                if ($LASTEXITCODE -eq 0) { $pushed = $true; break }
            }
            Start-Sleep -Seconds ($i * 10)
        }
        if (-not $pushed) { 'warning: could not push state/workday.json to GitHub' }
    }
} *>&1 | ForEach-Object { "$_" } | Out-File -Append -Encoding utf8 $log

# Keep only the last ~3000 lines of the log.
$lines = Get-Content $log -Tail 3000 -Encoding utf8
if ($lines.Count -ge 3000) { $lines | Set-Content -Encoding utf8 $log }
