# Starts the Tunes background service (asks Windows for permission).
param([switch]$Elevated)
. "$PSScriptRoot\common.ps1"
Ensure-Admin $PSCommandPath '-Elevated' | Out-Null
Stop-Tunes
Start-ScheduledTask -TaskName $TaskName
exit 0
