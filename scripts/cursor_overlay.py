"""Agent cursor overlay for Windows.

A small always-on-top, click-through, never-activated layered window that shows a
pointer in the driving agent's accent color with a rounded name pill. It glides to the location of each
Click / Move / Type that fastcall.py sends, ripples on click, and fades out when idle.

It listens on 127.0.0.1:8766 (UDP, localhost only) for JSON datagrams:
  {"op": "goto", "x": 120, "y": 340, "kind": "click" | "move" | "type" | "scroll", "agent": "claude"}
  (every message may carry "agent": the label and accent color switch live)
  {"op": "ripple"}            # ripple at the current spot
  {"op": "hide"}              # fade out now
  {"op": "quit"}              # exit
Coordinates are physical virtual-screen pixels, the same space windows-mcp uses
(a monitor placed left of the primary has negative x, for example -1920..0).

Run hidden:  pythonw.exe cursor_overlay.py
"""
import ctypes
import json
import math
import os
import socket
import sys
import threading
import time
from ctypes import wintypes

from PIL import Image, ImageDraw, ImageFont

HOST, PORT = "127.0.0.1", 8766
HERE = os.path.dirname(os.path.abspath(__file__))
PIDFILE = os.path.join(HERE, "overlay.pid")

WIN_W, WIN_H = 170, 84          # overlay window size in px
TIP = (30, 26)                  # pointer tip inside the window (room for ripple + shadow)
FPS = 60
GLIDE_MIN, GLIDE_MAX = 0.12, 0.30  # matches the 0.10 s glide wait in fastcall act
IDLE_FADE_AFTER = 4.0           # seconds of no events before fading
FADE_TIME = 0.6
RIPPLE_TIME = 0.5


# ---------------------------------------------------------------- DPI awareness
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
PM_REMOVE = 0x1
WM_DESTROY, WM_MOUSEACTIVATE, WM_NCHITTEST = 0x0002, 0x0021, 0x0084
MA_NOACTIVATE = 3
HTTRANSPARENT = -1
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte),
                ("SourceConstantAlpha", ctypes.c_byte), ("AlphaFormat", ctypes.c_byte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]


class WNDCLASSEX(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("style", ctypes.c_uint), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", ctypes.c_uint), ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", POINT)]


user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
                                       wintypes.HDC, ctypes.POINTER(POINT), wintypes.DWORD,
                                       ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
user32.GetDC.restype = wintypes.HDC


def _wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_MOUSEACTIVATE:
        return MA_NOACTIVATE
    if msg == WM_NCHITTEST:
        return HTTRANSPARENT
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_WNDPROC_REF = WNDPROC(_wndproc)


_CLASS_REGISTERED = set()


