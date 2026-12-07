# Removes the background service (Tunes goes back to running in a window via start.bat).
param([switch]$Elevated)
. "$PSScriptRoot\common.ps1"
Ensure-Admin $PSCommandPath '-Elevated' | Out-Null
Stop-Tunes
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
exit 0
Unregister-ScheduledTask -TaskName 'Waltz Screen Off' -Confirm:$false -ErrorAction SilentlyContinue
