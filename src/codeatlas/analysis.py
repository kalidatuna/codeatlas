"""Architectural rules, git blast-radius impact analysis, and graph query helpers."""

from __future__ import annotations

import fnmatch
import io
import json
import re
import subprocess
import tarfile
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import CallEdge, CodeGraph, FileSummary, SymbolNode
from .scanner import scan_directory

try:  # Python 3.11+
    import tomllib as _tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    _tomllib = None


@dataclass(slots=True)
class AtlasRule:
    """Architectural boundary rule forbidding calls between file glob patterns."""

    name: str
    from_pattern: str
    forbid_pattern: str


@dataclass(slots=True)
class AtlasConfig:
    """Configuration loaded from `.codeatlas.toml` and/or CLI overrides."""

    max_cycles: int = 0
    min_health: int = 0
    max_dead_ratio: float | None = None
    rules: list[AtlasRule] = field(default_factory=list)
    scan_ignores: list[str] = field(default_factory=list)


def _strip_toml_value(raw: str) -> Any:
    val = raw.strip()
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    try:
        return int(val)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        pass
    return val


def _strip_toml_comment(line: str) -> str:
    """Drop a trailing `# comment`, but keep `#` inside quoted strings (e.g. "src/#gen/*")."""
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(line):
        if quote:
            if escaped:
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return line[:idx]
    return line


_TOML_STRING_ARRAY_ITEM = re.compile(r"""\s*("(?:[^"\\]|\\.)*"|'[^']*')\s*(?:,|\Z)""")
_TOML_CONTROL_CHARACTER = re.compile(r"[\x00-\x08\x0A-\x1F\x7F]")
_TOML_BASIC_ESCAPE = re.compile(r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)")
_TOML_SIMPLE_ESCAPES = {
    "b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\",
}


def _decode_toml_escape(match: re.Match[str]) -> str:
    """Decode a TOML 1.0 basic-string escape."""
    escape = match[0][1:]
    if escape in _TOML_SIMPLE_ESCAPES:
        return _TOML_SIMPLE_ESCAPES[escape]
    if len(escape) > 1:
        codepoint = int(escape[1:], 16)
        if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
            raise ValueError(f"Invalid Unicode scalar in TOML escape {match[0]!r}")
        return chr(codepoint)
    raise ValueError(f"Invalid TOML escape {match[0]!r}")


def _parse_toml_string_array(value: str) -> list[str]:
    items: list[str] = []
    remaining = value[1:-1].strip()
    while remaining:
        match = _TOML_STRING_ARRAY_ITEM.match(remaining)
        if match is None:
            raise ValueError("Expected a TOML array of strings")
        token = match[1]
        contents = token[1:-1]
        if _TOML_CONTROL_CHARACTER.search(contents):
            raise ValueError("Unescaped control character in TOML string")
        items.append(_TOML_BASIC_ESCAPE.sub(_decode_toml_escape, contents) if token.startswith('"') else contents)
        remaining = remaining[match.end():].lstrip()
    return items


def _parse_toml_fallback(text: str) -> dict[str, Any]:
    """Minimal TOML subset parser for CodeAtlas configuration on Python 3.10."""
    data: dict[str, Any] = {}
    section: dict[str, Any] = data
    lines = iter(text.split("\n"))
    for raw_line in lines:
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line.startswith("[[") and line.endswith("]]"):
            key = line[2:-2].strip()
            lst = data.setdefault(key, [])
            if isinstance(lst, list):
                item: dict[str, Any] = {}
                lst.append(item)
                section = item
            continue
        if line.startswith("[") and line.endswith("]"):
            key = line[1:-1].strip()
            sec = data.setdefault(key, {})
            if isinstance(sec, dict):
                section = sec
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            key, value = k.strip(), v.strip()
            if section is data.get("scan") and key == "ignore" and value.startswith("["):
                while not value.endswith("]"):
                    next_line = next(lines, None)
                    if next_line is None:
                        raise ValueError("Unterminated [scan].ignore array")
                    value += "\n" + _strip_toml_comment(next_line).strip()
                section[key] = _parse_toml_string_array(value)
            else:
                section[key] = _strip_toml_value(value)
    return data


def parse_rule_spec(spec: str) -> AtlasRule:
    """Parse a CLI boundary rule formatted as `FROM_GLOB:FORBID_GLOB`."""
    if ":" not in spec:
        raise ValueError(f"Invalid rule '{spec}'. Expected FROM_GLOB:FORBID_GLOB")
    src, dst = spec.split(":", 1)
    src = src.strip()
    dst = dst.strip()
    if not src or not dst:
        raise ValueError(f"Invalid rule '{spec}'. Both patterns must be non-empty")
    return AtlasRule(name=f"{src} -> {dst}", from_pattern=src, forbid_pattern=dst)


