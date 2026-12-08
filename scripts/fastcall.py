"""Fast desktop client: direct Win32 act/shot loop, plus the persistent windows-mcp server.

Usage (run with the wmcp venv python):
  python fastcall.py act [action flags in order] [options]   # actions + settle + screenshot, no MCP
  python fastcall.py act @act.json                          # same, from a JSON file
  python fastcall.py shot [options]                         # screenshot only (act with no actions)
  python fastcall.py snap [--window TITLE] [--max-elements 120] [--interactive-only]
  python fastcall.py status                                 # is the server up, bound where, timings
  python fastcall.py list                                   # list tools
  python fastcall.py <Tool> [@args.json | '<json>']
  python fastcall.py batch @steps.json                      # several steps in one round trip
  python fastcall.py agent                                  # show which agent label would be used

act actions (run in command-line order; coordinates are in the LAST screenshot's pixels):
  --click X,Y  --right X,Y  --middle X,Y  --double X,Y  --triple X,Y  --move X,Y
  --drag X1,Y1,X2,Y2   --scroll X,Y,DIR[,N]   (DIR up/down/left/right, N notches, default 3)
  --type TEXT  (\\n is Enter, \\t is Tab)   --type @file.txt   --key "ctrl+s enter"   --wait SECONDS
act options:
  --settle auto|SECONDS  --monitor N|primary|all  --window TITLE  --region L,T,W,H  --remember
  --width 1280  --quality 70  --out PATH  --keep  --glide 0.10  --fast  --no-shot  --dry-run
  --abs  --b64  --print-path-only
  A --monitor/--window/--region in the same call only changes the NEW shot. The coordinates of
  that call still use the mapping of the previous shot (what the model saw).

Add --agent <name> (or set RCU_AGENT) to choose the cursor label: claude, codex, cursor,
gemini, copilot, windsurf, cline, aider, opencode, amp, grok, agent. Without it, fastcall
auto-detects the calling agent from the process tree, else shows "Agent".

Batch file: a JSON list of steps. Each step is one of
  {"tool": "Click", "args": {"loc": [x, y]}}
  {"tool": "Snapshot", "args": {"use_ui_tree": true}, "save_text": "snap.txt"}
  {"act": {"actions": [{"click": [640, 360]}, {"type": "hi"}], "settle": "auto"}}
  {"sleep": 0.5}                                  # client-side pause, seconds
  {"cursor": {"x": 100, "y": 200, "kind": "move"}} # move only the agent cursor overlay
Options: "no_cursor": true on a step skips the overlay glide.

The bearer token is read from config.toml next to this script (or its parent folder) and is
never printed. Images returned by tools are saved to shots/ next to this script.
"""
import base64, ctypes, json, os, re, socket, sys, time
from ctypes import wintypes as W
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = next((p for p in (os.path.join(HERE, "config.toml"),
                           os.path.join(os.path.dirname(HERE), "config.toml")) if os.path.exists(p)),
              os.path.join(HERE, "config.toml"))
SHOTS = os.path.join(HERE, "shots")
LATEST_JPG = os.path.join(SHOTS, "latest.jpg")
LATEST_JSON = os.path.join(SHOTS, "latest.json")
STATE_JSON = os.path.join(SHOTS, "state.json")
HOST = "127.0.0.1"
PORT = 8765
CURSOR_PORT = 8766
GLIDE_WAIT = 0.30  # MCP path: seconds to let the overlay cursor arrive before the action

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None


def load_config():
    global PORT
    key = None
    if os.path.exists(CONFIG) and tomllib:
        with open(CONFIG, "rb") as f:
            cfg = tomllib.load(f)
        srv = cfg.get("server", {})
        key = srv.get("auth_key") or None
        PORT = int(srv.get("port", PORT))
    return key


def load_json_arg(rest):
    if not rest:
        return {}
    s = " ".join(rest).strip()
    if s.startswith("@"):
        with open(s[1:], "r", encoding="utf-8-sig") as f:
            return json.load(f)
    return json.loads(s)


def save_image(data_b64, mime):
    os.makedirs(SHOTS, exist_ok=True)
    ext = "jpg" if mime and "jpeg" in mime else "png"
    path = os.path.join(SHOTS, datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + "." + ext)
    with open(path, "wb") as f:
        f.write(base64.b64decode(data_b64))
    return path


# ---------------------------------------------------------------- which agent is driving
# Resolution order: --agent <name> flag > RCU_AGENT env var > auto-detect from the
# calling process tree and known agent env markers > "agent".
AGENT = "agent"

_PROC_PATTERNS = [
    # (agent id, regex matched against "<exe name> <command line>" of each ancestor, nearest first)
    ("claude",   r"(^|[\\/\s])claude(\.exe)?(\s|$)|claude-code|@anthropic-ai[\\/]claude"),
    ("codex",    r"(^|[\\/\s])codex(\.exe)?(\s|$)|@openai[\\/]codex"),
    ("cursor",   r"(^|[\\/])cursor\.exe(\s|$)|[\\/]cursor[\\/]resources[\\/]app"),
    ("gemini",   r"(^|[\\/\s])gemini(\.exe)?(\s|$)|gemini-cli|@google[\\/]gemini"),
    ("copilot",  r"(^|[\\/\s])copilot(\.exe)?(\s|$)|@github[\\/]copilot"),
    ("windsurf", r"windsurf"),
    ("cline",    r"(^|[\\/\s])cline(\.exe|\.js)?(\s|$)"),
    ("aider",    r"(^|[\\/\s])aider(\.exe)?(\s|$)"),
    ("opencode", r"opencode"),
    ("amp",      r"(^|[\\/\s])amp(\.exe)?(\s|$)"),
    ("grok",     r"(^|[\\/\s])grok(\.exe)?(\s|$)"),
]


