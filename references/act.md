# act, shot and snap

`act` drives the screen directly with Win32 (SetCursorPos, SendInput) and Pillow screen capture. It does not use the MCP server and does not import the `mcp` package, so a call is one short Python process.

```text
python fastcall.py --agent NAME act [action flags in order] [options]
python fastcall.py --agent NAME act @act.json
python fastcall.py --agent NAME shot [options]        # same as act with no actions
python fastcall.py --agent NAME snap [--window TITLE] [--max-elements 120] [--interactive-only]
```

## Actions

Run in command-line order. `X,Y` is in the pixel space of the last screenshot.

| Flag | Does |
|---|---|
| `--click X,Y` | Left click. Also `--right`, `--middle`, `--double`, `--triple`. |
| `--move X,Y` | Move the pointer only. |
| `--drag X1,Y1,X2,Y2` | Press at 1, glide to 2 in about 0.2 s, release. |
| `--scroll X,Y,DIR[,N]` | Move to X,Y, then N wheel notches (default 3). DIR is up, down, left, right. |
| `--type TEXT` | Types literal text: real key events (with shift) for characters on the current layout, KEYEVENTF_UNICODE for the rest, 10 ms apart. `\n` is Enter, `\t` is Tab. |
| `--paste TEXT` | Puts the text on the clipboard and presses ctrl+v. Use for long text. Replaces the clipboard text. Also takes `@file.txt`. |
| `--type @file.txt` | Types the UTF-8 file's text as is (use this for quotes or literal backslashes). |
| `--key COMBO` | `enter`, `ctrl+s`, `ctrl+shift+t`, `alt+tab`, `win+d`, `f5`, `pagedown`. Several combos separated by spaces run in sequence: `--key "ctrl+a delete"`. |
| `--wait SECONDS` | Sleep between actions. |

Keys: modifiers `ctrl shift alt win`; letters; digits; `f1`..`f24`; `enter tab esc space backspace delete home end pageup pagedown insert left right up down capslock printscreen menu pause`; US-layout punctuation `plus minus comma period slash semicolon quote bracketleft bracketright backslash backtick` (`ctrl++` is ctrl+plus). Modifiers are always released, even on error.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--settle auto\|SECONDS` | `auto` | After the last action, poll small grayscale samples every 50 ms until two in a row match (min 0.10 s, max 1.2 s). The last poll frame is the screenshot. No actions means no wait. Tiny changes (caret, the agent cursor) still count as settled. |
| `--monitor N\|primary\|all` | `primary` | N is 0-based, monitors sorted left to right, then top to bottom. |
| `--window TITLE` | | Crop to the topmost visible window whose title contains TITLE (case-insensitive), using its DWM frame bounds. A screen crop, so anything on top of it shows. |
| `--region L,T,W,H` | | Crop to a physical rectangle. |
| `--remember` | | With `--monitor`, `--window` or `--region`: save it to `shots\state.json` as the default for later calls. `--monitor primary --remember` resets. |
| `--width N` | `1280` | Downscale to at most N px wide, keep aspect, never upscale. |
| `--quality Q` | `70` | JPEG quality. |
| `--out PATH` | `shots\shot_<time>.jpg` | Written atomically (temp file, then replace). Default is a new name per shot (last 25 kept) plus `latest.jpg` as an alias, because image file readers cache by path. |
| `--type-delay MS` | `10` | Pause between typed characters. `0` floods slow apps such as Notepad and drops or repeats characters. Env `RCU_TYPE_DELAY` (seconds) sets the default. |
| `--keep` | | Also keep a timestamped copy in `shots\`. |
| `--glide SECONDS` | `0.10` | Wait after cueing the overlay cursor, before a pointer action. Skipped when the overlay is not running. |
| `--fast` | | `--glide 0 --settle 0.1`. |
| `--no-shot` | | Do the actions, skip the screenshot. |
| `--dry-run` | | Parse, map and print physical coordinates. Injects nothing, does not touch the overlay, takes no shot. |
| `--abs` | | Coordinates in this call are raw physical virtual-screen px (can be negative). |
| `--b64` | | After the normal output, print the JPEG as base64 on a last line starting `B64:`. |
| `--print-path-only` | | Print only the image path. Warnings go to stderr. |

## Output

```text
act ok actions=2 settle=0.18s shot=0.07s total=0.41s
image: C:\Users\<user>\wmcp\shots\shot_214455123.jpg  1280x720  scale=1.5 (multiply image coords by 1.5 for physical px; already auto-mapped)
region: monitor primary left=0 top=0 1920x1080
monitors: 0:(-1920,0,1920x1080) 1:(0,0,1920x1080,primary)
```

`settle` is the wait after the last action, `shot` is the final capture plus encode plus write, `total` is from process creation (including Python startup) to the file written. Lines starting `warning:` flag a problem. Exit code 0 on success, 2 on a bad argument (nothing was injected), 1 if input injection failed.

## Coordinate mapping

Every shot writes `shots\latest.json`:

```json
{"left": 0, "top": 0, "width": 1920, "height": 1080, "out_w": 1280, "out_h": 720, "scale": 1.5,
 "monitors": [[-1920, 0, 1920, 1080, false], [0, 0, 1920, 1080, true]], "time": 1765000000.0,
 "region": "monitor primary left=0 top=0 1920x1080", "image": "C:\\...\\shots\\shot_214455123.jpg"}
