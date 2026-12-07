# Shared helpers for the Tunes service scripts.
$TunesDir = Split-Path $PSScriptRoot -Parent
$TaskName = 'Tunes'

function Ensure-Admin([string]$script, [string]$extra = '') {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if ($me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { return $true }
    try {
        $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
            -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$script`" $extra"
        exit $p.ExitCode
    } catch {
        Write-Host "  Windows didn't give permission (you need to click Yes)." -ForegroundColor Yellow
        exit 1
    }
}

function Stop-Tunes {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    # also stop whatever is still using Tunes' port (an old window, or a leftover process)
    Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}