def load_config(
    root: Path,
    config_path: Path | None = None,
    *,
    scan_only: bool = False,
) -> AtlasConfig:
    """Load project config, reading only scan settings when regenerating checks and rules."""
    base_dir = root if root.is_dir() else root.parent
    cfg_file = config_path if config_path is not None else (base_dir / ".codeatlas.toml")
    if config_path is not None and not cfg_file.is_file():
        raise FileNotFoundError(f"Config file not found: {cfg_file}")
    if not cfg_file.is_file():
        return AtlasConfig()

    try:
        raw_text = cfg_file.read_text(encoding="utf-8")
        if _tomllib is not None:
            parsed = _tomllib.loads(raw_text)
        else:
            parsed = _parse_toml_fallback(raw_text)
    except Exception as exc:
        raise ValueError(f"Invalid TOML config in {cfg_file}: {exc}") from exc

    scan = parsed.get("scan", {})
    if not isinstance(scan, dict):
        raise ValueError(f"Invalid [scan] section in {cfg_file}")
    scan_ignores = scan.get("ignore", [])
    if not isinstance(scan_ignores, list) or any(not isinstance(pattern, str) for pattern in scan_ignores):
        raise ValueError(f"Invalid [scan].ignore in {cfg_file}: expected an array of strings")
    if scan_only:
        return AtlasConfig(scan_ignores=scan_ignores)

    chk = parsed.get("check") or {}
    if not isinstance(chk, dict):
        raise ValueError(f"Invalid [check] section in {cfg_file}")

    rules: list[AtlasRule] = []
    raw_rules = parsed.get("rules") or []
    if not isinstance(raw_rules, list):
        raise ValueError(f"Invalid [[rules]] section in {cfg_file}")
    for idx, r in enumerate(raw_rules, start=1):
        if not isinstance(r, dict):
            continue
        src = str(r.get("from", "")).strip()
        dst = str(r.get("forbid", "")).strip()
        if src and dst:
            rules.append(
                AtlasRule(
                    name=str(r.get("name") or f"Rule #{idx}: {src} -> {dst}"),
                    from_pattern=src,
                    forbid_pattern=dst,
                )
            )

    try:
        raw_dead = chk.get("max_dead_ratio")
        return AtlasConfig(
            max_cycles=int(chk.get("max_cycles", 0)),
            min_health=int(chk.get("min_health", 0)),
            max_dead_ratio=float(raw_dead) if raw_dead is not None else None,
            rules=rules,
            scan_ignores=scan_ignores,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid numeric threshold in {cfg_file}: {exc}") from exc


def _strip_dot_slash(path: str) -> str:
    """Remove leading `./` segments without eating dot-directories like `.github/`."""
    while path.startswith("./"):
        path = path[2:]
    return path


def validate_git_ref(git_ref: str) -> str:
    """Reject refs that git could parse as options (e.g. `--output=FILE`) or that are malformed."""
    ref = git_ref.strip()
    if not ref or ref.startswith("-") or any(c in ref for c in "\0\n\r"):
        raise ValueError(f"Invalid git ref: {git_ref!r}")
    return ref


def _match_glob(path: str, pattern: str) -> bool:
    norm_path = _strip_dot_slash(path.replace("\\", "/"))
    norm_pat = _strip_dot_slash(pattern.replace("\\", "/"))
    if norm_pat.endswith("/"):
        norm_pat += "*"
    return fnmatch.fnmatch(norm_path, norm_pat) or fnmatch.fnmatch(f"/{norm_path}", f"/{norm_pat}")


def evaluate_check(graph: CodeGraph, config: AtlasConfig) -> dict[str, Any]:
    """Evaluate architectural gates and boundary rules against a scanned CodeGraph."""
    st = graph.stats()
    violations: list[dict[str, Any]] = []

    if len(graph.cycles) > config.max_cycles:
        for idx, cyc in enumerate(graph.cycles, start=1):
            chain = " -> ".join(c.split("::")[-1] for c in cyc[:6])
            violations.append({
                "kind": "cycle",
                "severity": "error",
                "message": f"Circular dependency #{idx} ({len(cyc)} symbols): {chain}",
                "symbols": cyc,
            })

    if st["health_score"] < config.min_health:
        violations.append({
            "kind": "health",
            "severity": "error",
            "message": f"Health score {st['health_score']}/100 is below minimum {config.min_health}/100",
            "actual": st["health_score"],
            "minimum": config.min_health,
        })

    callable_count = sum(1 for n in graph.nodes if n.kind != "class")
    dead_ratio = (st["unreferenced_count"] / callable_count) if callable_count else 0.0
    if config.max_dead_ratio is not None and dead_ratio > config.max_dead_ratio:
        violations.append({
            "kind": "dead_ratio",
            "severity": "error",
            "message": (
                f"Unreferenced symbol ratio {dead_ratio:.2f} exceeds "
                f"max_dead_ratio {config.max_dead_ratio:.2f}"
            ),
            "actual": round(dead_ratio, 4),
            "maximum": config.max_dead_ratio,
        })

    node_map = {n.id: n for n in graph.nodes}
    for rule in config.rules:
        seen_pairs: set[tuple[str, str]] = set()
        for edge in graph.edges:
            src = node_map.get(edge.source)
            tgt = node_map.get(edge.target)
            if not src or not tgt or src.file == tgt.file:
                continue
            if _match_glob(src.file, rule.from_pattern) and _match_glob(tgt.file, rule.forbid_pattern):
                pair = (src.id, tgt.id)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                violations.append({
                    "kind": "rule",
                    "severity": "error",
                    "rule": rule.name,
                    "source": src.id,
                    "target": tgt.id,
                    "source_file": src.file,
                    "target_file": tgt.file,
                    "line": src.start_line,
                    "message": (
                        f"Rule '{rule.name}': {src.file}:{src.start_line} ({src.name}) "
                        f"calls forbidden target {tgt.file} ({tgt.name})"
                    ),
                })

    return {
        "passed": len(violations) == 0,
        "violation_count": len(violations),
        "violations": violations,
        "stats": st,
        "config": {
            "max_cycles": config.max_cycles,
            "min_health": config.min_health,
            "max_dead_ratio": config.max_dead_ratio,
            "rule_count": len(config.rules),
        },
    }


def _run_git(root: Path, args: list[str]) -> tuple[int, str]:
    target_dir = root if root.is_dir() else root.parent
    try:
        proc = subprocess.run(
            ["git", "-C", str(target_dir), "-c", "core.quotePath=false", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def git_changed_files(root: Path, git_ref: str | None = None) -> tuple[list[str], str]:
    """Detect changed repository files via git diff or working tree status."""
    rc, inside = _run_git(root, ["rev-parse", "--is-inside-work-tree"])
    if rc != 0 or inside.strip() != "true":
        return [], "not-a-git-repo"

    paths: list[str] = []
    seen: set[str] = set()

    def add_lines(raw: str) -> None:
        for line in raw.splitlines():
            p = line.strip().replace("\\", "/")
            if p and p not in seen:
                seen.add(p)
                paths.append(p)

    if git_ref:
        try:
            git_ref = validate_git_ref(git_ref)
        except ValueError:
            return [], "invalid-git-ref"
        rc, out = _run_git(root, ["diff", "--name-only", "--relative", git_ref, "--"])
        if rc == 0:
            add_lines(out)
        return paths, f"git:{git_ref}"

    rc1, out_unstaged = _run_git(root, ["diff", "--name-only", "--relative"])
    rc2, out_staged = _run_git(root, ["diff", "--name-only", "--relative", "--cached"])
    rc3, out_untracked = _run_git(root, ["ls-files", "--others", "--exclude-standard"])
    if rc1 == 0:
        add_lines(out_unstaged)
    if rc2 == 0:
        add_lines(out_staged)
    if rc3 == 0:
        add_lines(out_untracked)

    if paths:
        return paths, "git:working-tree"

    # Fall back to the latest commit when the working tree is clean.
    rc4, out_head = _run_git(root, ["diff", "--name-only", "--relative", "HEAD~1", "HEAD"])
    if rc4 == 0:
        add_lines(out_head)
        return paths, "git:last-commit"

    return paths, "git:clean"


def is_test_path(rel_path: str) -> bool:
    """Heuristic check for test files across Python, JS/TS, Go, Rust, Java, and C++."""
    norm = rel_path.replace("\\", "/").lower()
    parts = norm.split("/")
    fname = parts[-1]
    if any(p in {"tests", "test", "__tests__", "spec", "e2e"} for p in parts[:-1]):
        return True
    return (
        fname.startswith("test_")
        or fname.endswith("_test.py")
        or fname.endswith("_test.go")
        or ".test." in fname
        or ".spec." in fname
    )


def resolve_symbols(graph: CodeGraph, query: str) -> list[SymbolNode]:
    """Resolve a symbol id (`file::name`) or symbol name cleanly."""
    q = query.strip()
    if not q:
        return []
    exact = [n for n in graph.nodes if n.id == q]
    if exact:
        return exact
    by_name = [n for n in graph.nodes if n.name == q]
    if by_name:
        return by_name
    q_lower = q.lower()
    by_ci_name = [n for n in graph.nodes if n.name.lower() == q_lower]
    if by_ci_name:
        return by_ci_name
    return [n for n in graph.nodes if q_lower in n.id.lower()]


def shortest_path(graph: CodeGraph, source_query: str, target_query: str) -> dict[str, Any]:
    """Find shortest directed call chain between two symbols via multi-source BFS."""
    sources = resolve_symbols(graph, source_query)
    targets = resolve_symbols(graph, target_query)
    if not sources:
        return {"found": False, "error": f"Source symbol not found: {source_query}", "path": []}
    if not targets:
        return {"found": False, "error": f"Target symbol not found: {target_query}", "path": []}

    target_ids = {t.id for t in targets}
    node_map = {n.id: n for n in graph.nodes}

    adj: dict[str, list[str]] = defaultdict(list)
    for e in graph.edges:
        adj[e.source].append(e.target)

    queue: deque[list[str]] = deque([[s.id] for s in sources[:10]])
    visited = {s.id for s in sources[:10]}
    while queue:
        path = queue.popleft()
        cur = path[-1]
        if cur in target_ids:
            return {
                "found": True,
                "hops": len(path) - 1,
                "path": [
                    {
                        "id": nid,
                        "name": node_map[nid].name,
                        "file": node_map[nid].file,
                        "line": node_map[nid].start_line,
                    }
                    for nid in path
                    if nid in node_map
                ],
            }
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                queue.append([*path, nxt])

    return {"found": False, "hops": None, "path": []}


def _match_changed_files(graph: CodeGraph, candidates: list[str]) -> list[str]:
    known = [f.path for f in graph.files]
    known_set = set(known)
    matched: list[str] = []
    seen: set[str] = set()
    root_path = Path(graph.root)

    for raw in candidates:
        norm = raw.strip().replace("\\", "/")
        if not norm:
            continue
        p = Path(raw)
        if p.is_absolute():
            try:
                norm = p.resolve().relative_to(root_path.resolve()).as_posix()
            except ValueError:
                pass
        norm = _strip_dot_slash(norm)
        if norm in known_set:
            if norm not in seen:
                seen.add(norm)
                matched.append(norm)
            continue
        # Allow partial path or directory prefix match when unique/useful.
        for k in known:
            if (k == norm or k.startswith(f"{norm.rstrip('/')}/") or k.endswith(f"/{norm}")) and k not in seen:
                seen.add(k)
                matched.append(k)
    return matched


def compute_impact(
    graph: CodeGraph,
    *,
    changed_files: list[str] | None = None,
    symbol_queries: list[str] | None = None,
    git_ref: str | None = None,
    use_git: bool = True,
    max_depth: int = 8,
) -> dict[str, Any]:
    """Compute reverse-caller blast radius for changed files, symbols, or git diff."""
    source_label = "explicit"
    raw_files = list(changed_files or [])
    if not raw_files and not symbol_queries and use_git:
        raw_files, source_label = git_changed_files(Path(graph.root), git_ref=git_ref)
    elif git_ref and use_git:
        raw_files, source_label = git_changed_files(Path(graph.root), git_ref=git_ref)

    matched_files = _match_changed_files(graph, raw_files)
    matched_file_set = set(matched_files)

    seed_nodes: dict[str, SymbolNode] = {}
    for node in graph.nodes:
        if node.file in matched_file_set:
            seed_nodes[node.id] = node

    if symbol_queries:
        for q in symbol_queries:
            for node in resolve_symbols(graph, q):
                seed_nodes[node.id] = node
                matched_file_set.add(node.file)

    matched_files = sorted(matched_file_set)
    node_map = {n.id: n for n in graph.nodes}

    callers_map: dict[str, list[str]] = defaultdict(list)
    for edge in graph.edges:
        if edge.source != edge.target:
            callers_map[edge.target].append(edge.source)

    visited_hop: dict[str, int] = {nid: 0 for nid in seed_nodes}
    via_map: dict[str, str] = {}
    queue: deque[str] = deque(seed_nodes.keys())

    while queue:
        cur = queue.popleft()
        cur_hop = visited_hop[cur]
        if cur_hop >= max_depth:
            continue
        for caller_id in callers_map.get(cur, ()):
            if caller_id not in visited_hop:
                visited_hop[caller_id] = cur_hop + 1
                via_map[caller_id] = cur
                queue.append(caller_id)

    impacted_symbols: list[dict[str, Any]] = []
    affected_entrypoints: list[dict[str, Any]] = []
    affected_tests: list[dict[str, Any]] = []
    impacted_files_set = set(matched_files)

    for nid, hop in visited_hop.items():
        node = node_map.get(nid)
        if not node:
            continue
        impacted_files_set.add(node.file)
        entry = {
            "id": node.id,
            "name": node.name,
            "file": node.file,
            "kind": node.kind,
            "language": node.language,
            "start_line": node.start_line,
            "hop": hop,
            "fan_in": node.fan_in,
            "fan_out": node.fan_out,
            "via": via_map.get(nid),
        }
        if hop > 0:
            impacted_symbols.append(entry)

        is_test = is_test_path(node.file) or node.name.startswith("test_")
        if is_test and node.kind != "class":
            affected_tests.append(entry)
        elif node.kind != "class" and node.fan_in == 0:
            affected_entrypoints.append(entry)

    impacted_symbols.sort(key=lambda item: (item["hop"], -item["fan_in"], item["id"]))
    risk = assess_risk(
        changed_symbols=len(seed_nodes),
        impacted_symbols=len(impacted_symbols),
        impacted_files=len(impacted_files_set),
        entrypoints=len(affected_entrypoints),
        tests=len(affected_tests),
        max_changed_fan_in=max((n.fan_in for n in seed_nodes.values()), default=0),
        max_changed_complexity=max((n.complexity for n in seed_nodes.values()), default=0),
    )
    affected_entrypoints.sort(key=lambda item: (item["hop"], item["id"]))
    affected_tests.sort(key=lambda item: (item["hop"], item["id"]))

    return {
        "source": source_label,
        "changed_files": matched_files,
        "changed_symbols": [
            {
                "id": n.id,
                "name": n.name,
                "file": n.file,
                "kind": n.kind,
                "language": n.language,
                "start_line": n.start_line,
            }
            for n in sorted(seed_nodes.values(), key=lambda x: x.id)
        ],
        "impacted_symbols": impacted_symbols,
        "impacted_files": sorted(impacted_files_set),
        "affected_entrypoints": affected_entrypoints,
        "affected_tests": affected_tests,
        "risk": risk,
        "summary": {
            "changed_file_count": len(matched_files),
            "changed_symbol_count": len(seed_nodes),
            "impacted_symbol_count": len(impacted_symbols),
            "impacted_file_count": len(impacted_files_set),
            "entrypoint_count": len(affected_entrypoints),
            "test_count": len(affected_tests),
            "max_depth": max_depth,
        },
    }


def assess_risk(
    changed_symbols: int,
    impacted_symbols: int,
    impacted_files: int,
    entrypoints: int,
    tests: int,
    max_changed_fan_in: int,
    max_changed_complexity: int = 0,
) -> dict[str, Any]:
    """Summarise how risky a change is from its blast radius (LOW / MEDIUM / HIGH / CRITICAL).

    Deliberately simple and explainable: every point comes with a human-readable reason.
    """
    score = 0
    reasons: list[str] = []
    if impacted_symbols >= 50:
        score += 3
        reasons.append(f"{impacted_symbols} upstream callers are affected")
    elif impacted_symbols >= 15:
        score += 2
        reasons.append(f"{impacted_symbols} upstream callers are affected")
    elif impacted_symbols >= 4:
        score += 1
        reasons.append(f"{impacted_symbols} upstream callers are affected")
    if impacted_files >= 15:
        score += 2
        reasons.append(f"the change reaches {impacted_files} files")
    elif impacted_files >= 6:
        score += 1
        reasons.append(f"the change reaches {impacted_files} files")
    if entrypoints >= 5:
        score += 2
        reasons.append(f"{entrypoints} entrypoints (handlers, commands, public API) depend on it")
    elif entrypoints >= 1:
        score += 1
        reasons.append(f"{entrypoints} entrypoint(s) depend on it")
    if max_changed_fan_in >= 20:
        score += 2
        reasons.append(f"a changed symbol is a hub called from {max_changed_fan_in} places")
    elif max_changed_fan_in >= 8:
        score += 1
        reasons.append(f"a changed symbol is called from {max_changed_fan_in} places")
    if max_changed_complexity >= 20:
        score += 2
        reasons.append(f"a changed function is very complex (cyclomatic complexity {max_changed_complexity})")
    elif max_changed_complexity >= 10:
        score += 1
        reasons.append(f"a changed function is complex (cyclomatic complexity {max_changed_complexity})")
    if changed_symbols and tests == 0:
        score += 2
        reasons.append("no test reaches the changed code")
    level = "LOW" if score <= 1 else "MEDIUM" if score <= 3 else "HIGH" if score <= 6 else "CRITICAL"
    if not changed_symbols:
        level, reasons = "NONE", ["no analysed symbols changed"]
    return {"level": level, "score": score, "reasons": reasons}


def pytest_node_ids(impact: dict[str, Any], graph: CodeGraph) -> list[str]:
    """Affected tests as pytest node IDs (`tests/test_x.py::TestCls::test_y`) for
    `pytest $(codeatlas impact --diff origin/main --format pytest)`."""
    nodes = {n.id: n for n in graph.nodes}
    ids: list[str] = []
    seen: set[str] = set()
    for t in impact.get("affected_tests", []):
        n = nodes.get(t["id"])
        if n is None or n.language != "python" or not n.name.startswith("test"):
            continue
        qual = n.id.split("::", 1)[1]
        parts = qual.split(".")
        if len(parts) > 2:
            continue  # nested helper inside a test, not collectable
        node_id = f"{n.file}::{'::'.join(parts)}"
        if node_id not in seen:
            seen.add(node_id)
            ids.append(node_id)
    return ids


def untested_hotspots(graph: CodeGraph, min_fan_in: int = 5, top: int = 15) -> list[dict[str, Any]]:
    """Test gaps: heavily used production functions that no test reaches through the call graph."""
    adj: dict[str, list[str]] = defaultdict(list)
    for e in graph.edges:
        adj[e.source].append(e.target)
    tests = [n.id for n in graph.nodes if is_test_path(n.file) or n.name.startswith("test_")]
    if not tests:
        return []
    reached: set[str] = set(tests)
    queue = deque(tests)
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, ()):
            if nxt not in reached:
                reached.add(nxt)
                queue.append(nxt)
    gaps = [
        n for n in graph.nodes
        if n.kind != "class" and n.fan_in >= min_fan_in and n.id not in reached and not is_test_path(n.file)
    ]
    gaps.sort(key=lambda n: (-n.fan_in, -n.complexity))
    return [
        {"id": n.id, "name": n.name, "file": n.file, "line": n.start_line, "fan_in": n.fan_in, "complexity": n.complexity}
        for n in gaps[:top]
    ]


def bridge_symbols(graph: CodeGraph, top: int = 10, max_sources: int = 400) -> list[dict[str, Any]]:
    """Chokepoints: symbols that lie on the most shortest call paths (betweenness centrality,
    Brandes' algorithm; sampled sources on big graphs). Breaking or changing these cuts the
    architecture in two, even when their own fan-in is modest."""
    adj: dict[str, list[str]] = defaultdict(list)
    for e in graph.edges:
        if e.source != e.target:
            adj[e.source].append(e.target)
    ids = [n.id for n in graph.nodes if n.kind != "class"]
    if not ids:
        return []
    sources = ids if len(ids) <= max_sources else [ids[i] for i in range(0, len(ids), max(1, len(ids) // max_sources))]
    score: dict[str, float] = defaultdict(float)
    for s in sources:
        stack: list[str] = []
        preds: dict[str, list[str]] = defaultdict(list)
        sigma: dict[str, int] = defaultdict(int)
        dist: dict[str, int] = {s: 0}
        sigma[s] = 1
        queue = deque([s])
        while queue:
            v = queue.popleft()
            stack.append(v)
            for w in adj.get(v, ()):
                if w not in dist:
                    dist[w] = dist[v] + 1
                    queue.append(w)
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    preds[w].append(v)
        delta: dict[str, float] = defaultdict(float)
        while stack:
            w = stack.pop()
            for v in preds[w]:
                delta[v] += sigma[v] / sigma[w] * (1 + delta[w])
            if w != s:
                score[w] += delta[w]
    nodes = {n.id: n for n in graph.nodes}
    scale = len(ids) / len(sources)
    ranked = sorted(score.items(), key=lambda kv: -kv[1])[:top]
    return [
        {"id": nid, "name": nodes[nid].name, "file": nodes[nid].file, "line": nodes[nid].start_line,
         "betweenness": round(val * scale, 1), "fan_in": nodes[nid].fan_in, "fan_out": nodes[nid].fan_out}
        for nid, val in ranked if val > 0
    ]


def format_impact_markdown(impact: dict[str, Any]) -> str:
    """Format blast-radius analysis for PR comments or Markdown summaries."""
    s = impact["summary"]
    lines = [
        "### CodeAtlas Change Impact (Blast Radius)",
        "",
        f"- **Risk:** **{impact['risk']['level']}**"
        + (f" ({'; '.join(impact['risk']['reasons'])})" if impact.get("risk", {}).get("reasons") else ""),
        f"- **Source:** `{impact['source']}`",
        f"- **Changed Files:** {s['changed_file_count']} | **Direct Symbols:** {s['changed_symbol_count']} | "
        f"**Upstream Impacted Symbols:** {s['impacted_symbol_count']} | **Entrypoints Affected:** {s['entrypoint_count']} | "
        f"**Tests Reaching Changes:** {s['test_count']}",
    ]
    if impact["affected_entrypoints"]:
        lines.extend(["", "#### Affected Entrypoints"])
        for ep in impact["affected_entrypoints"][:12]:
            lines.append(f"- `{ep['name']}` (`{ep['file']}:{ep['start_line']}`, hop {ep['hop']})")
    if impact["impacted_symbols"]:
        lines.extend(["", "#### Upstream Callers"])
        for sym in impact["impacted_symbols"][:20]:
            lines.append(f"- [hop {sym['hop']}] `{sym['name']}` (`{sym['file']}:{sym['start_line']}`)")
    if impact["affected_tests"]:
        lines.extend(["", "#### Related Tests"])
        for t in impact["affected_tests"][:15]:
            lines.append(f"- `{t['name']}` (`{t['file']}`)")
    return "\n".join(lines)


def format_impact_text(impact: dict[str, Any]) -> str:
    """Format blast-radius analysis cleanly for terminal output."""
    s = impact["summary"]
    lines = [
        f"CodeAtlas Impact ({impact['source']})",
        "-" * 60,
        f"Risk: {impact['risk']['level']}" + (f"  ({'; '.join(impact['risk']['reasons'])})" if impact['risk']['reasons'] else ""),
        (
            f"Changed Files: {s['changed_file_count']}  |  Direct Symbols: {s['changed_symbol_count']}  |  "
            f"Upstream Callers: {s['impacted_symbol_count']}  |  Entrypoints: {s['entrypoint_count']}  |  "
            f"Tests: {s['test_count']}"
        ),
    ]
    if impact["changed_files"]:
        lines.append("\nChanged Files:")
        for f in impact["changed_files"][:15]:
            lines.append(f"  * {f}")
    if impact["affected_entrypoints"]:
        lines.append("\nAffected Entrypoints:")
        for ep in impact["affected_entrypoints"][:12]:
            lines.append(f"  - {ep['name']} ({ep['file']}:{ep['start_line']}) [hop {ep['hop']}]")
    if impact["impacted_symbols"]:
        lines.append("\nUpstream Blast Radius:")
        for sym in impact["impacted_symbols"][:20]:
            via = f" via {sym['via'].split('::')[-1]}" if sym.get("via") else ""
            lines.append(f"  - [hop {sym['hop']}] {sym['name']} ({sym['file']}:{sym['start_line']}){via}")
    if impact["affected_tests"]:
        lines.append("\nTests Reaching Changed Code:")
        for t in impact["affected_tests"][:15]:
            lines.append(f"  - {t['name']} ({t['file']})")
    return "\n".join(lines)


def format_check_text(result: dict[str, Any]) -> str:
    """Format architectural gate check report for terminal/CI output."""
    st = result["stats"]
    status = "PASSED" if result["passed"] else "FAILED"
    lines = [
        f"CodeAtlas Check: {status}",
        "-" * 60,
        (
            f"Files: {st['total_files']}  |  Symbols: {st['total_symbols']}  |  "
            f"Cycles: {st['cycle_count']}  |  Health: {st['health_score']}/100  |  "
            f"Violations: {result['violation_count']}"
        ),
    ]
    if result["violations"]:
        lines.append("\nViolations:")
        for v in result["violations"]:
            lines.append(f"  [x] {v['message']}")
    return "\n".join(lines)


def dump_json(payload: Any) -> str:
    return json.dumps(payload, indent=2)


def load_graph_from_json(json_path: Path) -> CodeGraph:
    """Reconstruct a CodeGraph from a previously exported CodeAtlas JSON snapshot."""
    if not json_path.is_file():
        raise FileNotFoundError(f"Baseline JSON not found: {json_path}")
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        nodes = [
            SymbolNode(
                id=n["id"],
                name=n["name"],
                kind=n["kind"],
                file=n["file"],
                language=n["language"],
                start_line=int(n.get("start_line", 1)),
                end_line=int(n.get("end_line", 1)),
                docstring=str(n.get("docstring", "")),
                parent=n.get("parent"),
                fan_in=int(n.get("fan_in", 0)),
                fan_out=int(n.get("fan_out", 0)),
                ref_count=int(n.get("ref_count", 0)),
                complexity=int(n.get("complexity", 0)),
            )
            for n in raw.get("nodes", [])
        ]
        edges = [
            CallEdge(
                source=e["source"],
                target=e["target"],
                call_count=int(e.get("call_count", 1)),
            )
            for e in raw.get("edges", [])
        ]
        file_edges = [
            CallEdge(
                source=e["source"],
                target=e["target"],
                call_count=int(e.get("call_count", 1)),
            )
            for e in raw.get("file_edges", [])
        ]
        files = [
            FileSummary(
                path=f["path"],
                language=f["language"],
                lines=int(f.get("lines", 0)),
                symbol_count=int(f.get("symbol_count", 0)),
            )
            for f in raw.get("files", [])
        ]
        cycles = [list(c) for c in raw.get("cycles", [])]
        return CodeGraph(
            root=str(raw.get("root", str(json_path.parent))),
            nodes=nodes,
            edges=edges,
            file_edges=file_edges,
            files=files,
            cycles=cycles,
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid CodeAtlas JSON baseline {json_path}: {exc}") from exc


def scan_git_ref(root: Path, git_ref: str, *, extra_ignores: list[str] | None = None) -> CodeGraph:
    """Export a git ref via `git archive` into a temp directory and scan it without touching the worktree."""
    target_dir = root if root.is_dir() else root.parent
    git_ref = validate_git_ref(git_ref)
    try:
        proc = subprocess.run(
            ["git", "-C", str(target_dir), "archive", "--format=tar", git_ref, "--", "."],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Failed to run git archive for '{git_ref}': {exc}") from exc

    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"Could not archive git ref '{git_ref}': {err_msg or 'unknown git error'}")

    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td).resolve()
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                dest = (tmp_root / member.name).resolve()
                try:
                    dest.relative_to(tmp_root)
                except ValueError:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    dest.write_bytes(extracted.read())
        return scan_directory(tmp_root, extra_ignores=extra_ignores)


def compare_graphs(
    base: CodeGraph,
    head: CodeGraph,
    *,
    config: AtlasConfig | None = None,
    base_label: str = "base",
) -> dict[str, Any]:
    """Compare two CodeGraphs to isolate newly introduced cycles, rule violations, and deltas."""
    base_stats = base.stats()
    head_stats = head.stats()

    base_cycle_sets = {frozenset(c) for c in base.cycles}
    head_cycle_sets = {frozenset(c) for c in head.cycles}
    new_cycles = [c for c in head.cycles if frozenset(c) not in base_cycle_sets]
    resolved_cycles = [c for c in base.cycles if frozenset(c) not in head_cycle_sets]

    base_node_ids = {n.id for n in base.nodes}
    head_node_ids = {n.id for n in head.nodes}
    added_symbols = sorted(head_node_ids - base_node_ids)
    removed_symbols = sorted(base_node_ids - head_node_ids)

    base_edge_pairs = {(e.source, e.target) for e in base.edges}
    head_edge_pairs = {(e.source, e.target) for e in head.edges}
    added_edges = len(head_edge_pairs - base_edge_pairs)
    removed_edges = len(base_edge_pairs - head_edge_pairs)

    new_rule_violations: list[dict[str, Any]] = []
    if config and config.rules:
        base_chk = evaluate_check(base, AtlasConfig(max_cycles=10**9, min_health=0, rules=config.rules))
        head_chk = evaluate_check(head, AtlasConfig(max_cycles=10**9, min_health=0, rules=config.rules))
        base_rule_keys = {
            (v.get("rule"), v.get("source"), v.get("target"))
            for v in base_chk["violations"]
            if v.get("kind") == "rule"
        }
        for v in head_chk["violations"]:
            if v.get("kind") == "rule":
                key = (v.get("rule"), v.get("source"), v.get("target"))
                if key not in base_rule_keys:
                    new_rule_violations.append(v)

    return {
        "base": base_label,
        "base_stats": base_stats,
        "head_stats": head_stats,
        "health_delta": head_stats["health_score"] - base_stats["health_score"],
        "new_cycles": new_cycles,
        "resolved_cycles": resolved_cycles,
        "new_rule_violations": new_rule_violations,
        "added_symbols_count": len(added_symbols),
        "removed_symbols_count": len(removed_symbols),
        "added_symbols": added_symbols[:30],
        "removed_symbols": removed_symbols[:30],
        "added_edges_count": added_edges,
        "removed_edges_count": removed_edges,
    }


def evaluate_baseline_check(
    base: CodeGraph,
    head: CodeGraph,
    config: AtlasConfig,
    base_label: str = "base",
) -> dict[str, Any]:
    """Fail only on newly introduced cycles, new boundary violations, or health regression."""
    diff = compare_graphs(base, head, config=config, base_label=base_label)
    violations: list[dict[str, Any]] = []

    if len(diff["new_cycles"]) > config.max_cycles:
        for idx, cyc in enumerate(diff["new_cycles"], start=1):
            chain = " -> ".join(c.split("::")[-1] for c in cyc[:6])
            violations.append({
                "kind": "new_cycle",
                "severity": "error",
                "message": f"New circular dependency #{idx} ({len(cyc)} symbols): {chain}",
                "symbols": cyc,
            })

    violations.extend(diff["new_rule_violations"])

    head_health = diff["head_stats"]["health_score"]
    if config.min_health > 0 and head_health < config.min_health and diff["health_delta"] < 0:
        violations.append({
            "kind": "health_regression",
            "severity": "error",
            "message": (
                f"Health score regressed by {diff['health_delta']} to {head_health}/100 "
                f"(below minimum {config.min_health}/100)"
            ),
        })

    return {
        "passed": len(violations) == 0,
        "mode": "baseline",
        "base": base_label,
        "violation_count": len(violations),
        "violations": violations,
        "stats": diff["head_stats"],
        "diff": diff,
    }


def format_diff_text(diff: dict[str, Any]) -> str:
    """Format architectural diff cleanly for terminal output."""
    bs = diff["base_stats"]
    hs = diff["head_stats"]
    delta = diff["health_delta"]
    sign = "+" if delta > 0 else ""
    lines = [
        f"CodeAtlas Architecture Diff (vs {diff['base']})",
        "-" * 60,
        (
            f"Health: {bs['health_score']} -> {hs['health_score']}/100 ({sign}{delta})  |  "
            f"Symbols: +{diff['added_symbols_count']} / -{diff['removed_symbols_count']}  |  "
            f"Edges: +{diff['added_edges_count']} / -{diff['removed_edges_count']}"
        ),
        (
            f"New Cycles: {len(diff['new_cycles'])}  |  Resolved Cycles: {len(diff['resolved_cycles'])}  |  "
            f"New Rule Violations: {len(diff['new_rule_violations'])}"
        ),
    ]
    if diff["new_cycles"]:
        lines.append("\nNew Circular Dependencies:")
        for idx, cyc in enumerate(diff["new_cycles"], start=1):
            chain = " <-> ".join(c.split("::")[-1] for c in cyc[:6])
            lines.append(f"  [x] #{idx}: {chain}")
    if diff["new_rule_violations"]:
        lines.append("\nNew Boundary Rule Violations:")
        for v in diff["new_rule_violations"]:
            lines.append(f"  [x] {v['message']}")
    return "\n".join(lines)


def format_diff_markdown(diff: dict[str, Any], impact: dict[str, Any] | None = None) -> str:
    """Format a ready-to-post GitHub PR comment summarizing architectural diff and blast radius."""
    bs = diff["base_stats"]
    hs = diff["head_stats"]
    delta = diff["health_delta"]
    sign = "+" if delta > 0 else ""
    lines = [
        "<!-- codeatlas-pr-comment -->",
        "## CodeAtlas Architecture Report",
        "",
        f"Compared against `{diff['base']}`:",
        "",
        "| Metric | Base | Head | Delta |",
        "|---|---:|---:|---:|",
        f"| **Health Score** | {bs['health_score']}/100 | {hs['health_score']}/100 | `{sign}{delta}` |",
        f"| **Files** | {bs['total_files']} | {hs['total_files']} | `{hs['total_files'] - bs['total_files']:+d}` |",
        f"| **Symbols** | {bs['total_symbols']} | {hs['total_symbols']} | `+{diff['added_symbols_count']} / -{diff['removed_symbols_count']}` |",
        f"| **Call Edges** | {bs['total_edges']} | {hs['total_edges']} | `+{diff['added_edges_count']} / -{diff['removed_edges_count']}` |",
        f"| **Cycles** | {bs['cycle_count']} | {hs['cycle_count']} | `+{len(diff['new_cycles'])} / -{len(diff['resolved_cycles'])}` |",
    ]
    if diff["new_cycles"]:
        lines.extend(["", "### New Circular Dependencies"])
        for idx, cyc in enumerate(diff["new_cycles"][:10], start=1):
            chain = " ↔ ".join(f"`{c.split('::')[-1]}`" for c in cyc[:6])
            lines.append(f"{idx}. {chain}")
    if diff["new_rule_violations"]:
        lines.extend(["", "### New Architectural Rule Violations"])
        for v in diff["new_rule_violations"][:15]:
            lines.append(f"- {v['message']}")
    if impact:
        lines.extend(["", format_impact_markdown(impact)])
    return "\n".join(lines)