```

An action at image pixel (x, y) goes to physical `(left + round(x * width / out_w), top + round(y * height / out_h))`, clamped to the virtual screen.

- `--monitor`, `--window` or `--region` in a call change only the NEW shot. The actions in that same call still use the previous mapping, because that is the image the model was looking at.
- If `latest.json` is missing or older than 10 minutes and the call has actions, the default mapping (primary monitor, width 1280) is used and a warning is printed. Take a `shot` first.
- The process is per-monitor-v2 DPI aware, so everything is physical pixels: mixed scaling and a monitor left of the primary (negative x) work. If a capture ever comes back at a different size than the physical screen, it is resized to match and a warning is printed.
- `--abs` skips the mapping.

## JSON form

For PowerShell, where inner quotes get mangled. Same names as the flags, `_` or `-` both work:

```json
{"actions": [{"click": [640, 360]}, {"type": "He said \"yes\""}, {"key": "enter"}],
 "settle": "auto", "window": "Notepad"}
```

A bare list of actions also works. Extra CLI flags after `@act.json` are allowed. In `batch`, a step `{"act": {...}}` takes the same object.

## Getting the image to a remote agent

1. Best: read the printed image path directly with the agent's file-read tool aimed at the laptop. One extra call, image returned inline. Use the new path every time (readers cache by path).
2. Else copy the file to the agent's box, then read it there (two extra calls).
3. `--b64` prints the JPEG as base64, but a shell result goes back to the model, not to a file, so it only suits very small shots (`--width 640 --quality 50` is about 28 KB of text).

## Measured speed

Windows 11 laptop, two 1920x1080 monitors, wall time of the whole `python fastcall.py ...` process (Python start included), median of 6 to 12 runs:

| Step | v1 (MCP client) | v2 `act` |
|---|---|---|
| Screenshot only | 1.80 s (`Screenshot` tool) | 0.23 s (`shot`) |
| Click, settle, screenshot | 2.42 s (`Move` with the 0.3 s glide, no shot) | 0.44 s (`--fast`: 0.39 s) |
| Click, type 3 chars, Enter, settle, screenshot | n/a (3 calls) | 0.58 s |
| UI tree (`Snapshot`, busy browser page) | 6.3 to 6.6 s | about 6 to 7 s through `snap` with the old 500-element cap (the server walks every window; the filter only shortens the text; the 250 cap in start.ps1 is untested) |

The remaining cost per step is the machine-targeted shell round trip (about 1.4 to 2.9 s measured from the agent's box), which no client change can remove. That is why several actions go into one `act`.

## snap (fallback)

Calls the windows-mcp `Snapshot` tool with the UI tree on and vision, annotation and DOM off (only the parameters its live schema has). Snapshot always walks the whole desktop, so the text is filtered on the client: `--window` keeps only that window's section, `--interactive-only` keeps only rows with an `[action: ...]`, and output is cut at `--max-elements` lines (default 120). Needs the server running.

## Agent cursor

At the start of a call the overlay gets `{"op":"pulse"}`. Before each pointer action it gets `{"op":"goto","x":PX,"y":PY,"kind":"click|move|scroll"}` in physical px, then the client waits `--glide`. Typing and keys send kind `type` at the current pointer position without waiting. If the overlay is not running, nothing is sent and nothing waits.

The overlay is a normal layered window, so it can appear in screenshots near the last action point.
