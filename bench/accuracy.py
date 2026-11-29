"""Measure CodeAtlas call-graph accuracy on a Python project.

* Recall: against calls that really happened while the project's tests ran (bench/trace_calls.py).
  Only calls whose callee name appears at the call site ("syntactic" calls) count; callbacks that a
  framework invokes (registered views, decorators, dunder methods) cannot be seen statically by
  any call-graph tool and are reported separately.
* Precision: every CodeAtlas edge is checked with Jedi (the engine behind IDE "go to
  definition"). An edge is confirmed when Jedi resolves a call site in the caller to the callee,
  contradicted when Jedi resolves every such call site somewhere else, unknown otherwise.

Usage:
    python bench/accuracy.py REPO RUNTIME_EDGES.json [--json out.json] [--misses 25]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from codeatlas.scanner import scan_directory


def classify_call(line: str, name: str) -> str:
    """Syntax of the call site, used to group misses."""
    n = re.escape(name)
    if re.search(rf"\bsuper\(\)\s*\.\s*{n}\s*\(", line):
        return "super().x()"
    if re.search(rf"\b(self|cls)\s*\.\s*{n}\s*\(", line):
        return "self.x()"
    if re.search(rf"\b(self|cls)\s*\.\s*\w+\s*\.\s*{n}\s*\(", line):
        return "self.attr.x()"
    if re.search(rf"[\w\)\]]\s*\.\s*\w+\s*\.\s*{n}\s*\(", line):
        return "a.b.x()"
    if re.search(rf"\b\w+\s*\.\s*{n}\s*\(", line):
        return "obj.x()"
    if re.search(rf"\)\s*\.\s*{n}\s*\(", line):
        return "call().x()"
    if re.search(rf"(?<![\w.]){n}\s*\(", line):
        return "x()"
    return "other"


def build_node_index(graph):
    by_file = defaultdict(list)
    for n in graph.nodes:
        if n.kind != "class":
            by_file[n.file].append(n)
    return by_file


def map_function(by_file, file: str, firstline: int, qualname: str):
    """Match a runtime code object (file, co_firstlineno, co_qualname) to a CodeAtlas node."""
    short = qualname.split(".")[-1]
    best = None
    for n in by_file.get(file, ()):
        # co_firstlineno points at the first decorator; CodeAtlas stores the `def` line.
        if n.name == short and firstline <= n.start_line <= firstline + 12:
            if best is None or n.start_line < best.start_line:
                best = n
    return best


def measure_recall(graph, runtime_rows, root: Path):
    by_file = build_node_index(graph)
    static = {(e.source, e.target) for e in graph.edges}
    sources = {}
    pairs = {}
    for r in runtime_rows:
        a = map_function(by_file, r["caller_file"], r["caller_line"], r["caller"])
        b = map_function(by_file, r["callee_file"], r["callee_line"], r["callee"])
        if not a or not b or a.id == b.id:
            continue
        path = root / r["caller_file"]
        if path not in sources:
            try:
                sources[path] = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                sources[path] = []
        lines = sources[path]
        text = lines[r["call_line"] - 1] if 0 < r["call_line"] <= len(lines) else ""
        kind = classify_call(text, b.name)
        key = (a.id, b.id)
        if key not in pairs or pairs[key]["kind"] == "other":
            pairs[key] = {"kind": kind, "line": text.strip(), "caller": a.id, "callee": b.id}

    syntactic = {k: v for k, v in pairs.items() if v["kind"] != "other"}
    found = {k for k in syntactic if k in static}
    misses = [v for k, v in syntactic.items() if k not in static]
    by_kind_total = Counter(v["kind"] for v in syntactic.values())
    by_kind_found = Counter(syntactic[k]["kind"] for k in found)
    return {
        "runtime_pairs": len(pairs),
        "framework_or_indirect": len(pairs) - len(syntactic),
        "syntactic_pairs": len(syntactic),
        "found": len(found),
        "recall": round(len(found) / max(1, len(syntactic)), 4),
        "by_call_kind": {
            k: {"total": by_kind_total[k], "found": by_kind_found[k],
                "recall": round(by_kind_found[k] / by_kind_total[k], 3)}
            for k in sorted(by_kind_total, key=lambda x: -by_kind_total[x])
        },
        "misses": misses,
    }


def measure_precision(graph, root: Path, limit: int | None = None):
    import jedi

    nodes = {n.id: n for n in graph.nodes}
    static = {(e.source, e.target) for e in graph.edges}
    by_file_line = defaultdict(list)
    for n in graph.nodes:
        by_file_line[n.file].append(n)
    extra_paths = [str(p) for p in (root / "src", root) if p.is_dir()]
    project = jedi.Project(str(root), added_sys_path=extra_paths)
    scripts: dict[str, jedi.Script] = {}
    lines_cache: dict[str, list[str]] = {}
    verdicts = Counter()
    wrong = []
    edges = [e for e in graph.edges if nodes[e.source].language == "python"]
    if limit:
        edges = edges[:limit]
    for e in edges:
        a, b = nodes[e.source], nodes[e.target]
        path = root / a.file
        if a.file not in scripts:
            code = path.read_text(encoding="utf-8")
            scripts[a.file] = jedi.Script(code, path=str(path), project=project)
            lines_cache[a.file] = code.splitlines()
        script, lines = scripts[a.file], lines_cache[a.file]
        pat = re.compile(rf"(?<![\w]){re.escape(b.name)}\s*\(")
        def_line = re.compile(rf"^\s*(async\s+)?def\s+{re.escape(b.name)}\s*\(")
        resolved_any = False
        unresolved_site = False
        confirmed = False
        elsewhere = []
        for ln in range(a.start_line, min(a.end_line, len(lines)) + 1):
            if def_line.match(lines[ln - 1]):
                continue  # the definition of a same-named function, not a call
            for m in pat.finditer(lines[ln - 1]):
                try:
                    defs = script.goto(ln, m.start(), follow_imports=True)
                except Exception:
                    unresolved_site = True
                    continue
                if not any(d.module_path for d in defs):
                    unresolved_site = True
                for d in defs:
                    if d.module_path is None:
                        continue
                    resolved_any = True
                    try:
                        rel = Path(d.module_path).resolve().relative_to(root.resolve()).as_posix()
                    except ValueError:
                        rel = str(d.module_path)
                    if rel == b.file and d.line is not None and (
                        abs(d.line - b.start_line) <= 12 or b.start_line <= d.line <= b.end_line
                    ):  # merged overloads / if-else variants span several `def`s
                        confirmed = True
                    elif d.name == b.name and b.kind == "method" and any(
                        n.name == b.name and abs(n.start_line - (d.line or 0)) <= 12 and (a.id, n.id) in static
                        for n in by_file_line.get(rel, ())
                    ):
                        # Jedi resolved the base-class method, CodeAtlas links both the base and
                        # this override (virtual dispatch): the override edge is a real call path.
                        confirmed = True
                        verdicts["dispatch"] += 1
                    elif rel == a.file and d.line is not None and a.start_line <= d.line <= a.start_line + 12:
                        continue  # Jedi pointed at the caller itself: no information
                    else:
                        elsewhere.append(f"{rel}:{d.line}")
                if confirmed:
                    break
            if confirmed:
                break
        scope = "tests" if "test" in a.file.split("/")[0] or "/tests/" in "/" + a.file else "src"
        verdicts[f"{scope}_edges"] += 1
        if confirmed:
            verdicts["confirmed"] += 1
            verdicts[f"{scope}_confirmed"] += 1
        elif resolved_any and not unresolved_site:
            # Only "wrong" when Jedi resolved every call site of that name to something else.
            verdicts["contradicted"] += 1
            verdicts[f"{scope}_contradicted"] += 1
            wrong.append({"caller": a.id, "callee": b.id, "jedi": sorted(set(elsewhere))[:3]})
        else:
            verdicts["unknown"] += 1
    decided = verdicts["confirmed"] + verdicts["contradicted"]
    return {
        "edges_checked": len(edges),
        **verdicts,
        "precision": round(verdicts["confirmed"] / max(1, decided), 4),
        "wrong": wrong,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("runtime")
    ap.add_argument("--json")
    ap.add_argument("--misses", type=int, default=20)
    ap.add_argument("--precision-limit", type=int, default=None)
    ap.add_argument("--no-precision", action="store_true")
    args = ap.parse_args()
    root = Path(args.repo).resolve()
    graph = scan_directory(root)
    rows = json.loads(Path(args.runtime).read_text(encoding="utf-8"))
    rec = measure_recall(graph, rows, root)
    print(f"Recall: {rec['found']}/{rec['syntactic_pairs']} = {rec['recall']:.1%} of syntactic runtime calls "
          f"({rec['framework_or_indirect']} framework/indirect calls not counted)")
    for kind, v in rec["by_call_kind"].items():
        print(f"  {kind:14s} {v['found']:4d}/{v['total']:<4d} {v['recall']:.0%}")
    if args.misses:
        print("Sample misses:")
        for m in rec["misses"][: args.misses]:
            print(f"  [{m['kind']}] {m['caller'].split('::')[-1]} -> {m['callee']}   | {m['line'][:90]}")
    out = {"recall": rec}
    if not args.no_precision:
        prec = measure_precision(graph, root, args.precision_limit)
        print(f"Precision (Jedi): {prec['confirmed']}/{prec['confirmed'] + prec['contradicted']} = {prec['precision']:.1%} "
              f"({prec['unknown']} unknown of {prec['edges_checked']})")
        for scope in ("src", "tests"):
            c, w, t = prec.get(f"{scope}_confirmed", 0), prec.get(f"{scope}_contradicted", 0), prec.get(f"{scope}_edges", 0)
            print(f"  callers in {scope:5s}: {c} confirmed, {w} contradicted, {t - c - w} unknown of {t}")
        for w in prec["wrong"][: args.misses]:
            print(f"  wrong? {w['caller'].split('::')[-1]} -> {w['callee']}  jedi: {w['jedi']}")
        out["precision"] = prec
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