class LayeredWindow:
    def __init__(self, w=WIN_W, h=WIN_H, class_name="AgentCursorOverlay"):
        self.w, self.h = w, h
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEX()
        wc.cbSize = ctypes.sizeof(WNDCLASSEX)
        wc.lpfnWndProc = _WNDPROC_REF
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        if class_name not in _CLASS_REGISTERED:
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                raise ctypes.WinError()
            _CLASS_REGISTERED.add(class_name)
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(ex, wc.lpszClassName, "Agent cursor", WS_POPUP,
                                           0, 0, w, h, None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError()
        self.screen_dc = user32.GetDC(None)
        self.mem_dc = gdi32.CreateCompatibleDC(self.screen_dc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        self.bits = ctypes.c_void_p()
        self.bmp = gdi32.CreateDIBSection(self.mem_dc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        gdi32.SelectObject(self.mem_dc, self.bmp)
        self.shown = False

    def update(self, img_rgba: Image.Image, x: int, y: int, opacity: float):
        # premultiplied BGRA for UpdateLayeredWindow
        r, g, b, a = img_rgba.split()
        from PIL import ImageChops
        if opacity < 1.0:
            a = a.point(lambda v: int(v * opacity))
        r = ImageChops.multiply(r, a)
        g = ImageChops.multiply(g, a)
        b = ImageChops.multiply(b, a)
        bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
        ctypes.memmove(self.bits, bgra, len(bgra))
        dst = POINT(int(x), int(y))
        size = SIZE(self.w, self.h)
        src = POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(self.hwnd, self.screen_dc, ctypes.byref(dst), ctypes.byref(size),
                                   self.mem_dc, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA)
        if not self.shown:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            self.shown = True
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def pump(self):
        msg = MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# ---------------------------------------------------------------- agents
# Label + accent color per driving agent. Keys are normalized lowercase ids.
AGENTS = {
    "claude":    ("Claude",    (217, 119, 87)),
    "codex":     ("Codex",     (16, 163, 127)),
    "cursor":    ("Cursor",    (99, 102, 241)),
    "gemini":    ("Gemini",    (66, 133, 244)),
    "copilot":   ("Copilot",   (139, 92, 246)),
    "windsurf":  ("Windsurf",  (14, 165, 160)),
    "cline":     ("Cline",     (236, 72, 153)),
    "aider":     ("Aider",     (34, 160, 70)),
    "opencode":  ("OpenCode",  (220, 160, 30)),
    "amp":       ("Amp",       (239, 68, 68)),
    "grok":      ("Grok",      (30, 30, 34)),
    "agent":     ("Agent",     (124, 58, 237)),
}


def agent_style(name):
    key = (name or "agent").strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    aliases = {"claudecode": "claude", "geminicli": "gemini", "githubcopilot": "copilot",
               "openai": "codex", "openaicodex": "codex"}
    key = aliases.get(key, key)
    if key in AGENTS:
        return AGENTS[key]
    label = (name or "Agent").strip()[:18] or "Agent"
    return (label, AGENTS["agent"][1])


# ---------------------------------------------------------------- drawing
SS = 4  # supersampling factor


def _font(size):
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in ("seguisb.ttf", "segoeuisb.ttf", "SegUIVar.ttf", "segoeui.ttf", "arialbd.ttf"):
        for path in (os.path.join(fonts, name), name):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


FONT = _font(int(round(12.5 * SS)))

# Classic arrow pointer, tip at (0, 0), in 1x px. Smooth tail notch like macOS/Figma cursors.
POINTER = [
    (0.0, 0.0),
    (0.0, 17.6),
    (4.3, 13.6),
    (7.2, 20.2),
    (9.9, 19.0),
    (7.0, 12.6),
    (12.8, 12.6),
]


def _scale(pts, k, dx=0.0, dy=0.0):
    return [((x + dx) * k, (y + dy) * k) for x, y in pts]


def draw_frame(ripples, agent="agent"):
    """Render the cursor + pill at SS x resolution and downsample with LANCZOS.

    ripples: list of progress values 0..1.
    """
    from PIL import ImageFilter

    label, accent = agent_style(agent)
    k = SS
    W, H = WIN_W * k, WIN_H * k
    tx, ty = TIP[0] * k, TIP[1] * k

    # --- shadow layer (pointer + pill), blurred
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)

    # --- pill geometry first (needs text size)
    meas = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    bbox = meas.textbbox((0, 0), label, font=FONT)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 7 * k, 3.2 * k
    pill_w, pill_h = tw + 2 * pad_x, th + 2 * pad_y
    lx = tx + 13.5 * k
    ly = ty + 17.5 * k
    pill = [lx, ly, lx + pill_w, ly + pill_h]
    radius = pill_h / 2.0

    off = 1.2 * k
    sd.rounded_rectangle([pill[0] + off * 0.5, pill[1] + off, pill[2] + off * 0.5, pill[3] + off],
                         radius=radius, fill=(0, 0, 0, 95))
    sd.polygon(_scale(POINTER, k, TIP[0] + 0.4, TIP[1] + 1.1), fill=(0, 0, 0, 110))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=1.6 * k))

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img.alpha_composite(shadow)
    d = ImageDraw.Draw(img)

    # --- ripples: soft expanding ring + faint fill, quick fade
    for p in ripples:
        e = 1 - (1 - p) ** 2
        rad = (5 + 22 * e) * k
        alpha = int(170 * (1 - p) ** 1.4)
        d.ellipse([tx - rad, ty - rad, tx + rad, ty + rad], fill=accent + (int(alpha * 0.18),))
        d.ellipse([tx - rad, ty - rad, tx + rad, ty + rad], outline=(255, 255, 255, int(alpha * 0.55)),
                  width=int(2.6 * k))
        d.ellipse([tx - rad, ty - rad, tx + rad, ty + rad], outline=accent + (alpha,), width=int(1.4 * k))

    # --- pill: accent fill, hairline light edge
    d.rounded_rectangle(pill, radius=radius, fill=accent + (242,))
    d.rounded_rectangle(pill, radius=radius, outline=(255, 255, 255, 70), width=max(1, int(0.6 * k)))
    # center text optically
    cx = lx + pad_x - bbox[0]
    cy = ly + (pill_h - th) / 2.0 - bbox[1]
    d.text((cx, cy), label, font=FONT, fill=(255, 255, 255, 255))

    # --- pointer: white outline via stroke, accent fill on top
    pts = _scale(POINTER, k, TIP[0], TIP[1])
    d.line(pts + [pts[0]], fill=(255, 255, 255, 255), width=int(2.4 * k), joint="curve")
    d.polygon(pts, fill=(255, 255, 255, 255))
    d.polygon(pts, fill=accent + (255,))

    return img.resize((WIN_W, WIN_H), Image.LANCZOS)


