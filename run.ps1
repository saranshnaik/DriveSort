# DriveSort run (first run or monthly). Sorts loose files in each Drive's root and inbox folder(s)
# according to your rules file. Every stage stops for your confirmation. Nothing is deleted.
# Undo the last real run with the undo.ps1 written next to your rules file.
#
#   .\run.ps1                          # uses .\rules.yaml
#   .\run.ps1 -Rules D:\me\rules.yaml  # rules + all outputs live in D:\me
#   .\run.ps1 -Commit                  # also git-commit plan/log/undo in the rules folder (if a git repo)
#
# If your Google OAuth app is in "Testing" mode, sign-ins expire every 7 days:
#   rclone config reconnect <remote>:

param(
    [string]$Rules = 'rules.yaml',
    [switch]$Commit
)
$ErrorActionPreference = 'Stop'
$Code = $PSScriptRoot
$Rules = (Resolve-Path $Rules).Path
$Data = Split-Path $Rules -Parent

function Confirm-Step($msg) {
    $a = Read-Host "$msg  Type YES to continue"
    if ($a -ne 'YES') { Write-Host 'Stopped. Nothing further was done.'; exit 1 }
}
function Invoke-Step($script, [string[]]$extra) {
    python -I (Join-Path $Code $script) --rules $Rules @extra
    if ($LASTEXITCODE) { Write-Host "$script failed (exit $LASTEXITCODE). Stopped."; exit $LASTEXITCODE }
}

Write-Host "== 1/4 Read-only inventory   (rules: $Rules)" -ForegroundColor Cyan
Invoke-Step 'inventory.py'
Invoke-Step 'report.py' | Out-Null

Write-Host '== 2/4 Plan (local only)' -ForegroundColor Cyan
Invoke-Step 'plan.py'
Write-Host "Review $Data\plan.csv (and plan_skipped.csv) now."
Confirm-Step 'Plan reviewed?'

Write-Host '== 3/4 Dry run (no changes)' -ForegroundColor Cyan
Invoke-Step 'execute.py' @('--dry-run')
Confirm-Step 'Dry run looks right? Next step MOVES FILES.'

Write-Host '== 4/4 Execute' -ForegroundColor Cyan
python -I (Join-Path $Code 'execute.py') --rules $Rules --execute
$rc = $LASTEXITCODE

if ($Commit -and (Test-Path (Join-Path $Data '.git'))) {
    Push-Location $Data
    git add plan.csv plan_skipped.csv moves.log undo.ps1
    git commit -q -m "DriveSort run $(Get-Date -Format yyyy-MM-dd)"
    Pop-Location
}
exit $rc