def detect_agent():
    # env markers (presence only, values are not read out or printed)
    env_markers = [
        ("claude", ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")),
        ("codex", ("CODEX_SANDBOX", "CODEX_HOME", "CODEX_THREAD_ID")),
        ("cursor", ("CURSOR_TRACE_ID", "CURSOR_AGENT")),
        ("gemini", ("GEMINI_CLI",)),
        ("opencode", ("OPENCODE",)),
    ]
    try:
        import psutil
        proc = psutil.Process(os.getpid())
        chain = []
        for _ in range(12):
            proc = proc.parent()
            if proc is None:
                break
            try:
                chain.append((proc.name() or "") + " " + " ".join(proc.cmdline() or []))
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
        for desc in chain:
            low = desc.lower()
            for agent, pat in _PROC_PATTERNS:
                if re.search(pat, low):
                    return agent
    except Exception:
        pass
    for agent, names in env_markers:
        if any(n in os.environ for n in names):
            return agent
    return "agent"


def resolve_agent(argv):
    """Pull --agent <name> / --agent=<name> out of argv. Returns (agent, remaining argv)."""
    explicit = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--agent" and i + 1 < len(argv):
            explicit = argv[i + 1]
            i += 2
            continue
        if a.startswith("--agent="):
            explicit = a.split("=", 1)[1]
            i += 1
            continue
        rest.append(a)
        i += 1
    if explicit:
        return explicit.strip().lower(), rest
    if os.environ.get("RCU_AGENT"):
        return os.environ["RCU_AGENT"].strip().lower(), rest
    return detect_agent(), rest


# ---------------------------------------------------------------- overlay
CURSOR_TOOLS = {"Click": "click", "Move": "move", "Type": "type", "Scroll": "scroll"}


def overlay_send(msg):
    """Tell the agent cursor overlay something. Fire and forget over localhost UDP."""
    try:
        msg = dict(msg)
        msg.setdefault("agent", AGENT)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        s.sendto(json.dumps(msg).encode("utf-8"), (HOST, CURSOR_PORT))
        s.close()
        return True
    except OSError:
        return False


def overlay_alive():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((HOST, CURSOR_PORT))
        s.close()
        return False  # we could bind it, so nothing is listening
    except OSError:
        return True


def step_location(tool, args):
    loc = args.get("loc") if isinstance(args, dict) else None
    if isinstance(loc, str):
        try:
            loc = json.loads(loc)
        except ValueError:
            loc = None
    if isinstance(loc, (list, tuple)) and len(loc) == 2:
        try:
            return int(loc[0]), int(loc[1])
        except (TypeError, ValueError):
            return None
    return None


def cue_overlay(tool, args, skip=False):
    """Glide the overlay to the action location before the action. Returns True if cued."""
    if skip or tool not in CURSOR_TOOLS:
        return False
    pt = step_location(tool, args)
    if pt is None:
        return False  # label-based action: location unknown to the client
    if not overlay_alive():
        return False
    clicks = args.get("clicks", 1) if isinstance(args, dict) else 1
    kind = CURSOR_TOOLS[tool]
    if tool == "Click" and clicks == 0:
        kind = "move"
    overlay_send({"op": "goto", "x": pt[0], "y": pt[1], "kind": kind})
    time.sleep(GLIDE_WAIT)
    return True


# ================================================================ act: direct Win32, no MCP
ULONG_PTR = ctypes.c_size_t
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0001, 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
CLICKS = {"click": ("left", 1), "right": ("right", 1), "middle": ("middle", 1),
          "double": ("left", 2), "triple": ("left", 3)}
WHEEL_DIRS = ("up", "down", "left", "right")

GLIDE = 0.10          # act: wait after cueing the overlay, before the click
SETTLE_MIN, SETTLE_MAX, SETTLE_POLL = 0.10, 1.2, 0.05
GAP = 0.04            # between two actions, so a click can move focus before keys arrive
DRAG_TIME = 0.20
MAPPING_MAX_AGE = 600


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.LONG), ("dwFlags", W.DWORD),
                ("time", W.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", W.DWORD), ("wParamL", W.WORD), ("wParamH", W.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", W.DWORD), ("u", _INPUTUNION)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, ctypes.POINTER(W.RECT), W.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32")
dwmapi = ctypes.WinDLL("dwmapi")
user32.SendInput.argtypes = (W.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = W.UINT
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.GetCursorPos.argtypes = (ctypes.POINTER(W.POINT),)
user32.MapVirtualKeyW.argtypes = (W.UINT, W.UINT)
user32.MapVirtualKeyW.restype = W.UINT
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.EnumDisplayMonitors.argtypes = (W.HDC, ctypes.POINTER(W.RECT), MONITORENUMPROC, W.LPARAM)
user32.GetMonitorInfoW.argtypes = (W.HMONITOR, ctypes.POINTER(MONITORINFO))
user32.EnumWindows.argtypes = (WNDENUMPROC, W.LPARAM)
user32.IsWindowVisible.argtypes = (W.HWND,)
user32.IsIconic.argtypes = (W.HWND,)
user32.GetWindowTextLengthW.argtypes = (W.HWND,)
user32.GetWindowTextW.argtypes = (W.HWND, W.LPWSTR, ctypes.c_int)
user32.GetWindowRect.argtypes = (W.HWND, ctypes.POINTER(W.RECT))
dwmapi.DwmGetWindowAttribute.argtypes = (W.HWND, W.DWORD, ctypes.c_void_p, W.DWORD)
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
kernel32.GetCurrentProcess.restype = ctypes.c_void_p
kernel32.GetProcessTimes.argtypes = (ctypes.c_void_p,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4
kernel32.GetSystemTimePreciseAsFileTime.argtypes = (ctypes.POINTER(ctypes.c_ulonglong),)

# ---- keys
MODS = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "super": 0x5B,
        "meta": 0x5B, "cmd": 0x5B}
NAMED = {"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
         "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23,
         "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "left": 0x25, "up": 0x26,
         "right": 0x27, "down": 0x28, "insert": 0x2D, "ins": 0x2D, "capslock": 0x14,
         "printscreen": 0x2C, "prtsc": 0x2C, "menu": 0x5D, "apps": 0x5D, "pause": 0x13,
         # US layout punctuation keys
         "plus": 0xBB, "equal": 0xBB, "=": 0xBB, "minus": 0xBD, "-": 0xBD, "comma": 0xBC, ",": 0xBC,
         "period": 0xBE, ".": 0xBE, "slash": 0xBF, "/": 0xBF, "semicolon": 0xBA, ";": 0xBA,
         "quote": 0xDE, "'": 0xDE, "bracketleft": 0xDB, "[": 0xDB, "bracketright": 0xDD, "]": 0xDD,
         "backslash": 0xDC, "\\": 0xDC, "backtick": 0xC0, "`": 0xC0}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D}


