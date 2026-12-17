# Run manually only when the owner has enabled daily collection.
param(
    [Parameter(Mandatory)][string]$Python,
    [ValidateSet('full','match')][string]$Scope='full'
)
$ErrorActionPreference = 'Stop'
if ((Get-TimeZone).Id -ne 'Eastern Standard Time') { throw 'Set up a New York time trigger on this machine first.' }
$Python = (Resolve-Path -LiteralPath $Python).Path
$app = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot Bellhaven.pyz)).Path
$action = New-ScheduledTaskAction -Execute $Python -WorkingDirectory $PSScriptRoot -Argument ('"{0}" run --scope {1}' -f $app,$Scope)
$trigger = New-ScheduledTaskTrigger -Daily -At '06:15'
$settings = New-ScheduledTaskSettingsSet -MultipleInstances Queue -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -StartWhenAvailable
Register-ScheduledTask -TaskName 'Bellhaven daily review' -Action $action -Trigger $trigger -Settings $settings -Description 'Read directory and CRM, queue proposals only.'
