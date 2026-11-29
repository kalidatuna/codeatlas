"""Directory scanner, call-edge resolver, and graph analytics."""

from __future__ import annotations

import fnmatch
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from .analyzers import EXTENSION_LANGUAGE, analyze_file, has_treesitter
from .analyzers.base import ParsedFile
from .models import CallEdge, CodeGraph, FileSummary, SymbolNode

DEFAULT_IGNORE_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".svelte-kit",
    ".next",
    "coverage",
    "target",
})

# Very generic method/function names that cause false cross-file edges when unresolved.
_AMBIGUOUS_GLOBAL_NAMES = frozenset({
    "get", "set", "add", "remove", "delete", "update", "create", "read",
    "write", "open", "close", "run", "start", "stop", "init", "main",
    "append", "extend", "pop", "keys", "values", "items", "format",
    "join", "split", "strip", "replace", "find", "filter", "map", "reduce",
    "sort", "copy", "clear", "len", "str", "int", "float", "list", "dict",
    "print", "log", "info", "debug", "warn", "error", "parse", "render",
    "then", "catch", "finally", "resolve", "reject", "push", "slice", "splice",
    "shift", "unshift", "includes", "indexOf", "toString", "valueOf",
    "unwrap", "expect", "clone", "default", "new", "from", "into", "ok",
    "err", "some", "none", "collect", "iter", "next", "is_empty", "String", "Error",
    "setdefault", "count", "index", "insert", "encode", "decode", "lower", "upper", "exists",
    "send", "emit", "wait", "cancel", "result", "submit", "fetchone", "fetchall", "commit",
    "rollback", "json",
})


_TEST_DIR_PARTS = frozenset({"tests", "test", "__tests__", "spec", "e2e", "testing"})


def _looks_like_test(path: str) -> bool:
    parts = path.replace("\\", "/").lower().split("/")
    name = parts[-1]
    return (
        any(p in _TEST_DIR_PARTS for p in parts[:-1])
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or ".test." in name
        or ".spec." in name
    )


def _compile_ignore_patterns(patterns: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(fnmatch.translate(pat)) for pat in patterns]


def _load_gitignore(root: Path) -> list[str]:
    """Load simple non-comment patterns from .gitignore if present."""
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return []
    patterns: list[str] = []
    try:
        for raw in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            cleaned = line.strip("/")
            if cleaned:
                patterns.append(cleaned)
    except OSError:
        return []
    return patterns


def _is_virtualenv(dir_path: Path) -> bool:
    """Detect Python virtual environments regardless of their folder name (`.venv311`, `py-env`, ...)."""
    return (dir_path / "pyvenv.cfg").is_file()


def _is_ignored(rel_posix: str, name: str, compiled_patterns: list[re.Pattern[str]]) -> bool:
    if name in DEFAULT_IGNORE_DIRS:
        return True
    if name.endswith((".min.js", ".min.mjs", ".bundle.js")):
        return True
    for pat in compiled_patterns:
        if pat.match(name) or pat.match(rel_posix):
            return True
    return False


def _find_cycles(nodes: list[SymbolNode], edges: list[CallEdge], limit: int | None = None) -> list[list[str]]:
    """Find strongly connected components of size >= 2 using iterative Tarjan's algorithm."""
    adj: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        if e.source != e.target:
            adj[e.source].append(e.target)

    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    tarjan_stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    for root_node in nodes:
        if root_node.id in indices:
            continue
        if limit is not None and len(sccs) >= limit:
            break

        # Call stack entries: [node_id, neighbor_iterator_index]
        call_stack: list[list] = [[root_node.id, 0]]
        indices[root_node.id] = index_counter
        lowlink[root_node.id] = index_counter
        index_counter += 1
        tarjan_stack.append(root_node.id)
        on_stack.add(root_node.id)

        while call_stack:
            v, nb_idx = call_stack[-1]
            neighbors = adj.get(v, ())
            if nb_idx < len(neighbors):
                call_stack[-1][1] = nb_idx + 1
                w = neighbors[nb_idx]
                if w not in indices:
                    indices[w] = index_counter
                    lowlink[w] = index_counter
                    index_counter += 1
                    tarjan_stack.append(w)
                    on_stack.add(w)
                    call_stack.append([w, 0])
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]

                if lowlink[v] == indices[v]:
                    component: list[str] = []
                    while True:
                        w = tarjan_stack.pop()
                        on_stack.remove(w)
                        component.append(w)
                        if w == v:
                            break
                    if len(component) >= 2:
                        sccs.append(list(reversed(component)))
                        if limit is not None and len(sccs) >= limit:
                            return sccs

    return sccs if limit is None else sccs[:limit]


