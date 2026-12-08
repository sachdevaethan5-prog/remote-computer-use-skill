"""Fast client for the persistent localhost windows-mcp server (streamable HTTP).

Usage (run with the wmcp venv python):
  python fastcall.py status                      # is the server up, bound where, timings
  python fastcall.py list                        # list tools
  python fastcall.py <Tool> [@args.json | '<json>']
  python fastcall.py batch @steps.json           # several actions in one round trip
  python fastcall.py agent                       # show which agent label would be used

Add --agent <name> (or set RCU_AGENT) to choose the cursor label: claude, codex, cursor,
gemini, copilot, windsurf, cline, aider, opencode, amp, grok, agent. Without it, fastcall
auto-detects the calling agent from the process tree, else shows "Agent".

Batch file: a JSON list of steps. Each step is one of
  {"tool": "Click", "args": {"loc": [x, y]}}
  {"tool": "Snapshot", "args": {"use_ui_tree": true}, "save_text": "snap.txt"}
  {"sleep": 0.5}                                  # client-side pause, seconds
  {"cursor": {"x": 100, "y": 200, "kind": "move"}} # move only the agent cursor overlay
Options: "no_cursor": true on a step skips the overlay glide.

The bearer token is read from config.toml next to this script and is never printed.
Images returned by tools are saved to shots/ next to this script.
"""
import asyncio, base64, json, os, socket, sys, time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.toml")
SHOTS = os.path.join(HERE, "shots")
HOST = "127.0.0.1"
PORT = 8765
CURSOR_PORT = 8766
GLIDE_WAIT = 0.30  # seconds to let the overlay cursor arrive before the action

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
    import re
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


def print_tools(res):
    for tool in res.tools:
        schema = tool.input_schema if hasattr(tool, "input_schema") else getattr(tool, "inputSchema", {})
        props = (schema or {}).get("properties", {})
        req = (schema or {}).get("required", [])
        args = []
        for k, v in props.items():
            typ = v.get("type") or ("|".join(x.get("type", "?") for x in v.get("anyOf", [])))
            d = f"={json.dumps(v['default'])}" if "default" in v else ""
            args.append(f"{k}:{typ}{d}{'*' if k in req else ''}")
        desc = (tool.description or "").strip().splitlines()
        print(f"== {tool.name}({', '.join(args)})")
        if desc:
            print("   " + desc[0][:300])


# ---------------------------------------------------------------- main
async def run(argv):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client, create_mcp_http_client

    key = load_config()
    url = f"http://{HOST}:{PORT}/mcp"
    headers = {"Authorization": f"Bearer {key}"} if key else None
    mode = argv[0]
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
    asyncio.run(run(rest))