def vk_of(name):
    n = name.lower()
    if n in NAMED:
        return NAMED[n]
    if n in MODS:
        return MODS[n]
    if len(n) == 1 and n.isascii() and n.isalnum():
        return ord(n.upper())
    if re.fullmatch(r"f([1-9]|1\d|2[0-4])", n):
        return 0x6F + int(n[1:])
    raise ValueError(f"unknown key {name!r}")


def parse_keys(spec):
    """'ctrl+shift+t enter' -> [([0x11, 0x10], 0x54), ([], 0x0D)]"""
    combos = []
    for combo in spec.split():
        parts = combo[:-2].split("+") + ["plus"] if combo.endswith("++") else combo.split("+")
        if combo == "+":
            parts = ["plus"]
        if any(p == "" for p in parts):
            raise ValueError(f"bad key combo {combo!r}")
        for p in parts[:-1]:
            if p.lower() not in MODS:
                raise ValueError(f"{p!r} in {combo!r} is not a modifier (ctrl/shift/alt/win)")
        combos.append(([MODS[p.lower()] for p in parts[:-1]], vk_of(parts[-1])))
    if not combos:
        raise ValueError("--key needs at least one key")
    return combos


# ---- geometry (pure)
def split_vals(s):
    return [p for p in re.split(r"[,\s]+", str(s).strip()) if p]


def fnums(s, n, name):
    parts = split_vals(s)
    try:
        if len(parts) == n:
            return [float(p) for p in parts]
    except ValueError:
        pass
    raise ValueError(f"--{name} needs {n} numbers separated by commas, got {s!r}")


def make_mapping(rect, out_w, out_h):
    l, t, w, h = rect
    return {"left": l, "top": t, "width": w, "height": h, "out_w": out_w, "out_h": out_h,
            "scale": round(w / out_w, 4)}


def scaled_size(w, h, max_w):
    ow = min(w, max_w)
    return ow, max(1, round(h * ow / w))


def map_point(x, y, m):
    """Screenshot pixel -> physical virtual-screen pixel."""
    return (m["left"] + round(x * m["width"] / m["out_w"]),
            m["top"] + round(y * m["height"] / m["out_h"]))


def clamp_point(p, v):
    return (min(max(p[0], v[0]), v[0] + v[2] - 1), min(max(p[1], v[1]), v[1] + v[3] - 1))


def clip_rect(r, v):
    l, t = max(r[0], v[0]), max(r[1], v[1])
    rr, b = min(r[0] + r[2], v[0] + v[2]), min(r[1] + r[3], v[1] + v[3])
    return (l, t, rr - l, b - t) if rr > l and b > t else None


def primary_of(mons):
    return next((m for m in mons if m[4]), mons[0])


def default_mapping(mons):
    p = primary_of(mons)
    return make_mapping(p[:4], *scaled_size(p[2], p[3], 1280))


def monitor_rect(sel, mons, virt):
    sel = str(sel).lower()
    if sel == "all":
        return virt, "all"
    if sel == "primary":
        return primary_of(mons)[:4], "primary"
    try:
        return mons[int(sel)][:4], sel
    except (ValueError, IndexError):
        raise ValueError(f"--monitor must be primary, all or 0..{len(mons) - 1}, got {sel!r}")


def fmt_rect(r):
    return f"left={r[0]} top={r[1]} {r[2]}x{r[3]}"


def fmt_monitors(mons):
    return " ".join(f"{i}:({m[0]},{m[1]},{m[2]}x{m[3]}{',primary' if m[4] else ''})"
                    for i, m in enumerate(mons))


# ---- args (pure)
ACT_ACTIONS = {"click", "right", "middle", "double", "triple", "move", "drag", "type", "key",
               "scroll", "wait", "paste"}
ACT_VALUES = {"settle", "monitor", "window", "region", "width", "quality", "out", "glide", "type-delay"}
ACT_FLAGS = {"fast", "no-shot", "dry-run", "abs", "b64", "print-path-only", "keep", "remember"}
_NUMERIC_TAIL = re.compile(r"^(-?\d+(\.\d+)?|up|down|left|right)$", re.I)


