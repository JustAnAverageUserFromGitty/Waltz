# Stops Tunes until you start it again (or the PC restarts).
param([switch]$Elevated)
. "$PSScriptRoot\common.ps1"
Ensure-Admin $PSCommandPath '-Elevated' | Out-Null
Stop-Tunes
exit 0
