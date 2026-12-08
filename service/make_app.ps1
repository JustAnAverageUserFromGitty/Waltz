# Puts a "Waltz" app on the desktop and in the Start menu: it opens the Waltz player in its own
# window (Microsoft Edge's app mode: no address bar or tabs, its own taskbar icon, media keys work).
$root = Split-Path -Parent $PSScriptRoot
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
          "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { Write-Host "  Microsoft Edge isn't installed, so the app can't be made. Use option 5 instead."; exit 1 }
$icon = Join-Path $root "data\waltz.ico"
$shell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
    $link = $shell.CreateShortcut((Join-Path $dir "Waltz.lnk"))
    $link.TargetPath = $edge
    $link.Arguments = "--app=http://127.0.0.1:8765/"
    if (Test-Path $icon) { $link.IconLocation = $icon }
    $link.Description = "Waltz music player"
    $link.Save()
}
Write-Host "  Done: Waltz is on your desktop and in the Start menu."
Write-Host "  (To pin it to the taskbar: open it, then right-click its taskbar icon > Pin to taskbar.)"