def json_to_argv(obj):
    """{"actions": [{"click": [1, 2]}, ...], "settle": "auto", "no_shot": true} -> argv list."""
    if isinstance(obj, list):
        obj = {"actions": obj}
    fmt = lambda v: ",".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v)
    out = []
    for a in obj.get("actions", []):
        for k, v in a.items():
            out += [f"--{k.replace('_', '-')}", fmt(v)]
    for k, v in obj.items():
        if k == "actions" or v is None or v is False:
            continue
        out += [f"--{k.replace('_', '-')}"] if v is True else [f"--{k.replace('_', '-')}", fmt(v)]
    return out


def parse_act_args(argv):
    """Returns (actions [(name, value)] in order, options {name: value})."""
    argv = list(argv)
    acts, opts = [], {}
    i = 0
    while i < len(argv):
        a = argv[i]
        i += 1
        if not a.startswith("--"):
            if a.startswith("@"):
                with open(a[1:], "r", encoding="utf-8-sig") as f:
                    argv[i:i] = json_to_argv(json.load(f))
                continue
            # PowerShell turns 640,360 into an array and may split it: glue it back on
            if acts and acts[-1][0] in ACT_ACTIONS - {"type", "key", "wait", "paste"} and _NUMERIC_TAIL.match(a):
                acts[-1] = (acts[-1][0], acts[-1][1] + "," + a)
                continue
            raise ValueError(f"unexpected argument {a!r}")
        name, eq, val = a[2:].partition("=")
        if name in ACT_FLAGS:
            opts[name] = True
            continue
        if name not in ACT_ACTIONS and name not in ACT_VALUES:
            raise ValueError(f"unknown option --{name}")
        if not eq:
            if i >= len(argv):
                raise ValueError(f"--{name} needs a value")
            val = argv[i]
            i += 1
        if name in ACT_ACTIONS:
            acts.append((name, val))
        else:
            opts[name] = val
    return acts, opts


def read_text(val):
    if val.startswith("@") and os.path.isfile(val[1:]):
        with open(val[1:], "r", encoding="utf-8-sig") as f:
            return f.read().replace("\r\n", "\n")
    return val.replace("\\n", "\n").replace("\\t", "\t")


def build_plan(acts, mapping, virt, absolute=False):
    def pt(x, y):
        return clamp_point((round(x), round(y)) if absolute else map_point(x, y, mapping), virt)
    plan = []
    for name, val in acts:
        st = {"op": name, "src": val}
        if name in CLICKS or name == "move":
            st["pt"] = pt(*fnums(val, 2, name))
        elif name == "drag":
            a = fnums(val, 4, name)
            st["pt"], st["pt2"] = pt(a[0], a[1]), pt(a[2], a[3])
        elif name == "scroll":
            parts = split_vals(val)
            if len(parts) not in (3, 4) or parts[2].lower() not in WHEEL_DIRS:
                raise ValueError(f"--scroll needs X,Y,up|down|left|right[,N], got {val!r}")
            x, y = fnums(",".join(parts[:2]), 2, name)
            st.update(pt=pt(x, y), dir=parts[2].lower(), n=int(parts[3]) if len(parts) == 4 else 3)
        elif name in ("type", "paste"):
            st["text"] = read_text(val)
        elif name == "key":
            st["combos"] = parse_keys(val)
        elif name == "wait":
            st["secs"] = float(val)
        plan.append(st)
    return plan


# ---- Win32 side
def set_dpi_aware():
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # per-monitor v2
            return
    except AttributeError:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass


def get_monitors():
    """[(left, top, width, height, primary)] in physical px, sorted left to right, top to bottom."""
    mons = []

    def cb(hmon, hdc, lprect, lparam):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            mons.append((r.left, r.top, r.right - r.left, r.bottom - r.top, bool(mi.dwFlags & 1)))
        return True
    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return sorted(mons, key=lambda m: (m[0], m[1]))


def virtual_rect():
    g = user32.GetSystemMetrics
    return (g(76), g(77), g(78), g(79))


def find_window(sub):
    """First (topmost) visible, not minimized, not cloaked top-level window whose title
    contains sub. Returns (title, (l, t, w, h)) using the DWM extended frame bounds."""
    sub = sub.lower()
    hit = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if not n:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if title == "Agent cursor" or sub not in title.lower():
            return True
        cloaked = W.DWORD()
        if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4) == 0 and cloaked.value:
            return True
        r = W.RECT()
        if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            user32.GetWindowRect(hwnd, ctypes.byref(r))
        hit.append((title, (r.left, r.top, r.right - r.left, r.bottom - r.top)))
        return False
    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return hit[0] if hit else None


def cursor_pos():
    p = W.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def proc_elapsed():
    """Seconds since this process was created (includes interpreter startup)."""
    c, e, k, u, now = (ctypes.c_ulonglong() for _ in range(5))
    kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), *(ctypes.byref(x) for x in (c, e, k, u)))
    kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(now))
    return (now.value - c.value) / 1e7


def _send(*inputs, check=True):
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if check and n != len(inputs):
        raise OSError(f"SendInput sent {n}/{len(inputs)} events (secure desktop or elevated window?)")


def _mouse(flags, data=0, dx=0, dy=0):
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(dx, dy, data, flags, 0, 0)
    return i


def _key(vk=0, scan=0, flags=0):
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def _vk(vk, up):
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0)
    return _key(vk, user32.MapVirtualKeyW(vk, 0), flags)


def press_combo(mods, vk):
    down = []
    try:
        for m in mods:
            _send(_vk(m, False))
            down.append(m)
        _send(_vk(vk, False), _vk(vk, True))
    finally:
        for m in reversed(down):
            _send(_vk(m, True), check=False)


TYPE_DELAY = float(os.environ.get("RCU_TYPE_DELAY", "0.010"))  # seconds between characters; 0.010 is reliable in WinUI apps like Notepad, 0 floods them
TYPE_MODE = os.environ.get("RCU_TYPE_MODE", "vk")  # vk: real key events when the layout has the char; unicode: always VK_PACKET


