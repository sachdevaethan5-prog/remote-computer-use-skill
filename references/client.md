# Client And Overlay

## fastcall.py

```text
python fastcall.py [--agent <name>] act [actions] [options]     # direct Win32, see act.md
python fastcall.py [--agent <name>] shot [options]
python fastcall.py [--agent <name>] snap [--window TITLE] [--max-elements N] [--interactive-only]
python fastcall.py [--agent <name>] status
python fastcall.py [--agent <name>] list
python fastcall.py [--agent <name>] <Tool> [@args.json | '<json>']
python fastcall.py [--agent <name>] batch @steps.json
python fastcall.py [--agent <name>] agent
```

`act`, `shot` and the unit-testable helpers need only the stdlib, ctypes and Pillow. They are documented in [act, shot and snap](act.md).

The other modes connect to `http://127.0.0.1:8765/mcp` over streamable HTTP with the bearer token from `config.toml` (next to the script, or in its parent folder). The `mcp` package is imported only on these paths. Images in the result are saved to `shots\` and the path is printed. Each result prints the tool time, and the connection plus initialize time.

### Batch file

A JSON list of steps, run in one connection:

```json
[
  {"cursor": {"x": 640, "y": 400, "kind": "move"}},
  {"tool": "Click", "args": {"loc": [640, 400]}},
  {"sleep": 0.5},
  {"act": {"actions": [{"type": "hello"}, {"key": "enter"}], "settle": "auto"}},
  {"tool": "Screenshot", "args": {}}
]
```

- `{"tool": ..., "args": {...}}` calls a windows-mcp tool. Add `"save_text": "out.txt"` to save its text, or `"no_cursor": true` to skip the overlay glide.
- `{"act": {...}}` runs an `act` with the same fields as the CLI flags (see act.md). A failed act stops the batch.
- `{"sleep": seconds}` pauses on the client.
- `{"cursor": {"x": .., "y": .., "kind": "move|click|type"}}` moves only the overlay cursor.

### Cursor cue (MCP tools)

Before `Click`, `Move`, `Type`, or `Scroll` with a `loc`, fastcall sends the location to the overlay and waits about 0.3 s so the overlay cursor glides there before the action. Label-based clicks (`"label": 12`) do not carry a location, so the overlay does not move for them. `act` uses its own shorter `--glide` (0.10 s).

## cursor_overlay.py

A Win32 layered window with per-pixel alpha, started hidden with `pythonw.exe`.

- Styles: topmost, click-through (`WS_EX_TRANSPARENT`), never activated (`WS_EX_NOACTIVATE`), hidden from the taskbar and Alt+Tab (`WS_EX_TOOLWINDOW`).
- DPI aware per monitor v2, so it lines up with physical coordinates on mixed-DPI setups and on monitors with negative x.
- The pointer and pill are drawn at 4x with Pillow and downsampled with LANCZOS: a soft drop shadow, a thin white outline, accent color fill, and a rounded pill with Segoe UI Semibold (about 12.5 px) white text.
- Glide uses a smooth in-out easing and lasts 0.12 to 0.30 s depending on distance, so it matches the 0.10 s `act` glide wait. A click or type shows a soft, quick ripple at the tip. After about 4 s idle the cursor fades out.
- Border: four 2 px strips around the outer edge of the virtual desktop, muted lavender, at most about 35% opacity while an action runs, fading out within about 2 s of idle. Tune with `RCU_BORDER_PX` and `RCU_BORDER_OPACITY`.

Overlay messages (UDP `127.0.0.1:8766`, JSON):

```json
{"op": "goto", "x": 640, "y": 400, "kind": "click", "agent": "claude"}
{"op": "pulse", "agent": "claude"}
{"op": "ripple"}
{"op": "hide"}
{"op": "quit"}
```

## PowerShell Tips

- PowerShell strips or rewrites inner double quotes in arguments. Write JSON to a file and pass it as `'@file.json'` (quoted, so PowerShell does not treat `@` as splatting).
- An unquoted `640,360` is an array in PowerShell. fastcall accepts it either way, but quoting is clearest: `--click '640,360'`.
- Text with quotes: put it in a UTF-8 file and use `--type '@text.txt'`.

```powershell
'{"use_ui_tree": true}' | Set-Content -Encoding ascii snap.json
.\.venv\Scripts\python.exe fastcall.py Snapshot '@snap.json'
```
