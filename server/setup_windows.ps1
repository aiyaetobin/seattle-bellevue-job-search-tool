# One-time setup of the jobwatch Workday checker on this Windows PC. See README, "Workday checker".
# Run from your copy of the repo, in PowerShell:
#   powershell -ExecutionPolicy Bypass -File server\setup_windows.ps1
# It makes a separate copy of the repo (default: %USERPROFILE%\jobwatch-workday) for the checker, so it never
# touches the folder you edit in, and adds a scheduled task that runs it every 15 minutes while you're logged in.
param(
    [string]$Dir = (Join-Path $HOME 'jobwatch-workday'),
    [string]$TaskName = 'jobwatch Workday checker'
)
$ErrorActionPreference = 'Continue'   # failures are checked one by one below
$here = Split-Path -Parent $PSScriptRoot
$data = Join-Path $env:LOCALAPPDATA 'jobwatch'
$topicFile = Join-Path $data 'ntfy_topic.txt'

Write-Host '== 1/5 Checking Python and git'
foreach ($cmd in 'python', 'git') {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { Write-Host "$cmd is not installed or not on PATH."; exit 1 }
}
python -c 'import sys; assert sys.version_info >= (3, 11), "jobwatch needs Python 3.11 or newer"'
if ($LASTEXITCODE -ne 0) { exit 1 }
$url = (git -C $here remote get-url origin).Trim()

Write-Host '== 2/5 Checking that Workday answers this PC'
$env:PYTHONUTF8 = '1'
$out = (python (Join-Path $here 'jobwatch.py') --config (Join-Path $here 'config.toml') --check --only 'workday:cisco' 2>&1) -join "`n"
Write-Host $out
if ($out -notmatch '(?m)^OK') {
    Write-Host "`nWorkday is refusing this connection too, so this PC can't help. Nothing was installed."
    exit 1
}

Write-Host '== 3/5 Your ntfy topic (kept only on this PC)'
New-Item -ItemType Directory -Force $data | Out-Null
if ((Test-Path $topicFile) -and (Get-Content $topicFile -Raw).Trim()) {
    Write-Host "Using the topic already saved in $topicFile"
} else {
    $topic = (Read-Host 'ntfy topic (exactly the same as your NTFY_TOPIC secret)').Trim()
    if (-not $topic) { Write-Host 'No topic given.'; exit 1 }
    Set-Content -Path $topicFile -Value $topic -Encoding ascii -NoNewline
}

Write-Host "== 4/5 Making the checker's copy of the repo in $Dir"
if (-not (Test-Path (Join-Path $Dir '.git'))) { git clone -q $url $Dir; if ($LASTEXITCODE -ne 0) { exit 1 } }
git -C $Dir pull -q --rebase
git -C $Dir config user.name 'jobwatch-workday-checker'
git -C $Dir config user.email 'jobwatch-workday-checker@users.noreply.github.com'
git -C $Dir push --dry-run -q origin HEAD:main
if ($LASTEXITCODE -ne 0) {
    Write-Host "git can't push to $url from this PC. Sign in to GitHub when git asks (or run 'gh auth login'),"
    Write-Host 'then run this script again.'
    exit 1
}

Write-Host '== 5/5 Adding the 15-minute scheduled task'
$script = Join-Path $Dir 'server\run_workday.ps1'
# conhost --headless runs it without flashing a window every 15 minutes.
$action = New-ScheduledTaskAction -Execute 'conhost.exe' `
    -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$script`"" -WorkingDirectory $Dir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'Checks Workday career sites for jobwatch and pushes state/workday.json' -Force | Out-Null

Write-Host "== First run (saves the Workday jobs already open; takes about 2 minutes)"
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 5
while ((Get-ScheduledTask -TaskName $TaskName).State -eq 'Running') { Start-Sleep -Seconds 5 }
Get-Content (Join-Path $data 'workday.log') -Tail 15 -Encoding utf8
Write-Host ''
Write-Host 'Done. It runs every 15 minutes while you are logged in, and catches up after sleep or a restart.'
Write-Host 'Last step: in GitHub, add the repository variable JOBWATCH_SKIP_TYPES = workday (see README).'
