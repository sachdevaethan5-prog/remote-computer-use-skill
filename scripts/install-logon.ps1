# Adds a per-user logon start (Startup folder shortcut, no admin) for start.ps1.
$d = Split-Path -Parent $MyInvocation.MyCommand.Path
$startup = [Environment]::GetFolderPath('Startup')
$lnk = Join-Path $startup 'remote-computer-use.lnk'
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$s.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$d\start.ps1`""
$s.WorkingDirectory = $d
$s.WindowStyle = 7
$s.Description = 'Start localhost windows-mcp server and agent cursor overlay'
$s.Save()
"logon shortcut: $lnk"