def _type_char_vk(ch):
    """Real key down/up (with shift) for chars on the current layout. False if not typable that way."""
    r = user32.VkKeyScanW(ord(ch)) if len(ch.encode("utf-16-le")) == 2 else -1
    if r in (-1, 0xFFFF):
        return False
    vk, st = r & 0xFF, (r >> 8) & 0xFF
    if st not in (0, 1):  # needs ctrl/alt (AltGr): use the unicode route
        return False
    evs = []
    if st:
        evs.append(_vk(0x10, False))
    evs += [_vk(vk, False), _vk(vk, True)]
    if st:
        evs.append(_vk(0x10, True))
    _send(*evs)
    return True


def set_type_delay(sec):
    global TYPE_DELAY
    TYPE_DELAY = sec


def do_type(text):
    for ch in text:
        if ch == "\n":
            press_combo([], 0x0D)
        elif ch == "\t":
            press_combo([], 0x09)
        elif ch != "\r":
            if not (TYPE_MODE == "vk" and _type_char_vk(ch)):
                b = ch.encode("utf-16-le")
                evs = []
                for k in range(0, len(b), 2):  # surrogate pairs go as two units
                    u = int.from_bytes(b[k:k + 2], "little")
                    evs += [_key(0, u, KEYEVENTF_UNICODE), _key(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
                _send(*evs)
            if TYPE_DELAY:
                time.sleep(TYPE_DELAY)


def do_paste(text):
    """Put text on the clipboard and press ctrl+v. Fast for long text. Replaces the clipboard text."""
    k32 = ctypes.windll.kernel32
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    data = (text.replace("\n", "\r\n") + "\0").encode("utf-16-le")
    h = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    p = k32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    k32.GlobalUnlock(h)
    for _ in range(20):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        raise OSError("clipboard is busy")
    try:
        user32.EmptyClipboard()
        user32.SetClipboardData(13, h)  # CF_UNICODETEXT, the clipboard owns h now
    finally:
        user32.CloseClipboard()
    press_combo([0x11], 0x56)


def do_click(pt, button, count):
    user32.SetCursorPos(*pt)
    time.sleep(0.01)
    down, up = BUTTONS[button]
    for i in range(count):
        if i:
            time.sleep(0.03)
        _send(_mouse(down))
        try:
            time.sleep(0.01)
        finally:
            _send(_mouse(up), check=False)


def do_drag(p1, p2, virt):
    def absmove(x, y):
        return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0,
                      round((x - virt[0]) * 65535 / max(1, virt[2] - 1)),
                      round((y - virt[1]) * 65535 / max(1, virt[3] - 1)))
    user32.SetCursorPos(*p1)
    time.sleep(0.01)
    _send(_mouse(BUTTONS["left"][0]))
    try:
        steps = 12
        for k in range(1, steps + 1):
            time.sleep(DRAG_TIME / steps)
            _send(absmove(p1[0] + (p2[0] - p1[0]) * k / steps, p1[1] + (p2[1] - p1[1]) * k / steps))
        user32.SetCursorPos(*p2)
        time.sleep(0.02)
    finally:
        _send(_mouse(BUTTONS["left"][1]), check=False)


def do_scroll(pt, d, n):
    user32.SetCursorPos(*pt)
    time.sleep(0.01)
    flag = MOUSEEVENTF_HWHEEL if d in ("left", "right") else MOUSEEVENTF_WHEEL
    delta = 120 if d in ("up", "right") else -120
    for _ in range(n):
        _send(_mouse(flag, delta))
        time.sleep(0.01)


def execute(plan, glide, virt):
    live = overlay_alive()
    if live:
        overlay_send({"op": "pulse"})

    def cue(pt, kind, wait=True):
        if live:
            overlay_send({"op": "goto", "x": pt[0], "y": pt[1], "kind": kind})
            if wait and glide > 0:
                time.sleep(glide)
    for i, st in enumerate(plan):
        if i and plan[i - 1]["op"] != "wait":
            time.sleep(GAP)
        op = st["op"]
        if op in CLICKS:
            cue(st["pt"], "click")
            do_click(st["pt"], *CLICKS[op])
        elif op == "move":
            cue(st["pt"], "move")
            user32.SetCursorPos(*st["pt"])
        elif op == "drag":
            cue(st["pt"], "move")
            cue(st["pt2"], "move", wait=False)
            do_drag(st["pt"], st["pt2"], virt)
        elif op == "scroll":
            cue(st["pt"], "scroll")
            do_scroll(st["pt"], st["dir"], st["n"])
        elif op == "type":
            cue(cursor_pos(), "type", wait=False)
            do_type(st["text"])
        elif op == "paste":
            cue(cursor_pos(), "type", wait=False)
            do_paste(st["text"])
        elif op == "key":
            cue(cursor_pos(), "type", wait=False)
            for k, (mods, vk) in enumerate(st["combos"]):
                if k:
                    time.sleep(0.02)
                press_combo(mods, vk)
        elif op == "wait":
            time.sleep(st["secs"])


# ---- capture
def grab(rect, virt, prim, warns):
    from PIL import Image, ImageGrab
    inside = clip_rect(rect, prim[:4]) == tuple(rect) and prim[0] == 0 and prim[1] == 0
    base = prim[:4] if inside else virt
    im = ImageGrab.grab(all_screens=not inside)
    if im.size != (base[2], base[3]):
        msg = (f"capture is {im.size[0]}x{im.size[1]} but the screen is {base[2]}x{base[3]} physical px "
               f"(DPI awareness not applied?); resized to match")
        if msg not in warns:
            warns.append(msg)
        im = im.resize((base[2], base[3]), Image.BILINEAR)
    l, t = rect[0] - base[0], rect[1] - base[1]
    return im.crop((l, t, l + rect[2], t + rect[3]))


def _tiny(im):
    return im.reduce(max(1, im.width // 160)).convert("L")


def _same(a, b):
    from PIL import ImageChops
    h = ImageChops.difference(a, b).histogram()
    # small changes (caret, the agent cursor overlay, a ripple) still count as settled
    return sum(h[17:]) <= max(4, a.width * a.height // 400)


def settle_grab(rect, virt, prim, settle, had_actions, warns):
    """Wait for the screen to settle, return (image, settle_seconds). The last poll frame is
    the screenshot, so a settled screen costs no extra capture."""
    if not had_actions:
        return grab(rect, virt, prim, warns), 0.0
    t0 = time.perf_counter()
    if settle != "auto":
        time.sleep(float(settle))
        return grab(rect, virt, prim, warns), time.perf_counter() - t0
    prev = None
    while True:
        tg = time.perf_counter()
        im = grab(rect, virt, prim, warns)
        cur = _tiny(im)
        el = time.perf_counter() - t0
        if prev is not None and el >= SETTLE_MIN and _same(prev, cur):
            return im, el
        if el >= SETTLE_MAX:
            warns.append(f"screen still changing after {SETTLE_MAX}s, shot taken anyway")
            return im, el
        prev = cur
        time.sleep(max(0.0, SETTLE_POLL - (time.perf_counter() - tg)))


def atomic_write(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    for _ in range(10):  # a reader may hold the file open for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02)
    os.replace(tmp, path)


def load_mapping(mons, warns):
    try:
        with open(LATEST_JSON, "r", encoding="utf-8") as f:
            m = json.load(f)
        if time.time() - m.get("time", 0) <= MAPPING_MAX_AGE:
            return m, "shots\\latest.json"
        warns.append("shots\\latest.json is older than 10 minutes; mapping coordinates as if from a "
                     "default shot (primary monitor, width 1280). Take a shot first.")
    except (OSError, ValueError):
        warns.append("no shots\\latest.json yet; mapping coordinates as if from a default shot "
                     "(primary monitor, width 1280). Take a shot first.")
    return default_mapping(mons), "default primary width 1280"


def resolve_target(opts, mons, virt, warns):
    """Rectangle and description of what the NEW shot captures."""
    if opts.get("region"):
        r = clip_rect(tuple(round(v) for v in fnums(opts["region"], 4, "region")), virt)
        if r:
            return r, f"region {fmt_rect(r)}"
        warns.append("--region is off screen; using the primary monitor")
    elif opts.get("window"):
        hit = find_window(opts["window"])
        r = hit and clip_rect(hit[1], virt)
        if r:
            return r, f'window "{hit[0][:80]}" {fmt_rect(r)}'
        warns.append(f'no visible window title contains "{opts["window"]}"; using the primary monitor')
    else:
        r, name = monitor_rect(opts.get("monitor", "primary"), mons, virt)
        return r, f"monitor {name} {fmt_rect(r)}"
    r = primary_of(mons)[:4]
    return r, f"monitor primary {fmt_rect(r)}"


def act_main(argv, mode="act", t_start=None):
    warns = []
    out = sys.stdout
    try:
        acts, opts = parse_act_args(argv)
        path_only = opts.get("print-path-only")
        fast = opts.get("fast")
        glide = float(opts.get("glide", 0 if fast else GLIDE))
        if "type-delay" in opts:
            set_type_delay(float(opts["type-delay"]) / 1000.0)  # flag is in milliseconds
        settle = str(opts.get("settle", SETTLE_MIN if fast else "auto")).lower()
        if settle != "auto":
            float(settle)
        width, quality = int(opts.get("width", 1280)), int(opts.get("quality", 70))
        set_dpi_aware()
        mons, virt = get_monitors(), virtual_rect()
        mapping, msrc = (None, "abs") if opts.get("abs") or not acts else load_mapping(mons, warns)
        plan = build_plan(acts, mapping, virt, absolute=bool(opts.get("abs")))
        target_keys = ("region", "window", "monitor")
        if not any(k in opts for k in target_keys) and os.path.exists(STATE_JSON):
            try:
                with open(STATE_JSON, "r", encoding="utf-8") as f:
                    opts.update({k: v for k, v in json.load(f).items() if k in target_keys})
            except (OSError, ValueError):
                pass
        elif opts.get("remember") and not opts.get("dry-run"):
            atomic_write(STATE_JSON, json.dumps({k: opts[k] for k in target_keys if k in opts}).encode())
        if "monitor" in opts:  # fail now, not after the actions ran
            monitor_rect(opts["monitor"], mons, virt)
        if opts.get("region"):
            fnums(opts["region"], 4, "region")
    except (ValueError, OSError) as e:
        print(f"{mode} error: {e}", file=sys.stderr)
        return 2

    if opts.get("dry-run"):
        print(f"dry-run: nothing injected, overlay untouched. {len(plan)} action(s)")
        if mapping:
            print(f"mapping: {msrc} {fmt_rect((mapping['left'], mapping['top'], mapping['width'], mapping['height']))}"
                  f" image {mapping['out_w']}x{mapping['out_h']} scale={mapping['scale']:g}")
        elif plan:
            print("mapping: --abs, coordinates are raw physical px")
        for i, st in enumerate(plan, 1):
            op = st["op"]
            if "pt2" in st:
                print(f"{i}. {op} {st['src']} -> physical {st['pt']} to {st['pt2']}")
            elif op == "scroll":
                print(f"{i}. scroll {st['dir']} x{st['n']} at {st['src']} -> physical {st['pt']}")
            elif "pt" in st:
                print(f"{i}. {op} {st['src']} -> physical {st['pt']}")
            elif op in ("type", "paste"):
                print(f"{i}. {op} {st['text']!r} ({len(st['text'])} chars)")
            elif op == "key":
                print(f"{i}. key {st['src']} -> " + " ".join(
                    "+".join(f"0x{v:02X}" for v in mods + [vk]) for mods, vk in st["combos"]))
            else:
                print(f"{i}. wait {st['secs']}s")
        if not opts.get("no-shot"):
            rect, desc = resolve_target(opts, mons, virt, warns)
            print(f"shot: would capture {desc}, settle={settle if plan else 'none'}, width<={width}")
        print(f"monitors: {fmt_monitors(mons)}")
        for w in warns:
            print(f"warning: {w}")
        return 0

    try:
        execute(plan, glide, virt)
    except OSError as e:
        print(f"{mode} error: {e}", file=sys.stderr)
        return 1

    if opts.get("no-shot"):
        total = time.perf_counter() - t_start if t_start is not None else proc_elapsed()
        print(f"{mode} ok actions={len(plan)} total={total:.2f}s")
        for w in warns:
            print(f"warning: {w}")
        return 0

    import io
    from PIL import Image
    rect, desc = resolve_target(opts, mons, virt, warns)
    t_shot = time.perf_counter()
    im, settled = settle_grab(rect, virt, primary_of(mons), settle, bool(plan), warns)
    t_shot += settled  # shot = final capture + encode + write, not the settle wait
    if im.width > width:
        im = im.resize(scaled_size(im.width, im.height, width), Image.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=False)
    data = buf.getvalue()
    if opts.get("out"):
        path = os.path.abspath(opts["out"])
    else:
        # A fresh name per shot: file readers (image Read tools) cache by path, so reusing
        # one path would return the previous picture. latest.jpg is kept as a stable alias.
        path = os.path.join(SHOTS, "shot_" + datetime.now().strftime("%H%M%S%f")[:-3] + ".jpg")
        atomic_write(LATEST_JPG, data)
        try:
            old = sorted(f for f in os.listdir(SHOTS) if f.startswith("shot_") and f.endswith(".jpg"))
            for f in old[:-25]:
                os.remove(os.path.join(SHOTS, f))
        except OSError:
            pass
    atomic_write(path, data)
    if opts.get("keep"):
        atomic_write(os.path.join(SHOTS, datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + ".jpg"), data)
    m = make_mapping(rect, im.width, im.height)
    m.update(monitors=[list(x) for x in mons], time=time.time(), region=desc, image=path)
    atomic_write(LATEST_JSON, json.dumps(m).encode("utf-8"))
    shot = time.perf_counter() - t_shot
    total = time.perf_counter() - t_start if t_start is not None else proc_elapsed()

    if path_only:
        print(path)
        out = sys.stderr
    else:
        s = f"{m['scale']:g}"
        print(f"{mode} ok actions={len(plan)} settle={settled:.2f}s shot={shot:.2f}s total={total:.2f}s")
        print(f"image: {path}  {im.width}x{im.height}  scale={s} (multiply image coords by {s} "
              f"for physical px; already auto-mapped)")
        print(f"region: {desc}")
        print(f"monitors: {fmt_monitors(mons)}")
    for w in warns:
        print(f"warning: {w}", file=out)
    if opts.get("b64"):
        print("B64:" + base64.b64encode(data).decode("ascii"))
    return 0


# ================================================================ snap: filtered UI tree
_TEE, _ELBOW, _BAR = chr(0x251C), chr(0x2514), chr(0x2500)  # tree drawing chars, file stays ASCII
# the server's text is indented (dedent does not strip it), so allow leading spaces
_WINDOW_LINE = re.compile(r"^\s*[" + _TEE + _ELBOW + "]" + _BAR * 2 + r' window "(.*)"\s*$')


def filter_snapshot(text, window=None, max_lines=120, interactive_only=False):
    """Cut the whole-desktop Snapshot text down to one window / interactive rows / N lines."""
    head, sep, tree = text.partition("UI Tree:")
    if not sep:
        return text.strip()
    meta = [ln for ln in head.split("Active Desktop:")[0].strip().splitlines() if ln.strip()]
    sections = []
    for ln in tree.strip("\n").splitlines():
        mt = _WINDOW_LINE.match(ln)
        if mt:
            sections.append((mt.group(1), [ln]))
        elif sections:
            sections[-1][1].append(ln)
    if window:
        keep = [s for s in sections if window.lower() in s[0].lower()]
        if not keep:
            return "\n".join(meta + [f'no window section matches "{window}". Windows: '
                                     + "; ".join(s[0] for s in sections)])
        sections = keep
    out = []
    for _, lines in sections:
        out.append(lines[0])
        out += [ln for ln in lines[1:] if ln.strip() and (not interactive_only or "[action:" in ln)]
    if len(out) > max_lines:
        out = out[:max_lines] + [f"... {len(out) - max_lines} more lines cut (use --window or --max-elements)"]
    return "\n".join(meta + ["UI Tree:"] + out)


def parse_snap_args(argv):
    o = {"window": None, "max": 120, "interactive_only": False}
    i = 0
    while i < len(argv):
        a, i = argv[i], i + 1
        if a == "--interactive-only":
            o["interactive_only"] = True
        elif a in ("--window", "--max-elements") and i < len(argv):
            o["window" if a == "--window" else "max"] = argv[i] if a == "--window" else int(argv[i])
            i += 1
        else:
            raise ValueError(f"snap: unexpected argument {a!r}")
    return o


# ---------------------------------------------------------------- output
def render_result(tool, res, elapsed, save_text=None):
    import mcp.types as t
    is_err = getattr(res, "is_error", getattr(res, "isError", None))
    print(f"[tool={tool} elapsed={elapsed:.2f}s isError={is_err}]")
    texts = []
    for c in getattr(res, "content", []) or []:
        if isinstance(c, t.TextContent):
            print(c.text)
            texts.append(c.text)
        elif isinstance(c, t.ImageContent):
            p = save_image(c.data, getattr(c, "mime_type", None) or getattr(c, "mimeType", None))
            print(f"[image saved] {p}")
        else:
            print(repr(c)[:2000])
    if save_text:
        with open(save_text, "w", encoding="utf-8") as f:
            f.write("\n".join(texts))
        print(f"[text saved] {save_text}")


def tool_props(tool):
    schema = tool.input_schema if hasattr(tool, "input_schema") else getattr(tool, "inputSchema", {})
    return (schema or {}).get("properties", {}), (schema or {}).get("required", [])


def print_tools(res):
    for tool in res.tools:
        props, req = tool_props(tool)
        args = []
        for k, v in props.items():
            typ = v.get("type") or ("|".join(x.get("type", "?") for x in v.get("anyOf", [])))
            d = f"={json.dumps(v['default'])}" if "default" in v else ""
            args.append(f"{k}:{typ}{d}{'*' if k in req else ''}")
        desc = (tool.description or "").strip().splitlines()
        print(f"== {tool.name}({', '.join(args)})")
        if desc:
            print("   " + desc[0][:300])


# ---------------------------------------------------------------- main (MCP paths)
async def run(argv):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client, create_mcp_http_client

    key = load_config()
    url = f"http://{HOST}:{PORT}/mcp"
    headers = {"Authorization": f"Bearer {key}"} if key else None
    mode = argv[0]
    snap_opts = parse_snap_args(argv[1:]) if mode == "snap" else None
    t_start = time.perf_counter()
    async with create_mcp_http_client(headers=headers) as http:
        async with streamable_http_client(url, http_client=http) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                t_conn = time.perf_counter() - t_start
                if mode == "list":
                    print_tools(await session.list_tools())
                    print(f"[connect+init={t_conn:.2f}s]")
                    return
                if mode == "status":
                    res = await session.list_tools()
                    print(f"server up at {url} auth={'on' if key else 'off'} tools={len(res.tools)} "
                          f"connect+init={t_conn:.2f}s overlay={'running' if overlay_alive() else 'not running'}")
                    return
                if mode == "snap":
                    import mcp.types as t
                    tools = {x.name: x for x in (await session.list_tools()).tools}
                    props = tool_props(tools["Snapshot"])[0] if "Snapshot" in tools else {}
                    want = {"use_ui_tree": True, "use_vision": False, "use_annotation": False, "use_dom": False}
                    args = {k: v for k, v in want.items() if k in props} if props else {"use_ui_tree": True}
                    t0 = time.perf_counter()
                    res = await session.call_tool("Snapshot", args)
                    text = "\n".join(c.text for c in (res.content or []) if isinstance(c, t.TextContent))
                    print(filter_snapshot(text, snap_opts["window"], snap_opts["max"],
                                          snap_opts["interactive_only"]))
                    print(f"[snap elapsed={time.perf_counter() - t0:.2f}s connect+init={t_conn:.2f}s "
                          f"total={time.perf_counter() - t_start:.2f}s]")
                    return
                overlay_send({"op": "pulse"})
                if mode == "batch":
                    steps = load_json_arg(argv[1:])
                    if isinstance(steps, dict):
                        steps = steps.get("steps", [])
                    for i, step in enumerate(steps, 1):
                        if "sleep" in step:
                            time.sleep(float(step["sleep"]))
                            print(f"[step {i}] slept {step['sleep']}s")
                            continue
                        if "cursor" in step:
                            c = step["cursor"]
                            overlay_send({"op": c.get("op", "goto"), "x": c.get("x"), "y": c.get("y"),
                                          "kind": c.get("kind", "move")})
                            print(f"[step {i}] cursor {c}")
                            continue
                        if "act" in step:
                            print(f"[step {i}] act")
                            rc = act_main(json_to_argv(step["act"]), "act", time.perf_counter())
                            if rc:
                                print(f"[step {i}] act failed rc={rc}, batch stopped")
                                return
                            continue
                        tool = step["tool"]
                        args = step.get("args", {}) or {}
                        overlay_send({"op": "pulse"})
                        cue_overlay(tool, args, skip=bool(step.get("no_cursor")))
                        t0 = time.perf_counter()
                        res = await session.call_tool(tool, args)
                        print(f"[step {i}]", end=" ")
                        render_result(tool, res, time.perf_counter() - t0, step.get("save_text"))
                    print(f"[batch total={time.perf_counter() - t_start:.2f}s connect+init={t_conn:.2f}s]")
                    return
                args = load_json_arg(argv[1:])
                cue_overlay(mode, args)
                t0 = time.perf_counter()
                res = await session.call_tool(mode, args)
                render_result(mode, res, time.perf_counter() - t0)
                print(f"[connect+init={t_conn:.2f}s total={time.perf_counter() - t_start:.2f}s]")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    AGENT, rest = resolve_agent(sys.argv[1:])
    if len(rest) < 1:
        print(__doc__)
        sys.exit(2)
    if rest[0] == "agent":
        print(f"agent={AGENT}")
        sys.exit(0)
    if rest[0] in ("act", "shot"):
        sys.exit(act_main(rest[1:], rest[0]))
    import asyncio
    asyncio.run(run(rest))
