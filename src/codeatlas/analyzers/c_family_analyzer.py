"""Structural analyzer for Go, Rust, Java, and C/C++ source files."""

from __future__ import annotations

import re
from collections import Counter

from ..models import SymbolNode
from .base import ParsedFile
from .js_analyzer import (
    _build_line_index,
    _find_matching_brace,
    _line_at,
    _strip_comments_and_strings,
)

# Words that look like `name(...)` or `name(...) {` but are never user functions.
_SHARED_KEYWORDS = frozenset({
    "if", "else", "for", "while", "do", "switch", "case", "catch", "finally",
    "try", "return", "throw", "sizeof", "alignof", "typeof", "new", "delete",
    "class", "struct", "enum", "union", "interface", "static", "const",
    "super", "this",
})
# Keywords of one language are ordinary identifiers in another: `go()` or `select()` is a
# valid Java/C method, and `main` is a real entry point everywhere.
_LANG_KEYWORDS = {
    "go": frozenset({
        "if", "else", "for", "switch", "case", "return", "func", "go", "select", "chan", "defer",
        "package", "import", "range", "type", "struct", "interface", "map", "var", "const", "fmt",
    }),
    "rust": frozenset({
        "if", "else", "for", "while", "loop", "match", "return", "fn", "impl", "trait", "pub", "where",
        "use", "mod", "crate", "self", "Self", "super", "struct", "enum", "const", "static", "let", "mut",
        "as", "in", "unsafe", "async", "await", "move", "type", "dyn", "ref",
    }),
    "java": _SHARED_KEYWORDS | {"private", "protected", "public", "synchronized", "package", "import"},
    "c": _SHARED_KEYWORDS | {"printf"},
    "cpp": _SHARED_KEYWORDS | {"private", "protected", "public", "virtual", "override", "printf", "std"},
}
_C_FAMILY_KEYWORDS = frozenset().union(*_LANG_KEYWORDS.values())  # kept for backwards compatibility

# Go: func (r *Recv) Name(args) [ret] {  OR  func Name(args) [ret] {
_GO_FUNC_RE = re.compile(
    r"""(?:^|\n)\s*func\s+(?:\(\s*[A-Za-z_]\w*\s+\*?([A-Za-z_]\w*)\s*\)\s+)?([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\([^)]*\)[^{;]*\{""",
)
_GO_IMPORT_RE = re.compile(r'"([^"]+)"')

# Rust: [pub] [async] [unsafe] fn name[<T>](args) [-> Ret] [where ...] {
_RUST_STRUCT_IMPL_RE = re.compile(
    r"""(?:^|\n)\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|impl(?:\s*<[^>]*>)?(?:\s+[A-Za-z_][\w:<>]*\s+for)?)\s+([A-Za-z_]\w*)[^{;]*\{""",
)
_RUST_FN_RE = re.compile(
    r"""(?:^|\n)\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\([^)]*\)[^{;]*\{""",
)
_RUST_USE_RE = re.compile(r"""(?:^|\n)\s*use\s+([A-Za-z_][\w:]*)\s*;""")

# Java / C / C++ classes & functions/methods (no nested quantifiers to avoid ReDoS)
_CLASS_STRUCT_RE = re.compile(
    r"""(?:^|[\n;{}])\s*(?:(?:public|private|protected|abstract|final|static)\s+)*(?:class|struct|interface)\s+([A-Za-z_]\w*)[^{;]*\{""",
)
_CFAMILY_FUNC_RE = re.compile(
    r"""(?:^|[\n;{}])\s*(?:(?:public|private|protected|static|final|virtual|inline|explicit|constexpr|synchronized|native|async)\s+)*(?:[A-Za-z_~][\w:<>,*&]*\s+)+([A-Za-z_~][\w:]*(?:::[A-Za-z_~]\w*)?)\s*\([^;{}]*\)\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:throws\s+[A-Za-z0-9_.,\s]+)?\{""",
)
_JAVA_IMPORT_RE = re.compile(r"""(?:^|\n)\s*import\s+(?:static\s+)?([A-Za-z_][\w.]*)\s*;""")
_CPP_INCLUDE_RE = re.compile(r"""#\s*include\s*[<"]([^>"]+)[>"]""")

