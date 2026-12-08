# Setup

No admin rights are needed. Everything installs under the user profile.

## 1. Install uv and create the venv

```powershell
# uv, if missing (user install)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

mkdir $env:USERPROFILE\wmcp
cd $env:USERPROFILE\wmcp
uv venv .venv
uv pip install --python .venv\Scripts\python.exe windows-mcp mcp psutil pillow
```

Copy the scripts from this repository's `scripts/` folder into `%USERPROFILE%\wmcp`.

## 2. Create the server config with a token

Create `%USERPROFILE%\wmcp\config.toml` with a random token, then restrict it to the current user:

```toml
[server]
transport = "streamable-http"
host = "127.0.0.1"
port = 8765
auth_key = "<random token, 32+ bytes>"
stateless_http = true

[security]
ip_allowlist = ["127.0.0.1", "::1"]
```

```powershell
icacls $env:USERPROFILE\wmcp\config.toml /inheritance:r /grant:r "${env:USERNAME}:F"
```

Generate the token locally (for example with a cryptographic RNG in PowerShell or Python) and never print it, commit it, or paste it into chat. `fastcall.py` reads it from this file.

Check the flags with `.\.venv\Scripts\windows-mcp.exe serve --help`.

## 3. Start and stop

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\wmcp\start.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\wmcp\stop.ps1
```

`start.ps1` launches `windows-mcp.exe serve --config <wmcp>\config.toml` hidden and detached, waits until port 8765 listens, then starts the cursor overlay with `pythonw.exe`. It sets `WINDOWS_MCP_DISABLE_FLASH=1` so the built-in orange screenshot flash is off (the overlay draws a subtle 2 px muted border instead), `WINDOWS_MCP_MAX_TREE_ELEMENTS=250` so the fallback Snapshot stays small, and `PYTHONUNBUFFERED=1` and `PYTHONUTF8=1` for current logs and safe non-ASCII text.

`act`, `shot` and `snap` need only the venv Python and Pillow. `act` and `shot` do not need the server at all.

Verify:

```powershell
.\.venv\Scripts\python.exe fastcall.py status
Get-NetTCPConnection -State Listen -LocalPort 8765   # LocalAddress must be 127.0.0.1
```

A request without the bearer token gets HTTP 401.

## 4. Start at logon

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\wmcp\install-logon.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File $env:USERPROFILE\wmcp\uninstall-logon.ps1
```

This adds a shortcut to `start.ps1` in the current user's Startup folder. No admin, no scheduled task.

## Network Exposure

- Bind address is `127.0.0.1`. Do not change it to `0.0.0.0`.
- The overlay listens on UDP `127.0.0.1:8766` and ignores datagrams not from 127.x.
- The bearer token adds a second layer in case another local process tries to call the server.
