"""Structural analyzer for JavaScript, TypeScript, and Svelte files."""

from __future__ import annotations

import bisect
import re
from collections import Counter

from ..models import SymbolNode
from .base import ParsedFile

_KEYWORDS = frozenset({
    "if", "else", "for", "while", "do", "switch", "case", "catch", "finally",
    "try", "return", "throw", "typeof", "instanceof", "new", "delete", "void",
    "await", "yield", "import", "export", "from", "class", "function", "super",
    "this", "constructor", "static", "async",
})

_SVELTE_SCRIPT_RE = re.compile(
    r"<script(?:\s[^>]*)?>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)
_IMPORT_RE = re.compile(r"""import\s+([^;]*?)\s+from\s+['"]([^'"]+)['"]""")
_NAMED_ALIAS_RE = re.compile(r"""([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)""")
_FUNC_DECL_RE = re.compile(
    r"""(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^\{]+)?\{""",
)
_ARROW_DECL_RE = re.compile(
    r"""(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::\s*[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^=]+)?=>\s*\{""",
)
_CLASS_DECL_RE = re.compile(
    r"""(?:export\s+(?:default\s+)?)?class\s+([A-Za-z_$][\w$]*)(?:\s+(?:extends|implements)\s+([A-Za-z_$][\w$.<> ,]*))?\s*\{""",
)
_METHOD_DECL_RE = re.compile(
    r"""(?:^|[\n;{}])\s*(?:(?:public|private|protected|static|async|override|readonly|get|set)\s+)*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^\{]+)?\{""",
)
_CLASS_ARROW_PROP_RE = re.compile(
    r"""(?:^|[\n;{}])\s*(?:(?:public|private|protected|static|override|readonly)\s+)*([A-Za-z_$][\w$]*)\s*(?::\s*[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^=]+)?=>\s*\{""",
)
_CALL_RE = re.compile(r"""(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(""")
_OBJ_METHOD_CALL_RE = re.compile(r"""(?<![.\w$])([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)\s*\(""")
_NEW_VAR_RE = re.compile(r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*new\s+([A-Za-z_$][\w$]*)\s*\(""")
_TS_TYPE_BIND_RE = re.compile(r"""(?<![.\w$])([A-Za-z_$][\w$]*)\s*:\s*([A-Z][A-Za-z0-9_$]*)""")


def _extract_svelte_scripts(source: str) -> str:
    """Keep only <script> contents while preserving original line numbers."""
    chars = list(source)
    keep = [False] * len(chars)
    for match in _SVELTE_SCRIPT_RE.finditer(source):
        for idx in range(match.start(1), match.end(1)):
            keep[idx] = True

    return "".join(ch if (keep[idx] or ch == "\n") else " " for idx, ch in enumerate(chars))


_STRIP_RE = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`'
    # Candidate regex literal; _strip_comments_and_strings decides from the preceding token.
    r'|(?P<rx>/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[A-Za-z]*)'
)
_REGEX_PREV_CHARS = frozenset("=(,:[!&|?{};")
_REGEX_PREV_WORDS = ("return", "typeof", "case", "yield", "await")


def _blank(txt: str) -> str:
    if "\n" not in txt:
        return " " * len(txt)
    return "\n".join(" " * len(part) for part in txt.split("\n"))


def _blank_template_text(tpl: str) -> str:
    """Blank a template literal's text but keep the code inside `${...}` (calls live there)."""
    out: list[str] = []
    i, n = 0, len(tpl)
    while i < n:
        if tpl.startswith("${", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if tpl[j] == "{":
                    depth += 1
                elif tpl[j] == "}":
                    depth -= 1
                j += 1
            expr = tpl[i + 2 : j - 1]
            # Blank strings/comments inside the expression without recursing into the full
            # stripper (calls in templates nested inside `${}` are rare and not worth a cycle).
            out.append("  " + _STRIP_RE.sub(lambda m: _blank(m.group(0)), expr) + " ")
            i = j
        else:
            ch = tpl[i]
            out.append("\n" if ch == "\n" else " ")
            i += 1
    return "".join(out)


def _regex_allowed_at(code: str, idx: int) -> bool:
    """A "/" starts a regex literal (not a division) when an expression is expected here."""
    j = idx - 1
    while j >= 0 and code[j] in " \t":
        j -= 1
    if j < 0 or code[j] == "\n" or code[j] in _REGEX_PREV_CHARS:
        return True
    return code[max(0, j - 5) : j + 1].endswith(_REGEX_PREV_WORDS)


def _strip_comments_and_strings(code: str) -> str:
    """Blank comments, strings, templates and regex literals, keeping exact offsets and newlines.

    Regex literals matter: `/\\{/` or `/x{2,/` would otherwise unbalance brace matching and
    swallow every function after it.
    """
    out: list[str] = []
    pos = 0
    search = _STRIP_RE.search
    while True:
        m = search(code, pos)
        if m is None:
            out.append(code[pos:])
            return "".join(out)
        start = m.start()
        if m.group("rx") is not None and not _regex_allowed_at(code, start):
            out.append(code[pos : start + 1])  # division operator: keep it, rescan after it
            pos = start + 1
            continue
        out.append(code[pos:start])
        token = m.group(0)
        if token.startswith("`") and "${" in token:
            out.append(_blank_template_text(token))  # keep `${expr}` code, blank the literal text
        else:
            out.append(_blank(token))
        pos = m.end()


def _find_matching_brace(code: str, open_idx: int) -> int:
    """Return index of closing '}' matching the '{' at open_idx."""
    depth = 0
    for idx in range(open_idx, len(code)):
        if code[idx] == "{":
            depth += 1
        elif code[idx] == "}":
            depth -= 1
            if depth == 0:
                return idx
    return len(code) - 1


def _build_line_index(code: str) -> list[int]:
    """Build sorted char offsets of all newlines using C-level str.find."""
    newlines: list[int] = []
    pos = code.find("\n")
    while pos != -1:
        newlines.append(pos)
        pos = code.find("\n", pos + 1)
    return newlines


def _line_at(newlines: list[int], idx: int) -> int:
    return bisect.bisect_left(newlines, idx) + 1


_DEFAULT_IMPORT_RE = re.compile(r"""^\s*([A-Za-z_$][\w$]*)\s*(?:,|$)""")
_NAMESPACE_IMPORT_RE = re.compile(r"""\*\s*as\s+([A-Za-z_$][\w$]*)""")
_REQUIRE_RE = re.compile(
    r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*require\(\s*['"]([^'"]+)['"]\s*\)"""
)
_IDENT_RE = re.compile(r"""(?<![.\w$])[A-Za-z_$][\w$]*""")
_MEMBER_RE = re.compile(r"""(?<![.\w$])([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)""")
_THIS_REF_RE = re.compile(r"""\bthis\.([A-Za-z_$][\w$]*)(?!\s*\()""")
# this.x() outside any detected method body, e.g. inside a constructor (not a symbol itself)
_THIS_CALL_RE = re.compile(r"""\bthis\.([A-Za-z_$][\w$]*)\s*\(""")


def _module_stem(spec: str) -> str:
    """'./utils/api.js' -> 'api', './store/index' -> 'store', 'lodash' -> 'lodash'."""
    parts = [p for p in spec.replace("\\", "/").split("/") if p not in {"", ".", ".."}]
    if not parts:
        return ""
    last = parts[-1].split(".", 1)[0]
    if last == "index" and len(parts) > 1:
        return parts[-2].split(".", 1)[0]
    return last


def _extract_calls(
    body: str, header: str, module_names: dict[str, str]
) -> tuple[list[str], list[str], list[str], list[tuple[str, str]], list[tuple[str, str]]]:
    """Split call sites into bare, this.x(), untyped obj.x(), typed Owner.x() and module.x() calls."""
    local_types: dict[str, str] = {}
    for var, cls_name in _TS_TYPE_BIND_RE.findall(header):
        local_types[var] = cls_name
    for var, cls_name in _NEW_VAR_RE.findall(body):
        local_types[var] = cls_name
    for var, cls_name in _TS_TYPE_BIND_RE.findall(body):
        local_types.setdefault(var, cls_name)

    bare = [m.group(1) for m in _CALL_RE.finditer(body) if m.group(1) not in _KEYWORDS]
    self_calls: list[str] = []
    attr_calls: list[str] = []
    qualified: list[tuple[str, str]] = []
    module_calls: list[tuple[str, str]] = []
    for m in _OBJ_METHOD_CALL_RE.finditer(body):
        obj, meth = m.group(1), m.group(2)
        if meth in _KEYWORDS:
            continue
        if obj == "this":
            self_calls.append(meth)
            continue
        owner = local_types.get(obj)
        if owner:
            qualified.append((owner, meth))
        elif obj in module_names:
            module_calls.append((module_names[obj], meth))
        elif obj[:1].isupper():
            qualified.append((obj, meth))
        else:
            attr_calls.append(meth)
    return bare, self_calls, attr_calls, qualified, module_calls


def _without_children(clean: str, start: int, end: int, children: list[tuple[int, int]]) -> str:
    """Return clean[start:end] with nested symbol declarations blanked out (calls belong to them)."""
    if not children:
        return clean[start:end]
    out: list[str] = []
    pos = start
    for c_start, c_end in children:
        out.append(clean[pos:c_start])
        out.append(_blank(clean[c_start : c_end + 1]))
        pos = c_end + 1
    out.append(clean[pos:end])
    return "".join(out)


def analyze_js(source: str, rel_path: str, language: str = "javascript") -> ParsedFile:
    """Analyze JS/TS/Svelte source code for symbols, methods, aliases, and call sites."""
    working = _extract_svelte_scripts(source) if language == "svelte" else source

    imports: list[str] = []
    aliases: dict[str, str] = {}
    module_names: dict[str, str] = {}  # `import api from './api'`, `import * as api`, `require()`
    for clause, mod in _IMPORT_RE.findall(working):
        imports.append(mod)
        for orig, alias in _NAMED_ALIAS_RE.findall(clause):
            aliases[alias] = orig
        stem = _module_stem(mod)
        for rx in (_DEFAULT_IMPORT_RE, _NAMESPACE_IMPORT_RE):
            bound = rx.search(clause)
            if bound and stem:
                module_names[bound.group(1)] = stem
    for var, mod in _REQUIRE_RE.findall(working):
        imports.append(mod)
        if _module_stem(mod):
            module_names[var] = _module_stem(mod)

    clean = _strip_comments_and_strings(working)
    newlines = _build_line_index(clean)

    # Collect raw spans: (decl_start, open_brace, close_brace, name, kind)
    raw_spans: list[tuple[int, int, int, str, str]] = []
    seen_open_braces: set[int] = set()

    def add_span(name: str, kind: str, decl_start: int, open_brace: int) -> int:
        close_idx = _find_matching_brace(clean, open_brace)
        if open_brace in seen_open_braces:
            return close_idx
        seen_open_braces.add(open_brace)
        raw_spans.append((decl_start, open_brace, close_idx, name, kind))
        return close_idx

    class_base_at: dict[int, list[str]] = {}
    expr_starts: set[int] = set()

    # 1. Classes and direct class body methods/arrow properties
    for match in _CLASS_DECL_RE.finditer(clean):
        if match.group(2):
            class_base_at[match.start()] = [
                b.strip().split("<", 1)[0].split(".")[-1] for b in match.group(2).split(",") if b.strip()
            ]
        class_open = match.end() - 1
        class_close = add_span(match.group(1), "class", match.start(), class_open)
        class_body = clean[class_open + 1 : class_close]
        offset = class_open + 1

        # Precompute depth array once for O(1) depth check at any match position
        depth_at: list[int] = [0] * (len(class_body) + 1)
        cur_depth = 0
        for i, ch in enumerate(class_body):
            depth_at[i] = cur_depth
            if ch == "{":
                cur_depth += 1
            elif ch == "}":
                cur_depth -= 1
        depth_at[len(class_body)] = cur_depth

        for pat in (_METHOD_DECL_RE, _CLASS_ARROW_PROP_RE):
            for m in pat.finditer(class_body):
                method_name = m.group(1)
                if method_name in _KEYWORDS:
                    continue
                # Check brace depth right at the method identifier start
                if depth_at[m.start(1)] != 0:
                    continue
                add_span(method_name, "method", offset + m.start(1), offset + m.end() - 1)

    # 2. Functions and const/let/var arrow functions (including nested scopes)
    for pattern in (_FUNC_DECL_RE, _ARROW_DECL_RE):
        for match in pattern.finditer(clean):
            add_span(match.group(1), "function", match.start(), match.end() - 1)
            if match.group(0).lstrip().startswith("export"):
                # Exported functions are the module's public API, including framework
                # conventions such as Cloudflare/Next.js `export function onRequest()`.
                expr_starts.add(match.start())
            if pattern is _FUNC_DECL_RE:
                # `return function render() {}`, `x = function f() {}`, `cb(function f() {})`:
                # a function expression is used as a value right where it is defined.
                before = clean[max(0, match.start() - 12) : match.start()].rstrip()
                if before.endswith(("=", "(", ",", ":", "?", "[", "return", "default", "||", "&&")):
                    expr_starts.add(match.start())

    # Sort by source position and compute hierarchical qualified IDs
    raw_spans.sort(key=lambda sp: sp[0])
    scope_stack: list[tuple[int, str, str]] = []  # (close_idx, name, kind)

    symbols: list[SymbolNode] = []
    raw_calls: dict[str, list[str]] = {}
    self_calls: dict[str, list[str]] = {}
    attr_calls: dict[str, list[str]] = {}
    qualified_calls: dict[str, list[tuple[str, str]]] = {}
    module_calls: dict[str, list[tuple[str, str]]] = {}
    class_bases: dict[str, list[str]] = {}
    seen_ids: set[str] = set()

    for idx, (decl_start, open_brace, close_idx, name, kind) in enumerate(raw_spans):
        while scope_stack and scope_stack[-1][0] < decl_start:
            scope_stack.pop()

        parent = scope_stack[-1][1] if scope_stack else None
        qname = ".".join([*(s[1] for s in scope_stack), name])
        sym_id = f"{rel_path}::{qname}"
        if sym_id in seen_ids:
            continue
        seen_ids.add(sym_id)

        symbols.append(
            SymbolNode(
                id=sym_id,
                name=name,
                kind=kind,
                file=rel_path,
                language=language,
                start_line=_line_at(newlines, decl_start),
                end_line=_line_at(newlines, close_idx),
                parent=parent,
                ref_count=1 if decl_start in expr_starts else 0,
            )
        )
        if kind == "class" and decl_start in class_base_at:
            class_bases[sym_id] = class_base_at[decl_start]
        if kind != "class":
            # Direct children only: their calls are attributed to them, not to this symbol.
            children: list[tuple[int, int]] = []
            for j in range(idx + 1, len(raw_spans)):
                c_start, c_close = raw_spans[j][0], raw_spans[j][2]
                if c_start > close_idx:
                    break
                if c_close <= close_idx and (not children or c_start > children[-1][1]):
                    children.append((c_start, c_close))
            body = _without_children(clean, open_brace + 1, close_idx, children)
            bare, this_calls, untyped, qcalls, mcalls = _extract_calls(
                body, clean[decl_start:open_brace], module_names
            )
            raw_calls[sym_id] = bare
            if this_calls:
                self_calls[sym_id] = this_calls
            if untyped:
                attr_calls[sym_id] = untyped
            if qcalls:
                qualified_calls[sym_id] = qcalls
            if mcalls:
                module_calls[sym_id] = mcalls

        scope_stack.append((close_idx, name, kind))

    # References that keep a symbol alive without a resolvable call edge: callbacks
    # (`el.onclick = handler`, `arr.map(fmt)`), exports and top-level calls (`init();`).
    # Every bare identifier occurrence beyond the declaration itself counts.
    merged: list[list[int]] = []  # union of function/method body ranges
    for b_open, b_close in sorted((sp[1], sp[2]) for sp in raw_spans if sp[4] != "class"):
        if merged and b_open <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b_close)
        else:
            merged.append([b_open, b_close])
    merged_starts = [r[0] for r in merged]

    def inside_body(pos: int) -> bool:
        i = bisect.bisect_right(merged_starts, pos) - 1
        return i >= 0 and merged[i][0] < pos < merged[i][1]

    occurrences = Counter(_IDENT_RE.findall(clean))
    # Dynamic dispatch by name: handlers["save"], emit("save"), actions: { save: "save" }
    occurrences.update(re.findall(r"""["'`]([A-Za-z_$][\w$]{1,60})["'`]""", working))
    if language == "svelte":
        # Handlers used from markup (`onclick={save}`, `on:click={save}`, `{#each items}`) live
        # outside <script>, which was blanked for parsing; count them as references.
        markup = _SVELTE_SCRIPT_RE.sub(" ", source)
        occurrences.update(re.findall(r"[A-Za-z_$][\w$]*", "".join(re.findall(r"\{[^{}]*\}", markup))))
    occurrences.subtract(Counter(sp[3] for sp in raw_spans))
    refs = {aliases.get(name, name) for name, cnt in occurrences.items() if cnt > 0 and name not in _KEYWORDS}
    module_refs = {
        (module_names[obj], attr)
        for obj, attr in _MEMBER_RE.findall(clean)
        if obj in module_names
    } if module_names else set()

    return ParsedFile(
        symbols=symbols,
        raw_calls=raw_calls,
        qualified_calls=qualified_calls,
        imports=imports,
        aliases=aliases,
        split_calls=True,
        self_calls=self_calls,
        attr_calls=attr_calls,
        module_calls=module_calls,
        refs=refs,
        self_refs=set(_THIS_REF_RE.findall(clean))
        | {m.group(1) for m in _THIS_CALL_RE.finditer(clean) if not inside_body(m.start())},
        module_refs=module_refs,
        class_bases=class_bases,
    )
