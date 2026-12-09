# Moves the whole Waltz folder out of OneDrive, to a Tunes folder of its own on this PC
# (C:\Users\<you>\Tunes), and sets Waltz up again from there.
# OneDrive would otherwise upload every song Waltz keeps, every picture and every log line.
# Everything stays together: your library, playlists, password, cookies, songs and settings.
param([switch]$Elevated)
. "$PSScriptRoot\common.ps1"
$log = Join-Path $env:TEMP 'waltz_move.txt'
function Say([string]$text, [string]$color = 'Gray') {
    if ($Elevated) { Add-Content -Path $log -Value "$color|$text" } else { Write-Host "  $text" -ForegroundColor $color }
}
function Done([int]$code) {
    if (-not $Elevated) { Write-Host ''; Read-Host '  Press Enter to close' | Out-Null }
    exit $code
}

$src = (Resolve-Path $TunesDir).Path.TrimEnd('\')
$roots = @($env:OneDrive, $env:OneDriveConsumer, $env:OneDriveCommercial) | Where-Object { $_ } |
    ForEach-Object { $_.TrimEnd('\') }
$inOneDrive = ($roots | Where-Object { $src -like "$_\*" }) -or ($src -match '\\OneDrive( - [^\\]+)?\\')
Write-Host ''
if (-not $inOneDrive) {
    Say "Waltz isn't in OneDrive: it's in $src" Green
    Say 'Nothing to move.'
    Done 0
}
$dst = Join-Path $env:USERPROFILE 'Tunes'
if ($roots | Where-Object { $dst -like "$_\*" }) { $dst = 'C:\Tunes' }
if ((Test-Path $dst) -and (Get-ChildItem $dst -Force | Select-Object -First 1)) {
    Say "There's already something in $dst, so Waltz can't move there." Yellow
    Say 'Rename or empty that folder, then try again.'
    Done 1
}

if (-not $Elevated) {
    Say "Waltz is in OneDrive:  $src" Yellow
    Say "It will move to:       $dst"
    Write-Host ''
    Say 'Everything moves along: your library, playlists, password, songs and settings.'
    Say 'Waltz stops for a minute or two while it moves. Your phone keeps the same address.'
    Write-Host ''
    if ((Read-Host '  Move it now? Type Y and press Enter') -notmatch '^[Yy]') { Say 'Not moved.'; Done 0 }
    Say 'If Windows asks for permission, click Yes.'
    # the moving itself needs administrator (Waltz's background service runs as the system);
    # its window is hidden, so show what it says here, line by line
    Remove-Item $log -ErrorAction SilentlyContinue
    try {
        $p = Start-Process powershell.exe -Verb RunAs -PassThru -WindowStyle Hidden `
            -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Elevated"
    } catch { Say "Windows didn't give permission (you need to click Yes). Nothing was moved." Yellow; Done 1 }
    $shown = 0
    while ($true) {
        $done = $p.HasExited
        $lines = @(Get-Content $log -ErrorAction SilentlyContinue)
        $new = if ($lines.Count -gt $shown) { $lines[$shown..($lines.Count - 1)] } else { @() }
        foreach ($l in $new | Where-Object { $_ }) {
            $c, $t = $l -split '\|', 2
            Write-Host "  $t" -ForegroundColor $c
        }
        $shown = $lines.Count
        if ($done) { break }
        Start-Sleep -Milliseconds 500
    }
    Done $p.ExitCode
}
Set-Location $env:USERPROFILE

try {
    Say 'Stopping Waltz...'
    Stop-Tunes
    Start-Sleep -Seconds 3
    Get-Process python*, node*, deno* -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path -like "$src\*" } | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1

    Say 'Copying (files that are only in the cloud get downloaded first)...'
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    robocopy $src $dst /E /COPY:DAT /DCOPY:T /R:3 /W:2 /XJ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Some files couldn't be copied (robocopy code $LASTEXITCODE). Is OneDrive paused or offline?" }
    foreach ($f in 'server.py', 'VERSION', 'static\index.html', 'service\run.bat') {
        if (-not (Test-Path (Join-Path $dst $f))) { throw "$f is missing from the copy." }
    }
    if ((Test-Path "$src\data\library.json") -and -not (Test-Path "$dst\data\library.json")) { throw 'Your library is missing from the copy.' }

    # the Python setup usually works from anywhere; if not, make it again
    $py = Join-Path $dst '.venv\Scripts\python.exe'
    $ok = $false
    if (Test-Path $py) { & $py -c 'import flask, yt_dlp' *> $null; $ok = $LASTEXITCODE -eq 0 }
    if (-not $ok) {
        Say 'Setting up Python again in the new place...'
        $home_ = (Get-Content (Join-Path $dst '.venv\pyvenv.cfg') -ErrorAction SilentlyContinue |
            Where-Object { $_ -match '^home\s*=' } | ForEach-Object { ($_ -split '=', 2)[1].Trim() }) | Select-Object -First 1
        $base = if ($home_ -and (Test-Path "$home_\python.exe")) { "$home_\python.exe" } else { (Get-Command python -ErrorAction Stop).Source }
        & $base -m venv --clear (Join-Path $dst '.venv')
        & $py -m pip install -q -r (Join-Path $dst 'requirements.txt') *> $null
        if ($LASTEXITCODE -ne 0) { throw "Couldn't set up Python in $dst." }
    }

    Say 'Setting Waltz up in its new place...'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dst 'service\install.ps1') *> $null
    if ($LASTEXITCODE -ne 0) { throw 'Setting up the background service failed.' }
} catch {
    Write-Host ''
    Say "Moving didn't work: $($_.Exception.Message)" Red
    Say "Nothing was deleted: Waltz is still in $src. Starting it again there..." Yellow
    Start-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Done 1
}

# The new copy is running: take the old one out of OneDrive
# (it goes to OneDrive's recycle bin, kept there for 30 days).
Say 'Removing the old copy from OneDrive...'
try { Remove-Item -LiteralPath $src -Recurse -Force -ErrorAction Stop }
catch { Say "Couldn't delete all of $src (OneDrive may be busy). You can delete it yourself." Yellow }
Write-Host ''
Say "Done! Waltz now lives in $dst" Green
Say 'The Waltz and Waltz Control shortcuts on your desktop point there now.'
Done 0