def _build_import_paths(imports: list[str]) -> list[list[str]]:
    return [
        [p for p in imp.replace("\\", "/").replace(".", "/").split("/") if p]
        for imp in imports
    ]


def _resolve_target(
    callee_name: str,
    caller_node: SymbolNode | None,
    caller_file: str,
    caller_import_paths: list[list[str]],
    by_file_and_name: dict[tuple[str, str], list[SymbolNode]],
    by_name: dict[str, list[SymbolNode]],
    file_meta: dict[str, tuple[str, str, set[str]]],
    kinds: frozenset[str] | None = None,
    global_fallback: bool = True,
    strict_imports: bool = False,
) -> SymbolNode | None:
    """Resolve a raw or class-qualified (`Owner.method`) callee name to a SymbolNode.

    `kinds` restricts unqualified fallback matches: a bare `name()` call cannot invoke a
    method, and `obj.name()` cannot invoke a plain function. With `global_fallback=False`
    a name is only matched in the same file or an imported file, never as "the only symbol
    with this name in the repo" (an untyped `session.post()` is usually a library call).
    """
    if "." in callee_name:
        owner, meth = callee_name.rsplit(".", 1)
        owner_matches = [c for c in by_name.get(meth, ()) if c.parent == owner]
        if owner_matches:
            for c in owner_matches:
                if c.file == caller_file:
                    return c
            if caller_import_paths:
                best_score = 0
                best_candidate: SymbolNode | None = None
                for c in owner_matches:
                    stem, parent_dir, c_parts = file_meta[c.file]
                    for parts in caller_import_paths:
                        if not parts:
                            continue
                        if stem in parts:
                            score = sum(1 for p in parts if p in c_parts) + 1
                            if score > best_score:
                                best_score = score
                                best_candidate = c
                        elif parent_dir and parent_dir == parts[-1]:
                            score = sum(1 for p in parts if p in c_parts)
                            if score > best_score:
                                best_score = score
                                best_candidate = c
                if best_candidate is not None:
                    return best_candidate
            if len(owner_matches) == 1:
                return owner_matches[0]
        elif kinds is not None and not any(c.kind == "class" for c in by_name.get(owner, ())):
            # Typed receiver whose class is not in this repo (Path, Session, list...): external call.
            return None
        callee_name = meth

    # 1. Same-file symbol (prefer same-class method if caller is inside a class)
    local_matches = by_file_and_name.get((caller_file, callee_name))
    if local_matches and kinds is not None:
        local_matches = [m for m in local_matches if m.kind in kinds]
    if local_matches:
        if caller_node:
            # A nested helper defined inside the caller shadows same-named helpers elsewhere.
            for m in local_matches:
                if m.id.startswith(caller_node.id + "."):
                    return m
        if caller_node and caller_node.parent:
            for m in local_matches:
                if m.parent == caller_node.parent:
                    return m
        return local_matches[0]

    candidates = by_name.get(callee_name)
    if candidates and kinds is not None:
        candidates = [c for c in candidates if c.kind in kinds]
    if not candidates:
        return None
    strict = strict_imports or not global_fallback
    if strict and callee_name in _AMBIGUOUS_GLOBAL_NAMES:
        return None  # `client.get()`, `d.pop()`: far more likely dict/HTTP/library calls

    # 2. Imported module/file/package hint match (scored by matching path segments).
    # In strict mode only an explicitly imported module counts, not "any file in an
    # imported package" (`import flask` must not bind `x.get()` to flask/ctx.py).
    if caller_import_paths:
        best_score = 0
        best_candidate: SymbolNode | None = None
        for c in candidates:
            stem, parent_dir, c_parts = file_meta[c.file]
            for parts in caller_import_paths:
                if not parts:
                    continue
                if stem in parts:
                    score = sum(1 for p in parts if p in c_parts) + 1
                    if score > best_score:
                        best_score = score
                        best_candidate = c
                elif not strict and parent_dir and parent_dir == parts[-1]:
                    score = sum(1 for p in parts if p in c_parts)
                    if score > best_score:
                        best_score = score
                        best_candidate = c
        if best_candidate is not None:
            return best_candidate

    # 3. Unique symbol in codebase (skip overly generic names)
    if callee_name in _AMBIGUOUS_GLOBAL_NAMES:
        return None
    if strict:
        # Untyped receivers (`app.app_context()`, `current_app.json.dumps()`): accept the only
        # project method with that name, ignoring test fakes (`FakeSession.post`) that would
        # otherwise capture library calls.
        real = [c for c in candidates if not _looks_like_test(c.file)]
        if len(real) == 1 and (global_fallback or len(callee_name) >= 6 or "_" in callee_name):
            return real[0]
        return None
    if global_fallback and len(candidates) == 1:
        return candidates[0]

    return None


