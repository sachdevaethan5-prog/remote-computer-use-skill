# Stops the persistent windows-mcp server and the agent cursor overlay started by start.ps1.
$d = Split-Path -Parent $MyInvocation.MyCommand.Path
$udp = New-Object System.Net.Sockets.UdpClient
$bytes = [Text.Encoding]::UTF8.GetBytes('{"op":"quit"}')
[void]$udp.Send($bytes, $bytes.Length, '127.0.0.1', 8766)
$udp.Close()
Start-Sleep -Milliseconds 400

$procs = Get-CimInstance Win32_Process | Where-Object {
  ($_.CommandLine -like '*cursor_overlay.py*') -or
  ($_.Name -eq 'windows-mcp.exe' -and $_.CommandLine -like '*serve*' -and $_.CommandLine -like '*config.toml*')
}
foreach ($p in $procs) {
  # /T also ends child python processes spawned by the venv launchers
  taskkill /T /F /PID $p.ProcessId 2>&1 | Out-Null
  if (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue) { "could not stop pid $($p.ProcessId) $($p.Name)" } else { "stopped pid $($p.ProcessId) $($p.Name)" }
}
if (-not $procs) { "nothing running" }
Remove-Item (Join-Path $d 'server.pid'), (Join-Path $d 'overlay.pid') -ErrorAction SilentlyContinue
