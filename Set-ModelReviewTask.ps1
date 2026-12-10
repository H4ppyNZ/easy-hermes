<#
.SYNOPSIS
    Registers or updates a Hermes cron job that reviews the model chain and
    selects the first available model for pinned jobs.

.DESCRIPTION
    The job runs review_models.py as a no-agent script. The script reads the
    primary/fallback chain from config.yaml and the pinned jobs from
    cron/jobs.json, probes each model in order, and updates the effective
    model of jobs that have a pin. Unpinned jobs are reported only.

    The script is copied to %HERMES_HOME%\scripts\review_models.py and the
    run options are written to %HERMES_HOME%\cron\model_review.json.

.PARAMETER Schedule
    Cron expression. Default 25 7 * * * (after the 7:20 morning job).

.PARAMETER Name
    Cron job name. Default 'Model review'. Re-running updates the job.

.PARAMETER Deliver
    Hermes delivery target. Default 'local'. Use e.g. 'discord:CHAT_ID'.

.PARAMETER Scope
    Report scope: all, primary, fallback, or pinned. Default 'all'.

.PARAMETER ReportOnly
    Report health without changing any job.

.PARAMETER Timeout
    Per-probe timeout in seconds. Default 20.

.PARAMETER Delay
    Delay between probes in seconds. Default 0.2.

.PARAMETER HermesHome
    Hermes home. Default: HERMES_HOME or %LOCALAPPDATA%\hermes.

.EXAMPLE
    .\Set-ModelReviewTask.ps1 -Deliver 'discord:1234567890'

.EXAMPLE
    .\Set-ModelReviewTask.ps1 -ReportOnly -Scope primary
#>
param(
    [string]$Schedule = '25 7 * * *',
    [string]$Name = 'Model review',
    [string]$Deliver = 'local',
    [ValidateSet('all', 'primary', 'fallback', 'pinned')]
    [string]$Scope = 'all',
    [switch]$ReportOnly,
    [double]$Timeout = 20,
    [double]$Delay = 0.2,
    [string]$HermesHome = ''
)

$ErrorActionPreference = 'Stop'

if (-not $HermesHome) {
    $HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA 'hermes' }
}
if (-not (Test-Path -LiteralPath $HermesHome)) {
    throw "Hermes home not found: $HermesHome"
}

$hermesCmd = Get-Command hermes -ErrorAction SilentlyContinue
if (-not $hermesCmd) {
    throw "hermes not found on PATH. Install Hermes first."
}

$pythonExe = Join-Path $HermesHome 'hermes-agent\venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = 'python'
}

$repoScript = Join-Path $PSScriptRoot 'review_models.py'
$installScript = Join-Path $HermesHome 'easy-hermes\review_models.py'
if (Test-Path -LiteralPath $repoScript) {
    $scriptSource = $repoScript
}
elseif (Test-Path -LiteralPath $installScript) {
    $scriptSource = $installScript
}
else {
    throw "review_models.py not found next to $PSScriptRoot or in $installScript"
}

$scriptsDir = Join-Path $HermesHome 'scripts'
New-Item -ItemType Directory -Force -Path $scriptsDir | Out-Null
$scriptTarget = Join-Path $scriptsDir 'review_models.py'
$needsCopy = $true
if (Test-Path -LiteralPath $scriptTarget) {
    $needsCopy = ((Get-FileHash -LiteralPath $scriptSource).Hash -ne (Get-FileHash -LiteralPath $scriptTarget).Hash)
}
if ($needsCopy) {
    Copy-Item -LiteralPath $scriptSource -Destination $scriptTarget -Force
}

$cronDir = Join-Path $HermesHome 'cron'
New-Item -ItemType Directory -Force -Path $cronDir | Out-Null
$optionsPath = Join-Path $cronDir 'model_review.json'
$options = [ordered]@{
    scope = $Scope
    report_only = [bool]$ReportOnly
    timeout = $Timeout
    delay = $Delay
}
$options | ConvertTo-Json | Set-Content -LiteralPath $optionsPath -Encoding UTF8

$env:HERMES_HOME = $HermesHome
$env:REVIEW_JOB_NAME = $Name
$existingCheck = & $pythonExe -c "import json,os; p=os.path.join(os.environ['HERMES_HOME'],'cron','jobs.json'); d=json.load(open(p)); name=os.environ['REVIEW_JOB_NAME']; js=[j for j in d.get('jobs',[]) if j.get('name')==name]; print(js[0]['id'] if js else '')" 2>&1 | Out-String
$existingId = $existingCheck.Trim()
$jobId = ''
if ($existingId) {
    & hermes cron edit $existingId --schedule $Schedule --script review_models.py --no-agent --deliver $Deliver | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "hermes cron edit failed for $existingId"
    }
    $jobId = $existingId
}
else {
    $createOut = & hermes cron create $Schedule "Model chain review" --name $Name --script review_models.py --no-agent --deliver $Deliver 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        throw "hermes cron create failed:`n$createOut"
    }
    if ($createOut -match 'Created job:\s*([0-9a-f]+)') {
        $jobId = $Matches[1]
    }
    else {
        throw "Could not parse job id from: $createOut"
    }
}

Write-Output "Registered '$Name' ($Schedule) deliver=$Deliver scope=$Scope report_only=$([bool]$ReportOnly) (id=$jobId)."
Write-Output "Script: $scriptTarget"
Write-Output "Options: $optionsPath"
Write-Output "Check: hermes cron list"