_CALL_RE = re.compile(r"""(?<![.\w:])([A-Za-z_]\w*)\s*\(""")
_IDENT_RE = re.compile(r"""[A-Za-z_]\w*""")
_ANNOTATION_BEFORE_RE = re.compile(r"""@[A-Za-z_][\w.]*(?:\([^)]*\))?\s*$""")
# Called by the runtime, the OS or an interface contract rather than by visible code.
_IMPLICIT_NAMES = {
    "go": {"main", "init", "ServeHTTP", "String", "Error", "Less", "Len", "Swap"},
    "rust": {"main"},
    "java": {"main", "run", "call", "toString", "equals", "hashCode", "compareTo", "close"},
    "c": {"main"},
    "cpp": {"main"},
}
_MEMBER_CALL_RE = re.compile(r"""(?:\.|->|::)([A-Za-z_]\w*)\s*\(""")


def _extract_calls(body: str, keywords: frozenset[str] = _C_FAMILY_KEYWORDS) -> list[str]:
    calls = [m.group(1) for m in _CALL_RE.finditer(body) if m.group(1) not in keywords]
    calls.extend(m.group(1) for m in _MEMBER_CALL_RE.finditer(body) if m.group(1) not in keywords)
    return calls


def _innermost_parent(pos: int, spans: list[tuple[int, int, str]]) -> str | None:
    """Return the innermost enclosing class/impl name for pos."""
    best_span = None
    best_name = None
    for ob, cb, cname in spans:
        if ob < pos < cb:
            size = cb - ob
            if best_span is None or size < best_span:
                best_span = size
                best_name = cname
    return best_name