_BARE_KINDS = frozenset({"function", "class"})
_MEMBER_KINDS = frozenset({"method"})


def _resolve_module_member(
    module: str,
    name: str,
    caller_import_paths: list[list[str]],
    by_name: dict[str, list[SymbolNode]],
    file_meta: dict[str, tuple[str, str, set[str]]],
) -> SymbolNode | None:
    """Resolve `module.name` to a top-level function/class defined in a file called `module`."""
    cands = [
        c
        for c in by_name.get(name, ())
        if c.parent is None and c.kind in _BARE_KINDS and file_meta[c.file][0] == module
    ]
    if not cands:
        # Package re-exports: `flask.make_response` is defined in flask/helpers.py and
        # re-exported from flask/__init__.py. Accept a unique top-level match inside the package.
        in_pkg = [
            c
            for c in by_name.get(name, ())
            if c.parent is None and c.kind in _BARE_KINDS and module in file_meta[c.file][2]
        ]
        return in_pkg[0] if len(in_pkg) == 1 else None
    if len(cands) == 1:
        return cands[0]
    best: SymbolNode | None = None
    best_score = -1
    for c in cands:
        c_parts = file_meta[c.file][2]
        score = max((sum(1 for p in parts if p in c_parts) for parts in caller_import_paths if module in parts), default=0)
        if score > best_score:
            best, best_score = c, score
    return best


