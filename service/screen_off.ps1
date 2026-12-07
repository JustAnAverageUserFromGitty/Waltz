# Turns off every monitor. Waltz keeps running. Move the mouse or press a key to turn them back on.
Add-Type -Namespace Waltz -Name Screen -MemberDefinition @'
[DllImport("user32.dll")] public static extern System.IntPtr SendMessageTimeout(System.IntPtr hWnd, uint msg, System.IntPtr wParam, System.IntPtr lParam, uint flags, uint timeout, out System.IntPtr result);
[DllImport("user32.dll")] public static extern bool PostMessage(System.IntPtr hWnd, uint msg, System.IntPtr wParam, System.IntPtr lParam);
'@
# Wait until the key or click that started this is let go, or it wakes the screen right back up.
Start-Sleep -Milliseconds 1500
$off = [System.IntPtr]2; $cmd = [System.IntPtr]0xF170; $r = [System.IntPtr]::Zero
# Ask every window (some Windows versions ignore one of these, so send both ways).
[Waltz.Screen]::SendMessageTimeout([System.IntPtr]0xFFFF, 0x0112, $cmd, $off, 2, 2000, [ref]$r) | Out-Null
[Waltz.Screen]::PostMessage([System.IntPtr]0xFFFF, 0x0112, $cmd, $off) | Out-Null