# ---------------------------------------------------------------- subtle action border
# Replaces the built-in windows-mcp orange screenshot flash (disable that with
# WINDOWS_MCP_DISABLE_FLASH=1). Four thin click-through strips, one per edge of the
# virtual desktop, 2 px wide, muted violet, at most ~35% opacity while an action is
# running, fading to nothing when idle.
BORDER_PX = int(os.environ.get("RCU_BORDER_PX", "2"))
BORDER_RGB = (139, 124, 196)          # soft muted lavender
BORDER_MAX_OPACITY = float(os.environ.get("RCU_BORDER_OPACITY", "0.35"))
BORDER_HOLD = 1.2                    # seconds fully visible after the last action
BORDER_FADE = 0.8                    # fade-out duration


class Border:
    def __init__(self):
        vx, vy, vw, vh = virtual_screen()
        t = BORDER_PX
        self.strips = []
        specs = [
            (vx, vy, vw, t),                 # top
            (vx, vy + vh - t, vw, t),        # bottom
            (vx, vy, t, vh),                 # left
            (vx + vw - t, vy, t, vh),        # right
        ]
        for i, (x, y, w, h) in enumerate(specs):
            win = LayeredWindow(w, h, class_name=f"AgentBorder{i}")
            img = Image.new("RGBA", (w, h), BORDER_RGB + (255,))
            self.strips.append((win, img, x, y))
        self.last_q = -1

    def set_opacity(self, opacity):
        q = int(round(max(0.0, min(1.0, opacity)) * 50))
        if q == self.last_q:
            return
        self.last_q = q
        for win, img, x, y in self.strips:
            win.update(img, x, y, q / 50.0)


# ---------------------------------------------------------------- state + network
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.pos = None            # current tip position (screen px)
        self.start = None
        self.target = None
        self.t0 = 0.0
        self.dur = 0.0
        self.pending_ripple = 0
        self.ripples = []          # start times
        self.last_event = 0.0
        self.quit = False
        self.hide_now = False
        self.agent = "agent"


STATE = State()


def virtual_screen():
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