def _inside_any_span(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(ob < pos < cb for ob, cb in spans)


def _has_attribute_above(code: str, pos: int) -> bool:
    """Rust `#[test]`, `#[tokio::main]`, `#[tool(...)]`, `#[get("/")]` on the lines above a fn."""
    line_start = code.rfind("\n", 0, pos)
    above = code[max(0, line_start - 800) : max(0, line_start)].split("\n")[-6:]
    for line in reversed(above):
        stripped = line.strip()
        if not stripped or stripped.startswith("///") or stripped.startswith("//"):
            continue
        if stripped.startswith("#[") or stripped.endswith(")]") or stripped.endswith("]"):
            return True
        break
    return False


_STRING_IDENT_RE = re.compile(r"""["']([A-Za-z_]\w{1,60})["']""")


def analyze_c_family(source: str, rel_path: str, language: str) -> ParsedFile:
    """Analyze Go, Rust, Java, or C/C++ source code into symbols and call sites."""
    keywords = _LANG_KEYWORDS.get(language, _C_FAMILY_KEYWORDS)
    imports: list[str] = []
    if language == "go":
        imports.extend(_GO_IMPORT_RE.findall(source))
    elif language == "rust":
        imports.extend(m.replace("::", "/") for m in _RUST_USE_RE.findall(source))
    elif language == "java":
        imports.extend(_JAVA_IMPORT_RE.findall(source))
    elif language in {"c", "cpp"}:
        imports.extend(_CPP_INCLUDE_RE.findall(source))

    clean = _strip_comments_and_strings(source)
    newlines = _build_line_index(clean)

    symbols: list[SymbolNode] = []
    raw_calls: dict[str, list[str]] = {}
    seen_ids: set[str] = set()

    implicit_names = _IMPLICIT_NAMES.get(language, set())

    def annotated(decl_start: int) -> bool:
        """Java/C# style `@GetMapping(...)` / `@Override` / `@Test` right before a method."""
        line_start = clean.rfind("\n", 0, decl_start)
        prefix = clean[max(0, line_start - 300) : max(0, line_start)].rstrip()
        same_line = clean[line_start + 1 : decl_start]
        return bool(_ANNOTATION_BEFORE_RE.search(prefix)) or "@" in same_line

    def register(
        name: str,
        kind: str,
        decl_start: int,
        open_brace: int,
        parent: str | None = None,
        implicit: bool = False,
    ) -> int:
        close_idx = _find_matching_brace(clean, open_brace)
        qname = f"{parent}.{name}" if parent else name
        sym_id = f"{rel_path}::{qname}"
        if sym_id in seen_ids:
            return close_idx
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
                ref_count=1 if kind != "class" and (implicit or name in implicit_names) else 0,
            )
        )
        if kind != "class":
            raw_calls[sym_id] = _extract_calls(clean[open_brace + 1 : close_idx], keywords)
        return close_idx

    if language == "go":
        for m in _GO_FUNC_RE.finditer(clean):
            recv, name = m.group(1), m.group(2)
            kind = "method" if recv else "function"
            register(name, kind, m.start(2), m.end() - 1, parent=recv)

    elif language == "rust":
        impl_spans: list[tuple[int, int, str]] = []
        trait_impl_spans: list[tuple[int, int]] = []
        for m in _RUST_STRUCT_IMPL_RE.finditer(clean):
            cname = m.group(1)
            open_b = m.end() - 1
            close_b = _find_matching_brace(clean, open_b)
            register(cname, "class", m.start(1), open_b)
            impl_spans.append((open_b, close_b, cname))
            if re.search(r"\bimpl\b[^{]*\bfor\b", m.group(0)):
                # `impl Trait for Type`: methods are invoked through the trait (framework hooks).
                trait_impl_spans.append((open_b, close_b))

        fn_spans: list[tuple[int, int]] = []
        for m in _RUST_FN_RE.finditer(clean):
            fn_name = m.group(1)
            pos = m.start(1)
            if _inside_any_span(pos, fn_spans):
                continue
            parent = _innermost_parent(pos, impl_spans)
            open_b = m.end() - 1
            close_b = register(
                fn_name,
                "method" if parent else "function",
                pos,
                open_b,
                parent=parent,
                implicit=_inside_any_span(pos, trait_impl_spans) or _has_attribute_above(clean, pos),
            )
            fn_spans.append((open_b, close_b))

    else:
        # Java, C, C++
        class_spans: list[tuple[int, int, str]] = []
        for m in _CLASS_STRUCT_RE.finditer(clean):
            cname = m.group(1)
            if cname in keywords:
                continue
            open_b = m.end() - 1
            close_b = register(cname, "class", m.start(1), open_b)
            class_spans.append((open_b, close_b, cname))

        fn_spans = []
        for m in _CFAMILY_FUNC_RE.finditer(clean):
            raw_name = m.group(1)
            pos = m.start(1)
            if _inside_any_span(pos, fn_spans):
                continue

            parent: str | None = None
            fname = raw_name
            if "::" in raw_name:
                parts = raw_name.split("::")
                parent = parts[-2]
                fname = parts[-1]
            else:
                parent = _innermost_parent(pos, class_spans)

            if fname in keywords:
                continue

            open_b = m.end() - 1
            close_b = register(
                fname,
                "method" if parent else "function",
                pos,
                open_b,
                parent=parent,
                implicit=language == "java" and annotated(m.start(1)),
            )
            fn_spans.append((open_b, close_b))

    symbols.sort(key=lambda s: s.start_line)
    # Names used anywhere beyond their own declaration (handlers passed to routers such as
    # `post(auth::register)`, function pointers, callbacks) keep symbols out of dead code.
    occurrences = Counter(_IDENT_RE.findall(clean))
    # Names referenced from strings: serde `default = "default_scopes"`, reflection, registries.
    occurrences.update(_STRING_IDENT_RE.findall(source))
    occurrences.subtract(Counter(sym.name for sym in symbols))
    refs = {name for name, cnt in occurrences.items() if cnt > 0 and name not in keywords}
    return ParsedFile(symbols=symbols, raw_calls=raw_calls, imports=imports, refs=refs)
