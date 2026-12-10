# Trial: start the keeper (tools/checks/trial_keeper.py) every time you log in to Windows, so the intake,
# the Bolt judge loop and the classifier rounds carry on after a restart. It puts one shortcut,
# "Necromancer trial keeper", in your Startup folder and starts the keeper now if it is not running.
#   Turn on:   powershell -NoProfile -ExecutionPolicy Bypass -File tools/checks/trial_keeper_autostart.ps1
#   Turn off:  powershell -NoProfile -ExecutionPolicy Bypass -File tools/checks/trial_keeper_autostart.ps1 -Remove
param([switch]$Remove)

$root = 'D:\Launchers\OPENCODE\Necromancer'
$pyw = 'D:\Python Files\pythonw.exe'
$script = "$root\tools\checks\trial_keeper.py"
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Necromancer trial keeper.lnk'

if ($Remove) {
    if (Test-Path $lnk) { Remove-Item $lnk; "Removed: the keeper no longer starts at logon." } else { "There was no shortcut to remove." }
    "The keeper that is running now keeps going; create data\trial\STOP_KEEPER to stop it too."
    return
}

$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = "`"$script`""
$s.WorkingDirectory = $root
$s.WindowStyle = 7
$s.Description = 'Keeps the Necromancer trial jobs running. Delete this shortcut to stop it starting at logon.'
$s.Save()
"Added: $lnk"

$running = Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'trial_keeper\.py' }
if (-not $running) {
    Start-Process -FilePath $pyw -ArgumentList "`"$script`"" -WorkingDirectory $root -WindowStyle Hidden
    "Started the keeper."
} else {
    "The keeper is already running."
}