def listener():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((HOST, PORT))
    s.settimeout(0.5)
    # Windows: do not let a client's temporary bind on this port reset our socket
    SIO_UDP_CONNRESET = 0x9800000C
    try:
        import ctypes.wintypes as wt
        ret = wt.DWORD(0)
        ctypes.windll.ws2_32.WSAIoctl(ctypes.c_size_t(s.fileno()), wt.DWORD(SIO_UDP_CONNRESET),
                                      ctypes.byref(wt.BOOL(False)), wt.DWORD(ctypes.sizeof(wt.BOOL)),
                                      None, wt.DWORD(0), ctypes.byref(ret), None, None)
    except Exception:
        pass
    while True:
        with STATE.lock:
            if STATE.quit:
                return
        try:
            data, addr = s.recvfrom(4096)
        except socket.timeout:
            continue
        except ConnectionResetError:
            continue  # ICMP port-unreachable from an earlier probe, keep listening
        except OSError:
            return
        if not addr[0].startswith("127."):
            continue
        try:
            msg = json.loads(data.decode("utf-8"))
        except ValueError:
            continue
        op = msg.get("op", "goto")
        now = time.perf_counter()
        with STATE.lock:
            if msg.get("agent"):
                STATE.agent = str(msg["agent"])[:24]
            if op == "quit":
                STATE.quit = True
                return
            if op == "hide":
                STATE.hide_now = True
                continue
            if op == "pulse":
                # any tool call: brighten the border briefly without moving the cursor
                STATE.last_event = now
                STATE.hide_now = False
                continue
            if op == "ripple":
                STATE.ripples.append(now)
                STATE.last_event = now
                continue
            if op == "goto":
                try:
                    tx, ty = float(msg["x"]), float(msg["y"])
                except (KeyError, TypeError, ValueError):
                    continue
                kind = msg.get("kind", "move")
                if STATE.pos is None:
                    # appear slightly offset from the target and glide in
                    STATE.pos = (tx + 60, ty + 60)
                STATE.start = STATE.pos
                STATE.target = (tx, ty)
                dist = math.hypot(tx - STATE.pos[0], ty - STATE.pos[1])
                STATE.dur = max(GLIDE_MIN, min(GLIDE_MAX, 0.10 + dist / 4000.0))
                STATE.t0 = now
                if kind in ("click", "type"):
                    STATE.pending_ripple += 1
                STATE.last_event = now
                STATE.hide_now = False


def ease(p):
    # smooth in-out (quintic smootherstep): gentle start, soft landing
    return p * p * p * (p * (p * 6 - 15) + 10)


def main():
    win = LayeredWindow()
    border = Border() if BORDER_PX > 0 else None
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))
    threading.Thread(target=listener, daemon=True).start()
    frame_img_cache = {}
    while True:
        now = time.perf_counter()
        win.pump()
        with STATE.lock:
            if STATE.quit:
                break
            if STATE.target is not None:
                p = 1.0 if STATE.dur <= 0 else min(1.0, (now - STATE.t0) / STATE.dur)
                e = ease(p)
                sx, sy = STATE.start
                tx, ty = STATE.target
                STATE.pos = (sx + (tx - sx) * e, sy + (ty - sy) * e)
                if p >= 1.0:
                    while STATE.pending_ripple > 0:
                        STATE.ripples.append(now)
                        STATE.pending_ripple -= 1
                    STATE.target = None
            pos = STATE.pos
            STATE.ripples = [t for t in STATE.ripples if now - t < RIPPLE_TIME]
            rip = [min(1.0, (now - t) / RIPPLE_TIME) for t in STATE.ripples]
            idle = now - STATE.last_event
            hide_now = STATE.hide_now
            agent = STATE.agent
        if border is not None:
            if hide_now or STATE.last_event == 0.0:
                b = 0.0
            elif idle <= BORDER_HOLD:
                b = BORDER_MAX_OPACITY
            else:
                b = BORDER_MAX_OPACITY * max(0.0, 1.0 - (idle - BORDER_HOLD) / BORDER_FADE)
            border.set_opacity(b)
        if pos is None:
            time.sleep(1.0 / FPS)
            continue
        if hide_now:
            opacity = 0.0
        elif idle <= IDLE_FADE_AFTER:
            opacity = 1.0
        else:
            opacity = max(0.0, 1.0 - (idle - IDLE_FADE_AFTER) / FADE_TIME)
        key = (agent,) + tuple(round(r, 2) for r in rip)
        if key not in frame_img_cache:
            if len(frame_img_cache) > 96:
                frame_img_cache.clear()
            frame_img_cache[key] = draw_frame(list(key[1:]), agent)
        img = frame_img_cache[key]
        wx = int(round(pos[0] - TIP[0]))
        wy = int(round(pos[1] - TIP[1]))
        win.update(img, wx, wy, opacity)
        time.sleep(1.0 / FPS)
    try:
        os.remove(PIDFILE)
    except OSError:
        pass
    user32.DestroyWindow(win.hwnd)


if __name__ == "__main__":
    main()