def scan_directory(root_path: str | Path, extra_ignores: list[str] | None = None) -> CodeGraph:
    """Scan a codebase directory (or single source file) and return its resolved CodeGraph."""
    root = Path(root_path).resolve()
    files: list[FileSummary] = []
    parsed_files: list[tuple[str, ParsedFile]] = []
    all_nodes: list[SymbolNode] = []

    if root.is_file():
        compiled_patterns = _compile_ignore_patterns(extra_ignores or [])
        ignored = any(pattern.match(root.name) for pattern in compiled_patterns)
        analyzed = None if ignored else analyze_file(root, root.name)
        if analyzed is not None:
            lang, line_count, parsed = analyzed
            files.append(
                FileSummary(
                    path=root.name,
                    language=lang,
                    lines=line_count,
                    symbol_count=len(parsed.symbols),
                )
            )
            parsed_files.append((root.name, parsed))
            all_nodes.extend(parsed.symbols)
        root = root.parent
    else:
        patterns = _load_gitignore(root)
        if extra_ignores:
            patterns.extend(extra_ignores)
        compiled_patterns = _compile_ignore_patterns(patterns)

        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not _is_ignored(
                    f"{rel_dir}/{d}" if rel_dir != "." else d,
                    d,
                    compiled_patterns,
                )
                and not _is_virtualenv(Path(dirpath) / d)
            )

            for fname in sorted(filenames):
                dot = fname.rfind(".")
                if dot == -1 or fname[dot:].lower() not in EXTENSION_LANGUAGE:
                    continue

                rel_posix = f"{rel_dir}/{fname}" if rel_dir != "." else fname
                if _is_ignored(rel_posix, fname, compiled_patterns):
                    continue

                fpath = Path(dirpath) / fname
                analyzed = analyze_file(fpath, rel_posix)
                if analyzed is None:
                    continue

                lang, line_count, parsed = analyzed
                files.append(
                    FileSummary(
                        path=rel_posix,
                        language=lang,
                        lines=line_count,
                        symbol_count=len(parsed.symbols),
                    )
                )
                parsed_files.append((rel_posix, parsed))
                all_nodes.extend(parsed.symbols)

    by_file_and_name: dict[tuple[str, str], list[SymbolNode]] = defaultdict(list)
    by_name: dict[str, list[SymbolNode]] = defaultdict(list)
    node_map: dict[str, SymbolNode] = {}
    file_meta: dict[str, tuple[str, str, set[str]]] = {}

    for node in all_nodes:
        node_map[node.id] = node
        by_file_and_name[(node.file, node.name)].append(node)
        by_name[node.name].append(node)
        if node.file not in file_meta:
            c_path = Path(node.file)
            base = c_path.name.split(".", 1)[0]  # "offline.svelte.ts" -> "offline"
            stem = c_path.parent.name if base in {"__init__", "index"} else base
            parent_dir = c_path.parent.name
            file_meta[node.file] = (stem, parent_dir, set(c_path.with_suffix("").parts))

    edge_counts: Counter[tuple[str, str]] = Counter()
    resolve_cache: dict[tuple, SymbolNode | None] = {}
    file_lang = {f.path: f.language for f in files}
    direct_pairs: set[tuple[str, str]] = set()
    dispatch_pairs: set[tuple[str, str]] = set()

    # Class hierarchy (by class name) for virtual dispatch: `self.check()` in a base class also
    # reaches every override in project subclasses (class hierarchy analysis).
    children: dict[str, set[str]] = defaultdict(set)
    for _rel, _parsed in parsed_files:
        for class_id, bases in _parsed.class_bases.items():
            cls_node = node_map.get(class_id)
            if cls_node:
                for b in bases:
                    if b and b != cls_node.name:
                        children[b].add(cls_node.name)
    methods_by_class_name: dict[tuple[str, str], list[SymbolNode]] = defaultdict(list)
    for n in all_nodes:
        if n.kind == "method" and n.parent:
            methods_by_class_name[(n.parent, n.name)].append(n)

    bases_of: dict[str, set[str]] = defaultdict(set)
    for base, kids in children.items():
        for kid in kids:
            bases_of[kid].add(base)

    def ancestors(cls: str) -> set[str]:
        out: set[str] = set()
        todo = list(bases_of.get(cls, ()))
        while todo:
            c = todo.pop()
            if c not in out:
                out.add(c)
                todo.extend(bases_of.get(c, ()))
        return out

    def family_root(name: str) -> SymbolNode | None:
        """`tag.check(v)` on an untyped receiver: if every project method called `check` belongs
        to one class family, resolve to the family's root (overrides are added as dispatch)."""
        if name in _AMBIGUOUS_GLOBAL_NAMES:
            return None
        cands = [c for c in by_name.get(name, ()) if c.kind == "method" and c.parent and not _looks_like_test(c.file)]
        if len(cands) < 2:
            return None
        classes = {c.parent for c in cands}
        roots = [c for c in cands if not (ancestors(c.parent) & classes)]
        if len(roots) != 1:
            return None
        root = roots[0]
        if all(c is root or root.parent in ancestors(c.parent) for c in cands):
            return root
        return None

    # pytest fixtures across the repo (conftest.py and test modules): name -> produced type.
    fixture_votes: dict[str, set[str]] = defaultdict(set)
    for _rel, _parsed in parsed_files:
        for fname, ftype in _parsed.fixture_types.items():
            fixture_votes[fname].add(ftype)
    fixture_types = {k: next(iter(v)) for k, v in fixture_votes.items() if len(v) == 1}

    descendants_cache: dict[str, list[str]] = {}

    def descendants(cls: str) -> list[str]:
        cached = descendants_cache.get(cls)
        if cached is None:
            seen = {cls}
            order: list[str] = []
            todo = list(children.get(cls, ()))
            while todo:
                c = todo.pop()
                if c not in seen:
                    seen.add(c)
                    order.append(c)
                    todo.extend(children.get(c, ()))
            descendants_cache[cls] = cached = order
        return cached

    overrides_cache: dict[str, list[SymbolNode]] = {}

    def overrides(target: SymbolNode) -> list[SymbolNode]:
        """Same-named methods in project subclasses (at most 12), cached per target."""
        if target.kind != "method" or not target.parent or target.parent not in children:
            return []
        cached = overrides_cache.get(target.id)
        if cached is None:
            cached = []
            for cls in descendants(target.parent):
                for m in methods_by_class_name.get((cls, target.name), ()):
                    if m.id != target.id:
                        cached.append(m)
                if len(cached) >= 12:
                    break
            overrides_cache[target.id] = cached = cached[:12]
        return cached

    for rel_posix, parsed in parsed_files:
        import_paths = _build_import_paths(parsed.imports)
        split = parsed.split_calls

        def resolve(
            name: str,
            caller_node: SymbolNode | None,
            kinds: frozenset[str] | None,
            global_fallback: bool = True,
            strict_imports: bool = False,
        ) -> SymbolNode | None:
            key = (rel_posix, caller_node.id if caller_node else None, name, kinds, global_fallback, strict_imports)
            if key not in resolve_cache:
                resolve_cache[key] = _resolve_target(
                    name, caller_node, rel_posix, import_paths, by_file_and_name, by_name, file_meta,
                    kinds, global_fallback, strict_imports,
                )
            return resolve_cache[key]

        def module_member(module: str, name: str) -> SymbolNode | None:
            key = ("<module>", rel_posix, module, name)
            if key not in resolve_cache:
                resolve_cache[key] = _resolve_module_member(module, name, import_paths, by_name, file_meta)
            return resolve_cache[key]

        def add_edge(caller_id: str, target: SymbolNode | None, dispatch: bool = False) -> None:
            if target and target.id != caller_id:
                edge_counts[(caller_id, target.id)] += 1
                (dispatch_pairs if dispatch else direct_pairs).add((caller_id, target.id))

        consumed_per_caller: dict[str, Counter[str]] = defaultdict(Counter)
        for caller_id, qcallees in parsed.qualified_calls.items():
            caller_node = node_map.get(caller_id)
            for raw_owner, raw_meth in qcallees:
                resolved_owner = parsed.aliases.get(raw_owner, raw_owner)
                target = resolve(f"{resolved_owner}.{raw_meth}", caller_node, _MEMBER_KINDS if split else None)
                add_edge(caller_id, target)
                if split and target is not None:
                    for ov in overrides(target):
                        add_edge(caller_id, ov, dispatch=True)
                if not split:
                    # Legacy analyzers also list the method name in raw_calls; skip that duplicate.
                    consumed_per_caller[caller_id][raw_meth] += 1

        bare_kinds = _BARE_KINDS if split else None
        for caller_id, callees in parsed.raw_calls.items():
            caller_node = node_map.get(caller_id)
            skip_counts = consumed_per_caller.get(caller_id)
            for raw_callee in callees:
                if skip_counts and skip_counts[raw_callee] > 0:
                    skip_counts[raw_callee] -= 1
                    continue
                if (rel_posix, raw_callee) in by_file_and_name:
                    callee_name = raw_callee
                else:
                    callee_name = parsed.aliases.get(raw_callee, raw_callee)
                add_edge(caller_id, resolve(callee_name, caller_node, bare_kinds))

        if not split:
            # Structural analyzers only report which names occur beyond their declaration;
            # keep same-language symbols with those names out of the dead-code list.
            lang = file_lang.get(rel_posix)
            alive = {
                cand.id
                for name in parsed.refs
                for cand in by_name.get(name, ())
                if cand.language == lang and cand.kind != "class"
            }
            for nid in alive:
                node_map[nid].ref_count += 1
            continue

        # self.x() may hit an inherited method defined elsewhere; obj.x() on an untyped
        # receiver only matches methods in this file or in files it imports.
        member_names: set[str] = set()
        for calls, allow_global, strict in (
            (parsed.self_calls, True, False),
            (parsed.chain_calls, True, True),
            (parsed.attr_calls, False, True),
        ):
            for caller_id, methods in calls.items():
                caller_node = node_map.get(caller_id)
                for meth in methods:
                    member_names.add(meth)
                    target = resolve(meth, caller_node, _MEMBER_KINDS, allow_global, strict)
                    if target is None and calls is not parsed.self_calls:
                        target = family_root(meth)
                    add_edge(caller_id, target)
                    # self.m() and untyped receivers can be any subclass: add overrides (CHA).
                    if target is not None:
                        for ov in overrides(target):
                            add_edge(caller_id, ov, dispatch=True)

        if fixture_types:
            for caller_id, pairs in parsed.param_calls.items():
                caller_node = node_map.get(caller_id)
                for param, meth in pairs:
                    ftype = fixture_types.get(param)
                    if ftype:
                        target = resolve(f"{ftype}.{meth}", caller_node, _MEMBER_KINDS)
                        add_edge(caller_id, target)
                        if target is not None:
                            for ov in overrides(target):
                                add_edge(caller_id, ov, dispatch=True)

        for caller_id, pairs in parsed.submodule_calls.items():
            for module, name in pairs:
                add_edge(caller_id, module_member(module, name))

        for caller_id, pairs in parsed.module_calls.items():
            caller_node = node_map.get(caller_id)
            for module, name in pairs:
                target = module_member(module, name)
                if target is None:
                    # `from .globals import current_app` binds an object, not a module:
                    # treat `current_app.url_for()` as a method call on an untyped receiver.
                    target = resolve(name, caller_node, _MEMBER_KINDS, False, True)
                add_edge(caller_id, target)

        # Non-call references keep symbols out of the dead-code list without adding call edges.
        referenced: set[str] = set()
        for name in parsed.refs:
            if name not in by_name:
                continue
            real = parsed.aliases.get(name, name)
            # Same-file match of any callable kind: a method passed by name inside its class body
            # (`cmd.autocomplete("x")(_complete)`) is a reference too.
            local = [m for m in by_file_and_name.get((rel_posix, real), ()) if m.kind != "class"]
            if local:
                # Several same-named local helpers (`decorator`, `wrapper`): keep them all alive.
                referenced.update(m.id for m in local)
                continue
            target = resolve(real, None, _BARE_KINDS)
            if target:
                referenced.add(target.id)
        # Dead-code stays conservative: any `x.name()` keeps every method called `name` alive
        # (subclass overrides, duck typing, objects we could not type), without adding edges.
        for name in member_names | parsed.self_refs:
            for cand in by_name.get(name, ()):
                if cand.kind == "method":
                    referenced.add(cand.id)
        for name in parsed.self_refs:
            if name in by_name:
                target = resolve(name, None, _MEMBER_KINDS)
                if target:
                    referenced.add(target.id)
        for module, name in parsed.module_refs:
            target = module_member(module, name)
            if target:
                referenced.add(target.id)
        for nid in referenced:
            node_map[nid].ref_count += 1

    # Classes that extend something outside the repo (discord.py Cog/View, Django View, unittest,
    # React.Component, BaseHTTPRequestHandler...) get public methods called by that framework.
    project_classes = {n.name for n in all_nodes if n.kind == "class"}
    framework_classes: set[tuple[str, str]] = set()
    for _rel, parsed in parsed_files:
        for class_id, bases in parsed.class_bases.items():
            if any(b not in project_classes and b != "object" for b in bases):
                cls = node_map.get(class_id)
                if cls:
                    framework_classes.add((cls.file, cls.name))
    if framework_classes:
        for node in all_nodes:
            if (
                node.kind == "method"
                and (node.file, node.parent) in framework_classes
                and not node.name.startswith("_")
                and node.ref_count == 0
            ):
                node.ref_count = 1

    edges: list[CallEdge] = []
    file_edge_counts: Counter[tuple[str, str]] = Counter()
    for (src, tgt), count in sorted(edge_counts.items()):
        edges.append(CallEdge(source=src, target=tgt, call_count=count))
        src_node = node_map.get(src)
        tgt_node = node_map.get(tgt)
        if src_node:
            src_node.fan_out += 1
        if tgt_node:
            tgt_node.fan_in += 1
        if src_node and tgt_node and src_node.file != tgt_node.file:
            file_edge_counts[(src_node.file, tgt_node.file)] += count

    file_edges = [
        CallEdge(source=src_f, target=tgt_f, call_count=cnt)
        for (src_f, tgt_f), cnt in sorted(file_edge_counts.items())
    ]

    # Cycles are reported on direct calls only: virtual-dispatch edges (base method -> every
    # override) are real call paths but would turn template-method patterns into "cycles".
    dispatch_only = dispatch_pairs - direct_pairs
    cycles = _find_cycles(all_nodes, [e for e in edges if (e.source, e.target) not in dispatch_only])
    return CodeGraph(
        root=str(root),
        nodes=all_nodes,
        edges=edges,
        file_edges=file_edges,
        files=files,
        cycles=cycles,
        analyzer_engine="ast+treesitter" if has_treesitter() else "ast+structural",
    )
