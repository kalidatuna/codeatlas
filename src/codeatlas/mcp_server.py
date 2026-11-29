"""Zero-dependency Model Context Protocol (MCP) stdio server for CodeAtlas."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .analysis import (
    compare_graphs,
    bridge_symbols,
    compute_impact,
    untested_hotspots,
    evaluate_check,
    load_config,
    resolve_symbols,
    scan_git_ref,
    shortest_path,
    pytest_node_ids,
    validate_git_ref,
)
from .models import CodeGraph
from .scanner import scan_directory

PROTOCOL_VERSION = "2024-11-05"


def _limit(arguments: dict[str, Any], default: int) -> int:
    try:
        return max(1, min(500, int(arguments.get("limit") or default)))
    except (TypeError, ValueError):
        return default


def _bounded_impact(impact: dict[str, Any], limit: int, graph: CodeGraph) -> dict[str, Any]:
    """Keep blast-radius replies small for agents: totals stay exact, long lists are cut to
    the closest `limit` items (a hub can have thousands of transitive callers)."""
    slim_keys = ("id", "file", "start_line", "hop", "fan_in")
    out = {k: v for k, v in impact.items() if k not in {"impacted_symbols", "affected_entrypoints", "affected_tests", "impacted_files"}}
    for key in ("impacted_symbols", "affected_entrypoints", "affected_tests"):
        items = impact.get(key, [])
        out[key] = [{k: it[k] for k in slim_keys if k in it} for it in items[:limit]]
        out[f"{key}_truncated"] = max(0, len(items) - limit)
    files = impact.get("impacted_files", [])
    out["impacted_files"] = files[: limit * 2]
    out["pytest"] = pytest_node_ids(impact, graph)[:limit]
    return out


class UnknownToolError(LookupError):
    """Raised for tools/call requests naming a tool this server does not provide."""


def _tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "get_overview",
            "description": "Get repository call-graph summary: counts, languages, health score, top hubs, chokepoints (betweenness), most complex functions and cycles.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "search_symbols",
            "description": "Search functions, methods, or classes by name or file path.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Substring or symbol name to search"},
                    "language": {"type": "string", "description": "Optional language filter"},
                    "limit": {"type": "integer", "default": 25},
                },
                "required": ["query"],
            },
        },
        {
            "name": "get_callers",
            "description": "Find all functions/methods calling a given symbol id or name.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Symbol id or name"},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["symbol"],
            },
        },
        {
            "name": "get_callees",
            "description": "Find all functions/methods called by a given symbol id or name.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Symbol id or name"},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["symbol"],
            },
        },
        {
            "name": "trace_path",
            "description": "Find shortest directed call path between two symbols via BFS.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Source symbol id or name"},
                    "target": {"type": "string", "description": "Target symbol id or name"},
                },
                "required": ["source", "target"],
            },
        },
        {
            "name": "blast_radius",
            "description": "Compute upstream blast radius (impacted callers, entrypoints, tests) for a file, symbol, or git diff.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "description": "Optional relative file path"},
                    "symbol": {"type": "string", "description": "Optional symbol id or name"},
                    "git_ref": {"type": "string", "description": "Optional git diff ref"},
                    "max_depth": {"type": "integer", "default": 8},
                    "limit": {"type": "integer", "default": 40, "description": "Max items per list (totals stay exact)"},
                },
            },
        },
        {
            "name": "find_cycles_and_dead_code",
            "description": "List circular call dependencies, unreferenced symbols, and architectural rule violations.",
            "inputSchema": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "default": 30}},
            },
        },
        {
            "name": "check_changes",
            "description": (
                "Verify your edits before finishing: compares the working tree with a git ref and reports NEW "
                "circular dependencies, NEW boundary-rule violations (.codeatlas.toml), health delta and blast radius."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"base": {"type": "string", "default": "HEAD", "description": "Git ref to compare with"}},
            },
        },
        {
            "name": "get_symbol",
            "description": "Get a symbol's source code plus its direct callers and callees in one call (saves opening files).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Symbol id (file::Class.method) or name"},
                    "max_lines": {"type": "integer", "default": 200},
                },
                "required": ["symbol"],
            },
        },
        {
            "name": "get_file_outline",
            "description": "List the classes, functions and methods defined in a file with line ranges and fan-in/out.",
            "inputSchema": {
                "type": "object",
                "properties": {"file": {"type": "string", "description": "Repository-relative file path"}},
                "required": ["file"],
            },
        },
        {
            "name": "rescan",
            "description": "Rescan the repository from disk to refresh the call graph after edits.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    ]


class CodeAtlasMCPServer:
    """Stateful MCP request handler backed by a scanned CodeGraph."""

    def __init__(
        self, root: Path, graph: CodeGraph | None = None, *, extra_ignores: list[str] | None = None,
    ) -> None:
        self.root = root.resolve()
        self._extra_ignores = list(extra_ignores or [])
        # Scanned lazily on the first tool call so `initialize` answers instantly even on
        # repositories that take several seconds to scan (MCP clients time out on startup).
        self._graph = graph
        self._fingerprint: tuple[int, float] | None = self._compute_fingerprint() if graph is not None else None

    @property
    def graph(self) -> CodeGraph:
        if self._graph is None:
            return self._scan()
        return self._graph

    @graph.setter
    def graph(self, value: CodeGraph) -> None:
        self._graph = value

    def _scan(self) -> CodeGraph:
        graph = scan_directory(self.root, extra_ignores=self._extra_ignores)
        self._graph = graph
        self._fingerprint = self._compute_fingerprint()
        return graph

    def _compute_fingerprint(self) -> tuple[int, float]:
        """Cheap change detector: number of scanned files and their newest mtime."""
        graph = self._graph
        if graph is None:
            return (0, 0.0)
        base = Path(graph.root)
        newest = 0.0
        count = 0
        for f in graph.files:
            try:
                newest = max(newest, (base / f.path).stat().st_mtime)
                count += 1
            except OSError:
                count -= 1  # deleted file: forces a fingerprint change
        return count, newest

    def _refresh_if_stale(self) -> None:
        """Agents edit code between tool calls; rescan when a scanned file changed."""
        if self._graph is None or self._compute_fingerprint() != self._fingerprint:
            self._scan()

    def _neighbors(self, query: str, direction: str, limit: int = 50) -> dict[str, Any]:
        matches = resolve_symbols(self.graph, query)
        if not matches:
            return {"found": False, "error": f"Symbol not found: {query}", "matches": []}

        node_map = {n.id: n for n in self.graph.nodes}
        results: list[dict[str, Any]] = []
        for sym in matches[:5]:
            related: list[dict[str, Any]] = []
            for edge in self.graph.edges:
                peer_id = edge.source if (direction == "in" and edge.target == sym.id) else (
                    edge.target if (direction == "out" and edge.source == sym.id) else None
                )
                if peer_id and peer_id in node_map:
                    peer = node_map[peer_id]
                    related.append({
                        "id": peer.id,
                        "name": peer.name,
                        "file": peer.file,
                        "line": peer.start_line,
                        "call_count": edge.call_count,
                    })
            key = "callers" if direction == "in" else "callees"
            related.sort(key=lambda r: -r["call_count"])
            results.append({
                "symbol": sym.id,
                "file": sym.file,
                "line": sym.start_line,
                f"total_{key}": len(related),
                key: related[:limit],
            })
        return {"found": True, "results": results}

    def _symbol_detail(self, query: str, max_lines: int) -> dict[str, Any]:
        matches = resolve_symbols(self.graph, query)
        if not matches:
            return {"found": False, "error": f"Symbol not found: {query}"}
        # Several symbols share the name: show the most connected one, list the others.
        matches = sorted(matches, key=lambda n: (n.fan_in + n.fan_out), reverse=True)
        sym = matches[0]
        neighbors_in = self._neighbors(sym.id, "in")["results"][0]["callers"]
        neighbors_out = self._neighbors(sym.id, "out")["results"][0]["callees"]
        source = ""
        truncated = False
        path = (Path(self.graph.root) / sym.file).resolve()
        try:
            path.relative_to(Path(self.graph.root).resolve())
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            body = lines[sym.start_line - 1 : sym.end_line]
            limit = max(1, min(2000, max_lines))
            truncated = len(body) > limit
            source = "\n".join(body[:limit])
        except (OSError, ValueError):
            source = ""
        return {
            "found": True,
            "id": sym.id,
            "kind": sym.kind,
            "file": sym.file,
            "lines": [sym.start_line, sym.end_line],
            "doc": sym.docstring,
            "source": source,
            "truncated": truncated,
            "callers": neighbors_in,
            "callees": neighbors_out,
            "other_matches": [m.id for m in matches[1:10]],
        }

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Execute an MCP tool and return structured payload."""
        if name == "rescan":
            return {"rescanned": True, "stats": self._scan().stats()}

        self._refresh_if_stale()

        if name == "check_changes":
            base = validate_git_ref(str(arguments.get("base") or "HEAD"))
            cfg = load_config(self.root)
            base_graph = scan_git_ref(self.root, base, extra_ignores=self._extra_ignores)
            diff = compare_graphs(base_graph, self.graph, config=cfg, base_label=base)
            impact = compute_impact(self.graph, git_ref=base, use_git=True)
            return {
                "base": base,
                "ok": not diff["new_cycles"] and not diff["new_rule_violations"] and diff["health_delta"] >= 0,
                "health": {"before": diff["base_stats"]["health_score"], "after": diff["head_stats"]["health_score"]},
                "new_cycles": diff["new_cycles"],
                "new_rule_violations": [v["message"] for v in diff["new_rule_violations"]],
                "added_symbols": diff["added_symbols"],
                "removed_symbols": diff["removed_symbols"],
                "risk": impact["risk"],
                "blast_radius": {
                    "changed_files": impact["changed_files"],
                    "impacted_symbols": [s["id"] for s in impact["impacted_symbols"][:30]],
                    "affected_tests": [t["id"] for t in impact["affected_tests"][:30]],
                    "pytest": pytest_node_ids(impact, self.graph)[:50],
                },
            }

        if name == "get_symbol":
            return self._symbol_detail(str(arguments.get("symbol", "")), int(arguments.get("max_lines") or 200))

        if name == "get_file_outline":
            rel = str(arguments.get("file", "")).strip().replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            syms = sorted((n for n in self.graph.nodes if n.file == rel), key=lambda n: n.start_line)
            if not syms and not any(f.path == rel for f in self.graph.files):
                return {"found": False, "error": f"File not in scanned graph: {rel}"}
            return {
                "found": True,
                "file": rel,
                "symbols": [
                    {
                        "id": n.id,
                        "name": n.name,
                        "kind": n.kind,
                        "parent": n.parent,
                        "lines": [n.start_line, n.end_line],
                        "fan_in": n.fan_in,
                        "fan_out": n.fan_out,
                        "doc": n.docstring,
                    }
                    for n in syms
                ],
            }

        if name == "get_overview":
            complex_fns = sorted((n for n in self.graph.nodes if n.complexity >= 10), key=lambda n: -n.complexity)[:10]
            return {
                "root": self.graph.root,
                "stats": self.graph.stats(),
                "cycles": self.graph.cycles[:25],
                "chokepoints": bridge_symbols(self.graph, top=10),
                "untested_hotspots": untested_hotspots(self.graph, top=10),
                "most_complex": [
                    {"id": n.id, "complexity": n.complexity, "lines": [n.start_line, n.end_line]} for n in complex_fns
                ],
            }

        if name == "search_symbols":
            q = str(arguments.get("query") or "").strip().lower()
            lang = str(arguments.get("language") or "").strip().lower()
            limit = max(1, min(100, int(arguments.get("limit") or 25)))
            hits = [
                n.to_dict()
                for n in self.graph.nodes
                if (not lang or n.language.lower() == lang)
                and (not q or q in n.name.lower() or q in n.file.lower())
            ]
            hits.sort(key=lambda item: (item["fan_in"] + item["fan_out"]), reverse=True)
            return {"total_matches": len(hits), "symbols": hits[:limit]}

        if name == "get_callers":
            return self._neighbors(str(arguments.get("symbol", "")), "in", _limit(arguments, 50))

        if name == "get_callees":
            return self._neighbors(str(arguments.get("symbol", "")), "out", _limit(arguments, 50))

        if name == "trace_path":
            return shortest_path(
                self.graph,
                str(arguments.get("source", "")),
                str(arguments.get("target", "")),
            )

        if name == "blast_radius":
            file_arg = arguments.get("file")
            sym_arg = arguments.get("symbol")
            git_ref = arguments.get("git_ref")
            if git_ref:
                git_ref = validate_git_ref(str(git_ref))
            max_depth = max(1, min(20, int(arguments.get("max_depth") or 8)))
            return _bounded_impact(compute_impact(
                self.graph,
                changed_files=[str(file_arg)] if file_arg else None,
                symbol_queries=[str(sym_arg)] if sym_arg else None,
                git_ref=str(git_ref) if git_ref else None,
                use_git=not bool(file_arg or sym_arg),
                max_depth=max_depth,
            ), _limit(arguments, 40), self.graph)

        if name == "find_cycles_and_dead_code":
            limit = max(1, min(100, int(arguments.get("limit") or 30)))
            dead = [
                {
                    "id": n.id,
                    "name": n.name,
                    "kind": n.kind,
                    "file": n.file,
                    "line": n.start_line,
                }
                for n in self.graph.nodes
                if n.is_unreferenced
            ][:limit]
            cfg = load_config(self.root)
            chk = evaluate_check(self.graph, cfg)
            return {
                "cycles": self.graph.cycles,
                "unreferenced": dead,
                "rule_violations": chk["violations"],
            }

        raise UnknownToolError(f"Unknown tool: {name}")

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request or notification."""
        if not isinstance(msg, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
            }
        method = msg.get("method", "")
        msg_id = msg.get("id")
        raw_params = msg.get("params")
        params = raw_params if isinstance(raw_params, dict) else {}

        # Notifications do not carry `id` and expect no JSON-RPC response.
        if msg_id is None:
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "codeatlas", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _tool_definitions()}}

        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            raw_args = params.get("arguments")
            tool_args = raw_args if isinstance(raw_args, dict) else {}
            try:
                payload = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                        "isError": False,
                    },
                }
            except UnknownToolError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": str(exc)},
                }
            except Exception as exc:  # pragma: no cover - defensive error guard
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _read_message(stream: Any) -> tuple[dict[str, Any] | None, bool]:
    """Read either newline-delimited JSON or Content-Length framed JSON-RPC message."""
    raw_bin = getattr(stream, "buffer", None)
    if raw_bin is not None:
        while True:
            raw_line = raw_bin.readline()
            if raw_line == b"":
                return None, False
            stripped_b = raw_line.strip()
            if not stripped_b:
                continue
            if stripped_b.lower().startswith(b"content-length:"):
                length = int(stripped_b.split(b":", 1)[1].strip())
                if length < 0:
                    raise ValueError("Negative Content-Length")
                while True:
                    hdr = raw_bin.readline()
                    if hdr in (b"", b"\n", b"\r\n"):
                        break
                body_b = raw_bin.read(length)
                if not body_b:
                    return None, True
                return json.loads(body_b.decode("utf-8")), True
            return json.loads(stripped_b.decode("utf-8")), False

    while True:
        line = stream.readline()
        if line == "":
            return None, False
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith("content-length:"):
            length = int(stripped.split(":", 1)[1].strip())
            if length < 0:
                raise ValueError("Negative Content-Length")
            while True:
                hdr = stream.readline()
                if hdr in ("", "\n", "\r\n"):
                    break
            body = stream.read(length)
            if not body:
                return None, True
            return json.loads(body), True

        return json.loads(stripped), False


def serve_mcp_stdio(
    root: Path,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    *,
    extra_ignores: list[str] | None = None,
) -> int:
    """Run blocking stdio MCP loop until EOF."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    out_bin = getattr(out_stream, "buffer", None)
    server = CodeAtlasMCPServer(root, extra_ignores=extra_ignores)

    def write_bytes_or_text(payload_str: str) -> None:
        if out_bin is not None:
            out_bin.write(payload_str.encode("utf-8"))
            out_bin.flush()
        else:
            out_stream.write(payload_str)
            out_stream.flush()

    while True:
        try:
            msg, framed = _read_message(in_stream)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            err_resp = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
            write_bytes_or_text(err_resp + "\n")
            continue

        if msg is None:
            break

        resp = server.handle_message(msg)
        if resp is not None:
            encoded = json.dumps(resp)
            if framed:
                byte_len = len(encoded.encode("utf-8"))
                write_bytes_or_text(f"Content-Length: {byte_len}\r\n\r\n{encoded}")
            else:
                write_bytes_or_text(encoded + "\n")

    return 0
