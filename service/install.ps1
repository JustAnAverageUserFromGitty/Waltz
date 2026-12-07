# Sets Tunes up to run in the background: starts at boot (no login needed), restarts if it stops.
param([switch]$Elevated)
. "$PSScriptRoot\common.ps1"

if (-not $Elevated) {
    # ---- things that belong to you (not the administrator): done before asking for permission ----
    # programs yt-dlp needs, so the background service can find them
    $extra = @()
    foreach ($name in 'deno', 'ffmpeg') {
        $c = Get-Command $name -ErrorAction SilentlyContinue
        if ($c) { $extra += (Split-Path $c.Source) }
    }
    $links = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'
    if (Test-Path $links) { $extra += $links }
    $line = '@set "PATH=%PATH%;' + (($extra | Select-Object -Unique) -join ';') + '"'
    Set-Content -Path (Join-Path $PSScriptRoot 'env.bat') -Value $line -Encoding Default

    # Desktop and Start menu:
    #   "Waltz"         -> the music player, in its own window (Microsoft Edge app window)
    #   "Waltz Control" -> the control panel (status, address, password, restart)
    $ws = New-Object -ComObject WScript.Shell
    $ico = Join-Path $PSScriptRoot 'waltz.ico'
    $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    foreach ($folder in [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')) {
        Remove-Item (Join-Path $folder 'Tunes.lnk') -ErrorAction SilentlyContinue   # old name
        $l = $ws.CreateShortcut((Join-Path $folder 'Waltz.lnk'))
        if ($edge) { $l.TargetPath = $edge; $l.Arguments = '--app=http://127.0.0.1:8765/' }
        else { $l.TargetPath = "$env:WINDIR\explorer.exe"; $l.Arguments = 'http://127.0.0.1:8765/' }
        $l.WorkingDirectory = $TunesDir
        $l.Description = 'Waltz music player'
        if (Test-Path $ico) { $l.IconLocation = $ico }
        $l.Save()
        $c = $ws.CreateShortcut((Join-Path $folder 'Waltz Control.lnk'))
        $c.TargetPath = Join-Path $TunesDir 'Waltz Control.bat'
        $c.WorkingDirectory = $TunesDir
        $c.Description = 'Waltz control panel'
        if (Test-Path $ico) { $c.IconLocation = $ico }
        $c.Save()
    }
    # "Waltz Screen Off": turns the monitors off, Waltz keeps playing
    $off = Join-Path $PSScriptRoot 'screen_off.ps1'
    $offArgs = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$off`""
    $d = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Waltz Screen Off.lnk'))
    $d.TargetPath = 'powershell.exe'; $d.Arguments = $offArgs; $d.WindowStyle = 7
    $d.Description = 'Turn off the monitors (Waltz keeps running)'
    if (Test-Path $ico) { $d.IconLocation = $ico }
    $d.Save()
    # The same thing as a task that runs as you, so Waltz (and your phone) can start it:
    # the background service itself isn't allowed to touch your screen.
    try {
        $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $offArgs
        $who = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName 'Waltz Screen Off' -Action $act -Principal $who -Settings $set -Force | Out-Null
    } catch { Write-Host "  (Couldn't set up turning the screen off from your phone: $($_.Exception.Message))" }
    Remove-Item (Join-Path $TunesDir 'Tunes Control.bat') -ErrorAction SilentlyContinue   # renamed to Waltz Control.bat
    # the old way of starting Tunes (a window at login) isn't needed any more
    Remove-Item (Join-Path ([Environment]::GetFolderPath('Startup')) 'Tunes.lnk') -ErrorAction SilentlyContinue
}

Ensure-Admin $PSCommandPath '-Elevated' | Out-Null

# ---- needs administrator: the background task itself ----
Stop-Tunes
$run = Join-Path $PSScriptRoot 'run.bat'
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$run`"" -WorkingDirectory $TunesDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
exit 0
