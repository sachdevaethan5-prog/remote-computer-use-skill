# remote-computer-use

Agent Skill and scripts for driving a Windows desktop from a remote agent through machine-targeted shell calls. The default loop works like Claude computer use: `fastcall.py act` does pixel clicks, typing and keys with direct Win32 input, waits for the UI to settle and writes a screenshot, in one shell call, with no server. [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) still runs as a persistent localhost-only server for a filtered UI-tree fallback (`snap`) and the older tool modes. A visible agent cursor overlay shows the driving agent's name and accent color.

Forked from [easy-computer-use](https://github.com/LeeorNahum/easy-computer-use-skill) by Leeor Nahum.

- `SKILL.md`: the act loop, coordinates, speed rules, agent labels, safety
- `references/act.md`: every `act` / `shot` / `snap` flag, the coordinate mapping, output format
- `references/setup.md`: install, config and token, start and stop, logon start
- `references/client.md`: MCP modes and batch usage, overlay behavior and messages
- `scripts/`: `fastcall.py`, `cursor_overlay.py`, `start.ps1`, `stop.ps1`, `install-logon.ps1`, `uninstall-logon.ps1`, `test_mapping.py`
