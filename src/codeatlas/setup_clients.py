"""`codeatlas setup`: register the CodeAtlas MCP server with coding agents in this project.

Writes project-level config files and merges with whatever is already there (other servers
are kept). Nothing global is touched.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

CLIENTS = {
    "claude": (".mcp.json", "mcpServers"),
    "cursor": (".cursor/mcp.json", "mcpServers"),
    "vscode": (".vscode/mcp.json", "servers"),
}


def server_command() -> dict[str, Any]:
    """Prefer `uvx` (always the latest CodeAtlas, nothing to install); fall back to this Python."""
    if shutil.which("uvx"):
        return {"command": "uvx", "args": ["codeatlas-viz", "mcp"]}
    return {"command": sys.executable, "args": ["-m", "codeatlas", "mcp"]}


def plan(root: Path, clients: list[str]) -> list[tuple[str, Path, dict[str, Any], bool]]:
    """(client, file, new JSON content, changed?) for each requested client."""
    entry = server_command()
    out = []
    for client in clients:
        rel, key = CLIENTS[client]
        path = root / rel
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8") or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path} is not valid JSON ({exc}); fix or remove it first") from exc
            if not isinstance(data, dict):
                raise ValueError(f"{path} does not contain a JSON object")
        servers = data.setdefault(key, {})
        if not isinstance(servers, dict):
            raise ValueError(f"{path}: '{key}' must be an object")
        server = dict(entry)
        if client == "vscode":
            server = {"type": "stdio", **server, "args": [*entry["args"], "${workspaceFolder}"]}
        changed = servers.get("codeatlas") != server
        servers["codeatlas"] = server
        out.append((client, path, data, changed))
    return out


def apply(root: Path, clients: list[str], dry_run: bool = False) -> list[str]:
    messages = []
    for client, path, data, changed in plan(root, clients):
        rel = path.relative_to(root).as_posix()
        if not changed:
            messages.append(f"{client}: {rel} already configured")
            continue
        if dry_run:
            messages.append(f"{client}: would write {rel}:\n{json.dumps(data, indent=2)}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        messages.append(f"{client}: wrote {rel}")
    return messages
