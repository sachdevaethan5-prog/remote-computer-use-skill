# Starts the persistent localhost windows-mcp server and the agent cursor overlay.
# Safe to run twice: it skips anything already running.
$ErrorActionPreference = 'Stop'
$d = Split-Path -Parent $MyInvocation.MyCommand.Path
$cfg = Join-Path $d 'config.toml'
$py  = Join-Path $d '.venv\Scripts\python.exe'
$pyw = Join-Path $d '.venv\Scripts\pythonw.exe'
$exe = Join-Path $d '.venv\Scripts\windows-mcp.exe'
$port = 8765

function Test-Port([int]$p) {
  return [bool](Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue)
}

if (Test-Port $port) {
  "server: already listening on $port"
} else {
  # Turn off the built-in orange screenshot flash; the agent overlay draws a subtle border instead.
  $env:WINDOWS_MCP_DISABLE_FLASH = '1'
  # Cap the UI tree size. Snapshot is only the fallback path now (act is the default loop),
  # and a smaller tree is faster to walk and cheaper to send.
  $env:WINDOWS_MCP_MAX_TREE_ELEMENTS = '250'
  # Write logs straight through, no buffering, so server.*.log are current when debugging.
  $env:PYTHONUNBUFFERED = '1'
  # UTF-8 everywhere, so window titles and typed text with non-ASCII characters do not break.
  $env:PYTHONUTF8 = '1'
  $p = Start-Process -FilePath $exe -ArgumentList @('serve', '--config', "`"$cfg`"") -WorkingDirectory $d `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $d 'server.out.log') `
        -RedirectStandardError (Join-Path $d 'server.err.log')
  Set-Content -Path (Join-Path $d 'server.pid') -Value $p.Id
  $deadline = (Get-Date).AddSeconds(20)
  while (-not (Test-Port $port) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 250 }
  if (Test-Port $port) { "server: started pid $($p.Id) on 127.0.0.1:$port" } else { "server: NOT listening yet, see server.err.log" }
}

$ov = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
      Where-Object { $_.CommandLine -like '*cursor_overlay.py*' }
if ($ov) {
  "overlay: already running pid $($ov.ProcessId -join ',')"
} else {
  $o = Start-Process -FilePath $pyw -ArgumentList @("`"$d\cursor_overlay.py`"") -WorkingDirectory $d -WindowStyle Hidden -PassThru
  "overlay: started pid $($o.Id)"
}
Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
  Select-Object LocalAddress, LocalPort, OwningProcess | Format-Table -AutoSize
