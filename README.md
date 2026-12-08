# remote-computer-use

Agent Skill and scripts for driving a Windows desktop from a remote agent through machine-targeted shell calls. It runs [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) as a persistent localhost-only server, calls it with a fast client (`fastcall.py`, single or batch), and shows a visible agent cursor overlay with the driving agent's name and accent color.

Forked from [easy-computer-use](https://github.com/LeeorNahum/easy-computer-use-skill) by Leeor Nahum.

- `SKILL.md`: when to use it, the order of calls, agent labels, coordinates, safety
- `references/setup.md`: install, config and token, start and stop, logon start
- `references/client.md`: fastcall and batch usage, overlay behavior and messages
- `scripts/`: `fastcall.py`, `cursor_overlay.py`, `start.ps1`, `stop.ps1`, `install-logon.ps1`, `uninstall-logon.ps1`
